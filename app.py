import re
import streamlit as st
import pandas as pd
import requests

st.set_page_config(page_title="鈞泰升降台管理系統", page_icon="🏗️", layout="wide")

GAS_URL = st.secrets["gas_url"]
API_TOKEN = st.secrets["api_token"]


def normalize_key(val):
    """統一格式化唯一編號（去空白、轉大寫；空白或 N/A 視為無編號）。"""
    s = str(val).strip().upper()
    return "" if s in ("", "N/A", "NONE", "NAN") else s


def normalize_floor(val):
    """統一樓層名稱（例如 8f / 8F / 8樓 -> 8F，Gf -> GF）。"""
    s = str(val).strip().upper()
    if not s or s in ("NAN", "NONE"):
        return "未填寫"
    if s in ("G", "GF", "G/F", "地下"):
        return "GF"
    m_b = re.match(r"^B(\d+)(?:F|/F|樓)?$", s)
    if m_b:
        return f"B{int(m_b.group(1))}"
    m_f = re.match(r"^(\d+)(?:F|/F|樓)$", s)
    if m_f:
        return f"{int(m_f.group(1))}F"
    return s


def floor_sort_key(floor_label):
    """樓層邏輯排序：B2 < B1 < GF < 1F < 2F ... < 其他 < 未填寫。"""
    if floor_label == "未填寫":
        return (3, 9999, floor_label)
    if floor_label == "GF":
        return (1, 0, floor_label)
    m_b = re.match(r"^B(\d+)$", floor_label)
    if m_b:
        return (0, -int(m_b.group(1)), floor_label)
    m_f = re.match(r"^(\d+)F$", floor_label)
    if m_f:
        return (1, int(m_f.group(1)), floor_label)
    return (2, 0, floor_label)


@st.cache_data(ttl=60)
def get_worksheet_names():
    resp = requests.get(GAS_URL, params={"token": API_TOKEN}, timeout=20)
    data = resp.json()
    if data.get("status") != "ok":
        raise RuntimeError(data.get("message", "讀取工作表清單失敗"))
    return data["sheets"]


@st.cache_data(ttl=60)
def load_sheet_data(ws_name):
    resp = requests.get(
        GAS_URL, params={"token": API_TOKEN, "sheet": ws_name}, timeout=20
    )
    data = resp.json()
    if data.get("status") != "ok":
        raise RuntimeError(data.get("message", "讀取資料失敗"))

    all_values = data["values"]
    header_row_idx = None
    for idx, row in enumerate(all_values):
        if any(cell.strip() == "Permit No." for cell in row):
            header_row_idx = idx
            break

    if header_row_idx is None:
        return None, None

    raw_headers = [h.strip() for h in all_values[header_row_idx]]
    headers = [h if h else f"Col_{i+1}" for i, h in enumerate(raw_headers)]

    records = []
    sheet_row_numbers = []
    for r_idx in range(header_row_idx + 1, len(all_values)):
        row = all_values[r_idx]
        row = row + [""] * (len(headers) - len(row))
        row = row[: len(headers)]
        if not any(cell.strip() for cell in row):
            continue
        records.append(row)
        sheet_row_numbers.append(r_idx + 1)

    df = pd.DataFrame(records, columns=headers)
    df.insert(0, "_sheet_row", sheet_row_numbers)
    return df, headers


def update_cells_batch(ws_name, updates):
    payload = {
        "token": API_TOKEN,
        "sheet": ws_name,
        "action": "update",
        "updates": [
            {"row": r, "col": c, "value": val} for r, c, val in updates
        ],
    }
    resp = requests.post(GAS_URL, json=payload, timeout=20)
    data = resp.json()
    if data.get("status") != "ok":
        raise RuntimeError(data.get("message", "更新失敗"))
    st.cache_data.clear()
    return data.get("updated", len(updates))


def append_new_row(ws_name, headers, new_row_dict):
    payload = {
        "token": API_TOKEN,
        "sheet": ws_name,
        "action": "append",
        "row_values": [new_row_dict.get(h, "") for h in headers],
    }
    resp = requests.post(GAS_URL, json=payload, timeout=20)
    data = resp.json()
    if data.get("status") != "ok":
        raise RuntimeError(data.get("message", "新增失敗"))
    st.cache_data.clear()


