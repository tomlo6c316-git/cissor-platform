import streamlit as st
import pandas as pd
import requests

st.set_page_config(page_title="鈞泰升降台管理系統", page_icon="🏗️", layout="wide")

GAS_URL = st.secrets["gas_url"]
API_TOKEN = st.secrets["api_token"]


def normalize_owner_no(val):
    """統一格式化 Owner No. 用於比對（去空白、轉大寫；空白或 N/A 視為無編號）。"""
    s = str(val).strip().upper()
    return "" if s in ("", "N/A", "NONE", "NAN") else s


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
st.title("🏗️ 鈞泰升降台總表管理")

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

owner_col = "Owner No."
in_site_col = "In Site Y(位置) / X"
exp_status_col = "Exp. In a month"

active_df = df[
    (df.get(owner_col, "").astype(str).str.strip() != "")
    | (df.get("S/N", "").astype(str).str.strip() != "")
]

# 建立現有 Owner No. 對照表：{標準化 Owner No.: _sheet_row}
existing_owners = {}
if owner_col in df.columns:
    for _, r in df.iterrows():
        norm_id = normalize_owner_no(r[owner_col])
        if norm_id:
            existing_owners[norm_id] = int(r["_sheet_row"])

col1, col2, col3, col4 = st.columns(4)
col1.metric("總記錄數", len(active_df))
if in_site_col in active_df.columns:
    col2.metric("在場 (Y)", int((active_df[in_site_col].str.upper().str.strip() == "Y").sum()))
if exp_status_col in active_df.columns:
    col3.metric("⚠️ 即將/已到期", int(active_df[exp_status_col].str.contains("即將到期|已到期|過期", na=False).sum()))
if "Remark" in active_df.columns:
    col4.metric("分佈樓層數", int(active_df["Remark"].replace("", pd.NA).dropna().nunique()))

st.divider()

tab1, tab2, tab3 = st.tabs(["📱 快速單筆修改（手機適用）", "📊 整表篩選與批次修改", "➕ 新增 / 覆蓋升降台"])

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
            lambda r: f"#{r.get('Permit No.', '')} | {r.get(owner_col, '')} | {r.get('Model', '')} | 位置: {r.get('Remark', '')} (第 {r['_sheet_row']} 行)",
            axis=1,
        ).tolist()

        selected_idx = st.selectbox("選擇要修改的升降台", range(len(options)), format_func=lambda i: options[i])
        target_row = filtered.iloc[selected_idx]
        sheet_row = int(target_row["_sheet_row"])

        with st.form("single_edit_form"):
            st.subheader(f"編輯 Permit #{target_row.get('Permit No.', '')}（{target_row.get(owner_col, '')}）")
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

            with st.expander("展開其他基本資料（型號、S/N、Owner No. 等）"):
                oc1, oc2 = st.columns(2)
                for i, col_name in enumerate(other_fields):
                    target_col = oc1 if i % 2 == 0 else oc2
                    new_values[col_name] = target_col.text_input(col_name, value=str(target_row[col_name]))

            if st.form_submit_button("💾 儲存修改至 Google Sheets", type="primary", use_container_width=True):
                # 檢查是否將 Owner No. 改成與其他行重複
                new_owner_norm = normalize_owner_no(new_values.get(owner_col, ""))
                if new_owner_norm and new_owner_norm in existing_owners and existing_owners[new_owner_norm] != sheet_row:
                    st.error(
                        f"❌ Owner No. `{new_values[owner_col]}` 已存在於第 {existing_owners[new_owner_norm]} 行，不能重複！"
                        "如需覆蓋該台資料，請直接在「新增 / 覆蓋升降台」分頁輸入，或先搜尋該行編輯。"
                    )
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
        # 檢查批次修改後是否有重複的 Owner No.
        duplicate_error = None
        if owner_col in headers:
            seen_in_edit = {}
            for idx in edited_df.index:
                s_row = int(edited_df.loc[idx, "_sheet_row"])
                norm_id = normalize_owner_no(edited_df.loc[idx, owner_col])
                if not norm_id:
                    continue
                if norm_id in seen_in_edit:
                    duplicate_error = f"表格中出現重複的 Owner No.：`{edited_df.loc[idx, owner_col]}`（第 {seen_in_edit[norm_id]} 行與第 {s_row} 行）"
                    break
                if norm_id in existing_owners and existing_owners[norm_id] != s_row:
                    # 確認原行不是正在被這次編輯改掉
                    edited_rows = set(edited_df["_sheet_row"].astype(int))
                    if existing_owners[norm_id] not in edited_rows:
                        duplicate_error = f"Owner No. `{edited_df.loc[idx, owner_col]}` 與第 {existing_owners[norm_id]} 行重複！"
                        break
                seen_in_edit[norm_id] = s_row

        if duplicate_error:
            st.error(f"❌ 儲存取消：{duplicate_error}")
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
    st.info("💡 **Owner No. 唯一規則**：若輸入的 `Owner No.` 已存在於表格中，按下儲存後會**直接覆蓋該行原有資料**（留空的欄位會保留舊值，避免誤刪）。")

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

        if st.form_submit_button("💾 儲存（重複 Owner No. 自動覆蓋）", type="primary", use_container_width=True):
            raw_owner_no = new_record.get(owner_col, "").strip()
            norm_owner_no = normalize_owner_no(raw_owner_no)

            if not norm_owner_no and not new_record.get("Permit No.", "").strip():
                st.error("請至少填寫 Owner No. 或 Permit No.")
            elif norm_owner_no in existing_owners:
                # 已存在 -> 覆蓋該行（只覆蓋有填寫的欄位，並跳過公式欄）
                target_sheet_row = existing_owners[norm_owner_no]
                old_row = df[df["_sheet_row"] == target_sheet_row].iloc[0]

                updates = []
                for col_name, new_val in new_record.items():
                    if col_name == exp_status_col:
                        continue
                    # 覆蓋模式：有填寫內容且與舊值不同才覆蓋（避免空白欄位把原本的 S/N 或 Model 洗掉）
                    if new_val.strip() != "" and new_val != str(old_row[col_name]):
                        updates.append((target_sheet_row, headers.index(col_name) + 1, new_val))

                if updates:
                    count = update_cells_batch(selected_ws, updates)
                    st.success(f"🔄 偵測到重複 Owner No. `{raw_owner_no}`，已覆蓋第 {target_sheet_row} 行（共更新 {count} 欄）！")
                    st.rerun()
                else:
                    st.info(f"Owner No. `{raw_owner_no}` 已存在於第 {target_sheet_row} 行，且沒有需要更新的欄位。")
            else:
                # 不存在 -> 新增至最底行
                append_new_row(selected_ws, headers, new_record)
                st.success(f"✅ 已成功新增升降台 `{raw_owner_no or new_record.get('Permit No.', '')}`！")
                st.rerun()