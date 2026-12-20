const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
const ic = (name, cls = "") =>
  `<svg class="ic ${cls}" aria-hidden="true"><use href="/static/icons.svg#${name}"/></svg>`;

const STATUS_FALLBACK = {
  PENDING_DISPATCH: "待派单",
  ASSIGNED: "待接单",
  IN_PROGRESS: "处理中",
  PENDING_REVIEW: "待复核",
  REJECTED: "退回整改",
  CLOSED: "已销号",
};
const SUBMISSION_FALLBACK = {
  PENDING_REVIEW: "待复核",
  APPROVED: "已通过",
  REJECTED: "已退回",
  WITHDRAWN: "已撤回",
};
const ACTION_FALLBACK = {
  CREATE: "确认建单",
  ASSIGN: "派单",
  ACCEPT: "接单",
  DECLINE: "拒单",
  REASSIGN: "改派",
  UNASSIGN: "撤回指派",
  SUBMIT: "提交复核",
  WITHDRAW: "撤回提交",
  APPROVE_CLOSE: "复核销号",
  REJECT: "退回整改",
  REOPEN: "异常重开",
};
const SURVEY_STATUS_FALLBACK = {
  PENDING_DISPATCH: "待派单",
  ASSIGNED: "待接单",
  IN_PROGRESS: "采集中",
  PENDING_REVIEW: "待验收",
  REJECTED: "退回补采",
  COMPLETED: "已入库",
};
const SURVEY_ACTION_FALLBACK = {
  CREATE: "新建采集任务",
  ASSIGN: "指派飞手",
  REASSIGN: "改派飞手",
  UNASSIGN: "撤回指派",
  ACCEPT: "接单采集",
  DECLINE: "拒单",
  UPLOAD: "上传采集文件",
  DELETE_FILE: "移除草稿文件",
  SUBMIT: "提交采集数据",
  APPROVE: "验收并入库",
  REJECT: "退回补采",
};
const SURVEY_TASK_TYPE_OPTIONS = ["三维建模", "照片采集", "溶洞/天坑全景", "复查补采"];
const COLUMNS = [
  { key: "PENDING_DISPATCH", color: "#d99a2b" },
  { key: "ASSIGNED", color: "#3b7dd8" },
  { key: "IN_PROGRESS", color: "#1196ad" },
  { key: "PENDING_REVIEW", color: "#e5792b" },
  { key: "REJECTED", color: "#d0443a" },
  { key: "CLOSED", color: "#22a35a" },
];

const S = {
  user: null,
  overview: null,
  detail: null,
  detailLoading: false,
  activeOrderId: null,
  panel: "board",
  search: "",
  pilotFilter: "ALL",
  drafts: {},
  busy: new Set(),
  uploading: false,
  uploadProgress: "",
  offlineQueue: [],
  syncingOffline: false,
  ws: null,
  wsConnected: false,
  wsRetry: null,
  pollTimer: null,
  heartbeat: null,
  refreshTimer: null,
  refreshSeq: 0,
  knownOrders: new Map(),
  knownSurvey: new Map(),
  surveyUpload: null,
  loginRole: "admin",
  loginUser: "admin",
  loginPass: "admin123",
};
let DEMO_ACCOUNTS = [];
let toastTimer = null;

// ---------------------------------------------------------------------------
// 基础工具
// ---------------------------------------------------------------------------

const statusLabel = (s) => S.overview?.status_labels?.[s] || STATUS_FALLBACK[s] || s;
const actionLabel = (a) => S.overview?.action_labels?.[a] || ACTION_FALLBACK[a] || a;
const surveyStatusLabel = (s) => S.overview?.survey_status_labels?.[s] || SURVEY_STATUS_FALLBACK[s] || s;
const surveyActionLabel = (a) =>
  S.overview?.survey_action_labels?.[a] || SURVEY_ACTION_FALLBACK[a] || a;
const subLabel = (s) => SUBMISSION_FALLBACK[s] || s;

function surveyStatusChip(status, label) {
  return `<span class="survey-chip ${esc(String(status || "").toLowerCase())}">${esc(label || surveyStatusLabel(status))}</span>`;
}

function fmtBytes(n) {
  const v = Number(n) || 0;
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  if (v < 1024 * 1024 * 1024) return `${(v / 1024 / 1024).toFixed(1)} MB`;
  return `${(v / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function surveyToday() {
  const d = new Date();
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
const newKey = () =>
  crypto.randomUUID ? crypto.randomUUID() : `k-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const pad = (n) => String(n).padStart(2, "0");

function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).replace("T", " ").slice(0, 16);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function toast(message, kind = "info", ms = 3400) {
  const node = $("#toast");
  node.textContent = message || "";
  node.className = `show ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.className = kind;
  }, ms);
}

async function api(url, opts = {}) {
  let res;
  try {
    res = await fetch(url, { credentials: "same-origin", ...opts });
  } catch (cause) {
    const err = new Error("网络不可用，请检查连接");
    err.network = true;
    err.cause = cause;
    throw err;
  }
  const text = await res.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: res.ok ? "" : "服务返回了无法解析的内容" };
  }
  if (!res.ok) {
    const detail = data.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((x) => x.msg || "输入有误").join("；")
          : "请求失败，请稍后重试";
    const err = new Error(message);
    err.status = res.status;
    err.code = data.code;
    err.current = data.current;
    err.data = data;
    throw err;
  }
  return data;
}

function cssEscape(value) {
  return window.CSS && CSS.escape ? CSS.escape(value) : String(value).replace(/["\\]/g, "\\$&");
}

function getDraft(key, fallback = "") {
  return Object.prototype.hasOwnProperty.call(S.drafts, key) ? S.drafts[key] : fallback;
}

function readField(key, fallback = "") {
  const el = document.querySelector(`[data-draft="${cssEscape(key)}"]`);
  if (el) return el.type === "checkbox" ? el.checked : el.value;
  return getDraft(key, fallback);
}

function clearDraftsFor(oid) {
  const suffix = `:${oid}`;
  for (const key of Object.keys(S.drafts)) {
    if (key.endsWith(suffix)) delete S.drafts[key];
  }
}

function snapshotFocus() {
  const el = document.activeElement;
  if (!el || !el.dataset) return null;
  if (el.dataset.draft)
    return { type: "draft", key: el.dataset.draft, start: el.selectionStart, end: el.selectionEnd };
  if (el.id === "orderSearch")
    return { type: "id", id: "orderSearch", start: el.selectionStart, end: el.selectionEnd };
  return null;
}

function restoreFocus(snap) {
  if (!snap) return;
  const el =
    snap.type === "draft"
      ? document.querySelector(`[data-draft="${cssEscape(snap.key)}"]`)
      : document.getElementById(snap.id);
  if (!el) return;
  el.focus({ preventScroll: true });
  try {
    if (snap.start != null && typeof el.setSelectionRange === "function") {
      el.setSelectionRange(snap.start, snap.end);
    }
  } catch {
    /* 某些输入类型不支持光标恢复 */
  }
}

function statusChip(status, label) {
  return `<span class="status-chip ${esc(status)}">${esc(label || statusLabel(status))}</span>`;
}

// ---------------------------------------------------------------------------
// 离线待传队列（IndexedDB；失败时照片不会丢）
// ---------------------------------------------------------------------------

const IDB_NAME = "karst_collab_offline_v1";
const IDB_STORE = "uploads";

function idbOpen() {
  return new Promise((resolve, reject) => {
    if (!window.indexedDB) return reject(new Error("当前浏览器不支持本地队列"));
    const req = indexedDB.open(IDB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(IDB_STORE)) db.createObjectStore(IDB_STORE, { keyPath: "client_uuid" });
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function queuePut(item) {
  const db = await idbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(IDB_STORE, "readwrite");
    tx.objectStore(IDB_STORE).put(item);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

async function queueAll() {
  try {
    const db = await idbOpen();
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(IDB_STORE, "readonly");
      const req = tx.objectStore(IDB_STORE).getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => reject(req.error);
    });
  } catch {
    return [];
  }
}

async function queueDelete(clientUuid) {
  const db = await idbOpen();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(IDB_STORE, "readwrite");
    tx.objectStore(IDB_STORE).delete(clientUuid);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

async function refreshOfflineCount() {
  const all = await queueAll();
  S.offlineQueue = S.user ? all.filter((x) => x.user_id === S.user.id) : [];
}

function makeUploadItem(orderId, file) {
  const stamp = new Date().toISOString();
  return {
    client_uuid: newKey(),
    user_id: S.user.id,
    order_id: orderId,
    file,
    original_name: file.name || "photo.jpg",
    captured_at: stamp,
    client_captured_at: file.lastModified ? new Date(file.lastModified).toISOString() : "",
    created_at: stamp,
  };
}

async function uploadItem(item) {
  const fd = new FormData();
  fd.append("file", item.file, item.original_name || "photo.jpg");
  fd.append("client_uuid", item.client_uuid);
  fd.append("captured_at", item.captured_at || "");
  fd.append("client_captured_at", item.client_captured_at || "");
  return api(`/api/collab/orders/${item.order_id}/evidence`, { method: "POST", body: fd });
}

// ---------------------------------------------------------------------------
// 登录
// ---------------------------------------------------------------------------

function renderLogin(message = "", tone = "error") {
  clearTimeout(S.refreshTimer);
  clearTimeout(S.wsRetry);
  clearInterval(S.pollTimer);
  S.pollTimer = null;
  S.user = null;
  S.wsConnected = false;
  S.overview = null;
  S.detail = null;
  S.activeOrderId = null;
  document.title = "天坑净眸 · 协同巡护工作台";
  const successMessage = message && tone === "success" ? message : "";
  const errorMessage = message && tone !== "success" ? message : "";

  const accounts = DEMO_ACCOUNTS.filter((a) => a.password_hint);
  const app = $("#app");
  app.innerHTML = `
  <div class="login-page">
    <section class="login-art">
      <div class="art-brand"><img src="/static/logo.svg" alt=""><span>天坑净眸</span></div>
      <div class="art-copy">
        <p class="eyebrow light">KARST PATROL · 协同巡护系统</p>
        <h1>让每一次飞行，<br>都落到一次闭环处置。</h1>
        <p class="art-desc">飞手、调度与复核管理员在同一个项目内同时在线：AI 发现疑似固废，管理员确认派单，飞手现场清理并回传照片，管理员对照前后影像完成销号。</p>
        <ol class="art-steps">
          <li>AI 识别候选点</li>
          <li>管理员确认派单</li>
          <li>飞手接单清理</li>
          <li>前后对比销号</li>
        </ol>
      </div>
      <div class="art-foot">双角色并发在线 · 幂等动作 · 断线补齐 · 现场照片证据链</div>
    </section>
    <section class="login-panel">
      <div class="login-card">
        <div class="login-head">
          <h2>登录协同工作台</h2>
          <p>选择演示身份快速填充，或输入你的账号。</p>
        </div>
        ${successMessage ? `<div class="login-success" role="status">${ic("check")}<span>${esc(successMessage)}</span></div>` : ""}
        <div class="role-switch" role="tablist" aria-label="选择角色">
          <button type="button" class="role-card ${S.loginRole === "admin" ? "active" : ""}" data-login-role="admin">
            ${ic("layers")}<b>管理员</b><small>建单 · 派单 · 复核销号</small>
          </button>
          <button type="button" class="role-card ${S.loginRole === "pilot" ? "active" : ""}" data-login-role="pilot">
            ${ic("navigation")}<b>飞手</b><small>接单 · 清理 · 上传证据</small>
          </button>
        </div>
        <form id="loginForm" class="login-form" autocomplete="off">
          <label class="field"><span>账号</span>
            <input id="loginUser" name="username" autocomplete="username" maxlength="50" placeholder="输入账号" value="${esc(S.loginUser)}">
          </label>
          <label class="field"><span>密码</span>
            <input id="loginPass" name="password" type="password" autocomplete="current-password" maxlength="200" placeholder="输入密码" value="${esc(S.loginPass)}">
          </label>
          <p class="form-error" id="loginError">${esc(errorMessage)}</p>
          <button type="submit" class="btn primary big" id="loginBtn">进入工作台 ${ic("arrow-right")}</button>
        </form>
        ${
          accounts.length
            ? `<div class="demo-box">
          <div class="demo-title">演示账号 <span>可用两台设备同时登录</span></div>
          <div class="demo-accounts">
            ${accounts
              .map(
                (a) => `<button type="button" class="demo-account" data-demo-user="${esc(a.username)}" data-demo-pass="${esc(a.password_hint)}" data-demo-role="${esc(a.role)}">
                <span><b>${esc(a.display_name)}</b> <small>${esc(a.role_label)} · ${esc(a.username)}</small></span>
                <code>${esc(a.username)} / ${esc(a.password_hint)}</code>
              </button>`,
              )
              .join("")}
          </div>
        </div>`
            : ""
        }
        <p class="login-note">${ic("clipboard-check")} 管理员与飞手请使用独立账号；每个派单、接单、提交和销号动作都会记录真实操作人与时间。</p>
      </div>
    </section>
  </div>`;

  $$("[data-login-role]").forEach((btn) => {
    btn.onclick = () => {
      const role = btn.dataset.loginRole;
      S.loginRole = role;
      if (role === "admin") {
        S.loginUser = "admin";
        S.loginPass = "admin123";
      } else {
        S.loginUser = "pilot";
        S.loginPass = "pilot123";
      }
      renderLogin();
    };
  });
  $$("[data-demo-user]").forEach((btn) => {
    btn.onclick = () => {
      S.loginUser = btn.dataset.demoUser;
      S.loginPass = btn.dataset.demoPass;
      S.loginRole = btn.dataset.demoRole;
      renderLogin();
      setTimeout(() => $("#loginBtn")?.focus(), 30);
    };
  });
  $("#loginForm").onsubmit = async (e) => {
    e.preventDefault();
    S.loginUser = $("#loginUser").value.trim();
    S.loginPass = $("#loginPass").value;
    const btn = $("#loginBtn");
    const original = btn.innerHTML;
    $("#loginError").textContent = "";
    if (!S.loginUser || !S.loginPass) {
      $("#loginError").textContent = "请输入账号和密码";
      return;
    }
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner"></span>正在进入…`;
    try {
      const device = (navigator.userAgent || "browser").slice(0, 180);
      const res = await api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username: S.loginUser, password: S.loginPass, device }),
      });
      S.loginPass = "";
      await enterApp(res.user);
    } catch (err) {
      $("#loginError").textContent = err.message || "登录失败";
      btn.disabled = false;
      btn.innerHTML = original;
    }
  };
}

function logoutLocal(message = "", tone = "error") {
  if (S.ws) {
    const ws = S.ws;
    S.ws = null;
    ws.onclose = null;
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  }
  clearTimeout(S.refreshTimer);
  clearTimeout(S.wsRetry);
  clearInterval(S.pollTimer);
  clearInterval(S.heartbeat);
  S.pollTimer = null;
  S.heartbeat = null;
  S.ws = null;
  S.user = null;
  S.overview = null;
  S.detail = null;
  S.activeOrderId = null;
  S.drafts = {};
  S.busy.clear();
  S.offlineQueue = [];
  renderLogin(message, tone);
}

async function doLogout() {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch {
    /* 本地退出不受网络影响 */
  }
  logoutLocal("已安全退出登录，可切换账号重新登录。", "success");
}

async function enterApp(user) {
  S.user = user;
  S.panel = user.role === "admin" ? "board" : "tasks";
  S.activeOrderId = null;
  S.detail = null;
  S.detailLoading = false;
  S.search = "";
  S.pilotFilter = "ALL";
  S.drafts = {};
  S.busy.clear();
  S.uploading = false;
  S.uploadProgress = "";
  S.surveyUpload = null;
  S.knownOrders = new Map();
  S.knownSurvey = new Map();
  S.refreshSeq = 0;
  $("#app").innerHTML = `<div class="boot"><span class="spinner"></span>正在同步工单…</div>`;
  closeSocketOnly();
  connectSocket();
  startPolling();
  await refreshOfflineCount();
  await refreshAll(false);
  if (navigator.onLine && S.offlineQueue.length) flushOfflineQueue(true);
}

// ---------------------------------------------------------------------------
// 实时连接与刷新
// ---------------------------------------------------------------------------

function closeSocketOnly() {
  if (S.ws) {
    const ws = S.ws;
    S.ws = null;
    ws.onclose = null;
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  }
  clearTimeout(S.wsRetry);
  clearInterval(S.heartbeat);
  S.wsConnected = false;
}

function connectSocket() {
  if (!S.user) return;
  closeSocketOnly();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  let ws;
  try {
    ws = new WebSocket(`${proto}://${location.host}/ws/collab`);
  } catch {
    S.wsConnected = false;
    startPolling();
    return;
  }
  S.ws = ws;
  ws.onopen = () => {
    if (S.ws !== ws) return;
    S.wsConnected = true;
    stopPolling();
    clearInterval(S.heartbeat);
    S.heartbeat = setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) ws.send("ping");
    }, 20000);
    renderApp();
  };
  ws.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    handleSocketMessage(msg);
  };
  ws.onclose = () => {
    if (S.ws !== ws) return;
    S.wsConnected = false;
    clearInterval(S.heartbeat);
    startPolling();
    if (S.user) renderApp();
    clearTimeout(S.wsRetry);
    if (S.user) S.wsRetry = setTimeout(connectSocket, 2500);
  };
  ws.onerror = () => {
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  };
}