# ==================== 主畫面 ====================
st.markdown("""
<style>
  .block-container {padding-top: 1.4rem; padding-bottom: 2.5rem; max-width: 1500px;}
  [data-testid="stMetric"] {background: #f5f8fc; border: 1px solid #e6edf5; padding: 14px 16px; border-radius: 12px;}
  div[data-testid="stTabs"] button {font-weight: 650;}
  div[data-testid="stForm"] {border: 1px solid #e3eaf2; border-radius: 12px; padding: 1rem;}
  @media (max-width: 700px) { .block-container {padding-left: 1rem; padding-right: 1rem;} }
</style>
""", unsafe_allow_html=True)
st.title("🏗️ 鈞泰升降台總表管理")
st.caption("快速查看設備位置、調動樓層及管理升降台資料")

try:
    ws_names = get_worksheet_names()
except Exception as e:
    st.error(f"無法連接 Google Apps Script，請檢查 Secrets 設定：{e}")
    st.stop()

selected_ws = st.sidebar.selectbox("選擇工作表", ws_names, index=0)
if st.sidebar.button("🔄 重新整理資料", use_container_width=True):
    st.cache_data.clear()
    st.rerun()

df, headers = load_sheet_data(selected_ws)
if df is None:
    st.warning(f"工作表「{selected_ws}」找不到 `Permit No.` 表頭，請選擇其他工作表。")
    st.stop()

permit_col = "Permit No."
owner_col = "Owner No."
in_site_col = "In Site Y(位置) / X"
exp_status_col = "Exp. In a month"

active_df = df[
    (df.get(owner_col, "").astype(str).str.strip() != "")
    | (df.get("S/N", "").astype(str).str.strip() != "")
].copy()

# 建立現有 Permit No. 與 Owner No. 對照表：{標準化編號: _sheet_row}
existing_permits = {}
existing_owners = {}
for _, r in df.iterrows():
    s_row = int(r["_sheet_row"])
    if permit_col in df.columns:
        p_key = normalize_key(r[permit_col])
        if p_key:
            existing_permits[p_key] = s_row
    if owner_col in df.columns:
        o_key = normalize_key(r[owner_col])
        if o_key:
            existing_owners[o_key] = s_row

col1, col2, col3, col4 = st.columns(4)
col1.metric("總記錄數", len(active_df))
if in_site_col in active_df.columns:
    col2.metric("在場 (Y)", int((active_df[in_site_col].str.upper().str.strip() == "Y").sum()))
if exp_status_col in active_df.columns:
    col3.metric("⚠️ 即將/已到期", int(active_df[exp_status_col].str.contains("即將到期|已到期|過期", na=False).sum()))
if "Remark" in active_df.columns:
    normalized_floors = active_df["Remark"].apply(normalize_floor)
    col4.metric("分佈樓層數", int(normalized_floors[normalized_floors != "未填寫"].nunique()))

st.divider()

tab0, tab1, tab2, tab3 = st.tabs([
    "🏢 各樓層車輛分佈",
    "📱 快速單筆修改",
    "📊 整表篩選與批次修改",
    "➕ 新增 / 覆蓋升降台",
])

