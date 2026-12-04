import re
import base64
import mimetypes
from io import BytesIO
from pathlib import Path
import streamlit as st
import pandas as pd
import requests
from datetime import datetime, timedelta, timezone
from pypdf import PdfReader, PdfWriter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

st.set_page_config(page_title="鈞泰升降台管理系統", page_icon="🏗️", layout="wide")

GAS_URL = st.secrets["gas_url"]
API_TOKEN = st.secrets["api_token"]
PHOTO_GAS_URL = str(st.secrets.get("photo_gas_url", "")).strip()
PHOTO_API_TOKEN = str(st.secrets.get("photo_api_token", "")).strip()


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


def extract_form_fields(pdf_file):
    """從可搜尋文字的 Form 4 / Form 5 PDF 擷取設備資料及檢驗日期。"""
    reader = PdfReader(pdf_file)
    page_texts = [page.extract_text() or "" for page in reader.pages]
    text = "\n".join(page_texts)
    if not text.strip():
        raise ValueError("PDF 沒有可讀取的文字層；請上載可搜尋文字的 PDF，掃描版 OCR 暫不支援。")

    form_types = []
    for page_text in page_texts:
        match = re.search(r"\bFORM\s*([45])\b", page_text, re.IGNORECASE)
        if match:
            form_types.append(f"Form {match.group(1)}")

    id_match = re.search(r"Owner['’]?s\s*ID\s*:\s*([A-Z0-9-]+)", text, re.IGNORECASE)
    if not id_match:
        raise ValueError("找不到 Owner's ID，請確認 PDF 清晰並包含設備編號。")

    exam_match = re.search(
        r"(?:certify that on|thoroughly examined by me on)\s*(\d{1,2}/\d{1,2}/\d{4})",
        text, re.IGNORECASE,
    )
    if not exam_match:
        # Form 5 的檢驗日期表格欄位作為備援
        exam_match = re.search(r"Date of\s+examination\s+(\d{1,2}/\d{1,2}/\d{4})", text, re.IGNORECASE)

    expiry_match = re.search(
        r"(?:翻驗日期|Next Assessment Date)\s*[:：]?\s*(\d{1,2}/\d{1,2}/\d{4})",
        text, re.IGNORECASE,
    )
    def capture(pattern, group=1):
        match = re.search(pattern, text, re.IGNORECASE)
        return match.group(group).strip() if match else None

    serial = capture(r"S\s*/\s*N\.?\s*:\s*([A-Z0-9-]+)")
    maker = capture(r"Maker\s*:\s*([^\r\n]+)")
    model = capture(r"Model\s*:\s*([A-Z0-9][A-Z0-9./_-]*)")
    year = capture(r"Year\s*:\s*((?:19|20)\d{2})")
    height = capture(r"Max\.?\s*Working\s*Height\s*(?:is|:)\s*([\d.]+\s*m)")
    safe_load = capture(r"Safe\s*working\s*load\s*:\s*([\d.]+\s*kg)")
    if not safe_load:
        safe_load = capture(r"([\d.]+\s*kg)\s*\(Main Platform\)")
    extended_load = capture(r"Platform\s*Extended\s*:\s*([\d.]+\s*kg)")
    if not extended_load:
        extended_load = capture(r"([\d.]+\s*kg)\s*\(extension platform\)")
    certificate_raw = capture(r"Certification\s*No\.?\s*:\s*([A-Z0-9-]+(?:\s+\d+)?)")
    certificate = re.sub(r"\s+", "", certificate_raw) if certificate_raw else None

    field_values = {
        "equipment_id": id_match.group(1).strip().upper(),
        "serial_no": serial,
        "maker": maker,
        "model": model,
        "year": year,
        "working_height": height,
        "safe_working_load": safe_load,
        "platform_extended": extended_load,
        "exam_date": exam_match.group(1) if exam_match else None,
        "exp_date": expiry_match.group(1) if expiry_match else None,
        "certificate_no": certificate,
    }
    return {
        "form_types": list(dict.fromkeys(form_types)),
        "equipment_id": id_match.group(1).strip().upper(),
        "exam_date": exam_match.group(1) if exam_match else None,
        "exp_date": expiry_match.group(1) if expiry_match else None,
        "fields": field_values,
        "page_count": len(reader.pages),
    }


