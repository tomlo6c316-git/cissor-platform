import streamlit as st
import pandas as pd
import gspread
from gspread.utils import rowcol_to_a1
from google.oauth2.service_account import Credentials

st.set_page_config(page_title="鈞泰升降台管理系統", page_icon="🏗️", layout="wide")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


@st.cache_resource
def get_gspread_client():
    creds_dict = dict(st.secrets["gcp_service_account"])
    creds = Credentials.from_service_account_info(creds_dict, scopes=SCOPES)
    return gspread.authorize(creds)


def get_spreadsheet():
    client = get_gspread_client()
    return client.open_by_url(st.secrets["sheet_url"])


@st.cache_data(ttl=60)
def get_worksheet_names():
    sh = get_spreadsheet()
    return [ws.title for ws in sh.worksheets()]


@st.cache_data(ttl=60)
def load_sheet_data(ws_name):
    """自動尋找 'Permit No.' 所在行作為表頭，並記錄每筆資料的實際 Google Sheets 行號。"""
    sh = get_spreadsheet()
    ws = sh.worksheet(ws_name)
    all_values = ws.get_all_values()

    header_row_idx = None
    for idx, row in enumerate(all_values):
        if any(cell.strip() == "Permit No." for cell in row):
            header_row_idx = idx
            break

    if header_row_idx is None:
        return None, None, None

    raw_headers = [h.strip() for h in all_values[header_row_idx]]
    # 處理空白欄名，確保 DataFrame 欄位唯一
    headers = [h if h else f"Col_{i+1}" for i, h in enumerate(raw_headers)]

    records = []
    sheet_row_numbers = []
    for r_idx in range(header_row_idx + 1, len(all_values)):
        row = all_values[r_idx]
        # 補齊長度
        row = row + [""] * (len(headers) - len(row))
        row = row[: len(headers)]
        # 跳過完全空白行
        if not any(cell.strip() for cell in row):
            continue
        records.append(row)
        sheet_row_numbers.append(r_idx + 1)  # Google Sheets 行號從 1 開始

    df = pd.DataFrame(records, columns=headers)
    df.insert(0, "_sheet_row", sheet_row_numbers)
    return df, headers, header_row_idx + 1


def update_cells_batch(ws_name, updates):
    """updates: list of (row_num, col_num, new_value)"""
    if not updates:
        return 0
    sh = get_spreadsheet()
    ws = sh.worksheet(ws_name)
    batch_payload = [
        {"range": rowcol_to_a1(r, c), "values": [[val]]}
        for r, c, val in updates
    ]
    ws.batch_update(batch_payload, value_input_option="USER_ENTERED")
    st.cache_data.clear()
    return len(updates)


def append_new_row(ws_name, headers, new_row_dict):
    sh = get_spreadsheet()
    ws = sh.worksheet(ws_name)
    row_values = [new_row_dict.get(h, "") for h in headers]
    ws.append_row(row_values, value_input_option="USER_ENTERED")
    st.cache_data.clear()


# ==================== 主畫面 ====================
st.title("🏗️ 鈞泰升降台總表管理")

try:
    ws_names = get_worksheet_names()
except Exception as e:
    st.error(f"無法連接 Google 試算表，請檢查 Secrets 設定及共用權限：{e}")
    st.stop()

# 選擇工作表
selected_ws = st.sidebar.selectbox("選擇工作表", ws_names, index=0)
if st.sidebar.button("🔄 重新整理資料", use_container_width=True):
    st.cache_data.clear()
    st.rerun()

df, headers, header_row_num = load_sheet_data(selected_ws)

if df is None:
    st.warning(f"工作表「{selected_ws}」找不到 `Permit No.` 表頭，請選擇其他工作表。")
    st.stop()

# 過濾掉沒有 Owner No. 及 S/N 的預留空行（用於統計）
active_df = df[
    (df.get("Owner No.", "").astype(str).str.strip() != "")
    | (df.get("S/N", "").astype(str).str.strip() != "")
]

# 頂部統計數字
col1, col2, col3, col4 = st.columns(4)
col1.metric("總記錄數", len(active_df))
in_site_col = "In Site Y(位置) / X"
exp_status_col = "Exp. In a month"

if in_site_col in active_df.columns:
    in_site_count = (active_df[in_site_col].str.upper().str.strip() == "Y").sum()
    col2.metric("在場 (Y)", int(in_site_count))
if exp_status_col in active_df.columns:
    expiring_count = active_df[exp_status_col].str.contains("即將到期|已到期|過期", na=False).sum()
    col3.metric("⚠️ 即將/已到期", int(expiring_count))
if "Remark" in active_df.columns:
    floors_count = active_df["Remark"].replace("", pd.NA).dropna().nunique()
    col4.metric("分佈樓層數", int(floors_count))

st.divider()

