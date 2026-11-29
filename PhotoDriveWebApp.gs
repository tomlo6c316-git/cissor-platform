const PHOTO_API_TOKEN_PROPERTY = "PHOTO_API_TOKEN";
const PHOTO_FOLDER_ID_PROPERTY = "PHOTO_FOLDER_ID";
const MAX_PHOTO_BYTES = 8 * 1024 * 1024;
const ALLOWED_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp", "image/heic"];

/**
 * Run this once from the Apps Script editor to authorize Drive access and
 * verify the configured destination folder. It only reads folder metadata.
 */
function authorizePhotoFolder() {
  const properties = PropertiesService.getScriptProperties();
  const folderId = properties.getProperty(PHOTO_FOLDER_ID_PROPERTY);
  if (!folderId) throw new Error("Missing Script Property PHOTO_FOLDER_ID");
  const folder = DriveApp.getFolderById(folderId);
  Logger.log("Drive access authorized for destination folder: " + folder.getName());
  return folder.getName();
}

/** Streamlit photo endpoint. Deploy this project as a Web App, executing as you. */
function doPost(e) {
  try {
    const payload = JSON.parse(e && e.postData && e.postData.contents ? e.postData.contents : "{}");
    const properties = PropertiesService.getScriptProperties();
    const expectedToken = properties.getProperty(PHOTO_API_TOKEN_PROPERTY);
    const configuredFolderId = properties.getProperty(PHOTO_FOLDER_ID_PROPERTY);

    if (!expectedToken || !configuredFolderId) {
      throw new Error("Apps Script Script Properties are not configured.");
    }
    if (!payload.token || payload.token !== expectedToken) {
      throw new Error("Unauthorized: invalid photo API token.");
    }
    if (payload.folder_id !== configuredFolderId) {
      throw new Error("Requested folder does not match the configured photo folder.");
    }

    const folder = DriveApp.getFolderById(configuredFolderId);
    if (payload.action === "list_photos") {
      return jsonResponse_({ status: "ok", files: listPhotos_(folder) });
    }
    if (payload.action === "upload_photo") {
      return jsonResponse_({ status: "ok", file: uploadPhoto_(folder, payload) });
    }
    throw new Error("Unsupported action.");
  } catch (error) {
    return jsonResponse_({ status: "error", message: String(error && error.message ? error.message : error) });
  }
}

function listPhotos_(folder) {
  const files = [];
  const iterator = folder.getFiles();
  while (iterator.hasNext()) {
    const file = iterator.next();
    const mimeType = file.getMimeType();
    if (!mimeType || mimeType.indexOf("image/") !== 0) continue;
    files.push({
      id: file.getId(),
      name: file.getName(),
      mimeType: mimeType,
      webViewLink: file.getUrl(),
      createdTime: file.getDateCreated().toISOString(),
      size: file.getSize()
    });
  }
  return files;
}

function uploadPhoto_(folder, payload) {
  const name = String(payload.name || "").trim();
  const mimeType = String(payload.mime_type || "").toLowerCase();
  const base64Data = String(payload.content_base64 || "");

  if (!/^[A-Za-z0-9-]+_[A-Za-z0-9._-]{1,160}\.(jpg|jpeg|png|webp|heic)$/i.test(name)) {
    throw new Error("Invalid filename. Keep the Owner No. prefix and use an image extension.");
  }
  if (ALLOWED_IMAGE_TYPES.indexOf(mimeType) === -1) {
    throw new Error("Unsupported image type.");
  }
  if (!base64Data) throw new Error("No image content received.");

  const bytes = Utilities.base64Decode(base64Data);
  if (bytes.length > MAX_PHOTO_BYTES) {
    throw new Error("Image exceeds the 8 MB limit.");
  }
  if (folder.getFilesByName(name).hasNext()) {
    throw new Error("A file with this name already exists in the destination folder.");
  }

  const blob = Utilities.newBlob(bytes, mimeType, name);
  const file = folder.createFile(blob);
  return {
    id: file.getId(),
    name: file.getName(),
    mimeType: file.getMimeType(),
    webViewLink: file.getUrl(),
    createdTime: file.getDateCreated().toISOString(),
    size: file.getSize()
  };
}

function jsonResponse_(data) {
  return ContentService.createTextOutput(JSON.stringify(data))
    .setMimeType(ContentService.MimeType.JSON);
}