function handleSocketMessage(msg) {
  if (!S.user) return;
  if (msg.type === "pong" || msg.type === "ready") return;
  const fromMe = msg.actor && msg.actor.id === S.user.id;
  if (msg.type === "order.changed") {
    if (!fromMe) {
      const code = msg.code ? ` · ${msg.code}` : "";
      toast(`${msg.actor?.display_name || "对方"} ${msg.action_label || "更新了工单"}${code}`, "info", 3200);
    }
    scheduleRefresh(90);
  } else if (msg.type === "candidates.changed") {
    if (!fromMe) toast(`${msg.actor?.display_name || "管理员"} 已处理一个 AI 候选点`, "info", 3000);
    scheduleRefresh(120);
  } else if (msg.type === "survey.changed") {
    if (!fromMe) {
      const note = msg.note ? `：${msg.note}` : "";
      toast(`${msg.actor?.display_name || "对方"} ${msg.action_label || "更新了采集任务"}${msg.code ? ` · ${msg.code}` : ""}${note}`, "info", 3600);
    }
    scheduleRefresh(90);
  } else if (msg.type === "presence.changed") {
    scheduleRefresh(160);
  }
}

function scheduleRefresh(ms = 100) {
  clearTimeout(S.refreshTimer);
  S.refreshTimer = setTimeout(() => refreshAll(true), ms);
}

function startPolling() {
  if (S.pollTimer || !S.user) return;
  S.pollTimer = setInterval(() => {
    if (S.user && document.visibilityState !== "hidden") refreshAll(true);
  }, 4000);
}

function stopPolling() {
  clearInterval(S.pollTimer);
  S.pollTimer = null;
}

function detectNewAssignments(ov) {
  if (!ov || !S.user) return;
  if (S.user.role === "pilot") {
    const next = new Map(ov.orders.map((o) => [o.id, o.status]));
    if (S.knownOrders.size) {
      for (const o of ov.orders) {
        if (!S.knownOrders.has(o.id) && o.status === "ASSIGNED") {
          toast(`收到新派单：${o.code} · ${o.title}`, "success", 5000);
        }
      }
    }
    S.knownOrders = next;
    const pending = ov.orders.filter((o) => ["ASSIGNED", "IN_PROGRESS", "REJECTED"].includes(o.status)).length;
    const surveyPending = (ov.survey_tasks || []).filter((t) => ["ASSIGNED", "IN_PROGRESS", "REJECTED"].includes(t.status)).length;
    document.title = `${pending + surveyPending ? `(${pending + surveyPending}) ` : ""}天坑净眸 · 协同巡护工作台`;
  } else {
    S.knownOrders = new Map(ov.orders.map((o) => [o.id, o.status]));
    const pending = (ov.stats?.PENDING_DISPATCH || 0) + (ov.stats?.PENDING_REVIEW || 0);
    const surveyPending = (ov.survey_tasks || []).filter((t) => ["PENDING_DISPATCH", "PENDING_REVIEW"].includes(t.status)).length;
    document.title = `${pending + surveyPending ? `(${pending + surveyPending}) ` : ""}天坑净眸 · 协同巡护工作台`;
  }
}

function detectNewSurveyAssignments(ov) {
  if (!ov || !S.user) return;
  const tasks = ov.survey_tasks || [];
  if (S.user.role === "pilot") {
    const next = new Map(tasks.map((t) => [t.id, t.status]));
    if (S.knownSurvey.size) {
      for (const t of tasks) {
        if (!S.knownSurvey.has(t.id) && t.status === "ASSIGNED") {
          toast(`收到采集任务：${t.code} · ${t.pit_title} · ${t.location}`, "success", 5600);
        } else if (S.knownSurvey.has(t.id) && S.knownSurvey.get(t.id) !== t.status && t.status === "REJECTED") {
          toast(`采集任务被退回：${t.code}，请查看意见并补充上传`, "info", 5200);
        }
      }
    }
    S.knownSurvey = next;
  } else {
    S.knownSurvey = new Map(tasks.map((t) => [t.id, t.status]));
  }
}

async function refreshAll(silent = false) {
  if (!S.user) return;
  const seq = ++S.refreshSeq;
  try {
    const ov = await api("/api/collab/overview");
    if (seq !== S.refreshSeq || !S.user) return;
    S.overview = ov;
    S.user = ov.user;
    if (S.activeOrderId) {
      try {
        const d = await api(`/api/collab/orders/${S.activeOrderId}`);
        if (seq !== S.refreshSeq) return;
        S.detail = d;
        S.detailLoading = false;
      } catch (err) {
        if (err.status === 403 || err.status === 404 || err.code === "NOT_ASSIGNEE") {
          S.activeOrderId = null;
          S.detail = null;
          S.detailLoading = false;
          if (!silent) toast("该工单已改派或不可访问，已返回列表", "info", 3800);
        } else if (err.status === 401) {
          throw err;
        }
      }
    }
    detectNewAssignments(ov);
    detectNewSurveyAssignments(ov);
    renderApp();
  } catch (err) {
    if (err.status === 401) {
      logoutLocal("登录已过期，请重新登录");
      return;
    }
    if (!silent) toast(err.message || "刷新失败", "error");
  }
}

// ---------------------------------------------------------------------------
// 页面外壳
// ---------------------------------------------------------------------------

function renderApp() {
  if (!S.user) return;
  const snap = snapshotFocus();
  $("#app").innerHTML = shellHtml();
  restoreFocus(snap);
}

function shellHtml() {
  const u = S.user;
  const admin = u.role === "admin";
  const ov = S.overview;
  const actionable = (ov?.stats?.PENDING_DISPATCH || 0) + (ov?.stats?.PENDING_REVIEW || 0);
  const surveyTasks = ov?.survey_tasks || [];
  const surveyTodo = admin
    ? surveyTasks.filter((t) => ["PENDING_DISPATCH", "PENDING_REVIEW"].includes(t.status)).length
    : surveyTasks.filter((t) => ["ASSIGNED", "IN_PROGRESS", "REJECTED"].includes(t.status)).length;
  const cleanupTodo = (ov?.orders || []).filter((o) => ["ASSIGNED", "IN_PROGRESS", "REJECTED"].includes(o.status)).length;
  const tabs = admin
    ? [
        [
          "board",
          "clipboard-check",
          "工单看板",
          actionable
            ? `<span class="nav-badge ${ov?.stats?.PENDING_REVIEW ? "hot" : ""}">${actionable}</span>`
            : "",
        ],
        [
          "survey",
          "route",
          "采集任务",
          surveyTodo ? `<span class="nav-badge ${ov?.survey_stats?.PENDING_REVIEW ? "hot" : ""}">${surveyTodo}</span>` : "",
        ],
        [
          "candidates",
          "scan-search",
          "AI 候选点",
          ov?.candidate_total ? `<span class="nav-badge hot">${ov.candidate_total}</span>` : "",
        ],
        [
          "pilots",
          "users",
          "飞手协同",
          `<span class="nav-badge">${(ov?.pilots || []).filter((p) => p.online).length}/${(ov?.pilots || []).length}</span>`,
        ],
      ]
        .map(
          ([p, icon, label, badge]) => `<button type="button" class="nav-tab ${S.panel === p ? "active" : ""}" data-action="nav" data-panel="${p}">
            ${ic(icon)}${label}${badge || ""}
          </button>`,
        )
        .join("")
    : [
        ["tasks", "clipboard-check", "我的清理任务", cleanupTodo],
        ["survey", "route", "我的采集任务", surveyTodo],
      ]
        .map(
          ([p, icon, label, badge]) => `<button type="button" class="nav-tab ${S.panel === p ? "active" : ""}" data-action="nav" data-panel="${p}">
            ${ic(icon)}${label}${badge ? `<span class="nav-badge ${p === "survey" ? "" : "hot"}">${badge}</span>` : ""}
          </button>`,
        )
        .join("");
  const avatarChar = (u.display_name || u.username || "?").slice(0, 1);
  return `
  <header class="appbar">
    <div class="appbar-in">
      <a class="brand" href="/" data-action="home" title="返回工作台首页">
        <img src="/static/logo.svg" alt="">
        <div><b>天坑净眸</b><span>喀斯特天坑固废协同巡护</span></div>
      </a>
      <nav class="nav-tabs" aria-label="工作台导航">
        ${tabs}
        ${admin ? `<a class="nav-link" href="/studio" target="_blank" rel="noopener">${ic("layers")}三维 / 影像工作台</a>` : ""}
      </nav>
      <div class="appbar-right">
        <span class="conn ${S.wsConnected ? "on" : "off"}" title="${S.wsConnected ? "WebSocket 实时连接正常" : "实时连接不可用，正在轮询同步"}">
          <span class="dot"></span>${S.wsConnected ? "实时同步" : "轮询同步"}
        </span>
        <div class="userchip">
          <span class="avatar ${u.role}">${esc(avatarChar)}</span>
          <div><b>${esc(u.display_name)}</b><small>${esc(u.role_label)} · 多端在线</small></div>
        </div>
        <button type="button" class="btn ghost small logout-btn" data-action="logout" title="退出登录" aria-label="退出登录">${ic("log-out")}<span class="logout-label">退出登录</span></button>
      </div>
    </div>
  </header>
  <main class="view">${S.activeOrderId ? detailHtml() : panelHtml()}</main>`;
}

function panelHtml() {
  if (!S.overview) {
    return `<div class="loading-card"><span class="spinner"></span>正在读取工单数据…</div>`;
  }
  if (S.user.role === "admin") {
    if (S.panel === "survey") return adminSurveyHtml();
    if (S.panel === "candidates") return candidatesHtml();
    if (S.panel === "pilots") return pilotsHtml();
    return adminBoardHtml();
  }
  if (S.panel === "survey") return pilotSurveyHtml();
  return pilotTasksHtml();
}

// ---------------------------------------------------------------------------
// 图片与证据组件
// ---------------------------------------------------------------------------

function photoBox(before, opts = {}) {
  if (!before || !before.url) {
    return `<div class="photo-empty">${ic("image")} 暂无清理前影像</div>`;
  }
  const w = Number(before.w) || 1;
  const h = Number(before.h) || 1;
  const locate = !!opts.locate;
  const bb = Array.isArray(before.bbox) && before.bbox.length === 4 ? before.bbox : null;
  let overlay = "";
  if (bb) {
    const left = Math.max(0, Math.min(100, (bb[0] / w) * 100));
    const top = Math.max(0, Math.min(100, (bb[1] / h) * 100));
    const bw = Math.max(0, Math.min(100 - left, ((bb[2] - bb[0]) / w) * 100));
    const bh = Math.max(0, Math.min(100 - top, ((bb[3] - bb[1]) / h) * 100));
    overlay = `<span class="bbox-label${locate ? " target" : ""}" style="left:${left}%;top:${top}%;width:${bw}%;height:${bh}%"><i>${
      locate ? `清理点 · ${esc(before.label || "")}` : esc(before.label || "")
    }</i>${locate ? `<b class="target-pin">${ic("map-pin")}</b>` : ""}</span>`;
  }
  return `<div class="photo-box${locate ? " locate" : ""}" style="aspect-ratio:${w}/${h}">
    <img src="${esc(before.url)}" alt="${esc(before.label || "清理前影像")}" loading="lazy">
    ${overlay}
  </div>`;
}

function evidenceTile(ev, opts = {}) {
  const meta = [ev.width && ev.height ? `${ev.width}×${ev.height}` : "", ev.captured_at ? fmtTime(ev.captured_at) : fmtTime(ev.created_at)]
    .filter(Boolean)
    .join(" · ");
  return `<figure class="ev-tile">
    <a class="ev-img" href="${esc(ev.url)}" target="_blank" rel="noopener" title="打开原图">
      <img src="${esc(ev.url)}" alt="${esc(ev.original_name || "清理后照片")}" loading="lazy">
    </a>
    <figcaption><span>${esc(ev.original_name || "现场照片")}</span><small>${esc(meta)}</small></figcaption>
    ${
      opts.deletable
        ? `<button type="button" class="ev-del" data-action="do-delete-evidence" data-eid="${ev.id}" title="删除这张草稿照片" aria-label="删除草稿照片">${ic("trash-2")}</button>`
        : ""
    }
  </figure>`;
}

// ---------------------------------------------------------------------------
// 管理员端：看板、候选点、飞手
// ---------------------------------------------------------------------------

function filteredOrders() {
  const q = S.search.trim().toLowerCase();
  const orders = S.overview?.orders || [];
  if (!q) return orders;
  return orders.filter((o) =>
    [o.code, o.title, o.description, o.label, o.location, o.pit_title, o.assignee?.display_name]
      .filter(Boolean)
      .join(" ")
      .toLowerCase()
      .includes(q),
  );
}

function orderCardHtml(o) {
  const latest = o.latest_submission;
  return `<article class="order-card" data-action="open-order" data-id="${o.id}" tabindex="0" role="button" aria-label="查看工单 ${esc(o.code)}">
    <div class="card-top"><span class="code">${esc(o.code)}</span>
      <span class="card-top-right">${statusChip(o.status, o.status_label)}
        <button type="button" class="card-del" data-action="delete-order" data-id="${o.id}" title="删除工单" aria-label="删除工单 ${esc(o.code)}">${ic("trash-2")}</button>
      </span>
    </div>
    <h3>${esc(o.title)}</h3>
    <p class="card-desc">${esc(o.description)}</p>
    <div class="card-meta">
      <span>${ic("user-round")}${o.assignee ? esc(o.assignee.display_name) : "未指派飞手"}</span>
      <span>${ic("map-pin")}${esc(o.location || o.pit_title || "—")}</span>
    </div>
    ${
      o.status === "PENDING_REVIEW" && latest
        ? `<div class="review-call">${ic("clipboard-check")}第 ${latest.attempt_no} 次提交待复核</div>`
        : ""
    }
    ${
      o.status === "REJECTED" && latest?.review_comment
        ? `<div class="reject-line">${ic("triangle-alert")}${esc(latest.review_comment)}</div>`
        : ""
    }
    ${o.status === "IN_PROGRESS" && o.draft_count ? `<div class="draft-hint">${ic("cloud-upload")}已上传 ${o.draft_count} 张草稿，尚未提交</div>` : ""}
    <div class="card-foot"><span>${esc(fmtTime(o.updated_at))}</span><span class="go">查看 ${ic("chevron-right")}</span></div>
  </article>`;
}

function adminBoardHtml() {
  const all = S.overview?.orders || [];
  const orders = filteredOrders();
  const stats = S.overview?.stats || {};
  const statCards = COLUMNS.map(
    (c) => `<div class="stat-card">
      <span class="dot" style="background:${c.color}"></span>
      <div><b>${stats[c.key] || 0}</b><span>${esc(statusLabel(c.key))}</span></div>
    </div>`,
  ).join("");
  const columns = COLUMNS.map((c) => {
    const list = orders.filter((o) => o.status === c.key);
    return `<section class="kanban-col" data-status="${c.key}">
      <div class="col-head"><span class="dot" style="background:${c.color}"></span>${esc(statusLabel(c.key))}<span class="count">${list.length}</span></div>
      <div class="col-list">${
        list.length
          ? list.map(orderCardHtml).join("")
          : `<div class="col-empty">${S.search ? "没有匹配工单" : "暂无工单"}</div>`
      }</div>
    </section>`;
  }).join("");

  return `
  <section class="page-head">
    <div>
      <p class="eyebrow">协同处置 · 管理员</p>
      <h1>工单看板</h1>
      <p class="sub">确认 AI 疑似点、派单给在线飞手，并对照清理前后影像完成复核销号。飞手端操作会实时出现在看板上。</p>
    </div>
    <div class="head-actions">
      <button type="button" class="btn ghost" data-action="refresh">${ic("refresh-cw")}刷新</button>
      <a class="btn primary" href="/studio" target="_blank" rel="noopener">${ic("scan-search")}影像识别 / 三维核查</a>
    </div>
  </section>
  <div class="stat-row">${statCards}</div>
  ${
    !all.length
      ? `<div class="info-banner">${ic("scan-search")}<span>当前还没有协同工单。先到「AI 候选点」确认一条模型识别结果，即可生成待派单工单。</span></div>`
      : ""
  }
  <div class="board-toolbar">
    <div class="search-box">${ic("scan-search")}
      <input id="orderSearch" type="search" placeholder="搜索工单号、标题、飞手或位置" value="${esc(S.search)}" aria-label="搜索工单">
    </div>
    <div class="board-hint">${orders.length} / ${all.length} 条工单${S.search ? "（已筛选）" : ""} · 待复核 ${stats.PENDING_REVIEW || 0} 条</div>
  </div>
  <div class="kanban">${columns}</div>`;
}