# ==================== Tab 0: 各樓層車輛分佈 ====================
with tab0:
    if "Remark" not in active_df.columns:
        st.warning("此工作表沒有 `Remark`（樓層）欄位。")
    else:
        only_in_site = st.checkbox("只顯示在場升降台 (In Site = Y)", value=True)
        floor_df = active_df.copy()
        if only_in_site and in_site_col in floor_df.columns:
            floor_df = floor_df[floor_df[in_site_col].str.upper().str.strip() == "Y"]

        floor_df["_floor"] = floor_df["Remark"].apply(normalize_floor)

        # 按樓層分組彙總
        summary_rows = []
        unique_floors = sorted(floor_df["_floor"].unique(), key=floor_sort_key)

        for fl in unique_floors:
            sub = floor_df[floor_df["_floor"] == fl]
            owners = []
            for _, r in sub.iterrows():
                o_no = str(r.get(owner_col, "")).strip()
                p_no = str(r.get(permit_col, "")).strip()
                # 若沒有 Owner No. (例如 N/A)，則顯示 Permit No. 方便辨識
                owners.append(o_no if o_no and o_no.upper() != "N/A" else f"Permit#{p_no}")

            summary_rows.append({
                "樓層": fl,
                "車輛數 (部)": len(sub),
                "Owner No. 清單": ", ".join(owners),
            })

        summary_df = pd.DataFrame(summary_rows)

        st.subheader(f"各樓層統計（共 {len(floor_df)} 部）")
        st.dataframe(
            summary_df,
            use_container_width=True,
            hide_index=True,
            column_config={
                "樓層": st.column_config.TextColumn("樓層", width="small"),
                "車輛數 (部)": st.column_config.NumberColumn("數量 (部)", width="small"),
                "Owner No. 清單": st.column_config.TextColumn("Owner No. 清單", width="large"),
            },
        )

        # 點選指定樓層查看詳細清單
        st.divider()
        st.subheader("🔎 樓層設備清單")
        pick_floor = st.selectbox("查看哪個樓層", ["全部樓層"] + unique_floors, key="floor_detail_pick")
        detail_df = floor_df if pick_floor == "全部樓層" else floor_df[floor_df["_floor"] == pick_floor]
        show_cols = [c for c in [permit_col, owner_col, "Model", "Remark", exp_status_col, "Exp. Date", in_site_col] if c in detail_df.columns]
        st.dataframe(detail_df[show_cols], use_container_width=True, hide_index=True)

        # 快速調動樓層：僅更新 Remark 欄，不必進入整筆資料編輯
        st.divider()
        st.subheader("🚚 快速調動樓層")
        st.caption("選擇升降台和新樓層後按儲存，只會更新該筆資料的 Remark（樓層 / 位置）。")
        if "Remark" not in headers:
            st.warning("目前工作表沒有 Remark 欄位，無法使用樓層調動功能。")
        elif active_df.empty:
            st.info("目前沒有可調動的升降台記錄。")
        else:
            move_options = active_df.apply(
                lambda r: f"Permit #{str(r.get(permit_col, '')).strip() or '—'}  ·  Owner {str(r.get(owner_col, '')).strip() or '—'}  ·  目前：{normalize_floor(r.get('Remark', ''))}",
                axis=1,
            ).tolist()
            move_floors = [f for f in unique_floors if f != "未填寫"]
            common_floor_choices = sorted(set(move_floors + ["GF", "1F", "2F", "3F", "4F", "5F", "6F", "7F", "8F", "9F", "10F"]), key=floor_sort_key)
            with st.form("quick_floor_move_form"):
                move_idx = st.selectbox("選擇要調動的升降台", range(len(move_options)), format_func=lambda i: move_options[i], key="move_vehicle")
                move_row = active_df.iloc[move_idx]
                current_floor = normalize_floor(move_row.get("Remark", ""))
                floor_choices = [f for f in common_floor_choices if f != current_floor] + ["自訂樓層"]
                target_choice = st.selectbox("新樓層 / 位置", floor_choices, key="move_target_floor")
                custom_floor_input = st.text_input("自訂樓層名稱（選「自訂樓層」時填寫）", placeholder="例如：B3、12F、天台", key="move_custom_floor")
                if st.form_submit_button("📍 確認調動樓層", type="primary", use_container_width=True):
                    new_floor = normalize_floor(custom_floor_input) if target_choice == "自訂樓層" else target_choice
                    if not new_floor or new_floor == "未填寫":
                        st.error("請輸入有效的新樓層名稱。")
                    elif new_floor == current_floor:
                        st.info("新樓層與目前位置相同，無需更新。")
                    else:
                        row_number = int(move_row["_sheet_row"])
                        try:
                            count = update_cells_batch(selected_ws, [(row_number, headers.index("Remark") + 1, new_floor)])
                            st.success(f"已將設備由 {current_floor} 調動至 {new_floor}（更新 {count} 個儲存格）。")
                            st.rerun()
                        except Exception as e:
                            st.error(f"樓層更新失敗：{e}")

        # 一鍵複製純文字格式（適合發送 WhatsApp / Telegram）
        with st.expander("📋 複製樓層分佈文字清單（WhatsApp / Telegram 用）"):
            lines = [f"【{selected_ws} 樓層分佈｜共 {len(floor_df)} 部】"]
            for row in summary_rows:
                lines.append(f"{row['樓層']} ({row['車輛數 (部)']}部): {row['Owner No. 清單']}")
            st.code("\n".join(lines), language="text")

