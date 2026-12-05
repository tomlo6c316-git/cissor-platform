(() => {
  const PERMIT_COL = "Permit No.";
  const OWNER_COL = "Owner No.";
  const IN_SITE_COL = "In Site Y(位置) / X";
  const EXP_STATUS_COL = "Exp. In a month";
  const PRIORITY_FIELDS = [
    "Remark", IN_SITE_COL, "Exam. Date", "Exp. Date",
    "Certificate Number", "Form no.", "RPE No."
  ];

  const STORAGE_KEYS = {
    config: "kwantai_cfg_v1",
    sheets: "kwantai_sheets_v1",
    dataPrefix: "kwantai_sheetdata_v1_",
    queue: "kwantai_queue_v1",
    lastSync: "kwantai_lastsync_v1"
  };

  let state = {
    config: loadConfig(),
    sheets: JSON.parse(localStorage.getItem(STORAGE_KEYS.sheets) || "[]"),
    selectedSheet: "",
    headers: [],
    rows: [], // [{ _sheet_row: number, _tempId?: string, data: { [col]: string } }]
    queue: JSON.parse(localStorage.getItem(STORAGE_KEYS.queue) || "[]"),
    driveFiles: []
  };

  // ==================== 工具函式（對齊 app.py） ====================
  function loadConfig() {
    const def = window.APP_DEFAULT_CONFIG || {};
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEYS.config) || "{}");
    return {
      gasUrl: (saved.gasUrl || def.gasUrl || "").trim(),
      apiToken: (saved.apiToken || def.apiToken || "").trim(),
      photoGasUrl: (saved.photoGasUrl || def.photoGasUrl || "").trim(),
      photoApiToken: (saved.photoApiToken || def.photoApiToken || "").trim(),
      driveFolderId: (saved.driveFolderId || def.driveFolderId || "1TIsRB_0KxyjBj1Idpba3S2_dwJa21wU8").trim()
    };
  }

  function normalizeKey(val) {
    const s = String(val ?? "").trim().toUpperCase();
    return ["", "N/A", "NONE", "NAN"].includes(s) ? "" : s;
  }

  function normalizeFloor(val) {
    const s = String(val ?? "").trim().toUpperCase();
    if (!s || s === "NAN" || s === "NONE") return "未填寫";
    if (["G", "GF", "G/F", "地下"].includes(s)) return "GF";
    const mb = s.match(/^B(\d+)(?:F|\/F|樓)?$/);
    if (mb) return `B${parseInt(mb[1], 10)}`;
    const mf = s.match(/^(\d+)(?:F|\/F|樓)$/);
    if (mf) return `${parseInt(mf[1], 10)}F`;
    return s;
  }

  function floorSortKey(label) {
    if (label === "未填寫") return [3, 9999, label];
    if (label === "GF") return [1, 0, label];
    const mb = label.match(/^B(\d+)$/);
    if (mb) return [0, -parseInt(mb[1], 10), label];
    const mf = label.match(/^(\d+)F$/);
    if (mf) return [1, parseInt(mf[1], 10), label];
    return [2, 0, label];
  }

  function compareFloor(a, b) {
    const ka = floorSortKey(a), kb = floorSortKey(b);
    if (ka[0] !== kb[0]) return ka[0] - kb[0];
    if (ka[1] !== kb[1]) return ka[1] - kb[1];
    return ka[2].localeCompare(kb[2]);
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function showAlert(msg, type = "info") {
    const el = document.getElementById("globalAlert");
    el.textContent = msg;
    el.className = `alert show alert-${type}`;
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.remove("show"), 5500);
  }

  function saveQueue() {
    localStorage.setItem(STORAGE_KEYS.queue, JSON.stringify(state.queue));
    updateStatusBar();
    renderQueueList();
  }

  function saveCurrentSheetCache() {
    if (!state.selectedSheet) return;
    localStorage.setItem(
      STORAGE_KEYS.dataPrefix + state.selectedSheet,
      JSON.stringify({ headers: state.headers, rows: state.rows })
    );
  }

  function loadSheetFromCache(wsName) {
    const raw = localStorage.getItem(STORAGE_KEYS.dataPrefix + wsName);
    if (!raw) return false;
    const parsed = JSON.parse(raw);
    state.headers = parsed.headers || [];
    state.rows = parsed.rows || [];
    return true;
  }

  function getActiveRows() {
    return state.rows.filter(r =>
      String(r.data[OWNER_COL] || "").trim() !== "" ||
      String(r.data["S/N"] || "").trim() !== ""
    );
  }

  function buildUniqueMaps() {
    const permits = new Map(), owners = new Map();
    state.rows.forEach((r, idx) => {
      const pk = normalizeKey(r.data[PERMIT_COL]);
      const ok = normalizeKey(r.data[OWNER_COL]);
      if (pk) permits.set(pk, idx);
      if (ok) owners.set(ok, idx);
    });
    return { permits, owners };
  }

  // ==================== GAS API 呼叫 ====================
  async function gasGet(params) {
    const url = new URL(state.config.gasUrl);
    url.searchParams.set("token", state.config.apiToken);
    Object.entries(params || {}).forEach(([k, v]) => url.searchParams.set(k, v));
    const res = await fetch(url.toString(), { method: "GET" });
    const data = await res.json();
    if (data.status !== "ok") throw new Error(data.message || "讀取失敗");
    return data;
  }

  async function gasPost(payload) {
    // 使用 text/plain 避開 Android WebView CORS 預檢
    const res = await fetch(state.config.gasUrl, {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=utf-8" },
      body: JSON.stringify({ ...payload, token: state.config.apiToken })
    });
    const data = await res.json();
    if (data.status !== "ok") throw new Error(data.message || "寫入失敗");
    return data;
  }

  async function photoGasPost(payload) {
    const res = await fetch(state.config.photoGasUrl, {
      method: "POST",
      headers: { "Content-Type": "text/plain;charset=utf-8" },
      body: JSON.stringify({
        ...payload,
        token: state.config.photoApiToken,
        folder_id: state.config.driveFolderId
      })
    });
    const data = await res.json();
    if (data.status !== "ok") throw new Error(data.message || "相片請求失敗");
    return data;
  }

  function parseSheetValues(allValues) {
    const headerIdx = allValues.findIndex(row =>
      row.some(cell => String(cell ?? "").trim() === PERMIT_COL)
    );
    if (headerIdx === -1) return null;

    const headers = allValues[headerIdx].map((h, i) => {
      const t = String(h ?? "").trim();
      return t || `Col_${i + 1}`;
    });

    const rows = [];
    for (let r = headerIdx + 1; r < allValues.length; r++) {
      const rawRow = allValues[r] || [];
      const padded = headers.map((_, i) => String(rawRow[i] ?? ""));
      if (!padded.some(c => c.trim() !== "")) continue;
      const dataObj = {};
      headers.forEach((h, i) => dataObj[h] = padded[i]);
      rows.push({ _sheet_row: r + 1, data: dataObj });
    }
    return { headers, rows };
  }

  // ==================== 離線寫入 & 雲端同步 ====================
  function enqueueUpdate(sheetName, rowObj, changes) {
    // changes: [{ colName, value }]
    changes.forEach(ch => { rowObj.data[ch.colName] = ch.value; });
    saveCurrentSheetCache();

    // 若該筆是離線新增尚未同步的列，直接更新佇列裡的 append row_values
    if (rowObj._tempId) {
      const pendingAppend = state.queue.find(
        q => q.action === "append" && q.tempId === rowObj._tempId
      );
      if (pendingAppend) {
        pendingAppend.row_values = state.headers.map(h => rowObj.data[h] ?? "");
        saveQueue();
        return;
      }
    }

    const updates = changes.map(ch => ({
      row: rowObj._sheet_row,
      col: state.headers.indexOf(ch.colName) + 1,
      value: ch.value
    }));
    state.queue.push({
      id: Date.now() + "_" + Math.random().toString(36).slice(2, 6),
      sheet: sheetName,
      action: "update",
      updates,
      label: `更新 ${sheetName} 第 ${rowObj._sheet_row} 行 (${changes.map(c => c.colName).join(", ")})`,
      createdAt: new Date().toLocaleTimeString()
    });
    saveQueue();
  }

  function enqueueAppend(sheetName, newRecordObj) {
    const tempId = "tmp_" + Date.now();
    const rowValues = state.headers.map(h => newRecordObj[h] ?? "");
    state.rows.push({ _sheet_row: -1, _tempId: tempId, data: { ...newRecordObj } });
    saveCurrentSheetCache();

    state.queue.push({
      id: Date.now() + "_" + Math.random().toString(36).slice(2, 6),
      tempId,
      sheet: sheetName,
      action: "append",
      row_values: rowValues,
      label: `新增至 ${sheetName} (Permit: ${newRecordObj[PERMIT_COL] || "-"} / Owner: ${newRecordObj[OWNER_COL] || "-"})`,
      createdAt: new Date().toLocaleTimeString()
    });
    saveQueue();
  }

  async function syncAll() {
    if (!state.config.gasUrl || !state.config.apiToken) {
      showAlert("請先在「⚙️ 連線設定」填入 GAS URL 與 API Token。", "err");
      switchTab("tabSettings");
      return;
    }
    if (!navigator.onLine) {
      showAlert("目前處於離線狀態，所有修改已安全保存在手機，待有訊號時再同步。", "info");
      return;
    }

    const btn = document.getElementById("btnSync");
    btn.disabled = true;
    btn.textContent = "⏳ 同步中...";

    try {
      // 1. 依序推送待同步佇列
      let pushed = 0;
      while (state.queue.length > 0) {
        const job = state.queue[0];
        if (job.action === "update") {
          await gasPost({ sheet: job.sheet, action: "update", updates: job.updates });
        } else if (job.action === "append") {
          await gasPost({ sheet: job.sheet, action: "append", row_values: job.row_values });
        }
        state.queue.shift();
        saveQueue();
        pushed++;
      }

      // 2. 拉取工作表清單
      const wsRes = await gasGet({});
      state.sheets = wsRes.sheets || [];
      localStorage.setItem(STORAGE_KEYS.sheets, JSON.stringify(state.sheets));
      if (!state.selectedSheet || !state.sheets.includes(state.selectedSheet)) {
        state.selectedSheet = state.sheets[0] || "";
      }
      renderSheetSelect();

      // 3. 拉取目前工作表最新資料
      if (state.selectedSheet) {
        const dataRes = await gasGet({ sheet: state.selectedSheet });
        const parsed = parseSheetValues(dataRes.values || []);
        if (!parsed) {
          showAlert(`工作表「${state.selectedSheet}」找不到 Permit No. 表頭。`, "err");
        } else {
          state.headers = parsed.headers;
          state.rows = parsed.rows;
          saveCurrentSheetCache();
        }
      }

      const nowStr = new Date().toLocaleString("zh-HK", { hour12: false });
      localStorage.setItem(STORAGE_KEYS.lastSync, nowStr);
      updateStatusBar();
      renderAll();
      showAlert(pushed > 0 ? `✅ 已同步 ${pushed} 筆離線變更並更新最新資料！` : "✅ 已同步最新 Google Sheet 資料！", "ok");
    } catch (err) {
      showAlert(`同步失敗：${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "🔄 同步 Sheet";
    }
  }

  // ==================== 畫面渲染 ====================
  function updateStatusBar() {
    const netBadge = document.getElementById("netBadge");
    if (navigator.onLine) {
      netBadge.textContent = "● 線上";
      netBadge.className = "badge badge-online";
    } else {
      netBadge.textContent = "● 離線模式";
      netBadge.className = "badge badge-offline";
    }
    const pb = document.getElementById("pendingBadge");
    if (state.queue.length > 0) {
      pb.style.display = "inline-block";
      pb.textContent = `待同步：${state.queue.length} 筆`;
    } else {
      pb.style.display = "none";
    }
    const ls = localStorage.getItem(STORAGE_KEYS.lastSync);
    document.getElementById("lastSyncText").textContent = ls ? `上次同步：${ls}` : "尚未同步";
  }

  function renderSheetSelect() {
    const sel = document.getElementById("sheetSelect");
    sel.innerHTML = state.sheets.length
      ? state.sheets.map(s => `<option value="${esc(s)}" ${s === state.selectedSheet ? "selected" : ""}>${esc(s)}</option>`).join("")
      : `<option value="">（請先同步工作表）</option>`;
  }

  function renderMetrics() {
    const active = getActiveRows();
    const inSiteCount = active.filter(r => String(r.data[IN_SITE_COL] || "").trim().toUpperCase() === "Y").length;
    const expCount = active.filter(r => /即將到期|已到期|過期/.test(String(r.data[EXP_STATUS_COL] || ""))).length;
    const floors = new Set(active.map(r => normalizeFloor(r.data["Remark"])).filter(f => f !== "未填寫"));
    const cards = [
      ["總記錄數", active.length],
      ["在場 (Y)", inSiteCount],
      ["⚠️ 即將 / 已到期", expCount],
      ["分佈樓層數", floors.size]
    ];
    document.getElementById("metricsRow").innerHTML = cards.map(([l, v]) => `
      <div class="metric-card">
        <div class="metric-label">${l}</div>
        <div class="metric-value">${v}</div>
      </div>
    `).join("");
  }

  function renderTab0() {
    const onlyInSite = document.getElementById("onlyInSite").checked;
    let floorRows = getActiveRows();
    if (onlyInSite && state.headers.includes(IN_SITE_COL)) {
      floorRows = floorRows.filter(r => String(r.data[IN_SITE_COL] || "").trim().toUpperCase() === "Y");
    }

    const groups = new Map();
    floorRows.forEach(r => {
      const fl = normalizeFloor(r.data["Remark"]);
      if (!groups.has(fl)) groups.set(fl, []);
      groups.get(fl).push(r);
    });

    const uniqueFloors = Array.from(groups.keys()).sort(compareFloor);
    document.getElementById("floorSummaryCount").textContent = `共 ${floorRows.length} 部升降台`;

    const summaryBody = document.getElementById("floorSummaryBody");
    const waLines = [`【${state.selectedSheet || "升降台"} 樓層分佈｜共 ${floorRows.length} 部】`];

    summaryBody.innerHTML = uniqueFloors.map(fl => {
      const list = groups.get(fl);
      const owners = list.map(r => {
        const o = String(r.data[OWNER_COL] || "").trim();
        const p = String(r.data[PERMIT_COL] || "").trim();
        return (o && o.toUpperCase() !== "N/A") ? o : `Permit#${p}`;
      });
      waLines.push(`${fl} (${list.length}部): ${owners.join(", ")}`);
      return `<tr><td><strong>${esc(fl)}</strong></td><td>${list.length}</td><td class="wrap-cell">${esc(owners.join(", "))}</td></tr>`;
    }).join("") || `<tr><td colspan="3" class="muted">沒有資料</td></tr>`;

    document.getElementById("whatsappText").textContent = waLines.join("\n");

    // 樓層詳細清單下拉
    const pickSel = document.getElementById("floorDetailPick");
    const prevPick = pickSel.value || "全部樓層";
    pickSel.innerHTML = ["全部樓層", ...uniqueFloors].map(f =>
      `<option value="${esc(f)}" ${f === prevPick ? "selected" : ""}>${esc(f)}</option>`
    ).join("");
    renderFloorDetailTable(floorRows);

    // 快速調動樓層下拉
    const active = getActiveRows();
    const moveSel = document.getElementById("moveVehicleSelect");
    moveSel.innerHTML = active.map((r, i) => {
      const p = String(r.data[PERMIT_COL] || "—").trim();
      const o = String(r.data[OWNER_COL] || "—").trim();
      const fl = normalizeFloor(r.data["Remark"]);
      return `<option value="${i}">Permit #${esc(p)} · Owner ${esc(o)} · 目前：${esc(fl)}</option>`;
    }).join("");

    const defaultFloors = ["GF", "1F", "2F", "3F", "4F", "5F", "6F", "7F", "8F", "9F", "10F"];
    const allFloorOpts = Array.from(new Set([...uniqueFloors.filter(f => f !== "未填寫"), ...defaultFloors])).sort(compareFloor);
    document.getElementById("moveFloorSelect").innerHTML = [
      ...allFloorOpts.map(f => `<option value="${esc(f)}">${esc(f)}</option>`),
      `<option value="__CUSTOM__">自訂樓層</option>`
    ].join("");
  }

  function renderFloorDetailTable(floorRows) {
    const pick = document.getElementById("floorDetailPick").value;
    const rows = pick === "全部樓層"
      ? floorRows
      : floorRows.filter(r => normalizeFloor(r.data["Remark"]) === pick);
    document.getElementById("floorDetailBody").innerHTML = rows.map(r => `
      <tr>
        <td>${esc(r.data[PERMIT_COL])}</td>
        <td><strong>${esc(r.data[OWNER_COL])}</strong></td>
        <td>${esc(r.data["Model"])}</td>
        <td>${esc(r.data["Remark"])}</td>
        <td>${esc(r.data[EXP_STATUS_COL])}</td>
        <td>${esc(r.data["Exp. Date"])}</td>
        <td>${esc(r.data[IN_SITE_COL])}</td>
      </tr>
    `).join("") || `<tr><td colspan="7" class="muted">無設備</td></tr>`;
  }

  function renderTab1(selectRowIndex = null) {
    const q = document.getElementById("editSearch").value.trim().toLowerCase();
    const matched = state.rows
      .map((r, idx) => ({ r, idx }))
      .filter(({ r }) => !q || Object.values(r.data).some(v => String(v).toLowerCase().includes(q)));

    const sel = document.getElementById("editVehicleSelect");
    sel.innerHTML = matched.map(({ r, idx }) => {
      const rowLabel = r._sheet_row > 0 ? `第 ${r._sheet_row} 行` : "離線新增";
      return `<option value="${idx}">#${esc(r.data[PERMIT_COL])} | ${esc(r.data[OWNER_COL])} | ${esc(r.data["Model"])} | 位置:${esc(r.data["Remark"])} (${rowLabel})</option>`;
    }).join("");

    if (selectRowIndex !== null && matched.some(m => m.idx === selectRowIndex)) {
      sel.value = String(selectRowIndex);
    }
    renderSingleEditForm();
  }

  function renderSingleEditForm() {
    const sel = document.getElementById("editVehicleSelect");
    const card = document.getElementById("editFormCard");
    if (!sel.value && sel.value !== "0") {
      card.style.display = "none";
      return;
    }
    card.style.display = "block";
    const rowObj = state.rows[Number(sel.value)];
    if (!rowObj) return;

    document.getElementById("editFormTitle").textContent =
      `編輯 Permit #${rowObj.data[PERMIT_COL] || ""}（${rowObj.data[OWNER_COL] || ""}）`;

    const priority = PRIORITY_FIELDS.filter(h => state.headers.includes(h));
    const others = state.headers.filter(h => !priority.includes(h) && h !== EXP_STATUS_COL);

    const makeInput = (col) => `
      <label class="field">${esc(col === "Remark" ? "樓層 / 位置 (Remark)" : col)}
        <input type="text" data-edit-col="${esc(col)}" value="${esc(rowObj.data[col] || "")}" />
      </label>
    `;
    document.getElementById("editPriorityFields").innerHTML = priority.map(makeInput).join("");
    document.getElementById("editOtherFields").innerHTML = others.map(makeInput).join("");
  }

  function renderTab2Filters() {
    const statuses = ["全部", ...Array.from(new Set(state.rows.map(r => r.data[EXP_STATUS_COL]).filter(Boolean))).sort()];
    const sites = ["全部", ...Array.from(new Set(state.rows.map(r => r.data[IN_SITE_COL]).filter(Boolean))).sort()];
    document.getElementById("filterStatus").innerHTML = statuses.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join("");
    document.getElementById("filterSite").innerHTML = sites.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join("");
    renderTab2Table();
  }

  function renderTab2Table() {
    const flQ = document.getElementById("filterFloor").value.trim().toLowerCase();
    const stQ = document.getElementById("filterStatus").value;
    const siQ = document.getElementById("filterSite").value;

    const view = state.rows
      .map((r, idx) => ({ r, idx }))
      .filter(({ r }) => {
        if (flQ && !String(r.data["Remark"] || "").toLowerCase().includes(flQ)) return false;
        if (stQ && stQ !== "全部" && r.data[EXP_STATUS_COL] !== stQ) return false;
        if (siQ && siQ !== "全部" && r.data[IN_SITE_COL] !== siQ) return false;
        return true;
      });

    document.getElementById("filterCount").textContent = `顯示 ${view.length} / ${state.rows.length} 筆記錄`;
    const cols = [PERMIT_COL, OWNER_COL, "Model", "S/N", "Remark", IN_SITE_COL, "Exp. Date", EXP_STATUS_COL]
      .filter(c => state.headers.includes(c));
    document.getElementById("allTableHead").innerHTML = `<tr><th>行號</th>${cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr>`;
    document.getElementById("allTableBody").innerHTML = view.map(({ r, idx }) => `
      <tr class="clickable" data-jump-idx="${idx}">
        <td>${r._sheet_row > 0 ? r._sheet_row : "新"}</td>
        ${cols.map(c => `<td>${esc(r.data[c])}</td>`).join("")}
      </tr>
    `).join("") || `<tr><td colspan="${cols.length + 1}" class="muted">沒有符合條件的資料</td></tr>`;
  }

  function renderTab3() {
    const cols = state.headers.filter(h => h !== EXP_STATUS_COL);
    document.getElementById("addFormFields").innerHTML = cols.map(col => {
      const def = col === "QTY" ? "1" : (col === IN_SITE_COL ? "Y" : "");
      return `
        <label class="field">${esc(col)}
          <input type="text" data-add-col="${esc(col)}" value="${esc(def)}" />
        </label>
      `;
    }).join("");
  }

  function renderTab5Owners() {
    const seen = new Set();
    const opts = [];
    state.rows.forEach(r => {
      const o = normalizeKey(r.data[OWNER_COL]);
      if (o && !seen.has(o)) {
        seen.add(o);
        opts.push(`<option value="${esc(o)}">${esc(o)} · Permit ${esc(r.data[PERMIT_COL] || "—")} · ${esc(r.data["Model"] || "")}</option>`);
      }
    });
    document.getElementById("photoOwnerSelect").innerHTML = opts.join("") || `<option value="">無 Owner No. 設備</option>`;
  }

  function renderQueueList() {
    const el = document.getElementById("queueList");
    if (!state.queue.length) {
      el.textContent = "目前沒有待同步的離線修改。";
      return;
    }
    el.innerHTML = state.queue.map((q, i) => `<div>${i + 1}. [${esc(q.createdAt)}] ${esc(q.label)}</div>`).join("");
  }

  function renderConfigInputs() {
    document.getElementById("cfgGasUrl").value = state.config.gasUrl;
    document.getElementById("cfgApiToken").value = state.config.apiToken;
    document.getElementById("cfgPhotoGasUrl").value = state.config.photoGasUrl;
    document.getElementById("cfgPhotoApiToken").value = state.config.photoApiToken;
    document.getElementById("cfgDriveFolderId").value = state.config.driveFolderId;
  }

  function renderAll() {
    renderMetrics();
    renderTab0();
    renderTab1();
    renderTab2Filters();
    renderTab3();
    renderTab5Owners();
    renderQueueList();
  }

  function switchTab(tabId) {
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tabId));
    document.querySelectorAll(".tab-panel").forEach(p => p.classList.toggle("active", p.id === tabId));
  }

  // ==================== 事件綁定 ====================
  document.querySelectorAll(".tab-btn").forEach(btn => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("btnSync").addEventListener("click", syncAll);

  document.getElementById("sheetSelect").addEventListener("change", async (e) => {
    state.selectedSheet = e.target.value;
    if (loadSheetFromCache(state.selectedSheet)) {
      renderAll();
    }
    if (navigator.onLine) await syncAll();
  });

  document.getElementById("onlyInSite").addEventListener("change", renderTab0);
  document.getElementById("floorDetailPick").addEventListener("change", () => {
    const onlyInSite = document.getElementById("onlyInSite").checked;
    let floorRows = getActiveRows();
    if (onlyInSite && state.headers.includes(IN_SITE_COL)) {
      floorRows = floorRows.filter(r => String(r.data[IN_SITE_COL] || "").trim().toUpperCase() === "Y");
    }
    renderFloorDetailTable(floorRows);
  });

  document.getElementById("btnCopyWhatsapp").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(document.getElementById("whatsappText").textContent);
      showAlert("已複製樓層分佈清單！", "ok");
    } catch {
      showAlert("請長按上方文字手動複製。", "info");
    }
  });

  document.getElementById("moveFloorSelect").addEventListener("change", (e) => {
    document.getElementById("customFloorWrap").style.display = e.target.value === "__CUSTOM__" ? "flex" : "none";
  });

  document.getElementById("btnConfirmMove").addEventListener("click", () => {
    const active = getActiveRows();
    const idx = Number(document.getElementById("moveVehicleSelect").value);
    const targetRow = active[idx];
    if (!targetRow) return;

    const choice = document.getElementById("moveFloorSelect").value;
    const newFloor = choice === "__CUSTOM__"
      ? normalizeFloor(document.getElementById("moveCustomFloor").value)
      : choice;
    const curFloor = normalizeFloor(targetRow.data["Remark"]);

    if (!newFloor || newFloor === "未填寫") return showAlert("請輸入有效的新樓層名稱。", "err");
    if (newFloor === curFloor) return showAlert("新樓層與目前位置相同。", "info");

    enqueueUpdate(state.selectedSheet, targetRow, [{ colName: "Remark", value: newFloor }]);
    renderAll();
    showAlert(`✅ 已將 ${targetRow.data[OWNER_COL] || targetRow.data[PERMIT_COL]} 調動至 ${newFloor}（${navigator.onLine ? "可按同步寫回雲端" : "已離線暫存"}）`, "ok");
  });

  document.getElementById("editSearch").addEventListener("input", () => renderTab1());
  document.getElementById("editVehicleSelect").addEventListener("change", renderSingleEditForm);

  document.getElementById("btnSaveSingle").addEventListener("click", () => {
    const rowIdx = Number(document.getElementById("editVehicleSelect").value);
    const rowObj = state.rows[rowIdx];
    if (!rowObj) return;

    const newVals = {};
    document.querySelectorAll("[data-edit-col]").forEach(inp => {
      newVals[inp.dataset.editCol] = inp.value;
    });

    const { permits, owners } = buildUniqueMaps();
    const np = normalizeKey(newVals[PERMIT_COL]);
    const no = normalizeKey(newVals[OWNER_COL]);
    if (np && permits.has(np) && permits.get(np) !== rowIdx) {
      return showAlert(`❌ Permit No. ${newVals[PERMIT_COL]} 與其他列重複！`, "err");
    }
    if (no && owners.has(no) && owners.get(no) !== rowIdx) {
      return showAlert(`❌ Owner No. ${newVals[OWNER_COL]} 與其他列重複！`, "err");
    }

    const changes = [];
    Object.entries(newVals).forEach(([col, val]) => {
      if (val !== String(rowObj.data[col] ?? "")) changes.push({ colName: col, value: val });
    });
    if (!changes.length) return showAlert("沒有任何內容變更。", "info");

    enqueueUpdate(state.selectedSheet, rowObj, changes);
    renderAll();
    showAlert(`✅ 已儲存 ${changes.length} 個欄位（按「同步 Sheet」即可寫回雲端）。`, "ok");
  });

  document.getElementById("filterFloor").addEventListener("input", renderTab2Table);
  document.getElementById("filterStatus").addEventListener("change", renderTab2Table);
  document.getElementById("filterSite").addEventListener("change", renderTab2Table);
  document.getElementById("allTableBody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-jump-idx]");
    if (!tr) return;
    document.getElementById("editSearch").value = "";
    renderTab1(Number(tr.dataset.jumpIdx));
    switchTab("tab1");
  });

  document.getElementById("btnSaveAdd").addEventListener("click", () => {
    const newRec = {};
    document.querySelectorAll("[data-add-col]").forEach(inp => {
      newRec[inp.dataset.addCol] = inp.value;
    });
    const np = normalizeKey(newRec[PERMIT_COL]);
    const no = normalizeKey(newRec[OWNER_COL]);
    if (!np && !no) return showAlert("請至少填寫 Permit No. 或 Owner No.", "err");

    const { permits, owners } = buildUniqueMaps();
    const pIdx = np ? permits.get(np) : undefined;
    const oIdx = no ? owners.get(no) : undefined;

    if (pIdx !== undefined && oIdx !== undefined && pIdx !== oIdx) {
      return showAlert("❌ 編號衝突：Permit No. 與 Owner No. 屬於不同行！請核對後再儲存。", "err");
    }

    if (pIdx !== undefined || oIdx !== undefined) {
      const target = state.rows[pIdx !== undefined ? pIdx : oIdx];
      const changes = [];
      Object.entries(newRec).forEach(([col, val]) => {
        if (val.trim() !== "" && val !== String(target.data[col] ?? "")) {
          changes.push({ colName: col, value: val });
        }
      });
      if (!changes.length) return showAlert("資料已存在且無需更新。", "info");
      enqueueUpdate(state.selectedSheet, target, changes);
      renderAll();
      showAlert(`🔄 偵測到重複編號，已覆蓋 ${changes.length} 欄！`, "ok");
    } else {
      enqueueAppend(state.selectedSheet, newRec);
      renderAll();
      showAlert(`✅ 已新增升降台（Permit: ${newRec[PERMIT_COL] || "-"} / Owner: ${newRec[OWNER_COL] || "-"}）！`, "ok");
    }
  });

  // 相片統計與上載
  document.getElementById("btnLoadPhotos").addEventListener("click", async () => {
    if (!navigator.onLine) return showAlert("讀取 Drive 相片需要網絡連線。", "err");
    if (!state.config.photoGasUrl || !state.config.photoApiToken) {
      return showAlert("請先在「⚙️ 連線設定」填入 Photo GAS URL 與 Token。", "err");
    }
    try {
      const data = await photoGasPost({ action: "list_photos" });
      state.driveFiles = (data.files || []).filter(f => String(f.mimeType || "").startsWith("image/"));

      const owners = Array.from(new Set(state.rows.map(r => normalizeKey(r.data[OWNER_COL])).filter(Boolean)));
      const counts = Object.fromEntries(owners.map(o => [o, 0]));
      const sortedOwners = [...owners].sort((a, b) => b.length - a.length);

      state.driveFiles.forEach(f => {
        const fname = String(f.name || "").trim().toUpperCase();
        const hit = sortedOwners.find(o => new RegExp(`^${o.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?:$|[_\\-.])`).test(fname));
        if (hit) counts[hit]++;
      });

      const zeroRows = state.rows.filter(r => {
        const o = normalizeKey(r.data[OWNER_COL]);
        return o && counts[o] === 0;
      });
      document.getElementById("photoMetrics").textContent =
        `Drive 相片總數：${state.driveFiles.length} 張 ｜ 零相片設備：${zeroRows.length} 部`;
      document.getElementById("zeroPhotoWrap").style.display = "block";
      document.getElementById("zeroPhotoSummary").textContent = `⚠️ 零相片設備清單（${zeroRows.length} 部）`;
      document.getElementById("zeroPhotoBody").innerHTML = zeroRows.map(r => `
        <tr><td>${esc(r.data[PERMIT_COL])}</td><td><strong>${esc(r.data[OWNER_COL])}</strong></td><td>${esc(r.data["Model"])}</td><td>${esc(r.data["Remark"])}</td></tr>
      `).join("") || `<tr><td colspan="4" class="muted">所有設備均已有相片！</td></tr>`;
    } catch (err) {
      showAlert(`讀取相片失敗：${err.message}`, "err");
    }
  });

  document.getElementById("btnUploadPhotos").addEventListener("click", async () => {
    if (!navigator.onLine) return showAlert("上載相片需要網絡連線。", "err");
    const owner = document.getElementById("photoOwnerSelect").value;
    const files = Array.from(document.getElementById("photoFileInput").files || []);
    if (!owner) return showAlert("請先選擇設備 Owner No.", "err");
    if (!files.length) return showAlert("請先拍攝或選擇至少一張相片。", "err");

    const btn = document.getElementById("btnUploadPhotos");
    btn.disabled = true;
    btn.textContent = "⏳ 上載中...";
    try {
      const today = new Date().toISOString().slice(0, 10).replace(/-/g, "");
      let uploaded = 0;
      for (let i = 0; i < files.length; i++) {
        const file = files[i];
        if (file.size > 8 * 1024 * 1024) throw new Error(`${file.name} 超過 8MB 上限`);
        const base64 = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(",")[1]);
          reader.onerror = reject;
          reader.readAsDataURL(file);
        });
        const ext = (file.name.split(".").pop() || "jpg").toLowerCase();
        const filename = `${owner}_${today}_${String(Date.now()).slice(-4)}_${i + 1}.${ext}`;
        await photoGasPost({
          action: "upload_photo",
          name: filename,
          mime_type: file.type || "image/jpeg",
          content_base64: base64
        });
        uploaded++;
      }
      document.getElementById("photoFileInput").value = "";
      showAlert(`✅ 已成功上載 ${uploaded} 張相片至 Google Drive！`, "ok");
    } catch (err) {
      showAlert(`上載失敗：${err.message}`, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "⬆️ 上載相片至 Google Drive";
    }
  });

  // 設定頁
  document.getElementById("btnSaveConfig").addEventListener("click", async () => {
    state.config = {
      gasUrl: document.getElementById("cfgGasUrl").value.trim(),
      apiToken: document.getElementById("cfgApiToken").value.trim(),
      photoGasUrl: document.getElementById("cfgPhotoGasUrl").value.trim(),
      photoApiToken: document.getElementById("cfgPhotoApiToken").value.trim(),
      driveFolderId: document.getElementById("cfgDriveFolderId").value.trim()
    };
    localStorage.setItem(STORAGE_KEYS.config, JSON.stringify(state.config));
    await syncAll();
  });

  document.getElementById("btnClearCache").addEventListener("click", () => {
    if (!confirm("確定清除本地快取？（待同步佇列不會被刪除）")) return;
    state.sheets.forEach(s => localStorage.removeItem(STORAGE_KEYS.dataPrefix + s));
    localStorage.removeItem(STORAGE_KEYS.sheets);
    state.rows = [];
    renderAll();
    showAlert("已清除本地快取，按「同步 Sheet」可重新下載。", "info");
  });

  window.addEventListener("online", updateStatusBar);
  window.addEventListener("offline", updateStatusBar);

  // ==================== 啟動初始化 ====================
  renderConfigInputs();
  updateStatusBar();
  renderSheetSelect();
  if (state.sheets.length > 0) {
    state.selectedSheet = state.sheets[0];
    renderSheetSelect();
    loadSheetFromCache(state.selectedSheet);
    renderAll();
  }
  if (navigator.onLine && state.config.gasUrl && state.config.apiToken) {
    syncAll();
  }
})();
q