function candidatesHtml() {
  const ov = S.overview;
  const cands = ov?.candidates || [];
  const total = ov?.candidate_total || 0;
  const head = `
  <section class="page-head">
    <div>
      <p class="eyebrow">AI 识别结果 · 人工复核</p>
      <h1>AI 候选点</h1>
      <p class="sub">大模型检测结果先由管理员确认再进入工单流程，避免误检直接打扰飞手。确认后生成“待派单”工单，误报则忽略。</p>
    </div>
    <div class="head-actions">
      <button type="button" class="btn ghost" data-action="refresh">${ic("refresh-cw")}刷新</button>
      <a class="btn" href="/studio" target="_blank" rel="noopener">${ic("scan-search")}去影像识别补充候选点</a>
    </div>
  </section>
  <div class="info-banner">${ic("clipboard-check")}<span>同一处垃圾堆的多个视角会在影像识别中先做关联；若同一目标有重复候选，只需确认其中一条建单，其余点「误报忽略」。确认前请核对影像与识别框。</span></div>`;

  if (!cands.length) {
    return `${head}<div class="empty-state">
      ${ic("inbox")}
      <b>暂无待复核的 AI 疑似点</b>
      可以前往影像识别运行检测，或等待飞手回传新一批数据。
      <div style="margin-top:14px"><a class="btn" href="/studio" target="_blank" rel="noopener">${ic("layers")}打开影像识别</a></div>
    </div>`;
  }
  return `${head}
  <div class="cand-grid">
    ${cands
      .map((c) => {
        const busy = S.busy.has(`cand:${c.box_id}`);
        const before = c.before || {};
        const file = String(before.path || "").split("/").pop() || "影像";
        return `<article class="cand-card">
          ${photoBox(before)}
          <div class="cand-body">
            <div class="cand-title-row">
              <b>${esc(c.label || "疑似固废")}</b>
              <span class="tag">${esc(c.source || "模型检测")}</span>
            </div>
            <div class="cand-meta">
              <span>${ic("map-pin")} ${esc(before.pit_title || "")} · ${esc(before.batch || "")}</span>
              <span>${ic("image")} ${esc(file)}</span>
            </div>
            <p class="cand-reason">${esc(c.reason || "模型未提供说明，请结合影像核验目标位置。")}</p>
            <div class="cand-actions">
              <button type="button" class="btn primary" data-action="confirm-candidate" data-box="${c.box_id}" ${busy ? "disabled" : ""}>${ic("plus")}确认并建单</button>
              <button type="button" class="btn ghost" data-action="dismiss-candidate" data-box="${c.box_id}" ${busy ? "disabled" : ""}>误报忽略</button>
            </div>
          </div>
        </article>`;
      })
      .join("")}
  </div>
  ${total > cands.length ? `<p class="board-hint" style="margin-top:12px">仅显示最近 ${cands.length} 条，当前共有 ${total} 条待复核候选点。</p>` : ""}`;
}

function pilotsHtml() {
  const pilots = S.overview?.pilots || [];
  const head = `
  <section class="page-head">
    <div>
      <p class="eyebrow">现场协同 · 飞手</p>
      <h1>飞手协同</h1>
      <p class="sub">在线状态由实时连接维护；派单时可优先选择在线且手中任务较少的飞手。</p>
    </div>
    <div class="head-actions"><button type="button" class="btn ghost" data-action="refresh">${ic("refresh-cw")}刷新在线状态</button></div>
  </section>`;
  if (!pilots.length) {
    return `${head}<div class="empty-state">${ic("users")}<b>暂无飞手账号</b>请联系管理员在系统中添加飞手。</div>`;
  }
  return `${head}
  <div class="pilots-grid">
    ${pilots
      .map(
        (p) => `<article class="pilot-card">
        <div class="pilot-head">
          <span class="online-dot ${p.online ? "on" : ""}"></span>
          <div><b>${esc(p.display_name)}</b><small>@${esc(p.username)} · ${p.online ? "实时在线" : "离线"}</small></div>
        </div>
        <div class="pilot-stats-mini">
          <div><b>${p.active_count}</b><span>手中在办工单</span></div>
          <div><b>${p.online ? "在线" : "离线"}</b><span>当前连接状态</span></div>
        </div>
        <div class="pilot-orders">
          ${
            p.active_orders?.length
              ? p.active_orders
                  .map(
                    (o) => `<span class="tag" data-action="open-order" data-id="${o.id}" role="button" tabindex="0" style="cursor:pointer">${esc(o.code)} · ${esc(o.title)} <b>${esc(o.status_label)}</b></span>`,
                  )
                  .join("")
              : `<span class="side-empty">暂无在办工单</span>`
          }
        </div>
      </article>`,
      )
      .join("")}
  </div>`;
}

// ---------------------------------------------------------------------------
// 采集任务：管理员指派、飞手回传、验收入库
// ---------------------------------------------------------------------------

function surveyBusy(tid) {
  for (const key of S.busy) {
    if (key.startsWith(`survey:${tid}:`)) return true;
  }
  return false;
}

function surveyTypeTags(t) {
  const types = t.task_types || [];
  return types.length ? types.map((x) => `<span class="tag">${esc(x)}</span>`).join("") : `<span class="tag">未指定类型</span>`;
}

function surveyCountsHtml(counts) {
  const labels = { images: "照片", models: "模型", geometry: "点云", kml: "KML", AT: "AT" };
  return Object.entries(counts || {})
    .filter(([, n]) => Number(n) > 0)
    .map(([k, n]) => `<span class="sf-count">${esc(labels[k] || k)} ${n}</span>`)
    .join("");
}

function surveyFileRow(f, opts = {}) {
  const iconName =
    f.category === "models" ? "box" : f.category === "kml" ? "map" : f.category === "AT" ? "camera" : f.category === "images" ? "image" : "layers";
  const preview =
    f.preview && f.url
      ? `<a class="sf-thumb" href="${esc(f.url)}" target="_blank" rel="noopener" title="查看原图"><img src="${esc(f.url)}" alt="${esc(f.original_name || "影像")}" loading="lazy"></a>`
      : `<span class="sf-icon">${ic(iconName)}</span>`;
  const sub = [f.category_label, fmtBytes(f.size), f.rel_path && f.rel_path !== f.original_name ? f.rel_path : ""].filter(Boolean).join(" · ");
  return `<div class="survey-file">
    ${preview}
    <div class="sf-main"><b title="${esc(f.rel_path || f.original_name || "")}">${esc(f.original_name || f.rel_path || "文件")}</b><small>${esc(sub)}</small></div>
    ${
      opts.deletable
        ? `<button type="button" class="icon-btn sf-del" data-action="survey-remove-draft" data-tid="${opts.tid}" data-fid="${f.id}" title="移除草稿文件" aria-label="移除草稿文件">${ic("trash-2")}</button>`
        : ""
    }
  </div>`;
}

function surveyFilesBlock(files, title, counts, opts = {}) {
  if (!files?.length) return "";
  return `<div class="survey-files${opts.draft ? " draft" : ""}">
    <div class="sf-head"><b>${esc(title)}（${files.length} 个文件）</b><span>${surveyCountsHtml(counts)}</span></div>
    <div class="sf-list">${files.map((f) => surveyFileRow(f, opts)).join("")}</div>
  </div>`;
}

function surveyDraftCounts(files) {
  const counts = {};
  for (const f of files || []) counts[f.category] = (counts[f.category] || 0) + 1;
  return counts;
}

function surveyLogHtml(t) {
  const events = (t.events || []).slice(-8);
  if (!events.length) return "";
  return `<details class="survey-log"><summary>办理记录（${events.length}）</summary><ul>${events
    .map(
      (e) =>
        `<li><span>${esc(fmtTime(e.created_at))}</span><b>${esc(e.action_label || e.event_type)}</b> · ${esc(e.actor?.display_name || "系统")}${e.note ? `：${esc(e.note)}` : ""}</li>`,
    )
    .join("")}</ul></details>`;
}

function adminSurveyActions(t) {
  const acts = t.available_actions || [];
  const disabled = surveyBusy(t.id) ? "disabled" : "";
  const parts = [];
  if (acts.includes("ASSIGN")) {
    parts.push(`<button type="button" class="btn primary small" data-action="survey-assign" data-tid="${t.id}" ${disabled}>${ic("send-horizontal")}指派飞手</button>`);
  }
  if (acts.includes("REASSIGN")) {
    parts.push(`<button type="button" class="btn ghost small" data-action="survey-assign" data-tid="${t.id}" data-mode="reassign" ${disabled}>${ic("workflow")}改派飞手</button>`);
  }
  if (acts.includes("UNASSIGN")) {
    parts.push(`<button type="button" class="btn ghost small" data-action="survey-unassign" data-tid="${t.id}" ${disabled}>撤回指派</button>`);
  }
  if (acts.includes("APPROVE")) {
    parts.push(`<a class="btn ghost small" href="${esc(t.studio_url)}" target="_blank" rel="noopener">${ic("scan-search")}去影像识别</a>`);
    parts.push(`<button type="button" class="btn primary small" data-action="survey-approve" data-tid="${t.id}" ${disabled}>${ic("badge-check")}验收并入库</button>`);
  }
  if (acts.includes("REJECT")) {
    parts.push(`<button type="button" class="btn ghost small danger-text" data-action="survey-reject" data-tid="${t.id}" ${disabled}>${ic("undo")}退回补采</button>`);
  }
  if (t.status === "COMPLETED") {
    parts.push(`<a class="btn primary small" href="${esc(t.studio_url)}" target="_blank" rel="noopener">${ic("scan-search")}打开固废识别</a>`);
    parts.push(`<button type="button" class="btn ghost small" data-action="nav" data-panel="candidates">${ic("clipboard-check")}AI 候选点</button>`);
  }
  return parts.join("");
}

function surveyAdminCard(t) {
  const counts = t.file_counts || {};
  const pilotText = t.assignee ? `${t.assignee.display_name}${t.assignee_online ? " · 在线" : ""}` : "未指派飞手";
  const totalFiles = t.files?.length || 0;
  return `<article class="survey-card admin" data-tid="${t.id}">
    <div class="survey-card-head">
      <div class="sc-title"><span class="code">${esc(t.code)}</span>${surveyStatusChip(t.status, t.status_label)}</div>
      <div class="sc-meta">${ic("calendar-days", "sm")}批次 ${esc(t.batch)} · 更新 ${esc(fmtTime(t.updated_at))}</div>
    </div>
    <div class="sc-loc">
      <h3>${ic("map-pin")}${esc(t.pit_title)}${t.region ? ` · ${esc(t.region)}` : ""}</h3>
      <p class="sc-target">${ic("navigation", "sm")}指定位置：${esc(t.location)}</p>
    </div>
    <div class="sc-tags">
      ${surveyTypeTags(t)}
      <span class="sc-pilot ${t.assignee ? "" : "muted"}">${ic("user-round", "sm")}${esc(pilotText)}</span>
      ${t.due ? `<span class="sc-due">${ic("clock-3", "sm")}截止 ${esc(t.due)}</span>` : ""}
    </div>
    ${t.requirements ? `<p class="sc-req"><b>采集要求：</b>${esc(t.requirements)}</p>` : ""}
    ${t.status === "REJECTED" && t.review_comment ? `<div class="notice danger">${ic("triangle-alert")}<span><b>退回补采意见：</b>${esc(t.review_comment)}</span></div>` : ""}
    ${t.submit_note ? `<p class="sc-note">${ic("file-text", "sm")} 飞手提交说明：${esc(t.submit_note)}</p>` : ""}
    ${
      t.status === "PENDING_REVIEW" && t.mission?.warnings?.length
        ? `<div class="notice warn">${ic("triangle-alert")}<span><b>入库扫描提示：</b>${esc(t.mission.warnings.join("；"))}</span></div>`
        : ""
    }
    ${surveyFilesBlock(t.files, "已提交文件", counts)}
    <div class="sc-foot">
      <small class="sc-storage" title="${esc(t.storage?.absolute || "")}">${ic("folder-tree", "sm")}${esc(t.storage_hint)}${
        t.mission ? ` · 已索引 ${t.mission.image_count || 0} 张影像` : ""
      }${
        t.status === "COMPLETED" && t.storage
          ? ` · 已入库 ${t.storage.stored_count}/${totalFiles} 个文件`
          : ""
      }</small>
      <div class="sc-actions">${adminSurveyActions(t)}</div>
    </div>
    ${
      t.status === "COMPLETED" && t.storage?.absolute
        ? `<div class="sc-abs-path">${ic("folder-tree", "sm")} 本机入库目录：<code>${esc(t.storage.absolute)}</code></div>`
        : ""
    }
    ${surveyLogHtml(t)}
  </article>`;
}

function adminSurveyHtml() {
  const tasks = S.overview?.survey_tasks || [];
  const stats = S.overview?.survey_stats || {};
  const order = ["PENDING_DISPATCH", "ASSIGNED", "IN_PROGRESS", "PENDING_REVIEW", "REJECTED", "COMPLETED"];
  const statHtml = order
    .map((k) => `<span class="survey-stat ${k.toLowerCase()}"><b>${stats[k] || 0}</b>${esc(surveyStatusLabel(k))}</span>`)
    .join("");
  return `
  <section class="page-head">
    <div>
      <p class="eyebrow">建模采集 · 管理员</p>
      <h1>采集任务</h1>
      <p class="sub">给飞手指派指定天坑 / 溶洞位置的建模与拍照任务；飞手回传后自动存入对应天坑批次并扫描索引，再进入后台固废识别和清理派单。</p>
    </div>
    <div class="head-actions">
      <button type="button" class="btn ghost" data-action="refresh">${ic("refresh-cw")}刷新</button>
      <button type="button" class="btn primary" data-action="survey-new">${ic("plus")}新建采集任务</button>
    </div>
  </section>
  <div class="survey-steps">
    <div class="survey-step"><span>1</span><div><b>指派飞手去指定位置</b><small>选择天坑，填写具体位置、采集批次与建模/拍照要求</small></div></div>
    <div class="survey-arrow">${ic("chevron-right")}</div>
    <div class="survey-step"><span>2</span><div><b>飞手回传并自动入库</b><small>照片、模型、点云、KML、AT 按目录存入 data/天坑/批次</small></div></div>
    <div class="survey-arrow">${ic("chevron-right")}</div>
    <div class="survey-step"><span>3</span><div><b>后台固废识别并派单清理</b><small>验收入库后打开影像识别，确认 AI 候选点后派单给飞手</small></div></div>
  </div>
  ${
    tasks.length
      ? `<div class="survey-stats">${statHtml}</div><div class="survey-list">${tasks.map(surveyAdminCard).join("")}</div>`
      : `<div class="empty-state">${ic("route")}<b>还没有采集任务</b>点击右上角「新建采集任务」，指派飞手到指定天坑位置开展三维建模与拍照。</div>`
  }`;
}