def resolve_form_column(headers, field_key):
    """以欄名別稱自動配對 PDF 欄位與 Google Sheets 欄位。"""
    aliases = {
        "equipment_id": {"ownerid", "ownersid", "equipmentid", "ownerno"},
        "serial_no": {"sn", "serialno", "serialnumber"},
        "maker": {"maker", "manufacturer", "brand"},
        "model": {"model", "modelno", "modelnumber"},
        "year": {"year", "yearofmanufacture", "manufactureyear"},
        "working_height": {"maxworkingheight", "workingheight", "maxheight"},
        "safe_working_load": {"safeworkingload", "swl", "safeoperatingload"},
        "platform_extended": {"platformextended", "extendedplatform", "extensionplatformload"},
        "exam_date": {"examdate", "examinationdate", "dateofexamination", "testdate"},
        "exp_date": {"expdate", "expirydate", "expiredate", "expirationdate", "nextassessmentdate"},
        "certificate_no": {"certificateno", "certificatenumber", "certno"},
        "permit_no": {"permitno"},
        "owner_name": {"owner", "ownername"},
        "appliance_type": {"typeofappliance", "typeappliance", "appliancetype"},
        "qty": {"qty", "quantity"},
        "form_no": {"formno", "formnumber"},
        "enter_date": {"enterdate", "entrydate", "dateentered"},
        "rpe_no": {"rpeno", "rpenumber"},
        "in_site": {"insiteyx", "insite", "site"},
        "remark": {"remark", "remarks"},
    }
    normalized_headers = {re.sub(r"[^a-z0-9]", "", str(header).lower()): header for header in headers}
    # Form 4/5 Owner's ID is the BSL identifier and belongs in Owner No., not Permit No.
    if field_key == "equipment_id":
        for preferred in ("ownerno", "ownerid", "ownersid", "equipmentid"):
            if preferred in normalized_headers:
                return normalized_headers[preferred]
        if "permitno" in normalized_headers:
            return normalized_headers["permitno"]
    for alias in aliases.get(field_key, set()):
        if alias in normalized_headers:
            return normalized_headers[alias]
    return None