tab1, tab2, tab3 = st.tabs(["📱 快速單筆修改（手機適用）", "📊 整表篩選與批次修改", "➕ 新增升降台"])

# ==================== Tab 1: 快速單筆修改 ====================
with tab1:
    # 支援 QR Code 網址參數 ?owner_no=BSL2652 或 ?permit=1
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
            lambda r: f"#{r.get('Permit No.', '')} | {r.get('Owner No.', '')} | {r.get('Model', '')} | 位置: {r.get('Remark', '')} (第 {r['_sheet_row']} 行)",
            axis=1,
        ).tolist()

        selected_idx = st.selectbox("選擇要修改的升降台", range(len(options)), format_func=lambda i: options[i])
        target_row = filtered.iloc[selected_idx]
        sheet_row = int(target_row["_sheet_row"])

        with st.form("single_edit_form"):
            st.subheader(f"編輯 Permit #{target_row.get('Permit No.', '')}（{target_row.get('Owner No.', '')}）")

            # 常用欄位優先放頂部（方便手機單手改樓層與在場狀態）
            c1, c2 = st.columns(2)
            new_values = {}

            priority_fields = [
                "Remark",
                "In Site Y(位置) / X",
                "Exam. Date",
                "Exp. Date",
                "Certificate Number",
                "Form no.",
                "RPE No.",
            ]
            # 過濾掉公式欄 Exp. In a month，避免誤蓋公式
            skip_fields = {"Exp. In a month"}

            editable_priority = [f for f in priority_fields if f in headers]
            other_fields = [f for f in headers if f not in editable_priority and f not in skip_fields]

            for i, col_name in enumerate(editable_priority):
                target_col = c1 if i % 2 == 0 else c2
                label = "樓層 / 位置 (Remark)" if col_name == "Remark" else col_name
                new_values[col_name] = target_col.text_input(label, value=str(target_row[col_name]))

            with st.expander("展開其他基本資料（型號、S/N、Owner 等）"):
                oc1, oc2 = st.columns(2)
                for i, col_name in enumerate(other_fields):
                    target_col = oc1 if i % 2 == 0 else oc2
                    new_values[col_name] = target_col.text_input(col_name, value=str(target_row[col_name]))

            submitted = st.form_submit_button("💾 儲存修改至 Google Sheets", type="primary", use_container_width=True)
            if submitted:
                updates = []
                for col_name, new_val in new_values.items():
                    old_val = str(target_row[col_name])
                    if new_val != old_val:
                        col_num = headers.index(col_name) + 1
                        updates.append((sheet_row, col_num, new_val))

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

    st.caption("直接在表格內雙擊儲存格即可修改（`Exp. In a month` 設為唯讀以保護公式），完成後按下方按鈕儲存。")

    disabled_cols = ["_sheet_row"]
    if exp_status_col in headers:
        disabled_cols.append(exp_status_col)

    edited_df = st.data_editor(
        view_df,
        use_container_width=True,
        hide_index=True,
        disabled=disabled_cols,
        column_config={"_sheet_row": st.column_config.NumberColumn("行號", width="small")},
        key=f"editor_{selected_ws}",
    )

    if st.button("💾 儲存所有表格修改", type="primary"):
        updates = []
        # 逐格比對，只寫入有修改的儲存格
        for idx in view_df.index:
            sheet_row = int(view_df.loc[idx, "_sheet_row"])
            for col_name in headers:
                if col_name in disabled_cols:
                    continue
                old_val = str(view_df.loc[idx, col_name])
                new_val = str(edited_df.loc[idx, col_name])
                if new_val != old_val:
                    col_num = headers.index(col_name) + 1
                    updates.append((sheet_row, col_num, new_val))

        if updates:
            count = update_cells_batch(selected_ws, updates)
            st.success(f"✅ 已批次更新 {count} 個儲存格至 Google Sheets！")
            st.rerun()
        else:
            st.info("未偵測到任何修改。")

# ==================== Tab 3: 新增升降台 ====================
with tab3:
    with st.form("add_new_form"):
        st.subheader(f"新增記錄至「{selected_ws}」")
        ac1, ac2 = st.columns(2)
        new_record = {}
        for i, col_name in enumerate(headers):
            if col_name == exp_status_col:
                continue
            target_col = ac1 if i % 2 == 0 else ac2
            default_val = "1" if col_name == "QTY" else ("Y" if col_name == in_site_col else "")
            new_record[col_name] = target_col.text_input(col_name, value=default_val, key=f"add_{col_name}")

        if st.form_submit_button("➕ 新增至試算表最底行", type="primary", use_container_width=True):
            if not new_record.get("Permit No.", "").strip() and not new_record.get("Owner No.", "").strip():
                st.error("請至少填寫 Permit No. 或 Owner No.")
            else:
                append_new_row(selected_ws, headers, new_record)
                st.success("✅ 已成功新增一筆升降台記錄！")
                st.rerun()