function pilotSurveyCard(t) {
  const busy = surveyBusy(t.id) || S.surveyUpload?.tid === t.id;
  const acts = t.available_actions || [];
  const drafts = t.draft_files || [];
  const uploadId = `surveyFile-${t.id}`;
  const noteKey = `surveyNote:${t.id}`;
  const counts = t.file_counts || {};
  const draftCounts = surveyDraftCounts(drafts);
  const uploadingThis = S.surveyUpload?.tid === t.id;
  return `<article class="survey-card pilot ${esc(String(t.status || "").toLowerCase())}" data-tid="${t.id}">
    <div class="survey-card-head">
      <div class="sc-title"><span class="code">${esc(t.code)}</span>${surveyStatusChip(t.status, t.status_label)}</div>
      <div class="sc-meta">${ic("calendar-days", "sm")}批次 ${esc(t.batch)} · 更新 ${esc(fmtTime(t.updated_at))}</div>
    </div>
    <div class="sc-loc">
      <h3>${ic("map-pin")}${esc(t.pit_title)}${t.region ? ` · ${esc(t.region)}` : ""}</h3>
      <p class="sc-target">${ic("navigation", "sm")}指定位置：${esc(t.location)}</p>
    </div>
    <div class="sc-tags">${surveyTypeTags(t)}${t.due ? `<span class="sc-due">${ic("clock-3", "sm")}截止 ${esc(t.due)}</span>` : ""}</div>
    ${
      t.requirements
        ? `<div class="loc-guide">${ic("square-pen")}<div><b>采集要求</b><p>${esc(t.requirements)}</p></div></div>`
        : ""
    }
    ${
      t.status === "REJECTED" && t.review_comment
        ? `<div class="notice danger">${ic("triangle-alert")}<span><b>管理员退回意见：</b>${esc(t.review_comment)}<br>请补充或重新采集后，再次上传文件并提交管理员验收。</span></div>`
        : ""
    }
    ${
      acts.includes("ACCEPT")
        ? `<div class="notice">${ic("navigation")}<span>管理员已指派你到上述位置执行采集。请先核对位置、批次与要求，接单后前往现场建模和拍照，回传后提交验收。</span></div>
      <div class="btn-row">
        <button type="button" class="btn primary big" data-action="survey-act" data-tid="${t.id}" data-act="ACCEPT" ${busy ? "disabled" : ""}>${ic("check")}接单并开始采集</button>
        <button type="button" class="btn ghost" data-action="survey-act" data-tid="${t.id}" data-act="DECLINE" ${busy ? "disabled" : ""}>无法完成</button>
      </div>`
        : ""
    }
    ${
      acts.includes("SUBMIT")
        ? `${
            t.status === "REJECTED" && t.files?.length
              ? surveyFilesBlock(t.files, "上次已入库文件（被退回，仅供核对）", counts)
              : ""
          }
      <div class="upload-zone survey-upload-zone">
        <div>
          <b>上传建模数据与现场照片</b>
          <small>可多选照片，推荐把大疆智图导出的整个文件夹打成 ZIP 上传以保留目录结构；系统自动分入 images / models / geometry / kml / AT，提交后存入 ${esc(t.storage_hint)}。</small>
        </div>
        <input type="file" id="${uploadId}" data-survey-upload="${t.id}" multiple
          accept=".jpg,.jpeg,.png,.webp,.tiff,.tif,.bmp,.gif,.zip,.kml,.kmz,.obj,.mtl,.glb,.gltf,.ply,.json,.b3dm,.i3dm,.cmpt,.pnts,.bin,.ktx2,.basis,.wasm,.subtree,.las,.laz,.xyz,.csv,.e57"
          aria-label="选择采集照片或建模数据">
        <label class="btn primary" for="${uploadId}">${uploadingThis ? `<span class="spinner"></span>上传中…` : `${ic("upload")}选择照片 / 建模数据`}</label>
      </div>
      ${
        uploadingThis
          ? `<div class="upload-progress" id="surveyUploadProgress-${t.id}"><span class="spinner"></span>${esc(S.surveyUpload?.text || "正在上传采集文件…")}</div>`
          : ""
      }
      ${
        drafts.length
          ? surveyFilesBlock(drafts, "待提交草稿", draftCounts, { deletable: true, tid: t.id, draft: true })
          : `<p class="action-note">还没有待提交文件。请至少上传 1 张现场照片或 1 个建模数据文件（如 OBJ / GLB / ZIP）。</p>`
      }
      <label class="field"><span>采集说明（选填）</span>
        <textarea data-draft="${esc(noteKey)}" rows="2" maxlength="600" placeholder="可填写飞行架次、照片数量、使用大疆智图处理与导出格式、现场情况">${esc(getDraft(noteKey, ""))}</textarea>
      </label>
      <div class="btn-row">
        <span class="action-note">${ic("folder-tree", "sm")} 提交后文件将存入 ${esc(t.storage_hint)} 并自动扫描索引，等待管理员验收。</span>
        <span class="spacer"></span>
        <button type="button" class="btn primary" data-action="survey-act" data-tid="${t.id}" data-act="SUBMIT" ${busy || !drafts.length ? "disabled" : ""}>${ic("send-horizontal")}提交给管理员${drafts.length ? `（${drafts.length}）` : ""}</button>
      </div>`
        : ""
    }
    ${
      t.status === "PENDING_REVIEW"
        ? `<div class="notice">${ic("clock-3")}<span>已提交 ${t.files?.length || 0} 个文件，等待管理员验收；数据已存入 ${esc(t.storage_hint)}。</span></div>
        ${t.submit_note ? `<p class="sc-note">${ic("file-text", "sm")} 采集说明：${esc(t.submit_note)}</p>` : ""}
        ${surveyFilesBlock(t.files, "已提交文件", counts)}`
        : ""
    }
    ${
      t.status === "COMPLETED"
        ? `<div class="notice success">${ic("circle-check")}<span>管理员已验收入库，文件位于 ${esc(t.storage_hint)}，后续固废识别与清理派单由管理员处理。</span></div>
        ${surveyFilesBlock(t.files, "已入库文件", counts)}`
        : ""
    }
    ${surveyLogHtml(t)}
  </article>`;
}

function pilotSurveyHtml() {
  const ov = S.overview;
  const u = S.user;
  const tasks = [...(ov?.survey_tasks || [])].sort((a, b) => {
    const rank = { ASSIGNED: 0, REJECTED: 1, IN_PROGRESS: 2, PENDING_REVIEW: 3, COMPLETED: 4 };
    return (rank[a.status] ?? 9) - (rank[b.status] ?? 9);
  });
  const active = tasks.filter((t) => ["ASSIGNED", "IN_PROGRESS", "REJECTED"].includes(t.status)).length;
  return `
  <section class="pilot-hero">
    <div>
      <p class="eyebrow">飞手工作台 · 建模采集</p>
      <h1>我的采集任务</h1>
      <p class="sub">${esc(u.display_name)}，${active ? `你有 ${active} 项采集任务需要处理` : "当前没有待处理的采集任务，请保持在线等待管理员指派"}。</p>
    </div>
    <div class="pilot-pulse"><span class="online-dot ${S.wsConnected ? "on" : ""}"></span>${S.wsConnected ? "实时在线，等待指派" : "轮询同步中，稍后自动重连"}</div>
  </section>
  ${
    tasks.length
      ? `<div class="survey-list">${tasks.map(pilotSurveyCard).join("")}</div>`
      : `<div class="empty-state">${ic("route")}<b>暂时没有指派给你的采集任务</b>管理员创建采集任务并指派后，这里会实时出现并提醒你。</div>`
  }`;
}

// ---------------------------------------------------------------------------
// 飞手端：任务列表
// ---------------------------------------------------------------------------

function taskCardHtml(o) {
  const latest = o.latest_submission;
  let note = "";
  let noteClass = "";
  if (o.status === "ASSIGNED") note = "管理员已将任务派给你，点击进入并接单。";
  else if (o.status === "IN_PROGRESS")
    note = o.draft_count ? `已上传 ${o.draft_count} 张草稿，提交后等待管理员复核。` : "请前往现场清理，并上传清理后照片。";
  else if (o.status === "PENDING_REVIEW")
    note = `第 ${latest?.attempt_no || 1} 次提交已锁定，等待管理员复核。`;
  else if (o.status === "REJECTED") {
    note = `已退回：${latest?.review_comment || "请查看退回意见并重新提交"}`;
    noteClass = " rejected";
  } else if (o.status === "CLOSED") note = "管理员已复核通过，工单完成销号。";
  const thumb = o.before?.url
    ? `<img src="${esc(o.before.url)}" alt="${esc(o.title)}" loading="lazy">`
    : `<div class="thumb-empty">${ic("image")}</div>`;
  const cta = {
    ASSIGNED: "去接单",
    IN_PROGRESS: "继续处理",
    PENDING_REVIEW: "查看提交",
    REJECTED: "查看并整改",
    CLOSED: "查看记录",
  }[o.status] || "查看";
  return `<article class="task-card" data-action="open-order" data-id="${o.id}" tabindex="0" role="button" aria-label="打开任务 ${esc(o.code)}">
    <div class="task-thumb">${thumb}</div>
    <div class="task-body">
      <div class="task-top"><span class="code">${esc(o.code)}</span>${statusChip(o.status, o.status_label)}</div>
      <h3>${esc(o.title)}</h3>
      <div class="task-meta">${ic("map-pin", "sm")}<span>${esc(o.location || o.pit_title || "—")}</span></div>
      <p class="task-note${noteClass}">${esc(note)}</p>
      <div class="task-cta"><span>${esc(cta)} ${ic("chevron-right", "sm")}</span><small>${esc(fmtTime(o.updated_at))}</small></div>
    </div>
  </article>`;
}

function pilotTasksHtml() {
  const ov = S.overview;
  const u = S.user;
  const all = ov?.orders || [];
  const counts = {};
  for (const o of all) counts[o.status] = (counts[o.status] || 0) + 1;
  const filters = [
    ["ALL", "全部"],
    ["ASSIGNED", statusLabel("ASSIGNED")],
    ["IN_PROGRESS", statusLabel("IN_PROGRESS")],
    ["PENDING_REVIEW", statusLabel("PENDING_REVIEW")],
    ["REJECTED", statusLabel("REJECTED")],
    ["CLOSED", statusLabel("CLOSED")],
  ];
  const list = S.pilotFilter === "ALL" ? all : all.filter((o) => o.status === S.pilotFilter);
  const activeCount = all.filter((o) => ["ASSIGNED", "IN_PROGRESS", "REJECTED"].includes(o.status)).length;
  const chips = filters
    .map(([key, label]) => {
      const count = key === "ALL" ? all.length : counts[key] || 0;
      return `<button type="button" class="filter-chip ${S.pilotFilter === key ? "active" : ""}" data-action="pilot-filter" data-filter="${key}">${esc(label)}<b>${count}</b></button>`;
    })
    .join("");
  return `
  <section class="pilot-hero">
    <div>
      <p class="eyebrow">飞手工作台</p>
      <h1>我的任务</h1>
      <p class="sub">${esc(u.display_name)}，${activeCount ? `你有 ${activeCount} 项任务需要处理` : "当前没有待处理任务，请保持在线等待派单"}。</p>
    </div>
    <div class="pilot-pulse"><span class="online-dot ${S.wsConnected ? "on" : ""}"></span>${S.wsConnected ? "实时在线，等待派单" : "轮询同步中，稍后自动重连"}</div>
  </section>
  ${
    S.offlineQueue.length
      ? `<div class="offline-banner" style="margin-bottom:12px">${ic("cloud-off")}<span>有 ${S.offlineQueue.length} 张现场照片保存在本机待传队列，尚未进入工单。</span><button type="button" class="btn small" data-action="flush-offline">立即补传</button></div>`
      : ""
  }
  <div class="pilot-filter" role="tablist" aria-label="按状态筛选任务">${chips}</div>
  ${
    list.length
      ? `<div class="task-list">${list.map(taskCardHtml).join("")}</div>`
      : `<div class="empty-state">${ic("inbox")}<b>${S.pilotFilter === "ALL" ? "暂时没有派给你的工单" : `没有「${esc(statusLabel(S.pilotFilter))}」状态的任务`}</b>管理员派单后，这里会实时出现并提醒你。</div>`
  }`;
}

// ---------------------------------------------------------------------------
// 工单详情
// ---------------------------------------------------------------------------

function detailHtml() {
  if (S.detailLoading || !S.detail) {
    return `<div class="detail-head"><button type="button" class="btn ghost" data-action="back">${ic("arrow-left")}返回列表</button></div>
      <div class="loading-card"><span class="spinner"></span>正在读取工单…</div>`;
  }
  const o = S.detail;
  const isAdmin = S.user.role === "admin";
  const actions = o.available_actions || [];
  return `
  <div class="detail-head">
    <button type="button" class="btn ghost" data-action="back">${ic("arrow-left")}返回${isAdmin ? "工单看板" : "任务列表"}</button>
    <div class="detail-tools">
      <div class="detail-code">
        <span class="code">${esc(o.code)}</span>
        ${statusChip(o.status, o.status_label)}
        <span class="tag">数据版本 v${o.version}</span>
      </div>
      ${isAdmin ? `<button type="button" class="btn danger-text small" data-action="delete-order" data-id="${o.id}">${ic("trash-2")}删除工单</button>` : ""}
    </div>
  </div>
  <div class="detail-grid">
    <div class="detail-main">
      ${orderHeroHtml(o)}
      ${locationCardHtml(o, isAdmin)}
      ${beforeCardHtml(o)}
      ${mainActionHtml(o, isAdmin, actions)}
      ${historyCardHtml(o, isAdmin)}
    </div>
    <aside class="detail-side">
      ${timelineCardHtml(o)}
    </aside>
  </div>`;
}

function orderHeroHtml(o) {
  return `<section class="card order-hero">
    <h1>${esc(o.title)}</h1>
    <p class="desc">${esc(o.description)}</p>
    <div class="meta-grid">
      <div class="meta-item"><small>天坑 / 编号</small><b>${esc(o.pit_title || o.pit)}（${esc(o.pit)}）</b></div>
      <div class="meta-item"><small>点位</small><b>${esc(o.location || "—")}</b></div>
      <div class="meta-item"><small>当前飞手</small><b>${o.assignee ? esc(o.assignee.display_name) : "未指派"}</b></div>
      <div class="meta-item"><small>创建 / 更新时间</small><b>${esc(fmtTime(o.created_at))}</b></div>
    </div>
  </section>`;
}

function locationFullText(o) {
  const loc = o.cleanup_location || {};
  const coords = loc.coordinates;
  return (
    (coords
      ? `到达${loc.pit_title || o.pit_title || "现场"}${loc.region ? `（${loc.region}）` : ""}后，按三维模型坐标定位：X ${
          coords.x >= 0 ? "+" : ""
        }${coords.x.toFixed(2)} m、Y ${coords.y >= 0 ? "+" : ""}${coords.y.toFixed(2)} m、Z ${
          coords.z >= 0 ? "+" : ""
        }${coords.z.toFixed(2)} m；同时对照清理前影像中红框标出的“${loc.label || o.label || "疑似固废"}”位置，即为本次清理点。`
      : `到达${loc.pit_title || o.pit_title || "现场"}${loc.region ? `（${loc.region}）` : ""}后，前往${
          loc.batch ? ` ${loc.batch} 批次` : "初查"
        }影像${loc.image_name ? ` ${loc.image_name} ` : " "}中红框标出的“${loc.label || o.label || "疑似固废"}”位置${
          o.location ? `（${o.location}）` : ""
        }。`) +
    (o.dispatch_note ? ` 管理员派单说明：${o.dispatch_note}` : "")
  );
}

function locationCardHtml(o, isAdmin) {
  const loc = o.cleanup_location || {};
  const coords = loc.coordinates;
  const before = o.before || {};
  const pitText = `${loc.pit_title || o.pit_title || o.pit || "天坑"}${loc.region ? ` · ${loc.region}` : ""}`;
  const imageLabel = [loc.batch, loc.image_name].filter(Boolean).join(" · ");
  const coordText = coords ? loc.coordinate_text : "以清理前影像红框标注为准";
  const coordSub = coords ? "相对天坑三维模型原点（单位：米）" : "未记录三维坐标，请对照影像定位";
  return `<section class="card location-card" id="cleanupLocation">
    <div class="card-hd">
      <div class="card-title">${ic("map-pin")}清理点具体位置 <small>${
        isAdmin ? "飞手端接单前会看到以下位置信息" : "请先核对位置和清理前影像，再到场清理"
      }</small></div>
      <span class="tag">${esc(loc.label || o.label || "疑似固废")}</span>
    </div>
    <div class="card-body">
      <div class="loc-grid">
        <div class="loc-item loc-wide"><small>天坑 / 区域</small><b>${esc(pitText)}</b></div>
        <div class="loc-item"><small>清理点坐标</small><b>${esc(coordText)}</b><span>${esc(coordSub)}</span></div>
        <div class="loc-item"><small>清理点类别</small><b>${esc(loc.label || o.label || "疑似固废")}</b>${
          loc.kind ? `<span>${esc(loc.kind)}</span>` : ""
        }</div>
        <div class="loc-item"><small>初查批次 / 影像</small><b>${esc(imageLabel || "—")}</b>${
          loc.model ? `<span>模型 ${esc(loc.model)}</span>` : ""
        }</div>
      </div>
      <div class="loc-guide">${ic("route")}<div><b>如何找到清理点</b><p>${esc(locationFullText({ ...o, dispatch_note: "" }))}</p></div></div>
      ${
        o.dispatch_note
          ? `<div class="loc-note">${ic("square-pen")}<div><b>管理员派单说明</b><p>${esc(o.dispatch_note)}${
              o.dispatched_by ? `（${esc(o.dispatched_by)} · ${esc(fmtTime(o.dispatched_at))}）` : ""
            }</p></div></div>`
          : ""
      }
      <div class="loc-actions">
        ${before.url ? `<a class="btn ghost small" href="${esc(before.url)}" target="_blank" rel="noopener">${ic("maximize-2")}查看清理点大图</a>` : ""}
        <button type="button" class="btn ghost small" data-action="copy-location">${ic("file-text")}复制位置信息</button>
      </div>
    </div>
  </section>`;
}

function beforeCardHtml(o) {
  const before = o.before;
  return `<section class="card">
    <div class="card-hd">
      <div class="card-title">${ic("image")}清理前影像 <small>红框标出清理点 · 点击可看大图</small></div>
      <span class="tag">${esc(o.label || "疑似固废")}</span>
    </div>
    <div class="card-body">
      ${photoBox(before, { locate: true })}
      <div class="before-caption">
        <span><b>${esc(before?.label || o.label || "疑似固废")}</b>${before?.reason ? ` · ${esc(before.reason)}` : ""}</span>
        <span>${before?.batch ? `批次 ${esc(before.batch)}` : ""}${before?.path ? ` · ${esc(String(before.path).split("/").pop())}` : ""}</span>
      </div>
    </div>
  </section>`;
}