# ==================== Tab 1: 快速單筆修改 ====================
with tab1:
    q_owner = st.query_params.get("owner_no", "").strip()
    q_permit = st.query_params.get("permit", "").strip()

    search_text = st.text_input(
        "🔍 搜尋 Permit No. / Owner No. / S/N / 樓層",
        value=q_owner or q_permit,
        placeholder="例如：BSL2652 或 8f 或 12",
    )

    filtered = df.copy()
    if search_text.strip():
        mask = filtered.drop(columns=["_sheet_row"]).apply(
            lambda row: row.astype(str).str.contains(search_text.strip(), case=False, na=False).any(),
            axis=1,
        )
        filtered = filtered[mask]

    if filtered.empty:
        st.info("找不到符合條件的升降台。")
    else:
        options = filtered.apply(
            lambda r: f"#{r.get(permit_col, '')} | {r.get(owner_col, '')} | {r.get('Model', '')} | 位置: {r.get('Remark', '')} (第 {r['_sheet_row']} 行)",
            axis=1,
        ).tolist()

        selected_idx = st.selectbox("選擇要修改的升降台", range(len(options)), format_func=lambda i: options[i])
        target_row = filtered.iloc[selected_idx]
        sheet_row = int(target_row["_sheet_row"])

        with st.form("single_edit_form"):
            st.subheader(f"編輯 Permit #{target_row.get(permit_col, '')}（{target_row.get(owner_col, '')}）")
            c1, c2 = st.columns(2)
            new_values = {}

            priority_fields = [
                "Remark",
                in_site_col,
                "Exam. Date",
                "Exp. Date",
                "Certificate Number",
                "Form no.",
                "RPE No.",
            ]
            skip_fields = {exp_status_col}

            editable_priority = [f for f in priority_fields if f in headers]
            other_fields = [f for f in headers if f not in editable_priority and f not in skip_fields]

            for i, col_name in enumerate(editable_priority):
                target_col = c1 if i % 2 == 0 else c2
                label = "樓層 / 位置 (Remark)" if col_name == "Remark" else col_name
                new_values[col_name] = target_col.text_input(label, value=str(target_row[col_name]))

            with st.expander("展開其他基本資料（Permit No.、Owner No.、型號、S/N 等）"):
                oc1, oc2 = st.columns(2)
                for i, col_name in enumerate(other_fields):
                    target_col = oc1 if i % 2 == 0 else oc2
                    new_values[col_name] = target_col.text_input(col_name, value=str(target_row[col_name]))

            if st.form_submit_button("💾 儲存修改至 Google Sheets", type="primary", use_container_width=True):
                errors = []
                new_permit_key = normalize_key(new_values.get(permit_col, ""))
                new_owner_key = normalize_key(new_values.get(owner_col, ""))

                if new_permit_key and new_permit_key in existing_permits and existing_permits[new_permit_key] != sheet_row:
                    errors.append(f"Permit No. `{new_values[permit_col]}` 已存在於第 {existing_permits[new_permit_key]} 行")
                if new_owner_key and new_owner_key in existing_owners and existing_owners[new_owner_key] != sheet_row:
                    errors.append(f"Owner No. `{new_values[owner_col]}` 已存在於第 {existing_owners[new_owner_key]} 行")

                if errors:
                    st.error("❌ 不能重複：" + "；".join(errors))
                else:
                    updates = []
                    for col_name, new_val in new_values.items():
                        if new_val != str(target_row[col_name]):
                            updates.append((sheet_row, headers.index(col_name) + 1, new_val))

                    if updates:
                        count = update_cells_batch(selected_ws, updates)
                        st.success(f"✅ 已成功更新 {count} 個儲存格！")
                        st.rerun()
                    else:
                        st.info("沒有任何內容變更。")