def column_number_to_letter(column_number):
    """Convert 1-based Google Sheets column number to A1 column letters."""
    result = ""
    while column_number:
        column_number, remainder = divmod(column_number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def next_permit_number(values):
    """Return the next unused positive integer after the current maximum Permit No."""
    used = set()
    for value in values:
        raw = str(value).strip()
        if re.fullmatch(r"\d+(?:\.0+)?", raw):
            used.add(int(float(raw)))
    candidate = max(used, default=0) + 1
    while candidate in used:
        candidate += 1
    return str(candidate)


def resolve_date_column(headers, field_type):
    """以欄名別稱自動尋找 Exam / Expiry 日期欄。"""
    exam_aliases = {"examdate", "examinationdate", "dateofexamination", "testdate"}
    expiry_aliases = {"expdate", "expirydate", "expiredate", "expirationdate", "nextassessmentdate"}
    target_aliases = exam_aliases if field_type == "exam" else expiry_aliases
    for header in headers:
        normalized = re.sub(r"[^a-z0-9]", "", str(header).lower())
        if normalized in target_aliases:
            return header
    return None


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


def get_drive_configured():
    return bool(configured_drive_folder_id() and PHOTO_GAS_URL and PHOTO_API_TOKEN)


def configured_drive_folder_id():
    raw = str(st.secrets.get("drive_folder_id", "1TIsRB_0KxyjBj1Idpba3S2_dwJa21wU8")).strip()
    match = re.search(r"/folders/([A-Za-z0-9_-]+)", raw)
    return match.group(1) if match else raw


def call_photo_apps_script(payload, timeout=45):
    request_payload = dict(payload)
    request_payload["token"] = PHOTO_API_TOKEN
    request_payload["folder_id"] = configured_drive_folder_id()
    response = requests.post(PHOTO_GAS_URL, json=request_payload, timeout=timeout)
    try:
        data = response.json()
    except ValueError as error:
        raise RuntimeError(f"Apps Script 回傳非 JSON 回應（HTTP {response.status_code}）；請確認 Web App 已部署並允許外部呼叫。") from error
    if response.status_code >= 400 or data.get("status") != "ok":
        raise RuntimeError(data.get("message", f"Apps Script 請求失敗（HTTP {response.status_code}）"))
    return data


def list_equipment_photos():
    data = call_photo_apps_script({"action": "list_photos"})
    return data.get("files", [])


def upload_equipment_photo(uploaded_file, filename):
    content_type = uploaded_file.type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    photo_bytes = uploaded_file.getvalue()
    if len(photo_bytes) > 8 * 1024 * 1024:
        raise ValueError("單張相片不可超過 8 MB；請先在手機縮細圖片後再上載。")
    data = call_photo_apps_script({
        "action": "upload_photo",
        "name": filename,
        "mime_type": content_type,
        "content_base64": base64.b64encode(photo_bytes).decode("ascii"),
    }, timeout=120)
    return data["file"]


def photo_owner_from_filename(filename, owner_numbers):
    normalized_name = str(filename).strip().upper()
    for owner_number in sorted(owner_numbers, key=len, reverse=True):
        owner = normalize_key(owner_number)
        if owner and re.match(rf"^{re.escape(owner)}(?:$|[_\-.])", normalized_name):
            return owner
    return None


def safe_photo_stem(owner_number, stem):
    owner = normalize_key(owner_number)
    candidate = str(stem).strip().replace("\\", "/").split("/")[-1]
    candidate = re.sub(r"[^A-Za-z0-9._-]+", "_", candidate).strip("._-")
    if not candidate.upper().startswith(owner + "_"):
        raise ValueError(f"檔名必須以 {owner}_ 開頭，確保相片能正確歸到設備。")
    return candidate


def form1_display_value(value):
    """Convert a sheet value to clean display text without exposing NaN."""
    if value is None or pd.isna(value):
        return ""
    text = str(value).strip()
    return "" if text.upper() in {"NAN", "NONE"} else text


def wrap_form1_address(address, max_width=132, font_size=8.5, max_lines=3):
    """Wrap an installation address to the three available dotted lines."""
    text = str(address or "").replace("\r", "").strip()
    if not text:
        return []
    lines = []
    current = ""
    for paragraph in text.split("\n"):
        for char in paragraph:
            candidate = current + char
            if current and pdfmetrics.stringWidth(candidate, "Form1CJK", font_size) > max_width:
                lines.append(current)
                current = char
            else:
                current = candidate
        if current:
            lines.append(current)
            current = ""
    if len(lines) > max_lines:
        raise ValueError("安裝地址太長，請縮短至表格左上方可容納的三行。")
    return lines


def generate_form1_pdf(record, headers, owner_number, owner_name, installation_address):
    """Overlay verified Sheet values onto the provided Form 1 PDF template."""
    asset_dir = Path(__file__).resolve().parent / "assets"
    template_path = asset_dir / "LALG-F1.pdf"
    font_path = asset_dir / "WenQuanYiMicroHei-Regular.ttf"
    if not template_path.is_file() or not font_path.is_file():
        raise FileNotFoundError("找不到 Form 1 PDF 樣板或中文字型檔，請確認 assets 資料夾已部署。")
    if "Form1CJK" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("Form1CJK", str(font_path)))

    def sheet_value(field_key):
        column = resolve_form_column(headers, field_key)
        return form1_display_value(record.get(column, "")) if column else ""

    maker = sheet_value("maker")
    model = sheet_value("model")
    serial = sheet_value("serial_no")
    descriptions = [
        f"Maker: {maker}" if maker else "",
        f"Model: {model}" if model else "",
        f"Serial No.: {serial}" if serial else "",
        f"Owner's ID: {normalize_key(owner_number)}",
    ]
    address_lines = wrap_form1_address(installation_address)

    reader = PdfReader(str(template_path))
    if len(reader.pages) != 1:
        raise ValueError("Form 1 樣板應為一頁 PDF；請檢查 assets/LALG-F1.pdf。")
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    page = writer.pages[0]
    page.transfer_rotation_to_content()
    page_width = float(page.mediabox.width)
    page_height = float(page.mediabox.height)

    overlay_buffer = BytesIO()
    pdf = canvas.Canvas(overlay_buffer, pagesize=(page_width, page_height), pageCompression=1)
    pdf.setFillColorRGB(0, 0, 0)

    # Owner and installation address are placed on the existing dotted lines.
    if owner_name:
        name_font_size = 9
        while pdfmetrics.stringWidth(str(owner_name), "Form1CJK", name_font_size) > 132 and name_font_size > 6:
            name_font_size -= 0.5
        pdf.setFont("Form1CJK", name_font_size)
        pdf.drawString(59, 493, str(owner_name))
    pdf.setFont("Form1CJK", 9)
    for address_line, y_position in zip(address_lines, (420, 406, 392)):
        pdf.drawString(59, y_position, address_line)

    # Match the example PDF: identify the appliance on four lines and show the
    # yes/no safety-status prompt. Inspection date and signature stay blank.
    row_y_positions = (214, 193, 172, 151, 130, 109)
    for index, description in enumerate(descriptions):
        if description:
            description_font_size = 8.5
            while pdfmetrics.stringWidth(description, "Form1CJK", description_font_size) > 150 and description_font_size > 6:
                description_font_size -= 0.5
            pdf.setFont("Form1CJK", description_font_size)
            pdf.drawString(60, row_y_positions[index], description)
    pdf.setFont("Form1CJK", 8)
    result_text = "是／否 處於安全操作狀態"
    for y_position in row_y_positions:
        pdf.drawString(333, y_position, result_text)

    pdf.save()
    overlay_buffer.seek(0)
    page.merge_page(PdfReader(overlay_buffer).pages[0])
    # Flatten the output so empty AcroForm widgets do not show through in
    # viewers and the completed form cannot be accidentally edited.
    if "/Annots" in page:
        del page["/Annots"]
    if "/AcroForm" in writer._root_object:
        del writer._root_object["/AcroForm"]
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