function mainActionHtml(o, isAdmin, actions) {
  if (isAdmin) {
    if (o.status === "PENDING_REVIEW") return adminReviewCard(o);
    if (o.status === "PENDING_DISPATCH") return adminAssignCard(o);
    if (["ASSIGNED", "IN_PROGRESS", "REJECTED"].includes(o.status)) return adminReassignCard(o, actions);
    if (o.status === "CLOSED") return adminClosedCard(o);
    return "";
  }
  if (o.status === "ASSIGNED") return pilotAcceptCard(o);
  if (["IN_PROGRESS", "REJECTED"].includes(o.status)) return pilotWorkCard(o);
  if (o.status === "PENDING_REVIEW") return pilotWaitingCard(o);
  if (o.status === "CLOSED") return pilotClosedCard(o);
  return "";
}

function adminAssignCard(o) {
  const pilots = S.overview?.pilots || [];
  const key = `assignPilot:${o.id}`;
  const defaultPilot = (pilots.find((p) => p.online) || pilots[0])?.id;
  const selected = String(getDraft(key, defaultPilot ?? ""));
  const options = pilots
    .map(
      (p) =>
        `<option value="${p.id}" ${String(p.id) === selected ? "selected" : ""}>${esc(p.display_name)} · ${p.online ? "在线" : "离线"} · 在办 ${p.active_count}</option>`,
    )
    .join("");
  const busy = S.busy.has("act:ASSIGN");
  return `<section class="card action-card">
    <div class="card-hd"><div class="card-title">${ic("send-horizontal")}派单给飞手 <small>飞手端会实时收到任务提醒</small></div></div>
    <div class="card-body">
      <div class="action-row">
        <select data-draft="${esc(key)}" aria-label="选择飞手" ${pilots.length ? "" : "disabled"}>
          ${options || "<option>暂无可用飞手</option>"}
        </select>
        <button type="button" class="btn primary" data-action="do-assign" ${pilots.length && !busy ? "" : "disabled"}>${ic("send-horizontal")}确认派单</button>
      </div>
      <input type="text" data-draft="assignNote:${o.id}" value="${esc(getDraft(`assignNote:${o.id}`, ""))}" placeholder="派单说明（选填，如清理范围或注意事项）" maxlength="300" aria-label="派单说明">
      <p class="action-note">${ic("clock-3")} 飞手接单后工单进入「处理中」；飞手提交复核前，管理员仍可改派。</p>
    </div>
  </section>`;
}

function adminReassignCard(o, actions) {
  const pilots = (S.overview?.pilots || []).filter((p) => p.id !== o.assignee?.id);
  const key = `reassignPilot:${o.id}`;
  const defaultPilot = (pilots.find((p) => p.online) || pilots[0])?.id;
  const selected = String(getDraft(key, defaultPilot ?? ""));
  const busy = S.busy.has("act:REASSIGN") || S.busy.has("act:UNASSIGN");
  let info = "";
  if (o.status === "ASSIGNED") info = `等待 ${o.assignee?.display_name || "飞手"} 接单`;
  else if (o.status === "IN_PROGRESS")
    info = `${o.assignee?.display_name || "飞手"} 正在处理${o.draft_count ? `，已有 ${o.draft_count} 张草稿（改派后草稿留给旧指派，不计入新飞手提交）` : ""}`;
  else info = `${o.assignee?.display_name || "飞手"} 的任务已退回，可改派其他飞手`;
  const options = pilots
    .map(
      (p) =>
        `<option value="${p.id}" ${String(p.id) === selected ? "selected" : ""}>${esc(p.display_name)} · ${p.online ? "在线" : "离线"} · 在办 ${p.active_count}</option>`,
    )
    .join("");
  return `<section class="card action-card">
    <div class="card-hd"><div class="card-title">${ic("users")}调整指派 <small>${esc(info)}</small></div></div>
    <div class="card-body">
      ${
        pilots.length
          ? `<div class="action-row">
              <select data-draft="${esc(key)}" aria-label="改派飞手">${options}</select>
              <button type="button" class="btn" data-action="do-reassign" ${busy ? "disabled" : ""}>${ic("send-horizontal")}确认改派</button>
            </div>
            <input type="text" data-draft="reassignReason:${o.id}" value="${esc(getDraft(`reassignReason:${o.id}`, ""))}" placeholder="改派原因（必填，如飞手临时无法到场）" maxlength="300" aria-label="改派原因">`
          : `<p class="action-note">没有其他可改派的飞手。</p>`
      }
      ${
        actions.includes("UNASSIGN")
          ? `<div class="btn-row"><button type="button" class="btn ghost small" data-action="do-unassign" ${busy ? "disabled" : ""}>撤回指派</button><span class="action-note">仅待接单状态可撤回，工单会回到待派单。</span></div>`
          : ""
      }
      <p class="action-note">${ic("triangle-alert", "sm")} 改派会立即收回旧飞手的操作权限；旧飞手未提交的草稿仍保留为历史，不会进入新飞手的提交。</p>
    </div>
  </section>`;
}

function adminReviewCard(o) {
  const subs = o.submissions || [];
  const sub = [...subs].reverse().find((s) => s.status === "PENDING_REVIEW") || subs[subs.length - 1];
  if (!sub) {
    return `<section class="card action-card review"><div class="card-body"><div class="notice danger">未找到待复核提交，请刷新页面。</div></div></section>`;
  }
  const busy = S.busy.has("act:APPROVE_CLOSE") || S.busy.has("act:REJECT");
  const checked = !!getDraft(`approveCheck:${o.id}`, false);
  const comment = getDraft(`reviewComment:${o.id}`, "");
  return `<section class="card action-card review">
    <div class="card-hd">
      <div class="card-title">${ic("clipboard-check")}复核并销号 <small>第 ${sub.attempt_no} 次提交 · ${esc(sub.submitted_by?.display_name || "")} · ${esc(fmtTime(sub.submitted_at))}</small></div>
    </div>
    <div class="card-body">
      <div class="compare-grid">
        <div class="compare-col">
          <div class="compare-label">${ic("image")}清理前 <small>AI 疑似点</small></div>
          ${photoBox(o.before)}
        </div>
        <div class="compare-col">
          <div class="compare-label">${ic("camera")}清理后 <small>${sub.evidence.length} 张 · 点击看原图</small></div>
          <div class="ev-grid">${sub.evidence.map((ev) => evidenceTile(ev)).join("") || `<div class="photo-empty">没有清理后照片</div>`}</div>
        </div>
      </div>
      ${sub.note ? `<div class="submission-note"><b>飞手说明：</b>${esc(sub.note)}</div>` : `<p class="action-note">飞手未填写处置说明。</p>`}
      <div class="checkbox-row">
        <input type="checkbox" id="approveCheck" data-draft="approveCheck:${o.id}" ${checked ? "checked" : ""}>
        <label for="approveCheck">我已对照清理前后影像，确认点位清晰可见、垃圾已清理完毕，同意销号。</label>
      </div>
      <label class="field"><span>复核意见</span>
        <textarea data-draft="reviewComment:${o.id}" rows="2" maxlength="600" placeholder="通过时选填；退回整改时必填，请说明残留位置和整改要求">${esc(comment)}</textarea>
      </label>
      <div class="btn-row">
        <button type="button" class="btn danger-outline" data-action="do-reject" ${busy ? "disabled" : ""}>${ic("rotate-ccw")}退回整改</button>
        <span class="spacer"></span>
        <button type="button" class="btn success" data-action="do-approve" ${busy ? "disabled" : ""}>${ic("check-check")}通过并销号</button>
      </div>
      <p class="action-note">${ic("triangle-alert", "sm")} 通过或退回都会把本次提交固化为历史；退回后飞手必须重新拍摄并上传新照片，不能复用已提交照片。</p>
    </div>
  </section>`;
}

function adminClosedCard(o) {
  const approved = [...(o.submissions || [])].reverse().find((s) => s.status === "APPROVED");
  return `<section class="card action-card">
    <div class="card-hd"><div class="card-title">${ic("circle-check")}工单已销号 <small>默认终态</small></div></div>
    <div class="card-body">
      <div class="closure-box">${ic("check-check")}
        <div><b>${esc(o.closed_by?.display_name || "管理员")}</b> 于 ${esc(fmtTime(o.closed_at))} 复核通过，完成销号。${
          approved?.review_comment ? `<br>复核意见：${esc(approved.review_comment)}` : ""
        }</div>
      </div>
      <div class="btn-row">
        <button type="button" class="btn ghost small" data-action="do-reopen">${ic("rotate-ccw")}异常重开</button>
        <span class="action-note">仅销号后发现问题时使用；重开回到待派单，全部历史保留。</span>
      </div>
    </div>
  </section>`;
}

function pilotAcceptCard(o) {
  const busy = S.busy.has("act:ACCEPT") || S.busy.has("act:DECLINE");
  return `<section class="card action-card">
    <div class="card-hd"><div class="card-title">${ic("send-horizontal")}新派单待响应 <small>来自管理员</small></div></div>
    <div class="card-body">
      <p class="action-note">${ic("map-pin", "sm")} 管理员已将任务派给你。请先核对上方“清理点具体位置”和清理前影像红框，确认能找到点位后再接单；接单后请前往现场清理，并上传清理后的现场照片。如无法到场，请填写原因拒单，工单会回到待派单。</p>
      <div class="btn-row">
        <button type="button" class="btn primary big" data-action="do-accept" ${busy ? "disabled" : ""}>${ic("check")}接单并开始处理</button>
        <button type="button" class="btn ghost" data-action="do-decline" ${busy ? "disabled" : ""}>无法处理</button>
      </div>
    </div>
  </section>`;
}

function pilotWorkCard(o) {
  const drafts = o.draft_evidence || [];
  const rejected = [...(o.submissions || [])].reverse().find((s) => s.status === "REJECTED");
  const busy = S.busy.has("act:SUBMIT");
  const offline = S.offlineQueue.length;
  const disabled = S.uploading || busy || !drafts.length || offline > 0;
  return `<section class="card action-card">
    <div class="card-hd">
      <div class="card-title">${ic("camera")}上传清理后照片并提交 <small>${drafts.length} 张草稿</small></div>
    </div>
    <div class="card-body">
      ${
        o.status === "REJECTED" && rejected
          ? `<div class="notice danger">${ic("triangle-alert")}<span><b>管理员退回意见：</b>${esc(rejected.review_comment || "请重新处理并上传新照片")}<br>请重新拍摄清理后照片，之前提交过的照片不能再次使用。</span></div>`
          : ""
      }
      ${
        offline
          ? `<div class="offline-banner">${ic("cloud-off")}<span>有 ${offline} 张现场照片保存在本机待传队列，补传完成后才能提交复核。</span><button type="button" class="btn small" data-action="flush-offline">立即补传</button></div>`
          : ""
      }
      <div class="upload-zone">
        <div>
          <b>拍摄或选择清理后照片</b>
          <small>支持 JPG / PNG / WEBP / TIFF，单张不超过 30 MB；弱网时自动存入本机待传队列。</small>
        </div>
        <input type="file" id="evidenceFile" accept="image/*" multiple aria-label="选择清理后照片">
        <label class="btn primary" for="evidenceFile">${S.uploading ? `<span class="spinner"></span>上传中…` : `${ic("camera")}拍照 / 选择照片`}</label>
      </div>
      ${
        S.uploading
          ? `<div class="upload-progress"><span class="spinner"></span>${esc(S.uploadProgress || "正在上传照片…")}</div>`
          : ""
      }
      ${
        drafts.length
          ? `<div class="draft-grid">${drafts.map((ev) => evidenceTile(ev, { deletable: true })).join("")}</div>`
          : `<p class="action-note">还没有草稿照片。请拍摄同一位置的清理后照片，至少上传 1 张后再提交。</p>`
      }
      <label class="field"><span>处置说明（选填）</span>
        <textarea data-draft="submitNote:${o.id}" rows="2" maxlength="600" placeholder="可填写清理情况、清运去向或需要管理员注意的事项">${esc(getDraft(`submitNote:${o.id}`, ""))}</textarea>
      </label>
      <div class="btn-row">
        <span class="action-note">${ic("clipboard-check", "sm")} 提交后本次照片锁定，等待管理员对比前后影像复核。</span>
        <span class="spacer"></span>
        <button type="button" class="btn primary" data-action="do-submit" ${disabled ? "disabled" : ""}>
          ${ic("send-horizontal")}提交复核${drafts.length ? `（${drafts.length} 张）` : ""}
        </button>
      </div>
    </div>
  </section>`;
}

function pilotWaitingCard(o) {
  const sub = [...(o.submissions || [])].reverse().find((s) => s.status === "PENDING_REVIEW");
  const busy = S.busy.has("act:WITHDRAW");
  return `<section class="card action-card">
    <div class="card-hd"><div class="card-title">${ic("clock-3")}等待管理员复核 <small>第 ${sub?.attempt_no || 1} 次提交已锁定</small></div></div>
    <div class="card-body">
      <div class="notice">${ic("clipboard-check")}<span>本次提交的照片已锁定，管理员复核前不能再修改。如果发现传错照片，可以撤回提交后重新上传。</span></div>
      <div class="btn-row">
        <button type="button" class="btn ghost small" data-action="do-withdraw" ${busy ? "disabled" : ""}>${ic("rotate-ccw")}撤回提交</button>
        <span class="action-note">如果管理员已抢先复核，撤回会收到冲突提示并刷新最新状态。</span>
      </div>
    </div>
  </section>`;
}

function pilotClosedCard(o) {
  const approved = [...(o.submissions || [])].reverse().find((s) => s.status === "APPROVED");
  return `<section class="card action-card">
    <div class="card-hd"><div class="card-title">${ic("circle-check")}已完成销号</div></div>
    <div class="card-body">
      <div class="closure-box">${ic("check-check")}<div>${esc(o.closed_by?.display_name || "管理员")} 于 ${esc(fmtTime(o.closed_at))} 复核通过，工单已销号。${
        approved?.review_comment ? `<br>复核意见：${esc(approved.review_comment)}` : ""
      }</div></div>
    </div>
  </section>`;
}

function historyCardHtml(o, isAdmin) {
  let subs = o.submissions || [];
  if (isAdmin && o.status === "PENDING_REVIEW") subs = subs.filter((s) => s.status !== "PENDING_REVIEW");
  if (!subs.length) return "";
  const items = [...subs]
    .reverse()
    .map((s) => {
      const current = s.status === "PENDING_REVIEW";
      return `<article class="submission-card ${current ? "current" : ""}">
        <div class="submission-head">
          <b>第 ${s.attempt_no} 次提交</b>
          <span class="status-chip ${esc(s.status)}">${esc(subLabel(s.status))}</span>
        </div>
        <div class="ev-grid">${(s.evidence || []).map((ev) => evidenceTile(ev)).join("") || `<div class="photo-empty">无照片</div>`}</div>
        <div class="submission-meta">
          <span>提交：${esc(s.submitted_by?.display_name || "飞手")} · ${esc(fmtTime(s.submitted_at))}</span>
          ${s.reviewed_by ? `<span>复核：${esc(s.reviewed_by.display_name)} · ${esc(fmtTime(s.reviewed_at))}</span>` : ""}
        </div>
        ${s.note ? `<div class="submission-note"><b>飞手说明：</b>${esc(s.note)}</div>` : ""}
        ${s.review_comment ? `<div class="comment-box ${s.status === "REJECTED" ? "rejected" : ""}"><b>${s.status === "REJECTED" ? "退回意见" : s.status === "WITHDRAWN" ? "撤回说明" : "复核意见"}：</b>${esc(s.review_comment)}</div>` : ""}
      </article>`;
    })
    .join("");
  return `<section class="card">
    <div class="card-hd"><div class="card-title">${ic("images")}提交记录 <small>共 ${subs.length} 次 · 旧记录只读保留</small></div></div>
    <div class="card-body"><div class="history-list">${items}</div></div>
  </section>`;
}

function timelineCardHtml(o) {
  const events = [...(o.events || [])].reverse();
  const iconFor = (type) => {
    if (type === "CREATE") return "plus";
    if (type === "ASSIGN") return "send-horizontal";
    if (type === "ACCEPT") return "check";
    if (type === "SUBMIT") return "upload";
    if (type === "APPROVE_CLOSE") return "check-check";
    if (type === "REJECT") return "triangle-alert";
    if (type === "REASSIGN") return "users";
    return "rotate-ccw";
  };
  const clsFor = (type) => {
    if (type === "REJECT" || type === "DECLINE") return "reject";
    if (type === "APPROVE_CLOSE" || type === "ACCEPT") return "approve";
    if (type === "CREATE") return "create";
    return "";
  };
  const roleName = (r) => (r === "admin" ? "管理员" : r === "pilot" ? "飞手" : "");
  return `<section class="card">
    <div class="card-hd"><div class="card-title">${ic("clock-3")}办理时间线 <small>${events.length} 条留痕</small></div></div>
    <div class="card-body">
      <div class="timeline">
        ${
          events
            .map(
              (e) => `<div class="tl-item ${clsFor(e.event_type)}">
                <span class="tl-dot">${ic(iconFor(e.event_type))}</span>
                <div class="tl-content">
                  <div class="tl-head"><b>${esc(e.action_label || actionLabel(e.event_type))}</b><small>${esc(fmtTime(e.created_at))}</small></div>
                  <div class="tl-meta">${esc(e.actor?.display_name || "系统")}${e.actor?.role ? ` · ${roleName(e.actor.role)}` : ""}</div>
                  ${e.note ? `<div class="tl-note">${esc(e.note)}</div>` : ""}
                </div>
              </div>`,
            )
            .join("") || `<div class="side-empty">暂无办理记录</div>`
        }
      </div>
    </div>
  </section>`;
}

