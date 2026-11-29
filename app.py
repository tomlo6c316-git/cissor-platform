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
        pick_floor = st.selectbox("🔍 查看指定樓層詳細資料", ["全部樓層"] + unique_floors)
        detail_df = floor_df if pick_floor == "全部樓層" else floor_df[floor_df["_floor"] == pick_floor]
        show_cols = [c for c in [permit_col, owner_col, "Model", "Remark", exp_status_col, "Exp. Date", in_site_col] if c in detail_df.columns]
        st.dataframe(detail_df[show_cols], use_container_width=True, hide_index=True)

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
            other_fields = [f for f