# ==================== Tab 2: 整表篩選與批次修改 ====================
with tab2:
    fc1, fc2, fc3 = st.columns(3)
    with fc1:
        floor_filter = st.text_input("按樓層 (Remark) 篩選", placeholder="例如：8f")
    with fc2:
        status_options = ["全部"] + sorted(df[exp_status_col].dropna().unique().tolist()) if exp_status_col in df.columns else ["全部"]
        status_filter = st.selectbox("到期狀態篩選", status_options)
    with fc3:
        site_options = ["全部"] + sorted(df[in_site_col].dropna().unique().tolist()) if in_site_col in df.columns else ["全部"]
        site_filter = st.selectbox("在場狀態篩選", site_options)

    view_df = df.copy()
    if floor_filter.strip() and "Remark" in view_df.columns:
        view_df = view_df[view_df["Remark"].str.contains(floor_filter.strip(), case=False, na=False)]
    if status_filter != "全部" and exp_status_col in view_df.columns:
        view_df = view_df[view_df[exp_status_col] == status_filter]
    if site_filter != "全部" and in_site_col in view_df.columns:
        view_df = view_df[view_df[in_site_col] == site_filter]

    disabled_cols = ["_sheet_row"] + ([exp_status_col] if exp_status_col in headers else [])

    edited_df = st.data_editor(
        view_df,
        use_container_width=True,
        hide_index=True,
        disabled=disabled_cols,
        column_config={"_sheet_row": st.column_config.NumberColumn("行號", width="small")},
        key=f"editor_{selected_ws}",
    )

    if st.button("💾 儲存所有表格修改", type="primary"):
        merged_df = df.set_index("_sheet_row").copy()
        merged_df.update(edited_df.set_index("_sheet_row"))

        duplicate_errors = []
        for check_col in [permit_col, owner_col]:
            if check_col not in merged_df.columns:
                continue
            seen = {}
            for s_row, val in merged_df[check_col].items():
                key = normalize_key(val)
                if not key:
                    continue
                if key in seen:
                    duplicate_errors.append(f"{check_col} `{val}` 重複（第 {seen[key]} 行與第 {s_row} 行）")
                    break
                seen[key] = s_row

        if duplicate_errors:
            st.error("❌ 儲存取消：" + "；".join(duplicate_errors))
        else:
            updates = []
            for idx in view_df.index:
                sheet_row = int(view_df.loc[idx, "_sheet_row"])
                for col_name in headers:
                    if col_name in disabled_cols:
                        continue
                    old_val = str(view_df.loc[idx, col_name])
                    new_val = str(edited_df.loc[idx, col_name])
                    if new_val != old_val:
                        updates.append((sheet_row, headers.index(col_name) + 1, new_val))

            if updates:
                count = update_cells_batch(selected_ws, updates)
                st.success(f"✅ 已批次更新 {count} 個儲存格！")
                st.rerun()
            else:
                st.info("未偵測到任何修改。")

# ==================== Tab 3: 新增 / 覆蓋升降台 ====================
with tab3:
    st.info("💡 **雙重唯一規則**：`Permit No.` 與 `Owner No.` 皆為唯一。若其中任一編號已存在，儲存時將**直接覆蓋該行原有資料**（留空欄位保留舊值）。")

    with st.form("add_or_overwrite_form"):
        st.subheader(f"新增或覆蓋記錄至「{selected_ws}」")
        ac1, ac2 = st.columns(2)
        new_record = {}
        for i, col_name in enumerate(headers):
            if col_name == exp_status_col:
                continue
            target_col = ac1 if i % 2 == 0 else ac2
            default_val = "1" if col_name == "QTY" else ("Y" if col_name == in_site_col else "")
            new_record[col_name] = target_col.text_input(col_name, value=default_val, key=f"add_{col_name}")

        if st.form_submit_button("💾 儲存（重複自動覆蓋）", type="primary", use_container_width=True):
            raw_permit = new_record.get(permit_col, "").strip()
            raw_owner = new_record.get(owner_col, "").strip()
            norm_permit = normalize_key(raw_permit)
            norm_owner = normalize_key(raw_owner)

            if not norm_permit and not norm_owner:
                st.error("請至少填寫 Permit No. 或 Owner No.")
            else:
                permit_row = existing_permits.get(norm_permit) if norm_permit else None
                owner_row = existing_owners.get(norm_owner) if norm_owner else None

                if permit_row and owner_row and permit_row != owner_row:
                    st.error(
                        f"❌ 編號衝突：Permit No. `{raw_permit}` 屬於第 {permit_row} 行，"
                        f"但 Owner No. `{raw_owner}` 屬於第 {owner_row} 行！請核對後再儲存。"
                    )
                elif permit_row or owner_row:
                    target_sheet_row = permit_row or owner_row
                    old_row = df[df["_sheet_row"] == target_sheet_row].iloc[0]

                    updates = []
                    for col_name, new_val in new_record.items():
                        if col_name == exp_status_col:
                            continue
                        if new_val.strip() != "" and new_val != str(old_row[col_name]):
                            updates.append((target_sheet_row, headers.index(col_name) + 1, new_val))

                    if updates:
                        count = update_cells_batch(selected_ws, updates)
                        st.success(f"🔄 偵測到重複編號，已覆蓋第 {target_sheet_row} 行（共更新 {count} 欄）！")
                        st.rerun()
                    else:
                        st.info(f"資料已存在於第 {target_sheet_row} 行，且沒有需要更新的欄位。")
                else:
                    append_new_row(selected_ws, headers, new_record)
                    st.success(f"✅ 已成功新增升降台（Permit: `{raw_permit}` / Owner: `{raw_owner}`）！")
                    st.rerun()