# ==================== 主畫面 ====================
st.markdown("""
<style>
  .block-container {padding-top: 1.4rem; padding-bottom: 2.5rem; max-width: 1500px;}
  .metric-card {background: linear-gradient(135deg, #152738, #20394d); border: 1px solid #35536d; border-radius: 12px; padding: 12px 14px; min-height: 74px; box-sizing: border-box;}
  .metric-label {color: #bbcede; font-size: .82rem; line-height: 1.25;}
  .metric-value {color: #f5f9fc; font-size: 1.35rem; font-weight: 700; line-height: 1.25; margin-top: 6px; overflow-wrap: anywhere;}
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

summary_metrics = [("總記錄數", len(active_df))]
if in_site_col in active_df.columns:
    summary_metrics.append(("在場 (Y)", int((active_df[in_site_col].str.upper().str.strip() == "Y").sum())))
if exp_status_col in active_df.columns:
    summary_metrics.append(("⚠️ 即將 / 已到期", int(active_df[exp_status_col].str.contains("即將到期|已到期|過期", na=False).sum())))
if "Remark" in active_df.columns:
    normalized_floors = active_df["Remark"].apply(normalize_floor)
    summary_metrics.append(("分佈樓層數", int(normalized_floors[normalized_floors != "未填寫"].nunique())))
for metric_col, (metric_label, metric_value) in zip(st.columns(len(summary_metrics)), summary_metrics):
    metric_col.markdown(
        f'<div class="metric-card"><div class="metric-label">{metric_label}</div><div class="metric-value">{metric_value}</div></div>',
        unsafe_allow_html=True,
    )

st.divider()

tab0, tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs([
    "🏢 各樓層車輛分佈",
    "📱 快速單筆修改",
    "📊 整表篩選與批次修改",
    "➕ 新增 / 覆蓋升降台",
    "📄 Form 4 / 5 日期更新",
    "📸 設備相片",
    "🧾 表格一生成",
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


# ==================== Tab 4: Form 4 / Form 5 日期更新 ====================
with tab4:
    st.subheader("📄 上載 Form 4 / Form 5")
    st.caption("上載後會辨認 Owner's ID、Exam Date 及 Expiry Date。核對設備和日期後，才會寫入 Google Sheets。")
    uploaded_pdf = st.file_uploader("選擇 Form 4 / Form 5 PDF", type=["pdf"], key="form_pdf_uploader")

    if uploaded_pdf is not None:
        try:
            extracted = extract_form_fields(uploaded_pdf)
            st.success("已完成 PDF 文字辨識。辨識結果請先核對原件。")
            st.write("表格類型：" + ("、".join(extracted["form_types"]) if extracted["form_types"] else "未能判斷"))
            st.write(f"頁數：{extracted['page_count']}")
            for result_col, (label, value) in zip(
                st.columns(3),
                [("Owner's ID", extracted["equipment_id"]), ("Exam Date", extracted["exam_date"] or "未辨認"), ("Expiry Date", extracted["exp_date"] or "未辨認")],
            ):
                result_col.markdown(
                    f'<div class="metric-card"><div class="metric-label">{label}</div><div class="metric-value">{value}</div></div>',
                    unsafe_allow_html=True,
                )

            exam_col = resolve_date_column(headers, "exam")
            exp_col = resolve_date_column(headers, "expiry")
            if not exam_col or not exp_col:
                st.warning("未能自動配對所有日期欄位。請從下方選擇要寫入的 Google Sheets 欄位；未選擇的日期不會寫入。")
                candidates = ["— 不更新此日期 —"] + headers
                if not exam_col:
                    picked_exam = st.selectbox("Exam Date 要寫入哪一欄？", candidates, key=f"manual_exam_col_{selected_ws}")
                    exam_col = None if picked_exam == candidates[0] else picked_exam
                if not exp_col:
                    picked_exp = st.selectbox("Expiry Date 要寫入哪一欄？", candidates, key=f"manual_exp_col_{selected_ws}")
                    exp_col = None if picked_exp == candidates[0] else picked_exp
            if exam_col and exp_col and exam_col == exp_col:
                st.error("Exam Date 和 Expiry Date 不能選擇同一欄，請重新選擇。")
                exam_col = None
                exp_col = None

            normalized_id = normalize_key(extracted["equipment_id"])
            matches = df[
                df[permit_col].apply(normalize_key).eq(normalized_id)
                | df[owner_col].apply(normalize_key).eq(normalized_id)
            ].copy()
            field_labels = {
                "equipment_id": "Owner's ID / 設備 ID",
                "serial_no": "S/N 序號",
                "maker": "廠牌 / Maker",
                "model": "型號 / Model",
                "year": "製造年份",
                "working_height": "最大工作高度",
                "safe_working_load": "安全工作負荷",
                "platform_extended": "延伸平台負荷",
                "exam_date": "Exam Date",
                "exp_date": "Expiry Date",
                "certificate_no": "Certificate No.",
            }
            if matches.empty:
                st.warning(f"在「{selected_ws}」找不到 Owner No. {extracted['equipment_id']}，以下資料可新增為新設備。")
                st.caption("請核對每個 PDF 欄位對應的 Google Sheets 欄位；固定資料及 Permit No. 會自動預填，Remark 留空。")
                field_values = extracted["fields"]
                importable_keys = [key for key in field_labels if field_values.get(key)]
                skip_option = "— 不匯入 —"
                column_options = [skip_option] + headers
                chosen_mappings = {}
                with st.container(border=True):
                    for key in importable_keys:
                        default_col = resolve_form_column(headers, key)
                        default_index = column_options.index(default_col) if default_col in column_options else 0
                        selected_col = st.selectbox(
                            f"{field_labels[key]}：{field_values[key]}",
                            column_options,
                            index=default_index,
                            key=f"new_vehicle_map_{selected_ws}_{key}",
                        )
                        chosen_mappings[key] = None if selected_col == skip_option else selected_col

                hk_today = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8))).strftime("%d/%m/%Y")
                permit_value = next_permit_number(df[permit_col].tolist() if permit_col in df.columns else [])
                form_number = ",".join(re.sub(r"^Form\s*", "", form) for form in extracted["form_types"])
                fixed_values = {
                    "permit_no": permit_value,
                    "owner_name": "鈞泰",
                    "appliance_type": "Scissor Working Platform",
                    "qty": "1",
                    "form_no": form_number or "4,5",
                    "enter_date": hk_today,
                    "rpe_no": "RPE0659910",
                    "in_site": "Y",
                }
                fixed_preview = []
                fixed_targets = {}
                for key, value in fixed_values.items():
                    col = resolve_form_column(headers, key)
                    fixed_targets[key] = col
                    fixed_preview.append({"固定資料": key, "預填值": value, "Google Sheets 欄位": col or "未配對"})
                st.markdown("**自動預填的固定資料**")
                st.dataframe(pd.DataFrame(fixed_preview), use_container_width=True, hide_index=True)

                mapping_targets = [column for column in chosen_mappings.values() if column]
                mapping_targets += [column for column in fixed_targets.values() if column]
                duplicate_targets = sorted({column for column in mapping_targets if mapping_targets.count(column) > 1})
                if duplicate_targets:
                    st.error("PDF 欄位與固定資料重複對應到同一欄，請檢查表頭設定：" + "、".join(duplicate_targets))
                id_target = chosen_mappings.get("equipment_id")
                if not id_target:
                    st.warning("請將 PDF 的 BSL Owner's ID 指定至 Google Sheets 的 Owner No. 欄。")

                status_col = next((h for h in headers if re.sub(r"[^a-z0-9]", "", str(h).lower()) == "expinamonth"), None)
                expiry_col = resolve_form_column(headers, "exp_date")
                next_sheet_row = int(df["_sheet_row"].max()) + 1 if not df.empty else None
                formula_ready = bool(status_col and expiry_col and next_sheet_row)
                if not formula_ready:
                    st.warning("無法安全建立 Exp. In a month 公式：需有 Exp. Date 欄、Exp. In a month 欄及可判斷的新資料列號。")
                else:
                    expiry_letter = column_number_to_letter(headers.index(expiry_col) + 1)
                    status_formula = f'=IF({expiry_letter}{next_sheet_row}-TODAY()<=7,"即將到期","末到期")'
                    st.caption(f"Exp. In a month 會寫入第 {next_sheet_row} 列公式：{status_formula}")

                add_confirmed = st.checkbox("我已核對 PDF、固定預填資料及欄位配對，確認新增至 Google Sheets。", key=f"new_vehicle_confirm_{selected_ws}")
                required_fixed = ["permit_no", "owner_name", "appliance_type", "qty", "form_no", "enter_date", "rpe_no", "in_site"]
                missing_fixed = [key for key in required_fixed if not fixed_targets.get(key)]
                can_append = add_confirmed and id_target and not duplicate_targets and formula_ready and not missing_fixed
                if missing_fixed:
                    st.warning("找不到以下固定欄位標題，暫不能新增：" + "、".join(missing_fixed))
                if st.button("➕ 確認新增設備至 Google Sheets", type="primary", disabled=not can_append, use_container_width=True, key=f"append_new_vehicle_{selected_ws}"):
                    new_record = {header: "" for header in headers}
                    for key, column in chosen_mappings.items():
                        if column and field_values.get(key) is not None:
                            new_record[column] = str(field_values[key])
                    for key, value in fixed_values.items():
                        column = fixed_targets.get(key)
                        if column:
                            new_record[column] = value
                    new_record[status_col] = status_formula
                    remark_col = resolve_form_column(headers, "remark")
                    if remark_col:
                        new_record[remark_col] = ""
                    try:
                        append_new_row(selected_ws, headers, new_record)
                        st.success(f"已新增設備：Permit No. {permit_value}、Owner No. {extracted['equipment_id']}。未能從 PDF 取得的欄位保持空白。")
                        st.rerun()
                    except Exception as e:
                        st.error(f"新增設備失敗：{e}")
            else:
                match_options = matches.apply(
                    lambda r: f"Permit #{str(r.get(permit_col, '')).strip() or '—'} · Owner {str(r.get(owner_col, '')).strip() or '—'} · S/N {str(r.get('S/N', '')).strip() or '—'} · 第 {int(r['_sheet_row'])} 行",
                    axis=1,
                ).tolist()
                chosen_idx = st.selectbox("確認要更新的升降台", range(len(match_options)), format_func=lambda i: match_options[i], key="form_pdf_target")
                chosen_row = matches.iloc[chosen_idx]
                comparison_rows = []
                for field_key in field_labels:
                    value = extracted["fields"].get(field_key)
                    if value is None:
                        continue
                    if field_key == "exam_date":
                        sheet_column = exam_col
                    elif field_key == "exp_date":
                        sheet_column = exp_col
                    else:
                        sheet_column = resolve_form_column(headers, field_key)
                    if sheet_column:
                        current_value = str(chosen_row[sheet_column]).strip()
                        clean_value = re.sub(r"[^A-Z0-9]", "", str(value).upper())
                        clean_current = re.sub(r"[^A-Z0-9]", "", str(current_value).upper())
                        same = clean_value == clean_current
                        result = "相同" if same else ("表格空白" if not current_value else "不同")
                    else:
                        current_value = "（未配對欄位）"
                        result = "請先選擇欄位"
                    comparison_rows.append({
                        "資料項目": field_labels[field_key],
                        "PDF / 新值": str(value),
                        "Google Sheets 欄位": sheet_column or "未配對",
                        "目前資料": current_value,
                        "比對結果": result,
                        "更新": bool(sheet_column and result != "相同"),
                    })
                st.subheader("PDF 與 Google Sheets 逐欄比對")
                st.caption("可直接修正「PDF / 新值」，勾選「更新」的欄位會寫入；未勾選的資料保持不變。")
                comparison_df = pd.DataFrame(comparison_rows)
                edited_comparison = st.data_editor(
                    comparison_df,
                    use_container_width=True,
                    hide_index=True,
                    disabled=["資料項目", "Google Sheets 欄位", "目前資料", "比對結果"],
                    column_config={
                        "PDF / 新值": st.column_config.TextColumn("核對 / 修正後的值"),
                        "更新": st.column_config.CheckboxColumn("更新此欄", default=False),
                    },
                    key=f"form_compare_editor_{selected_ws}",
                )
                confirmed = st.checkbox("我已核對原件、設備及勾選的更新內容，確認寫入 Google Sheets。", key=f"form_update_confirm_{selected_ws}")
                has_selected_updates = bool(edited_comparison["更新"].fillna(False).any())
                if st.button("✅ 確認更新所選欄位", type="primary", disabled=not (confirmed and has_selected_updates), use_container_width=True, key=f"form_update_button_{selected_ws}"):
                    selected_rows = edited_comparison[edited_comparison["更新"].fillna(False)]
                    date_pattern = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
                    invalid_dates = []
                    updates = []
                    row_number = int(chosen_row["_sheet_row"])
                    for _, update_row in selected_rows.iterrows():
                        column = update_row["Google Sheets 欄位"]
                        value = str(update_row["PDF / 新值"]).strip()
                        label = str(update_row["資料項目"])
                        if column not in headers:
                            continue
                        if not value:
                            st.error(f"{label} 的新值不可留空；如不更新請取消該列勾選。")
                            invalid_dates.append(label)
                            continue
                        if label in ("Exam Date", "Expiry Date") and not date_pattern.fullmatch(value):
                            st.error(f"{label} 格式不正確，請使用 DD/MM/YYYY。")
                            invalid_dates.append(label)
                            continue
                        if value != str(chosen_row[column]).strip():
                            updates.append((row_number, headers.index(column) + 1, value))
                    if not invalid_dates:
                        if not updates:
                            st.info("所選資料與目前值相同，無需更新。")
                        else:
                            try:
                                count = update_cells_batch(selected_ws, updates)
                                st.success(f"已更新第 {row_number} 行的 {count} 個欄位。")
                                st.rerun()
                            except Exception as e:
                                st.error(f"更新失敗：{e}")
        except Exception as e:
            st.error(f"無法辨認 PDF：{e}")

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


# ==================== Tab 5: 設備相片上載與統計 ====================
with tab5:
    st.subheader("📸 設備相片：手機拍攝、上載及缺相統計")
    st.caption("相片會直接存入指定 Google Drive 資料夾；檔名固定以 Owner No. 開頭，用於統計每部設備的相片數。")

    if owner_col not in df.columns:
        st.error("目前工作表找不到 `Owner No.` 欄，不能按設備統計相片。")
    elif not get_drive_configured():
        st.warning("尚未設定相片用 Apps Script Web App。請依照專案中的 `GOOGLE_DRIVE_SETUP.md` 部署端點並設定 Streamlit Secrets。")
    else:
        try:
            folder_id = configured_drive_folder_id()
            st.markdown(f"相片目的地：[開啟指定 Drive 資料夾](https://drive.google.com/drive/folders/{folder_id})")
            drive_files = [
                item for item in list_equipment_photos()
                if str(item.get("mimeType", "")).startswith("image/")
            ]

            equipment = df[df[owner_col].apply(lambda value: bool(normalize_key(value)))].copy()
            owner_numbers = list(dict.fromkeys(equipment[owner_col].apply(normalize_key).tolist()))
            photo_counts = {owner: 0 for owner in owner_numbers}
            photos_by_owner = {owner: [] for owner in owner_numbers}
            for drive_file in drive_files:
                owner = photo_owner_from_filename(drive_file.get("name", ""), owner_numbers)
                if owner:
                    photo_counts[owner] += 1
                    photos_by_owner[owner].append(drive_file)

            zero_photo_owners = {owner for owner, count in photo_counts.items() if count == 0}
            stats_rows = []
            for _, equipment_row in equipment.iterrows():
                owner = normalize_key(equipment_row.get(owner_col, ""))
                stats_rows.append({
                    "Permit No.": str(equipment_row.get(permit_col, "")).strip(),
                    "Owner No.": owner,
                    "Model": str(equipment_row.get("Model", "")).strip(),
                    "Remark / 位置": str(equipment_row.get("Remark", "")).strip(),
                    "相片數": photo_counts.get(owner, 0),
                    "狀態": "未有相片" if photo_counts.get(owner, 0) == 0 else "已上載",
                })
            stats_df = pd.DataFrame(stats_rows)

            m1, m2, m3 = st.columns(3)
            m1.metric("Drive 資料夾相片總數", len(drive_files))
            m2.metric("已對應設備相片", sum(photo_counts.values()))
            m3.metric("零相片設備", len(zero_photo_owners))
            st.caption("統計只涵蓋 Google Sheet 中已填 Owner No. 的設備；無法按 Owner No. 配對的 Drive 圖片不計入設備相片數。")

            st.markdown("**各設備相片狀況**")
            st.dataframe(
                stats_df,
                use_container_width=True,
                hide_index=True,
                column_config={"相片數": st.column_config.NumberColumn("相片數", format="%d")},
            )
            with st.expander(f"⚠️ 零相片設備清單（{len(zero_photo_owners)} 部）", expanded=True):
                zero_df = stats_df[stats_df["相片數"] == 0] if not stats_df.empty else stats_df
                if zero_df.empty:
                    st.success("所有有 Owner No. 的設備至少已有一張相片。")
                else:
                    st.dataframe(zero_df, use_container_width=True, hide_index=True)

            st.divider()
            st.markdown("**拍攝或選擇相片**")
            st.caption("透過 Apps Script 以你的 Google 帳戶存入 Drive；每張上限 8 MB。")
            unique_equipment = equipment.drop_duplicates(subset=[owner_col], keep="first")
            owner_options = unique_equipment[owner_col].apply(normalize_key).tolist()
            photo_widget_version_key = f"photo_upload_version_{selected_ws}"
            photo_widget_version = st.session_state.get(photo_widget_version_key, 0)
            owner_labels = {
                normalize_key(row[owner_col]): f"{normalize_key(row[owner_col])}  ·  Permit {str(row.get(permit_col, '—')).strip() or '—'}  ·  {str(row.get('Model', '')).strip()}"
                for _, row in unique_equipment.iterrows()
            }
            if owner_options:
                selected_owner = st.selectbox(
                    "選擇相片所屬設備 (Owner No.)",
                    owner_options,
                    format_func=lambda owner: owner_labels.get(owner, owner),
                    key=f"photo_owner_{selected_ws}",
                )
            else:
                selected_owner = ""
                st.warning("目前工作表沒有已填寫 Owner No. 的設備，因此不能把相片安全地對應到設備。")
            capture = st.camera_input(
                "直接用手機相機拍攝",
                key=f"equipment_camera_{selected_ws}_{photo_widget_version}",
            )
            picked_files = st.file_uploader(
                "或從手機相簿選擇相片（可多選）",
                type=["jpg", "jpeg", "png", "webp", "heic"],
                accept_multiple_files=True,
                key=f"equipment_photo_files_{selected_ws}_{photo_widget_version}",
            )
            upload_items = ([capture] if capture is not None else []) + list(picked_files or [])

            if upload_items:
                today_hk = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8))).strftime("%Y%m%d")
                existing_today = [
                    f for f in photos_by_owner.get(selected_owner, [])
                    if str(f.get("name", "")).upper().startswith(f"{selected_owner}_{today_hk}_".upper())
                ]
                first_sequence = len(existing_today) + 1
                photo_names = []
                name_errors = []
                for index, photo in enumerate(upload_items):
                    extension = mimetypes.guess_extension(photo.type or "") or ".jpg"
                    if extension == ".jpe":
                        extension = ".jpg"
                    suggested_stem = f"{selected_owner}_{today_hk}_{first_sequence + index:02d}"
                    edited_stem = st.text_input(
                        f"相片 {index + 1} 檔名（不含副檔名）：{photo.name}",
                        value=suggested_stem,
                        key=f"photo_filename_{selected_ws}_{photo_widget_version}_{index}_{photo.name}",
                    )
                    try:
                        photo_names.append(safe_photo_stem(selected_owner, edited_stem) + extension)
                    except ValueError as error:
                        photo_names.append(None)
                        name_errors.append(str(error))

                existing_names = {str(item.get("name", "")).casefold() for item in drive_files}
                selected_names = set()
                for filename in photo_names:
                    if filename and filename.casefold() in existing_names:
                        name_errors.append(f"Drive 資料夾已存在檔名 `{filename}`，請修改相片檔名。")
                    if filename and filename.casefold() in selected_names:
                        name_errors.append(f"本次選取的相片檔名重複：`{filename}`。")
                    if filename:
                        selected_names.add(filename.casefold())
                if name_errors:
                    for error in name_errors:
                        st.error(error)
                else:
                    st.caption("上載前檔名預覽：" + "、".join(photo_names))
                confirmed_upload = st.checkbox(
                    "我已確認所選設備及檔名，現在上載至 Google Drive。",
                    key=f"photo_upload_confirm_{selected_ws}_{photo_widget_version}",
                )
                if st.button(
                    f"⬆️ 上載 {len(upload_items)} 張相片",
                    type="primary",
                    disabled=not confirmed_upload or bool(name_errors) or not selected_owner,
                    use_container_width=True,
                    key=f"photo_upload_button_{selected_ws}",
                ):
                    try:
                        uploaded = []
                        for photo, filename in zip(upload_items, photo_names):
                            uploaded.append(upload_equipment_photo(photo, filename))
                        st.success(f"已上載 {len(uploaded)} 張相片至指定 Drive 資料夾：" + "、".join(item["name"] for item in uploaded))
                        st.session_state[photo_widget_version_key] = photo_widget_version + 1
                        st.rerun()
                    except Exception as error:
                        st.error(f"上載失敗：{error}")
        except Exception as error:
            st.error(f"無法讀取指定 Google Drive 資料夾或建立上載連線：{error}")


# ==================== Tab 6: 表格一 PDF 生成 ====================
with tab6:
    st.subheader("🧾 根據 Owner No. 產生表格一")
    st.caption("輸入 Owner No. 後，系統會從目前 Google Sheet 讀取設備資料，套用你提供的 Form 1 樣板。")
    st.info("依照你提供的示例，檢查結果欄會顯示「是／否 處於安全操作狀態」供檢查時確認；實際檢查日期及檢查者簽署欄會留白，不會以 Form 4/5 的檢驗日期代填。")

    if owner_col not in df.columns:
        st.error("目前工作表找不到 `Owner No.` 欄，不能按 Owner ID 查找設備。")
    else:
        form1_owner_input = st.text_input(
            "輸入 Owner ID / Owner No.",
            placeholder="例如：BSL3191",
            key=f"form1_owner_search_{selected_ws}",
        )
        form1_owner_key = normalize_key(form1_owner_input)
        if form1_owner_key:
            form1_matches = df[df[owner_col].apply(normalize_key).eq(form1_owner_key)].copy()
            if form1_matches.empty:
                st.warning(f"在工作表「{selected_ws}」找不到 Owner No. {form1_owner_key}。請核對編號，或先切換到正確工作表。")
            else:
                if len(form1_matches) > 1:
                    form1_options = form1_matches.apply(
                        lambda row: f"Permit #{str(row.get(permit_col, '')).strip() or '—'} · {str(row.get('Model', '')).strip()} · S/N {str(row.get('S/N', '')).strip()} · 第 {int(row['_sheet_row'])} 行",
                        axis=1,
                    ).tolist()
                    form1_selected_index = st.selectbox(
                        "此 Owner ID 有多筆資料，請選擇正確設備",
                        range(len(form1_options)),
                        format_func=lambda index: form1_options[index],
                        key=f"form1_duplicate_pick_{selected_ws}_{form1_owner_key}",
                    )
                    form1_record = form1_matches.iloc[form1_selected_index]
                else:
                    form1_record = form1_matches.iloc[0]

                owner_name_col = resolve_form_column(headers, "owner_name")
                name_from_sheet = form1_display_value(form1_record.get(owner_name_col, "")) if owner_name_col else ""
                default_owner_name = name_from_sheet or "鈞泰"
                address_aliases = {"address", "addressofinstallation", "installationaddress", "siteaddress", "projectaddress"}
                address_col = next(
                    (
                        header for header in headers
                        if re.sub(r"[^a-z0-9]", "", str(header).lower()) in address_aliases
                    ),
                    None,
                )
                address_from_sheet = form1_display_value(form1_record.get(address_col, "")) if address_col else ""
                default_address = address_from_sheet or "威爾斯親王醫院重建計劃第二期\n(第一階段)"

                st.markdown("**將填入表格一的設備資料**")
                preview_items = [
                    ("Owner ID", form1_owner_key),
                    ("Maker", form1_display_value(form1_record.get(resolve_form_column(headers, "maker"), "")) if resolve_form_column(headers, "maker") else ""),
                    ("Model", form1_display_value(form1_record.get(resolve_form_column(headers, "model"), "")) if resolve_form_column(headers, "model") else ""),
                    ("Serial No.", form1_display_value(form1_record.get(resolve_form_column(headers, "serial_no"), "")) if resolve_form_column(headers, "serial_no") else ""),
                ]
                st.dataframe(pd.DataFrame(preview_items, columns=["欄位", "Google Sheet 資料"]), use_container_width=True, hide_index=True)

                with st.expander("確認擁有人及安裝地址", expanded=True):
                    form1_owner_name = st.text_input(
                        "Name of owner 擁有人姓名",
                        value=default_owner_name,
                        key=f"form1_owner_name_{selected_ws}_{form1_owner_key}",
                    )
                    form1_address = st.text_area(
                        "Address of installation 安裝地址",
                        value=default_address,
                        height=90,
                        key=f"form1_installation_address_{selected_ws}_{form1_owner_key}",
                    )

                if not all(value for _, value in preview_items):
                    st.warning("部分設備欄位在 Google Sheet 內是空白；該欄會留空，Owner ID 則會照常填入。")
                if form1_owner_name.strip() and form1_address.strip():
                    try:
                        form1_pdf = generate_form1_pdf(
                            form1_record,
                            headers,
                            form1_owner_key,
                            form1_owner_name.strip(),
                            form1_address.strip(),
                        )
                        st.download_button(
                            "⬇️ 下載已填寫的表格一 PDF",
                            data=form1_pdf,
                            file_name=f"Form1_{form1_owner_key}.pdf",
                            mime="application/pdf",
                            type="primary",
                            use_container_width=True,
                            key=f"form1_download_{selected_ws}_{form1_owner_key}",
                        )
                    except Exception as error:
                        st.error(f"無法產生表格一 PDF：{error}")
                else:
                    st.warning("擁有人姓名及安裝地址不可留空。")
