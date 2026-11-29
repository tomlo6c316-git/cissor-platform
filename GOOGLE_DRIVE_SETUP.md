# 使用 Apps Script 上載設備相片

目前 Google Drive 資料夾位於個人「我的雲端硬碟」。服務帳戶沒有個人 Drive 儲存空間，故相片功能改由 **Apps Script 以你的 Google 帳戶執行**；上載檔案會計入該 Google 帳戶的 Drive 儲存空間。

照片用 Apps Script 是獨立 Web App，不會修改目前負責 Google Sheets 的 Apps Script，避免覆蓋既有 `doGet`／`doPost`。程式碼在 repository 的 `PhotoDriveWebApp.gs`。

## 1. 建立相片 Apps Script

1. 用擁有目標 Drive 資料夾的 Google 帳戶登入 [script.google.com](https://script.google.com/)；按「新專案」。
2. 將新專案預設的 `Code.gs` 內容清除，把 `PhotoDriveWebApp.gs` 的完整程式碼貼入並儲存。
3. 在左側齒輪「專案設定」→「指令碼屬性」新增以下兩項：
   - `PHOTO_FOLDER_ID`：`1TIsRB_0KxyjBj1Idpba3S2_dwJa21wU8`
   - `PHOTO_API_TOKEN`：自行產生一個長而隨機的專用密碼，建議至少 32 個隨機字元。不要使用 Google 密碼，也不要把它貼在聊天或放在 GitHub。
4. 回到程式編輯器，於函式清單選 `authorizePhotoFolder`，按「執行」。第一次會要求 Google Drive 權限，請以資料夾擁有者帳戶授權。執行成功代表 Apps Script 可讀取目的資料夾。

## 2. 部署成 Web App

1. 按「部署」→「新增部署」，類型選「網頁應用程式」。
2. 「執行身分」選 **我**，使上載檔案由你的 Google 帳戶建立並使用你的 Drive 配額。
3. 「誰可以存取」選 **任何人**，因為 Streamlit 伺服器不能用你的 Google 登入 Cookie 呼叫服務。若 Workspace 管理員不允許公開 Web App，須請管理員調整政策，或使用其他已授權的上載代理。
4. 按部署並完成授權，複製網頁應用程式網址，網址應以 `/exec` 結尾。

Web App 的 URL 可被外部呼叫；程式要求每個請求都帶有 Script Properties 裡的 `PHOTO_API_TOKEN`，而且只接受 Script Properties 指定的單一資料夾、只列出圖片及只接收圖片。請像保管密碼一樣保護 token。任何取得 token 的人都能透過這個 API 在該資料夾上載或讀取圖片清單。

## 3. 設定 Streamlit Secrets

在 Streamlit app 的管理頁 **Settings → Secrets** 加入或更新以下內容：

```toml
photo_gas_url = "貼上 Apps Script Web App 的 /exec 網址"
photo_api_token = "貼上與 Script Properties 完全相同的 PHOTO_API_TOKEN"
drive_folder_id = "1TIsRB_0KxyjBj1Idpba3S2_dwJa21wU8"
```

不要修改既有的 `gas_url` 和 `api_token`；它們仍供 Google Sheets 功能使用。不要把 token 寫入程式碼、提交至 GitHub 或貼在聊天。儲存 Secrets 後重新啟動／部署 Streamlit app。

成功測試 App 的相片上載後，可從 Streamlit Secrets 移除舊的 `[gcp_service_account]` 憑證。新流程不再使用服務帳戶，也不再需要 Google Drive Python API 套件。

## 使用限制

- 支援手機相機拍攝及相簿選圖；單張相片上限為 8 MB。
- 上載前可修改檔名，但要保留 Owner No. 前綴，例如 `BSL2388_20261130_01.jpg`。
- 統計從指定資料夾的直接檔案中讀取圖片，再按 Owner No. 前綴計數；零相片設備會列出。子資料夾內的圖片不會遞迴統計。
- 建立及上載的照片由執行 Web App 的 Google 帳戶擁有，因此會使用該帳戶的可用 Drive 儲存空間；若帳戶容量用盡，上載仍會失敗。