// ---------------------------------------------------------------------------
// 弹窗
// ---------------------------------------------------------------------------

function promptDialog({
  title,
  hint = "",
  label = "说明",
  placeholder = "",
  confirmText = "确认",
  required = true,
  danger = false,
}) {
  return new Promise((resolve) => {
    const modal = $("#modal");
    modal.className = "";
    modal.innerHTML = `<form class="modal-card">
      <div class="modal-head"><h2>${esc(title)}</h2><button type="button" class="icon-btn" data-modal-close aria-label="关闭">${ic("x")}</button></div>
      <div class="modal-body">
        ${hint ? `<p>${esc(hint)}</p>` : ""}
        <label class="field-label" for="modalInput">${esc(label)}${required ? "" : "（选填）"}</label>
        <textarea id="modalInput" rows="3" maxlength="600" placeholder="${esc(placeholder)}"></textarea>
        <p class="field-error" id="modalError"></p>
      </div>
      <div class="modal-foot">
        <button type="button" class="btn ghost" data-modal-close>取消</button>
        <button type="submit" class="btn ${danger ? "danger" : "primary"}">${esc(confirmText)}</button>
      </div>
    </form>`;
    if (!modal.open) modal.showModal();
    const input = $("#modalInput");
    const finish = (value) => {
      modal.oncancel = null;
      modal.close();
      modal.innerHTML = "";
      resolve(value);
    };
    $$("[data-modal-close]", modal).forEach((b) => (b.onclick = () => finish(null)));
    modal.oncancel = (e) => {
      e.preventDefault();
      finish(null);
    };
    $("form", modal).onsubmit = (e) => {
      e.preventDefault();
      const value = input.value.trim();
      if (required && !value) {
        $("#modalError").textContent = "请填写内容后再提交";
        input.focus();
        return;
      }
      finish(value);
    };
    setTimeout(() => input.focus(), 30);
  });
}

function confirmDialog({ title, message = "", html = "", confirmText = "确认", danger = false }) {
  return new Promise((resolve) => {
    const modal = $("#modal");
    modal.className = "";
    modal.innerHTML = `<form class="modal-card">
      <div class="modal-head"><h2>${esc(title)}</h2><button type="button" class="icon-btn" data-modal-close aria-label="关闭">${ic("x")}</button></div>
      <div class="modal-body"><p>${html || esc(message)}</p></div>
      <div class="modal-foot">
        <button type="button" class="btn ghost" data-modal-close>取消</button>
        <button type="submit" class="btn ${danger ? "danger" : "primary"}">${esc(confirmText)}</button>
      </div>
    </form>`;
    if (!modal.open) modal.showModal();
    const finish = (value) => {
      modal.oncancel = null;
      modal.close();
      modal.innerHTML = "";
      resolve(value);
    };
    $$("[data-modal-close]", modal).forEach((b) => (b.onclick = () => finish(false)));
    modal.oncancel = (e) => {
      e.preventDefault();
      finish(false);
    };
    $("form", modal).onsubmit = (e) => {
      e.preventDefault();
      finish(true);
    };
  });
}

function logoutConfirmDialog() {
  return new Promise((resolve) => {
    const u = S.user || {};
    const avatarChar = (u.display_name || u.username || "用").trim().slice(0, 1) || "用";
    const detailDrafts = S.detail?.draft_evidence?.length || 0;
    const overviewDrafts = Math.max(0, ...(S.overview?.orders || []).map((o) => Number(o.draft_count) || 0));
    const draftCount = Math.max(detailDrafts, overviewDrafts);
    const offlineCount = S.offlineQueue?.length || 0;
    const pending = [];
    if (draftCount) pending.push(`${draftCount} 张草稿照片尚未提交`);
    if (offlineCount) pending.push(`${offlineCount} 张现场照片仍在本地待传队列`);
    const modal = $("#modal");
    modal.className = "";
    modal.innerHTML = `<form class="modal-card logout-card">
      <div class="modal-head">
        <div class="logout-title"><span class="logout-icon">${ic("log-out")}</span><h2>退出登录</h2></div>
        <button type="button" class="icon-btn" data-modal-close aria-label="关闭">${ic("x")}</button>
      </div>
      <div class="modal-body logout-body">
        <p class="logout-lead">确认退出当前账号并返回登录界面吗？退出后可切换管理员或飞手账号重新登录。</p>
        <div class="logout-user">
          <span class="avatar ${esc(u.role || "")}">${esc(avatarChar)}</span>
          <div><b>${esc(u.display_name || "当前用户")}</b><small>${esc(u.role_label || "")}${u.username ? ` · ${esc(u.username)}` : ""}</small></div>
        </div>
        ${
          pending.length
            ? `<div class="notice warn">${ic("triangle-alert")}<span>当前有${esc(pending.join("，"))}。退出不会删除草稿或待传队列，下次登录后可继续处理。</span></div>`
            : `<div class="logout-safe">${ic("check")}<span>当前没有未提交的草稿照片，确认后将安全结束本次会话。</span></div>`
        }
      </div>
      <div class="modal-foot">
        <button type="button" class="btn ghost" data-modal-close>取消</button>
        <button type="submit" class="btn danger">${ic("log-out")}确认退出登录</button>
      </div>
    </form>`;
    if (!modal.open) modal.showModal();
    const finish = (value) => {
      modal.oncancel = null;
      modal.close();
      modal.innerHTML = "";
      resolve(value);
    };
    $$("[data-modal-close]", modal).forEach((b) => (b.onclick = () => finish(false)));
    modal.oncancel = (e) => {
      e.preventDefault();
      finish(false);
    };
    $("form", modal).onsubmit = (e) => {
      e.preventDefault();
      finish(true);
    };
    setTimeout(() => $('[data-modal-close]', modal)?.focus(), 30);
  });
}

// ---------------------------------------------------------------------------
// 采集任务业务动作
// ---------------------------------------------------------------------------

function surveyTaskById(tid) {
  return (S.overview?.survey_tasks || []).find((t) => t.id === tid) || null;
}

