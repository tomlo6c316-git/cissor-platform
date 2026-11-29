# Google Drive 相片上載設定

App 使用 Google Drive API 直接存取指定的私人資料夾。相片功能只有在 Streamlit 部署環境設定服務帳戶憑證後才會啟用；不需把資料夾公開。

## 指定資料夾

目前 app 預設資料夾為 `1TIsRB_0KxyjBj1Idpba3S2_dwJa21wU8`（使用者提供的資料夾）。若要日後更換，可在 Streamlit Secrets 加入 `drive_folder_id`，填入資料夾 ID 或完整 Drive 資料夾網址。

## 建立 Drive 服務帳戶

1. 在 Google Cloud Console 選擇或建立專案，啟用 **Google Drive API**。
2. 建立服務帳戶並下載 JSON 金鑰。JSON 私密金鑰是機密，不要提交至 GitHub、貼在聊天訊息或放進程式碼。
3. 把目標 Drive 資料夾分享給 JSON 內的 `client_email`，授予編輯者權限。若資料夾在 Shared Drive，將服務帳戶加為有足夠上載權限的成員。
4. 在部署 Streamlit app 的 **App settings → Secrets** 加入以下 TOML 設定，將方括號內內容換成服務帳戶 JSON 的對應值：

```toml
drive_folder_id = "1TIsRB_0KxyjBj1Idpba3S2_dwJa21wU8"

[gcp_service_account]
type = "service_account"
project_id = "你的 Google Cloud 專案 ID"
private_key_id = "JSON 中的 private_key_id"
private_key = """-----BEGIN PRIVATE KEY-----\n貼上 JSON 的完整 private_key\n-----END PRIVATE KEY-----\n"""
client_email = "服務帳戶的 client_email"
client_id = "JSON 中的 client_id"
auth_uri = "https://accounts.google.com/o/oauth2/auth"
token_uri = "https://oauth2.googleapis.com/token"
auth_provider_x509_cert_url = "https://www.googleapis.com/oauth2/v1/certs"
client_x509_cert_url = "JSON 中的 client_x509_cert_url"
universe_domain = "googleapis.com"
```

Streamlit Secrets 只放在部署平台，不放到 repository。儲存設定後重新啟動或重新部署 app。

## 使用和統計規則

- 可用手機相機直接拍攝，或從相簿多選圖片。
- 上載前可修改檔名；檔名必須保留 `OwnerNo_` 前綴，例如 `BSL2388_20261130_01.jpg`，以便準確對應設備。
- 統計讀取所選資料夾內的圖片檔，按檔名開頭的 Owner No. 計算張數。檔名不以既有 Owner No. 開頭的圖片不會歸入設備；沒有圖片匹配的設備會列在「零相片設備」清單。
- App 只建立和讀取照片，不會刪除 Drive 檔案。