async function surveyAct(tid, act, payload = {}) {
  const task = surveyTaskById(tid);
  if (!task) {
    toast("采集任务不存在或已更新，已刷新列表", "warn");
    refreshAll(true);
    return null;
  }
  const key = `survey:${tid}:${act}`;
  if (S.busy.has(key)) return null;
  S.busy.add(key);
  renderApp();
  try {
    const detail = await api(`/api/collab/survey-tasks/${tid}/actions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action: act,
        expected_version: task.version,
        idempotency_key: newKey(),
        payload,
      }),
    });
    const lastEvent = detail.events?.[detail.events.length - 1];
    toast(lastEvent?.note || `已${surveyActionLabel(act)}`, "success", 3800);
    await refreshAll(true);
    return detail;
  } catch (err) {
    if (err.status === 401) {
      logoutLocal("登录已过期，请重新登录");
      return null;
    }
    toast(err.message || "操作失败，请刷新后重试", err.code === "STALE_STATE" ? "warn" : "error", 4600);
    await refreshAll(true);
    return null;
  } finally {
    S.busy.delete(key);
    renderApp();
  }
}

async function handleSurveyPilotAction(tid, act) {
  if (act === "ACCEPT") {
    await surveyAct(tid, "ACCEPT", {});
    return;
  }
  if (act === "DECLINE") {
    const reason = await promptDialog({
      title: "无法执行采集任务？",
      hint: "请填写拒单原因（必填），任务会退回待派单，管理员将重新指派其他飞手。",
      label: "拒单原因",
      placeholder: "例如：设备故障 / 天气原因无法起飞 / 现场封闭无法进入",
      required: true,
      confirmText: "确认拒单",
    });
    if (reason === null) return;
    if (!reason.trim()) {
      toast("请填写拒单原因", "error");
      return;
    }
    await surveyAct(tid, "DECLINE", { reason: reason.trim().slice(0, 300) });
    return;
  }
  if (act === "SUBMIT") {
    const noteKey = `surveyNote:${tid}`;
    const note = (getDraft(noteKey, "") || "").trim().slice(0, 600);
    const detail = await surveyAct(tid, "SUBMIT", { note });
    if (detail) {
      delete S.drafts[noteKey];
      renderApp();
    }
  }
}

function openSurveyCreateDialog() {
  if (S.user?.role !== "admin") return;
  const modal = $("#modal");
  const pits = (S.overview?.survey_pits || []).filter((p) => p.id !== "DEMO");
  const pilots = S.overview?.pilots || [];
  if (modal.open) modal.close();
  const defaultPit = pits.length ? pits[0].id : "__new__";
  const defaultPilot = pilots.length ? String(pilots[0].id) : "";
  const pitOptions = pits
    .map((p) => `<option value="${esc(p.id)}" ${p.id === defaultPit ? "selected" : ""}>${esc(p.title)}（${esc(p.id)}）${p.region ? ` · ${esc(p.region)}` : ""}</option>`)
    .join("");
  const newOption = `<option value="__new__" ${defaultPit === "__new__" ? "selected" : ""}>＋ 新建天坑 / 溶洞</option>`;
  const pilotOptions = [
    `<option value="" ${defaultPilot ? "" : "selected"}>暂不指派（创建后待派单）</option>`,
    ...pilots.map(
      (p) =>
        `<option value="${p.id}" ${String(p.id) === defaultPilot ? "selected" : ""}>${esc(p.display_name)}（@${esc(p.username)} · ${p.online ? "在线" : "离线"}${p.active_count ? ` · 清理工单 ${p.active_count} 项在办` : ""}）</option>`,
    ),
  ].join("");
  const firstPit = pits.find((p) => p.id === defaultPit);
  const pitHint = firstPit
    ? firstPit.missions?.length
      ? `已有批次：${firstPit.missions.map((m) => m.batch).join("、")}；同一批次同一时间只能有一个进行中的采集任务。`
      : "该天坑还没有采集批次，建议批次填当天日期；创建时将自动建立 images / models / geometry / kml / AT 目录。"
    : "首次使用：填写新天坑编号与名称，系统会自动创建 data/天坑/批次 目录结构。";
  modal.className = "wide";
  modal.innerHTML = `<form class="modal-card order-form" id="surveyCreateForm" novalidate>
    <div class="modal-head">
      <div><p class="eyebrow">采集任务 · 管理员</p><h2>新建建模采集任务</h2></div>
      <button type="button" class="icon-btn" data-modal-close aria-label="关闭">${ic("x")}</button>
    </div>
    <div class="modal-body">
      <p class="modal-lead">${ic("route")} 指派飞手到指定天坑 / 溶洞位置开展三维建模与拍照。飞手回传的数据会自动存入 data/天坑/批次，并立即进入后台影像识别。</p>
      <div class="form-grid">
        <label class="field"><span>目标天坑 / 溶洞 *</span>
          <select id="surveyPit" name="pit">${pitOptions}${newOption}</select>
          <small class="field-hint" id="surveyPitHint">${esc(pitHint)}</small>
        </label>
        <label class="field"><span>采集批次 *</span>
          <input id="surveyBatch" type="text" value="${esc(surveyToday())}" placeholder="例如 2026-12-20" maxlength="40" autocomplete="off">
          <small class="field-hint">仅支持字母、数字、短横线、下划线和点</small>
        </label>
      </div>
      <div class="form-grid new-pit-fields" id="surveyNewPitFields" ${defaultPit === "__new__" ? "" : "hidden"}>
        <label class="field"><span>新天坑编号 *</span>
          <input id="surveyPitId" type="text" placeholder="例如 TK-006" maxlength="30" autocomplete="off">
        </label>
        <label class="field"><span>新天坑名称 *</span>
          <input id="surveyPitTitle" type="text" placeholder="例如 鹿院坪天坑" maxlength="70" autocomplete="off">
        </label>
        <label class="field"><span>所在区域</span>
          <input id="surveyRegion" type="text" placeholder="例如 恩施市板桥镇" maxlength="100" autocomplete="off">
        </label>
        <label class="field"><span>管护单位 / 责任人</span>
          <input id="surveyOwner" type="text" placeholder="例如 恩施职业技术学院" maxlength="100" autocomplete="off">
        </label>
      </div>
      <label class="field"><span>具体采集位置 *</span>
        <input id="surveyLocation" type="text" placeholder="例如 天坑北侧观景台至坑底、溶洞口 50m 范围" maxlength="200" autocomplete="off">
        <small class="field-hint">飞手接单后会看到这里填写的位置描述，请尽量具体到天坑 / 溶洞的方位和范围</small>
      </label>
      <div class="field"><span>采集任务类型（可多选）</span>
        <div class="survey-type-picks">
          ${SURVEY_TASK_TYPE_OPTIONS.map(
            (x, i) =>
              `<label class="survey-type-pick"><input type="checkbox" name="surveyType" value="${esc(x)}" ${i < 2 ? "checked" : ""}><span>${esc(x)}</span></label>`,
          ).join("")}
        </div>
      </div>
      <div class="form-grid">
        <label class="field"><span>指派飞手（可暂不指派，稍后在列表指派）</span>
          <select id="surveyPilot">${pilotOptions}</select>
        </label>
        <label class="field"><span>截止日期（选填）</span>
          <input id="surveyDue" type="date" value="${esc(surveyToday())}">
        </label>
      </div>
      <label class="field"><span>采集要求（给飞手的具体说明）</span>
        <textarea id="surveyReq" rows="3" maxlength="1000" placeholder="例如：绕天坑飞行 2 圈拍正射照片；用大疆智图生成三维模型并导出 models/、geometry/、kml/、AT/ 目录，打成 ZIP 后回传"></textarea>
      </label>
      <div class="form-error" id="surveyFormError" hidden></div>
    </div>
    <div class="modal-foot">
      <button type="button" class="btn ghost" data-modal-close>取消</button>
      <button type="submit" class="btn primary" id="surveyCreateSubmit">${ic("plus")}创建采集任务</button>
    </div>
  </form>`;
  if (!modal.open) modal.showModal();
  const close = () => {
    modal.close();
    modal.className = "";
    modal.innerHTML = "";
  };
  $$("[data-modal-close]", modal).forEach((b) => (b.onclick = close));
  modal.oncancel = (e) => {
    e.preventDefault();
    close();
  };
  const pitSel = $("#surveyPit", modal);
  const syncPitFields = () => {
    const isNew = pitSel.value === "__new__";
    $("#surveyNewPitFields", modal).hidden = !isNew;
    const pit = pits.find((p) => p.id === pitSel.value);
    $("#surveyPitHint", modal).textContent = isNew
      ? "首次使用：填写新天坑编号与名称，系统会自动创建 data/天坑/批次 目录结构。"
      : pit?.missions?.length
        ? `已有批次：${pit.missions.map((m) => m.batch).join("、")}；同一批次同一时间只能有一个进行中的采集任务。`
        : "该天坑还没有采集批次，建议批次填当天日期；创建时将自动建立 images / models / geometry / kml / AT 目录。";
  };
  pitSel.onchange = syncPitFields;
  modal.querySelector("form").onsubmit = async (e) => {
    e.preventDefault();
    const errBox = $("#surveyFormError", modal);
    const fail = (msg) => {
      errBox.textContent = msg;
      errBox.hidden = false;
    };
    errBox.hidden = true;
    const isNew = pitSel.value === "__new__";
    let pitId = pitSel.value;
    let pitTitle = pits.find((p) => p.id === pitId)?.title || "";
    let region = pits.find((p) => p.id === pitId)?.region || "";
    let owner = pits.find((p) => p.id === pitId)?.owner || "";
    if (isNew) {
      pitId = $("#surveyPitId", modal).value.trim().toUpperCase();
      pitTitle = $("#surveyPitTitle", modal).value.trim();
      region = $("#surveyRegion", modal).value.trim();
      owner = $("#surveyOwner", modal).value.trim();
      if (!pitId) return fail("请填写新天坑编号");
      if (!/^[A-Z0-9][A-Z0-9_-]{0,29}$/.test(pitId)) return fail("天坑编号仅支持字母、数字、短横线和下划线，例如 TK-006");
      if (pitId === "DEMO") return fail("DEMO 为教学演示目录，请使用其他编号");
      if (!pitTitle) return fail("请填写新天坑名称");
    }
    const batch = $("#surveyBatch", modal).value.trim();
    if (!batch) return fail("请填写采集批次");
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$/.test(batch)) return fail("批次仅支持字母、数字、短横线、下划线和点，例如 2026-12-20");
    const location = $("#surveyLocation", modal).value.trim();
    if (!location) return fail("请填写具体采集位置");
    const taskTypes = $$('input[name="surveyType"]:checked', modal).map((x) => x.value);
    if (!taskTypes.length) return fail("请至少选择一种采集任务类型");
    const pilotRaw = $("#surveyPilot", modal).value;
    const payload = {
      idempotency_key: newKey(),
      pit_id: pitId,
      pit_title: pitTitle,
      region,
      owner,
      batch,
      location,
      task_types: taskTypes,
      requirements: $("#surveyReq", modal).value.trim().slice(0, 1000),
      due: $("#surveyDue", modal).value || "",
      pilot_id: pilotRaw ? Number(pilotRaw) : null,
    };
    const submitBtn = $("#surveyCreateSubmit", modal);
    submitBtn.disabled = true;
    try {
      const detail = await api("/api/collab/survey-tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      close();
      toast(
        payload.pilot_id
          ? `采集任务 ${detail.code} 已创建并指派给 ${detail.assignee?.display_name || "飞手"}`
          : `采集任务 ${detail.code} 已创建，等待指派飞手`,
        "success",
        4600,
      );
      await refreshAll(true);
    } catch (err) {
      if (err.status === 401) {
        close();
        logoutLocal("登录已过期，请重新登录");
        return;
      }
      submitBtn.disabled = false;
      fail(err.message || "创建失败，请重试");
      if (err.code === "BATCH_BUSY" || err.code === "STALE_STATE") refreshAll(true);
    }
  };
  setTimeout(() => $("#surveyLocation", modal)?.focus(), 40);
}

function openSurveyAssignDialog(tid, mode = "assign") {
  const t = surveyTaskById(tid);
  if (!t) {
    toast("采集任务不存在或已更新", "warn");
    refreshAll(true);
    return;
  }
  const reassign = mode === "reassign";
  const pilots = (S.overview?.pilots || []).filter((p) => !reassign || p.id !== t.assignee?.id);
  if (!pilots.length) {
    toast(reassign ? "没有其他可改派的飞手，请先在飞手协同中新增飞手账号" : "暂无可指派的飞手账号", "warn", 4600);
    return;
  }
  const modal = $("#modal");
  if (modal.open) modal.close();
  modal.className = "";
  modal.innerHTML = `<form class="modal-card order-form" id="surveyAssignForm" novalidate>
    <div class="modal-head">
      <div><p class="eyebrow">采集任务 · ${reassign ? "改派" : "指派"}飞手</p><h2>${reassign ? "改派采集飞手" : "指派采集飞手"}</h2></div>
      <button type="button" class="icon-btn" data-modal-close aria-label="关闭">${ic("x")}</button>
    </div>
    <div class="modal-body">
      <div class="survey-summary">
        <b>${esc(t.code)} · ${esc(t.pit_title)}</b>
        <p>${ic("navigation", "sm")}指定位置：${esc(t.location)}</p>
        <p>${ic("calendar-days", "sm")}批次 ${esc(t.batch)}${t.assignee ? ` · 当前飞手：${esc(t.assignee.display_name)}` : ""}</p>
      </div>
      <label class="field"><span>选择飞手 *</span>
        <select id="surveyAssignPilot">
          ${pilots
            .map(
              (p) =>
                `<option value="${p.id}">${esc(p.display_name)}（@${esc(p.username)} · ${p.online ? "在线" : "离线"}${p.active_count ? ` · 清理工单 ${p.active_count} 项在办` : ""}）</option>`,
            )
            .join("")}
        </select>
      </label>
      <label class="field"><span>${reassign ? "改派原因 *" : "指派说明（选填）"}</span>
        <textarea id="surveyAssignNote" rows="2" maxlength="300" placeholder="${
          reassign ? "请填写改派原因，飞手与办理记录可见" : "例如：请今天下午前往指定位置建模并拍照回传"
        }"></textarea>
      </label>
      <div class="form-error" id="surveyAssignError" hidden></div>
    </div>
    <div class="modal-foot">
      <button type="button" class="btn ghost" data-modal-close>取消</button>
      <button type="submit" class="btn primary" id="surveyAssignSubmit">${ic("send-horizontal")}${reassign ? "确认改派" : "确认指派"}</button>
    </div>
  </form>`;
  if (!modal.open) modal.showModal();
  const close = () => {
    modal.close();
    modal.className = "";
    modal.innerHTML = "";
  };
  $$("[data-modal-close]", modal).forEach((b) => (b.onclick = close));
  modal.oncancel = (e) => {
    e.preventDefault();
    close();
  };
  modal.querySelector("form").onsubmit = async (e) => {
    e.preventDefault();
    const errBox = $("#surveyAssignError", modal);
    errBox.hidden = true;
    const pilotId = Number($("#surveyAssignPilot", modal).value);
    const note = $("#surveyAssignNote", modal).value.trim().slice(0, 300);
    if (!pilotId) {
      errBox.textContent = "请选择飞手";
      errBox.hidden = false;
      return;
    }
    if (reassign && !note) {
      errBox.textContent = "请填写改派原因";
      errBox.hidden = false;
      return;
    }
    const btn = $("#surveyAssignSubmit", modal);
    btn.disabled = true;
    const detail = await surveyAct(tid, reassign ? "REASSIGN" : "ASSIGN", reassign ? { pilot_id: pilotId, reason: note } : { pilot_id: pilotId, note });
    if (detail) {
      close();
    } else {
      btn.disabled = false;
    }
  };
  setTimeout(() => $("#surveyAssignPilot", modal)?.focus(), 30);
}

async function approveSurvey(tid) {
  const t = surveyTaskById(tid);
  if (!t) return;
  const ok = await confirmDialog({
    title: "验收通过并入库？",
    html: `任务 <b>${esc(t.code)}</b>（${esc(t.pit_title)} · 批次 ${esc(t.batch)}）已收到 <b>${t.files?.length || 0}</b> 个采集文件，入库目录为 <b>${esc(t.storage_hint)}</b>。<br>本机目录：<code>${esc(t.storage?.absolute || t.storage_hint)}</code><br>验收时系统会复核 data 目录中的文件完整性，缺失文件自动从提交备份恢复，并重新扫描索引；验收后可立即打开影像识别开展固废识别，并派单给飞手清理。`,
    confirmText: "验收并入库",
  });
  if (!ok) return;
  await surveyAct(tid, "APPROVE", { comment: "" });
}

async function rejectSurvey(tid) {
  const t = surveyTaskById(tid);
  if (!t) return;
  const comment = await promptDialog({
    title: "退回补采",
    hint: `任务 ${t.code}（${t.pit_title} · 批次 ${t.batch}）将退回给飞手 ${t.assignee?.display_name || ""}，请填写需要补充或重采的内容。`,
    label: "退回补采原因",
    placeholder: "例如：模型缺少纹理 / 照片覆盖不完整，请补充天坑东侧和坑底照片",
    required: true,
    confirmText: "确认退回补采",
  });
  if (comment === null) return;
  if (!comment.trim()) {
    toast("请填写退回补采原因", "error");
    return;
  }
  await surveyAct(tid, "REJECT", { comment: comment.trim().slice(0, 600) });
}

async function unassignSurvey(tid) {
  const t = surveyTaskById(tid);
  if (!t) return;
  const ok = await confirmDialog({
    title: "撤回指派？",
    html: `将撤回飞手 <b>${esc(t.assignee?.display_name || "")}</b> 对该采集任务的指派，飞手尚未提交的采集草稿会被清空，任务回到「待派单」。`,
    confirmText: "确认撤回",
    danger: true,
  });
  if (!ok) return;
  await surveyAct(tid, "UNASSIGN", { reason: "管理员撤回指派" });
}

async function removeSurveyDraft(tid, fid) {
  const ok = await confirmDialog({
    title: "移除草稿文件？",
    html: "移除后该文件不再随任务提交，如需使用需要重新上传。",
    confirmText: "移除",
    danger: true,
  });
  if (!ok) return;
  const key = `survey:${tid}:draft:${fid}`;
  if (S.busy.has(key)) return;
  S.busy.add(key);
  renderApp();
  try {
    await api(`/api/collab/survey-tasks/${tid}/drafts/${fid}`, { method: "DELETE" });
    toast("已移除草稿文件", "success");
    await refreshAll(true);
  } catch (err) {
    if (err.status === 401) {
      logoutLocal("登录已过期，请重新登录");
      return;
    }
    toast(err.message || "移除失败，请重试", "error", 4200);
    await refreshAll(true);
  } finally {
    S.busy.delete(key);
    renderApp();
  }
}

async function uploadSurveyFiles(tid, fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;
  const key = `survey:${tid}:upload`;
  if (S.busy.has(key)) {
    toast("当前任务正在上传，请稍候", "info");
    return;
  }
  S.busy.add(key);
  S.surveyUpload = { tid, text: `准备上传 ${files.length} 个文件…` };
  renderApp();
  const fd = new FormData();
  for (const f of files) fd.append("files", f, f.name);
  try {
    const res = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/collab/survey-tasks/${tid}/files`);
      xhr.withCredentials = true;
      xhr.upload.onprogress = (e) => {
        if (!e.lengthComputable) return;
        const pct = Math.min(100, Math.round((e.loaded / e.total) * 100));
        S.surveyUpload = {
          tid,
          text: `正在上传 ${files.length} 个文件 · ${fmtBytes(e.loaded)} / ${fmtBytes(e.total)}（${pct}%）`,
        };
        const box = document.getElementById(`surveyUploadProgress-${tid}`);
        if (box) box.innerHTML = `<span class="spinner"></span>正在上传 ${files.length} 个文件 · ${fmtBytes(e.loaded)} / ${fmtBytes(e.total)}（${pct}%）`;
      };
      xhr.onload = () => {
        let data = {};
        try {
          data = JSON.parse(xhr.responseText || "{}");
        } catch {
          data = {};
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          resolve(data);
          return;
        }
        const detail = data.detail;
        const message =
          typeof detail === "string"
            ? detail
            : Array.isArray(detail)
              ? detail.map((x) => x.msg || "输入有误").join("；")
              : `上传失败（${xhr.status}）`;
        const err = new Error(message);
        err.status = xhr.status;
        err.code = data.code;
        reject(err);
      };
      xhr.onerror = () => reject(new Error("网络不可用，请检查连接后重试"));
      xhr.onabort = () => reject(new Error("上传已取消"));
      xhr.send(fd);
    });
    const saved = res.saved || [];
    const skipped = res.skipped || [];
    S.surveyUpload = null;
    S.busy.delete(key);
    if (saved.length) {
      let msg = `已上传 ${saved.length} 个采集文件`;
      if (skipped.length) {
        const names = skipped
          .slice(0, 2)
          .map((s) => `${s.name || s.original_name || "文件"}（${s.reason || "已跳过"}）`)
          .join("、");
        msg += `，跳过 ${skipped.length} 个：${names}${skipped.length > 2 ? " 等" : ""}`;
      }
      toast(msg, skipped.length ? "info" : "success", skipped.length ? 5600 : 3600);
    } else {
      const names = skipped
        .slice(0, 3)
        .map((s) => `${s.name || s.original_name || "文件"}（${s.reason || "已跳过"}）`)
        .join("、");
      toast(`未上传任何文件${names ? `：${names}` : ""}`, "warn", 5600);
    }
    await refreshAll(true);
  } catch (err) {
    S.surveyUpload = null;
    S.busy.delete(key);
    if (err.status === 401) {
      logoutLocal("登录已过期，请重新登录");
      return;
    }
    toast(err.message || "上传失败，请重试", "error", 5000);
    await refreshAll(true);
  } finally {
    if (S.surveyUpload?.tid === tid) S.surveyUpload = null;
    S.busy.delete(key);
    renderApp();
  }
}

// ---------------------------------------------------------------------------
// 业务动作
// ---------------------------------------------------------------------------

async function openOrder(id, preloaded = null) {
  if (!id) return;
  window.scrollTo({ top: 0, behavior: "instant" in window ? "instant" : "auto" });
  if (S.activeOrderId !== id) {
    S.activeOrderId = id;
    S.detail = null;
    S.detailLoading = true;
  }
  if (preloaded) {
    S.detail = preloaded;
    S.detailLoading = false;
    renderApp();
    refreshAll(true);
    return;
  }
  if (!S.detail || S.detail.id !== id) {
    S.detail = null;
    S.detailLoading = true;
    renderApp();
    try {
      S.detail = await api(`/api/collab/orders/${id}`);
    } catch (err) {
      S.activeOrderId = null;
      S.detail = null;
      S.detailLoading = false;
      toast(err.message || "工单不可访问", "error", 4200);
      await refreshAll(true);
      return;
    }
  }
  S.detailLoading = false;
  if (S.activeOrderId === id) renderApp();
}

function closeDetail() {
  S.activeOrderId = null;
  S.detail = null;
  S.detailLoading = false;
  renderApp();
}

async function deleteOrder(oid) {
  const o = (S.detail && S.detail.id === oid ? S.detail : (S.overview?.orders || []).find((x) => x.id === oid)) || null;
  if (!o) {
    toast("工单不存在或已删除，正在刷新列表", "info", 3000);
    await refreshAll(true);
    return;
  }
  if (S.user?.role !== "admin") {
    toast("仅管理员可以删除工单", "error", 3200);
    return;
  }
  const extra = [];
  if (o.source_issue_id) {
    extra.push(`来源处置工单 W-${String(o.source_issue_id).padStart(3, "0")} 会保留；若它处于待复查，将回到待处置。`);
  } else {
    extra.push("对应 AI 候选点会重新回到「AI 候选点」列表，可重新确认建单。");
  }
  const ok = await confirmDialog({
    title: `删除工单 ${o.code}`,
    html: `确认永久删除工单 <b>${esc(o.code)}</b>（${esc(o.title || "")}）吗？<br><br>将同时删除该工单的派单、提交、办理记录和全部现场照片，<b>删除后不可恢复</b>。<br>${esc(extra.join(""))}`,
    confirmText: "确认删除",
    danger: true,
  });
  if (!ok) return;
  const key = `delete-order:${oid}`;
  if (S.busy.has(key)) return;
  S.busy.add(key);
  renderApp();
  try {
    const res = await api(`/api/collab/orders/${oid}`, { method: "DELETE" });
    clearDraftsFor(oid);
    if (S.activeOrderId === oid) {
      S.activeOrderId = null;
      S.detail = null;
      S.detailLoading = false;
    }
    toast(res.message || `已删除工单 ${o.code}`, "success", 3600);
    await refreshAll(true);
  } catch (err) {
    if (err.status === 401) {
      logoutLocal("登录已过期，请重新登录");
      return;
    }
    toast(err.message || "删除失败，请重试", "error", 4600);
    await refreshAll(true);
  } finally {
    S.busy.delete(key);
    renderApp();
  }
}

function actionSuccessMessage(action, result) {
  switch (action) {
    case "ASSIGN":
      return `已派单给 ${result.assignee?.display_name || "飞手"}`;
    case "ACCEPT":
      return "已接单，开始现场处理";
    case "DECLINE":
      return "已拒单，工单回到待派单";
    case "REASSIGN":
      return `已改派给 ${result.assignee?.display_name || "新飞手"}`;
    case "UNASSIGN":
      return "已撤回指派，工单回到待派单";
    case "SUBMIT":
      return "已提交复核，等待管理员处理";
    case "WITHDRAW":
      return "已撤回提交，可补充照片后重新提交";
    case "APPROVE_CLOSE":
      return "复核通过，工单已销号";
    case "REJECT":
      return "已退回整改";
    case "REOPEN":
      return "工单已重开并回到待派单";
    default:
      return "操作成功";
  }
}

async function runOrderAction(action, payload = {}) {
  if (!S.detail) return false;
  const oid = S.activeOrderId;
  const busyKey = `act:${action}`;
  if (S.busy.has(busyKey) || [...S.busy].some((k) => k.startsWith("act:"))) return false;
  S.busy.add(busyKey);
  renderApp();
  try {
    const res = await api(`/api/collab/orders/${oid}/actions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action,
        expected_version: S.detail.version,
        idempotency_key: newKey(),
        payload,
      }),
    });
    clearDraftsFor(oid);
    S.detail = res;
    S.detailLoading = false;
    toast(actionSuccessMessage(action, res), "success", 3800);
    await refreshAll(true);
    renderApp();
    return true;
  } catch (err) {
    if (err.status === 401) {
      logoutLocal("登录已过期，请重新登录");
      return false;
    }
    if (err.code === "NOT_ASSIGNEE" || (S.user?.role === "pilot" && (err.status === 403 || err.status === 404))) {
      toast(err.message || "工单已改派或收回", "error", 4500);
      closeDetail();
      await refreshAll(true);
      return false;
    }
    if (err.status === 409) {
      if (err.current) S.detail = err.current;
      toast(err.message || "工单已被其他操作更新，已为你刷新最新状态", "error", 4600);
      await refreshAll(true);
      renderApp();
      return false;
    }
    toast(err.message || "操作失败", "error", 4600);
    return false;
  } finally {
    S.busy.delete(busyKey);
    if (S.activeOrderId === oid) renderApp();
  }
}

async function assignOrder() {
  const oid = S.activeOrderId;
  const sel = document.querySelector(`[data-draft="${cssEscape(`assignPilot:${oid}`)}"]`);
  const pilotId = Number(sel?.value ?? getDraft(`assignPilot:${oid}`, 0));
  if (!pilotId) return toast("请选择要派单的飞手", "error");
  const note = String(readField(`assignNote:${oid}`, "")).trim();
  await runOrderAction("ASSIGN", { pilot_id: pilotId, note });
}

async function reassignOrder() {
  const oid = S.activeOrderId;
  const sel = document.querySelector(`[data-draft="${cssEscape(`reassignPilot:${oid}`)}"]`);
  const pilotId = Number(sel?.value ?? getDraft(`reassignPilot:${oid}`, 0));
  if (!pilotId) return toast("请选择改派飞手", "error");
  const reason = String(readField(`reassignReason:${oid}`, "")).trim();
  if (!reason) {
    toast("请填写改派原因", "error");
    document.querySelector(`[data-draft="${cssEscape(`reassignReason:${oid}`)}"]`)?.focus();
    return;
  }
  await runOrderAction("REASSIGN", { pilot_id: pilotId, reason });
}

async function acceptOrder() {
  await runOrderAction("ACCEPT", {});
}

async function declineOrder() {
  const reason = await promptDialog({
    title: "无法处理这张工单？",
    hint: "拒单后工单会回到「待派单」，由管理员重新指派。",
    label: "拒单原因",
    placeholder: "如距离过远、现场封闭或临时无法到场",
    confirmText: "确认拒单",
    required: true,
    danger: true,
  });
  if (reason === null) return;
  await runOrderAction("DECLINE", { reason });
}

async function unassignOrder() {
  const reason = await promptDialog({
    title: "撤回当前指派？",
    hint: "工单会回到「待派单」，飞手将立即失去该工单的操作权限。",
    label: "撤回原因",
    placeholder: "撤回原因（选填）",
    confirmText: "确认撤回",
    required: false,
  });
  if (reason === null) return;
  await runOrderAction("UNASSIGN", { reason });
}

async function approveOrder() {
  const oid = S.activeOrderId;
  const checked = !!readField(`approveCheck:${oid}`, false);
  if (!checked) {
    toast("请先勾选确认已核对清理前后影像并同意销号", "error", 4200);
    return;
  }
  const comment = String(readField(`reviewComment:${oid}`, "")).trim();
  await runOrderAction("APPROVE_CLOSE", { confirmed_clean: true, comment });
}

async function rejectOrder() {
  const oid = S.activeOrderId;
  const comment = String(readField(`reviewComment:${oid}`, "")).trim();
  if (!comment) {
    toast("请填写退回原因，说明残留位置和整改要求", "error", 4200);
    document.querySelector(`[data-draft="${cssEscape(`reviewComment:${oid}`)}"]`)?.focus();
    return;
  }
  await runOrderAction("REJECT", { comment });
}

async function reopenOrder() {
  const reason = await promptDialog({
    title: "异常重开工单？",
    hint: "重开后工单回到「待派单」，原销号记录和全部提交会保留。",
    label: "重开原因",
    placeholder: "说明为什么需要重新处理",
    confirmText: "确认重开",
    required: true,
    danger: true,
  });
  if (reason === null) return;
  await runOrderAction("REOPEN", { reason });
}

async function submitPilotOrder() {
  const oid = S.activeOrderId;
  const d = S.detail;
  if (!d) return;
  if (S.offlineQueue.length) {
    toast("还有现场照片在本机待传队列，请先补传", "error", 4200);
    return;
  }
  if (S.uploading) {
    toast("照片仍在上传，请稍候", "info");
    return;
  }
  const ids = (d.draft_evidence || []).map((e) => e.id);
  if (!ids.length) {
    toast("请先上传至少一张清理后照片", "error", 4200);
    return;
  }
  const note = String(readField(`submitNote:${oid}`, "")).trim();
  await runOrderAction("SUBMIT", { evidence_ids: ids, note });
}

async function withdrawOrder() {
  const reason = await promptDialog({
    title: "撤回本次提交？",
    hint: "撤回后照片会保留在历史中，需要重新上传新照片再提交；如果管理员已经复核，撤回会被拒绝并刷新状态。",
    label: "撤回说明",
    placeholder: "撤回原因（选填）",
    confirmText: "确认撤回",
    required: false,
  });
  if (reason === null) return;
  await runOrderAction("WITHDRAW", { reason });
}

async function deleteEvidence(eid) {
  if (!S.activeOrderId) return;
  const ok = await confirmDialog({
    title: "删除这张草稿照片？",
    message: "仅从当前草稿中移除，删除后可以重新拍摄上传；已提交的照片不能删除。",
    confirmText: "删除照片",
    danger: true,
  });
  if (!ok) return;
  try {
    await api(`/api/collab/orders/${S.activeOrderId}/evidence/${eid}`, { method: "DELETE" });
    toast("已删除草稿照片", "info", 2200);
    await refreshAll(true);
    renderApp();
  } catch (err) {
    if (err.status === 409) {
      if (err.current) S.detail = err.current;
      toast(err.message || "工单状态已变化", "error", 4200);
      await refreshAll(true);
      renderApp();
    } else {
      toast(err.message || "删除失败", "error", 4200);
    }
  }
}

async function confirmCandidate(boxId) {
  const key = `cand:${boxId}`;
  if (S.busy.has(key)) return;
  S.busy.add(key);
  renderApp();
  try {
    const res = await api(`/api/collab/candidates/${boxId}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ idempotency_key: newKey() }),
    });
    S.panel = "board";
    S.activeOrderId = res.order.id;
    S.detail = res.order;
    S.detailLoading = false;
    toast(`已建单 ${res.order.code}，请派单给飞手`, "success", 4200);
    await refreshAll(true);
    renderApp();
  } catch (err) {
    toast(err.message || "建单失败", "error", 4500);
    await refreshAll(true);
    renderApp();
  } finally {
    S.busy.delete(key);
    renderApp();
  }
}

async function dismissCandidate(boxId) {
  const ok = await confirmDialog({
    title: "忽略这个 AI 候选点？",
    message: "忽略后不会生成工单，该候选点会从待复核列表中移除，影像和原始检测记录仍保留。",
    confirmText: "确认误报忽略",
  });
  if (!ok) return;
  const key = `cand:${boxId}`;
  if (S.busy.has(key)) return;
  S.busy.add(key);
  renderApp();
  try {
    await api(`/api/collab/candidates/${boxId}/dismiss`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ idempotency_key: newKey(), reason: "人工判定为误报" }),
    });
    toast("已忽略该候选点", "info", 2600);
    await refreshAll(true);
  } catch (err) {
    toast(err.message || "操作失败", "error", 4200);
    await refreshAll(true);
  } finally {
    S.busy.delete(key);
    renderApp();
  }
}

// ---------------------------------------------------------------------------
// 照片上传与离线补传
// ---------------------------------------------------------------------------

async function handleFiles(files) {
  const list = [...files].filter(Boolean);
  if (!list.length || S.uploading || !S.activeOrderId) return;
  const oid = S.activeOrderId;
  S.uploading = true;
  let ok = 0;
  let queued = 0;
  let lastError = "";
  try {
    for (let i = 0; i < list.length; i++) {
      S.uploadProgress = `正在上传 ${i + 1}/${list.length}：${list[i].name || "照片"}`;
      renderApp();
      const item = makeUploadItem(oid, list[i]);
      try {
        await uploadItem(item);
        ok++;
      } catch (err) {
        if (err.network || !err.status || err.status >= 500) {
          try {
            await queuePut(item);
            queued++;
          } catch {
            lastError = "照片无法上传，且本地待传队列写入失败";
          }
        } else {
          lastError = `${list[i].name || "照片"}：${err.message}`;
        }
      }
    }
  } finally {
    S.uploading = false;
    S.uploadProgress = "";
  }
  await refreshOfflineCount();
  if (lastError) toast(lastError, "error", 4800);
  if (queued) toast(`网络异常，${queued} 张照片已保存到本地待传队列`, "info", 4800);
  else if (ok && !lastError) toast(`已上传 ${ok} 张清理后照片`, "success", 3200);
  if (S.activeOrderId === oid) {
    try {
      S.detail = await api(`/api/collab/orders/${oid}`);
    } catch (err) {
      if (err.status === 403 || err.status === 404 || err.code === "NOT_ASSIGNEE") {
        closeDetail();
      }
    }
  }
  await refreshAll(true);
  renderApp();
}

async function flushOfflineQueue(auto = false) {
  if (S.syncingOffline || !S.user) return;
  await refreshOfflineCount();
  const items = [...S.offlineQueue];
  if (!items.length) {
    if (!auto) toast("没有待补传的照片", "info", 2200);
    return;
  }
  if (!navigator.onLine) {
    if (!auto) toast("当前网络不可用，待恢复后再补传", "error", 3600);
    return;
  }
  S.syncingOffline = true;
  S.uploading = true;
  let ok = 0;
  let stopped = false;
  let stopMessage = "";
  try {
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      S.uploadProgress = `正在补传 ${i + 1}/${items.length}：${item.original_name || "照片"}`;
      renderApp();
      try {
        await uploadItem(item);
        await queueDelete(item.client_uuid);
        ok++;
      } catch (err) {
        stopped = true;
        stopMessage = err.network || !err.status || err.status >= 500 ? "网络仍不可用" : err.message || "补传失败";
        break;
      }
    }
  } finally {
    S.syncingOffline = false;
    S.uploading = false;
    S.uploadProgress = "";
  }
  await refreshOfflineCount();
  if (ok) toast(`已补传 ${ok} 张照片`, "success", 3600);
  if (stopped && S.offlineQueue.length) {
    if (!auto || stopMessage !== "网络仍不可用") {
      toast(`${stopMessage}，仍有 ${S.offlineQueue.length} 张照片保留在本地待传队列`, "info", 4600);
    }
  }
  await refreshAll(true);
  renderApp();
}

// ---------------------------------------------------------------------------
// 事件委托
// ---------------------------------------------------------------------------

function locationCopyText(o) {
  const loc = o.cleanup_location || {};
  const lines = [
    `清理点：${loc.label || o.label || "疑似固废"}（${o.code || ""}）`,
    `天坑 / 区域：${[loc.pit_title || o.pit_title || o.pit, loc.region].filter(Boolean).join(" · ")}`,
    loc.coordinates ? `模型坐标：${loc.coordinate_text}` : "",
    [loc.batch, loc.image_name].filter(Boolean).length
      ? `初查批次 / 影像：${[loc.batch, loc.image_name].filter(Boolean).join(" / ")}`
      : "",
    o.location ? `位置说明：${o.location}` : "",
    `现场定位：${locationFullText({ ...o, dispatch_note: "" })}`,
    o.dispatch_note ? `管理员派单说明：${o.dispatch_note}` : "",
  ].filter(Boolean);
  return lines.join("\n");
}

async function copyLocationText(o) {
  const text = locationCopyText(o);
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* 局域网 HTTP 下 Clipboard API 可能不可用，改用文本框复制 */
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

async function handleClick(e) {
  const el = e.target.closest?.("[data-action]");
  if (!el || !S.user) return;
  const action = el.dataset.action;
  if (action === "home") {
    e.preventDefault();
    S.panel = S.user.role === "admin" ? "board" : "tasks";
    S.activeOrderId = null;
    S.detail = null;
    S.detailLoading = false;
    renderApp();
    return;
  }
  if (action === "logout") {
    e.preventDefault();
    const ok = await logoutConfirmDialog();
    if (ok) await doLogout();
    return;
  }
  if (action === "nav") {
    S.panel = el.dataset.panel || "board";
    S.activeOrderId = null;
    S.detail = null;
    S.detailLoading = false;
    window.scrollTo(0, 0);
    renderApp();
    return;
  }
  if (action === "refresh") {
    await refreshAll(false);
    toast("已刷新最新数据", "info", 1600);
    return;
  }
  if (action === "survey-new") {
    openSurveyCreateDialog();
    return;
  }
  if (action === "survey-assign") {
    openSurveyAssignDialog(Number(el.dataset.tid), el.dataset.mode === "reassign" ? "reassign" : "assign");
    return;
  }
  if (action === "survey-act") {
    await handleSurveyPilotAction(Number(el.dataset.tid), el.dataset.act);
    return;
  }
  if (action === "survey-approve") {
    await approveSurvey(Number(el.dataset.tid));
    return;
  }
  if (action === "survey-reject") {
    await rejectSurvey(Number(el.dataset.tid));
    return;
  }
  if (action === "survey-unassign") {
    await unassignSurvey(Number(el.dataset.tid));
    return;
  }
  if (action === "survey-remove-draft") {
    await removeSurveyDraft(Number(el.dataset.tid), Number(el.dataset.fid));
    return;
  }
  if (action === "open-order") {
    await openOrder(Number(el.dataset.id));
    return;
  }
  if (action === "delete-order") {
    await deleteOrder(Number(el.dataset.id));
    return;
  }
  if (action === "back") {
    closeDetail();
    return;
  }
  if (action === "pilot-filter") {
    S.pilotFilter = el.dataset.filter || "ALL";
    renderApp();
    return;
  }
  if (action === "confirm-candidate") {
    await confirmCandidate(Number(el.dataset.box));
    return;
  }
  if (action === "copy-location") {
    const ok = await copyLocationText(S.detail || {});
    toast(
      ok ? "清理点位置信息已复制，可粘贴发给飞手或写入导航备注" : "当前浏览器不支持自动复制，请长按页面文字手动复制",
      ok ? "success" : "error",
      3200,
    );
    return;
  }
  if (action === "dismiss-candidate") {
    await dismissCandidate(Number(el.dataset.box));
    return;
  }
  if (action === "do-assign") return assignOrder();
  if (action === "do-reassign") return reassignOrder();
  if (action === "do-accept") return acceptOrder();
  if (action === "do-decline") return declineOrder();
  if (action === "do-unassign") return unassignOrder();
  if (action === "do-submit") return submitPilotOrder();
  if (action === "do-withdraw") return withdrawOrder();
  if (action === "do-delete-evidence") return deleteEvidence(Number(el.dataset.eid));
  if (action === "do-approve") return approveOrder();
  if (action === "do-reject") return rejectOrder();
  if (action === "do-reopen") return reopenOrder();
  if (action === "flush-offline") return flushOfflineQueue(false);
}

function handleDraftEvent(e) {
  const el = e.target;
  if (!el || !el.dataset) return;
  if (el.id === "evidenceFile") {
    if (el.files && el.files.length && !S.uploading) wrap(handleFiles(el.files));
    return;
  }
  const key = el.dataset.draft;
  if (key) {
    S.drafts[key] = el.type === "checkbox" ? el.checked : el.value;
    return;
  }
  if (el.id === "orderSearch" && S.user?.role === "admin" && S.panel === "board") {
    S.search = el.value;
    renderApp();
  }
}

function handleChange(e) {
  const el = e.target;
  if (!el) return;
  if (el.id === "evidenceFile") {
    wrap(handleFiles(el.files));
    return;
  }
  if (el.dataset && el.dataset.surveyUpload) {
    const files = Array.from(el.files || []);
    if (!files.length) return;
    const tid = Number(el.dataset.surveyUpload);
    el.value = "";
    wrap(uploadSurveyFiles(tid, files));
    return;
  }
  handleDraftEvent(e);
}

function wrap(promise) {
  Promise.resolve(promise).catch((err) => {
    if (err && err.status === 401) logoutLocal("登录已过期，请重新登录");
    else toast(err?.message || "操作失败", "error", 4600);
  });
}

function handleKeydown(e) {
  if ((e.key === "Enter" || e.key === " ") && e.target?.matches?.('[data-action="open-order"]')) {
    e.preventDefault();
    e.target.click();
  }
}

async function init() {
  document.addEventListener("click", (e) => wrap(handleClick(e)));
  // 使用捕获阶段监听 input/change，兼容自动化工具或部分浏览器只触发非冒泡的文件变更事件
  document.addEventListener("input", handleDraftEvent, true);
  document.addEventListener("change", handleChange, true);
  document.addEventListener("keydown", handleKeydown);
  window.addEventListener("online", () => flushOfflineQueue(true));
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && S.user) refreshAll(true);
  });
  try {
    const data = await api("/api/auth/demo-accounts");
    DEMO_ACCOUNTS = data.accounts || [];
  } catch {
    DEMO_ACCOUNTS = [];
  }
  try {
    const me = await api("/api/auth/me");
    await enterApp(me.user);
  } catch (err) {
    renderLogin(err.status && err.status !== 401 ? "无法连接服务，请确认 Python 服务已启动" : "");
  }
}

init();