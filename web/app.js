import { volumeSummary, volumeText, areaText, volumeTotals } from "./volume.js";
import { mountOrders, openOrder, nextAction } from "./orders.js?v=35";
import { mount, issueID } from "./viewer.js";
import { measureDialog } from "./measure.js?v=31";
const $ = (q) => document.querySelector(q),
  $$ = (q) => [...document.querySelectorAll(q)];
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
const ic = (n) => `<svg class="ic" aria-hidden="true"><use href="/static/icons.svg#${n}"/></svg>`;
const btn = (id, icon, t = "", cls = "") =>
  `<button type="button" id="${id}" class="${cls}">${ic(icon)}${t}</button>`;
const opt = (k, v, chosen) =>
  `<option value="${esc(k)}" ${k == chosen ? "selected" : ""}>${esc(v)}</option>`;
const field = (title, id, v = "", placeholder = "", type = "text") =>
  `<label>${title}<input id="${id}" value="${esc(v)}" placeholder="${esc(placeholder)}" type="${type}"></label>`;
const no = (t) => `<div class="empty">${ic("folder-open")}${esc(t)}</div>`;
const chip = (s) =>
  `<span class="tag ${["已销号", "已确认", "可预览"].includes(s) ? "green" : ["已排除", "已撤回"].includes(s) ? "muted" : ["待整改", "待补拍"].includes(s) ? "red" : ["待处置", "待复查"].includes(s) ? "blue" : ""}">${esc(s)}</span>`;
const val = (sel) => $(sel)?.value.trim() || "";
const on = (sel, fn) => {
  if ($(sel))
    $(sel).onclick = async (e) => {
      try {
        await fn(e);
      } catch (err) {
        error(err);
      }
    };
};
const modal = $("#modal");
let toastTimer,
  meta,
  D,
  mid,
  model = "",
  page = 0,
  viewer,
  imgid = "",
  bid = 0,
  iid = 0,
  raw = false,
  picking = false,
  job = null;
let actor = localStorage.operator || "巡护员";
const bootParams = new URLSearchParams(location.search);
let bootPit = (bootParams.get("pit") || "").trim();
let bootBatch = (bootParams.get("batch") || "").trim();
let bootReview = bootParams.get("review") === "1";
const panels = [
  ["layers", "三维核查"],
  ["scan-search", "影像识别"],
  ["notebook-tabs", "一坑一档"],
  ["clipboard-check", "处置工单"],
  ["chart-no-axes-combined", "统计分析"],
];
const task = () => D?.mission;
const box = () => D?.boxes.find((b) => b.id === bid);
const issue = () => D?.issues.find((s) => s.id === iid);
const photos = () => D.images.filter((i) => i.mid === mid && i.active);
const photo = () => D?.images.find((i) => i.id === imgid);
const currentBoxes = () => D.boxes.filter((b) => b.image === imgid);
const activeIssues = () => D.issues.filter((s) => s.state !== "已撤回");
const openIssues = () => activeIssues().filter((s) => s.state !== "已销号");
const pic = (id, w = 1600) => "/api/img/" + id + "?size=" + w;
const where = (s) => (s.point ? s.point.xyz.map((n) => Number(n.toFixed(3))).join(", ") : "待定位");
const short = (p) => p.split("/").pop();
const clickable = (attr, fn) =>
  $$("[" + attr + "]").forEach(
    (n) => (n.onclick = (e) => Promise.resolve(fn(n.getAttribute(attr), e)).catch(error)),
  );
function toast(t, ms = 3200) {
  let n = $("#toast");
  n.textContent = t;
  n.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => n.classList.remove("show"), ms);
}
function error(e) {
  if (modal.open && $("#msg")) {
    $("#msg").textContent = e.message;
    $("#msg").scrollIntoView({ block: "nearest" });
  } else toast(e.message || String(e), 6000);
}
window.addEventListener("unhandledrejection", (e) => error(e.reason));
async function api(path, data, method) {
  const opt = { method: method || (data ? "POST" : "GET") };
  if (data instanceof FormData) opt.body = data;
  else if (data) {
    opt.headers = { "Content-Type": "application/json" };
    opt.body = JSON.stringify(data);
  }
  const r = await fetch(path, opt);
  let content;
  try {
    content = await r.json();
  } catch {
    throw Error("服务未响应，请检查 Python 窗口");
  }
  if (!r.ok) {
    const d = content.detail;
    throw Error(
      Array.isArray(d)
        ? "请检查输入内容 " + d.map((e) => e.loc.at(-1) + " " + e.msg).join(" ")
        : d || "操作失败",
    );
  }
  return content;
}
function dialog(t, html, action = "", fn = null, wide = false) {
  modal.className = wide ? "wide" : "";
  modal.innerHTML = `<form><div class="dh"><h2>${esc(t)}</h2>${btn("close", "x")}</div><div class="dc">${html}<div id="msg"></div></div>
 ${fn ? `<div class="df"><button type="button" id="cancel">取消</button><button type="submit" class="primary">${action}</button></div>` : ""}</form>`;
  if (!modal.open) modal.showModal();
  on("#close", () => modal.close());
  on("#cancel", () => modal.close());
  $("dialog form").onsubmit = async (e) => {
    e.preventDefault();
    if (!fn) return;
    const b = e.submitter;
    if (b) b.disabled = true;
    try {
      const result = await fn();
      if (result !== false) modal.close();
    } catch (x) {
      error(x);
    } finally {
      if (b) b.disabled = false;
    }
  };
}
function tools() {
  $("#nav").innerHTML = panels
    .map(
      ([icon, t], i) =>
        `<button data-page="${i}" class="${page === i ? "active" : ""}">${ic(icon)}${t}</button>`,
    )
    .join("");
  clickable("data-page", (i) => {
    page = +i;
    render();
  });
  $("#actor").innerHTML = ic("user-round") + esc(actor) + ic("chevron-down");
  on("#actor", () =>
    dialog("操作人", field("记录姓名", "username", actor), "保存", () => {
      if (!val("#username")) throw Error("请输入姓名");
      actor = localStorage.operator = val("#username");
      tools();
    }),
  );
  const pit = D?.pit,
    m = task();
  const pending = D ? queue().length : 0;
  $("#tools").innerHTML = `<div class="tools"><div class="row picks">
 <label for="pitSel">天坑</label><div class="select title"><select aria-label="天坑" id="pitSel">${meta.pits.map((p) => opt(p.id, p.title, pit?.id)).join("")}</select>${ic("chevron-down")}</div>
 ${pit?.id === "DEMO" ? '<span class="demo">合成演示</span>' : ""}
 <label for="missionSel">巡检批次</label>
 <div class="select">${ic("calendar-days")}<select aria-label="巡检批次" id="missionSel">${
   meta.pits
     .find((p) => p.id === pit?.id)
     ?.missions.map((x) => opt(x.id, x.batch + (x.active ? "" : "（已移出）"), mid))
     .join("") || ""
 }</select>${ic("chevron-down")}</div>
 </div><div class="row ops">${D && page < 2 ? `<button id="pending" class="textBtn" title="定位本批待复核标注" ${pending ? "" : "disabled"}>待复核 <b>${pending}</b>${ic("chevron-right")}</button><span class="sep"></span>` : ""}${btn("dataBtn", "folder-up", "数据管理")}${btn("exportBtn", "download", "导出档案", "primary")}</div></div>
 <div id="job"></div>${meta.warnings.length ? `<div class="notice">${esc(meta.warnings.join(" / "))}</div>` : ""}`;
  $("#pitSel").onchange = (e) => load(defaultMid(meta.pits.find((p) => p.id === e.target.value)));
  $("#missionSel").onchange = (e) => load(e.target.value);
  on("#pending", nextPending);
  on("#dataBtn", manage);
  on("#exportBtn", exportMenu);
  $("#exportBtn").disabled = !D;
  showJob();
}
function defaultMid(p) {
  return (
    (p?.id === "DEMO" ? p.missions.find((m) => m.batch === "2026-05-08") : null)?.id ||
    p?.missions[0]?.id
  );
}
async function load(key, keep = false) {
  meta = await api("/api");
  let forcedMid = "";
  if (bootPit) {
    const pit = meta.pits.find((p) => p.id.toUpperCase() === bootPit.toUpperCase());
    const hit =
      pit?.missions.find((m) => !bootBatch || m.batch === bootBatch) || (bootBatch ? null : pit?.missions[0]);
    if (hit) {
      forcedMid = hit.id;
      if (bootReview) page = 1;
    } else if (bootReview) {
      toast(`未找到 ${bootPit}${bootBatch ? " · " + bootBatch : ""} 的采集批次，已打开默认批次`, 5200);
    }
    bootPit = "";
    bootBatch = "";
    bootReview = false;
  }
  const next = forcedMid || (meta.pits.some((p) => p.missions.some((m) => m.id === key))
    ? key
    : defaultMid(meta.pits[0]));
  if (!next) {
    D = null;
    mid = null;
    render();
    return;
  }
  if (!keep || mid !== next) {
    model = "";
    raw = false;
    statusFilter = "全部";
    searchTerm = "";
    imgid = "";
    bid = iid = 0;
  }
  mid = next;
  localStorage.mid = mid;
  D = await api("/api/m/" + mid);
  if (iid && !D.issues.some((s) => s.id === iid)) iid = 0;
  const a = task().assets;
  if (![...a.models, ...a.geometry, ...(a.layers.length ? ["KML"] : [])].includes(model))
    model = a.models[0] || (a.layers.length ? "KML" : "") || a.geometry[0] || "";
  if (!photos().some((i) => i.id === imgid)) {
    imgid = photos()[0]?.id;
    iid = 0;
  }
  if (!currentBoxes().some((b) => b.id === bid)) bid = (visibleBoxes()[0] || currentBoxes()[0])?.id || 0;
  if (!iid) iid = box()?.issue || 0;
  render();
}
function render() {
  frameObserver?.disconnect();
  viewer?.dispose();
  viewer = null;
  picking = false;
  tools();
  if (!D) {
    $("#content").innerHTML = no("没有数据。点击「数据管理」新建巡检或扫描 data 目录。");
    return;
  }
  [desk, recognition, archive, orders, stats][page]();
}

const styleFor = (name) => {
  const { color, ink } = Object.hasOwn(D.swatches, name) ? D.swatches[name] : D.swatches["未知固废"];
  return `--cat:${color};--cat-ink:${ink}`;
};
const keyFor = (name) => `<i class="swatch" style="${styleFor(name)}"></i>${esc(name)}`;
const visibleBoxes = () => currentBoxes().filter((b) => b.state !== "已排除");
const boxCode = (b) => (b.issue ? issueID(b.issue) : "#" + b.id);
let statusFilter = "全部",
  searchTerm = "";
function queue() {
  const list = new Map(photos().map((i) => [i.id, []]));
  for (const b of D.boxes) if (b.state === "待复核") list.get(b.image)?.push(b);
  return [...list.values()].flat();
}
function nextPending() {
  const list = queue();
  if (!list.length) return toast("本批次没有待复核标注");
  const next = list[(list.findIndex((b) => b.id === bid) + 1) % list.length];
  page = 1;
  imgid = next.image;
  bid = next.id;
  iid = 0;
  raw = false;
  render();
  $(".boxrow.sel")?.scrollIntoView({ block: "nearest" });
}
function desk() {
  const a = task().assets,
    models = [...a.models, ...a.geometry, ...(a.layers.length ? ["KML"] : [])];
  $("#content").innerHTML =
    volumeSummary(D.issues) +
    `<div class="layout"><section class="card scene"><div class="ch"><h3>${ic("layers")}空间模型</h3>
 <div class="select mini"><select id="models" aria-label="选择模型">${models.map((f) => opt(f, f === "KML" ? "KML 地理图层" : f, model)).join("")}</select>${ic("chevron-down")}</div></div>
 <div class="viewport"><div id="space"></div><div class="float-tools">
 <button id="reset" title="复位">${ic("rotate-ccw")}</button><button id="top" title="俯视">${ic("view")}</button><button id="zoom" title="放大场景">${ic("maximize-2")}</button></div>
 <div id="tips"></div></div><div class="sceneFoot"></div></section>
 <section class="card photo" id="photo"></section></div><section id="issues" class="card"></section>`;
  showPhoto();
  issueList();
  foot();
  $("#models").onchange = (e) => {
    model = e.target.value;
    deskReload();
  };
  on("#reset", () => viewer?.reset());
  on("#top", () => viewer?.top());
  on("#zoom", () => $(".scene").classList.toggle("big"));
  const host = $("#space");
  if (!model) {
    host.innerHTML = no("未导入三维模型或 KML，请在数据管理中查看目录");
    return;
  }
  mount(
    host,
    task(),
    model,
    activeIssues().map((s) => ({ ...s, swatch: D.swatches[s.label] })),
    iid,
    choose,
    placePoint,
    api,
  ).then((v) => {
    if (host.isConnected) viewer = v;
    else v?.dispose();
  });
}
function deskReload() {
  viewer?.dispose();
  viewer = null;
  picking = false;
  desk();
}
function foot() {
  if (!$(".sceneFoot")) return;
  let s = issue();
  $("#tips").innerHTML = picking
    ? "点击模型表面选点，按 Esc 取消"
    : model === "KML"
      ? "地理图层 · 拖动平移 / 滚轮缩放"
      : "拖动旋转 · 滚轮缩放 · 右键平移";
  $(".sceneFoot").innerHTML =
    `<div class="location"><b>${s ? issueID(s.id) + "　" + keyFor(s.label) : "未选择问题"}</b><small>${s ? esc(s.mid !== mid ? "非初查批次" : s.point && s.point.model !== model ? "请切换至 " + s.point.model : s.point ? (model === "KML" ? "经纬高  " : "XYZ  ") + where(s) : where(s)) : "请先确认标注或选择问题"}</small></div>
 ${s ? `<div class="pickedVolume"><span>${s.state === "已销号" ? "历史估算体积" : "估算体积"} <b>${volumeText(s)}</b></span><small>投影面积　${areaText(s)}</small></div>` : ""}
 <div class="row">
 ${btn("place", "map-pin", picking ? "取消" : "落点")}${btn("estimate", "ruler", "估量", "primary")}</div>`;
  const writable = s && s.mid === mid && s.state !== "已销号" && s.state !== "已撤回";
  $("#place").disabled = !writable || !model;
  $("#estimate").disabled = !writable;
  on("#place", () => {
    if (!viewer) throw Error("请等待三维资源加载或切换模型");
    picking = !picking;
    viewer.place(picking);
    foot();
  });
  on("#estimate", () => startMeasure(s));
}
function startMeasure(s) {
  if (!task().assets.geometry.length)
    throw Error("请先将 surface.csv、LAS 或其他几何数据放入该批次的 geometry 文件夹，再扫描");
  measureDialog({
    s,
    m: task(),
    api,
    dialog,
    actor,
    load: () => load(mid, true),
    on,
    esc,
    btn,
    opt,
    toast,
  });
}
document.addEventListener("keydown", (e) => {
  if (modal.open || !D || e.target.closest("input,select,textarea,[contenteditable]")) return;
  if (
    page <= 1 &&
    !picking &&
    !$(".scene.big") &&
    !e.altKey &&
    !e.ctrlKey &&
    !e.metaKey &&
    !e.shiftKey &&
    ["ArrowLeft", "ArrowRight"].includes(e.key)
  ) {
    e.preventDefault();
    stepPhoto(e.key === "ArrowLeft" ? -1 : 1);
  }
  if (e.key === "Escape") {
    if (picking) {
      picking = false;
      viewer?.place(false);
      foot();
    } else $(".scene")?.classList.remove("big");
  }
});
function placePoint(xyz, kind) {
  const s = issue();
  if (!s) return;
  picking = false;
  viewer?.place(false);
  foot();
  dialog(
    "核实点位",
    `<p>${issueID(s.id)}　${esc(s.label)}</p><p>${esc(model)}　${kind}</p><code>${xyz.map((n) => n.toFixed(6)).join(" , ")}</code>
 <p class="help">${model === "KML" ? "经纬度为度，高程 0 为占位。" : "请核对坐标、遮挡和其他视角。局部坐标和全球地心坐标不能混用。"}</p>`,
    "保存位置",
    async () => {
      await api("/api/issue/" + s.id + "/point", { actor, model, xyz, kind });
      await load(mid, true);
    },
  );
}

function issueList() {
  const keys = new Set(photos().map((im) => im.id));
  const linked = new Set(D.boxes.filter((b) => keys.has(b.image)).map((b) => b.issue));
  const ss = activeIssues().filter((s) => s.mid === mid || linked.has(s.id));
  $("#issues").innerHTML = `<div class="ch listHeader">
    <h3>本批问题清单 <small>共 ${ss.length} 处</small></h3>
    <div class="row wrap"><input type="search" id="findCase" aria-label="按编号或类别搜索" placeholder="问题编号 / 固废类别" value="${esc(searchTerm)}">
    <select id="caseStatus" aria-label="筛选状态">${["全部", "待派单", "待处置", "待整改", "待复查", "待补拍", "已销号"].map((k) => opt(k, k === "全部" ? "全部状态" : k, statusFilter)).join("")}</select>
    ${btn("allIssues", "arrow-up-right", "工单管理", "textBtn")}</div></div><div id="caseBody"></div>`;
  function update() {
    statusFilter = val("#caseStatus");
    searchTerm = $("#findCase").value;
    const term = searchTerm.trim().toLowerCase();
    const rows = ss.filter(
      (s) =>
        (statusFilter === "全部" || s.stage === statusFilter) &&
        (issueID(s.id) + " " + s.label).toLowerCase().includes(term),
    );
    $("#caseBody").innerHTML = ss.length && !rows.length ? no("没有符合条件的问题") : issueTable(rows);
    bindIssues();
  }
  $("#findCase").oninput = update;
  $("#caseStatus").onchange = update;
  on("#allIssues", () => {
    page = 3;
    render();
  });
  update();
}

function issueTable(ss) {
  return ss.length
    ? `<div class="scroll"><table><thead><tr><th>问题编号</th><th>固废类别</th><th>估算体积</th><th>定位方式</th><th>证据影像</th><th>责任单位</th><th>处置期限</th><th>状态</th><th>操作</th></tr></thead><tbody>${ss
        .map(
          (s) =>
            `<tr data-issue="${s.id}" class="${s.id === iid ? "sel" : ""}"><td><b>${issueID(s.id)}</b></td><td>${keyFor(s.label)}</td>
 <td class="volumeCell">${volumeText(s)}</td><td>${esc(s.point?.kind || "待定位")}</td><td>${new Set(D.boxes.filter((b) => b.issue === s.id).map((b) => b.image)).size} 张</td>
 <td>${esc(s.owner || "—")}</td><td>${esc(s.due || "—")}</td><td>${chip(s.stage)}</td>
 <td><button class="textBtn" data-history="${s.id}">${nextAction(s)} ${ic("chevron-right")}</button></td></tr>`,
        )
        .join("")}</tbody></table></div>`
    : no("本批次暂无已确认的问题");
}
function bindIssues() {
  clickable("data-issue", (t) => (page === 0 ? choose(+t) : history(+t)));
  clickable("data-history", (t, e) => {
    e.stopPropagation();
    history(+t);
  });
}
function choose(id) {
  picking = false;
  viewer?.place(false);
  iid = id;
  const s = issue();
  const b =
    box()?.issue === iid
      ? box()
      : D.boxes.find((b) => b.issue === iid && photos().some((i) => i.id === b.image));
  if (b) {
    imgid = b.image;
    bid = b.id;
    raw = false;
    showPhoto();
  }
  if (s?.point && s.mid === mid && s.point.model !== model) {
    model = s.point.model;
    deskReload();
    return;
  }
  viewer?.focus(s);
  issueList();
  foot();
}
function showImage(id) {
  imgid = id;
  raw = false;
  bid = (visibleBoxes()[0] || currentBoxes()[0])?.id || 0;
  iid = box()?.issue || 0;
  if (page === 0) {
    picking = false;
    viewer?.place(false);
    showPhoto();
    foot();
    issueList();
    viewer?.highlight(iid);
  } else recognition();
}

function imageMarkup() {
  const im = photo();
  if (!im) return no("当前批次没有影像");
  const boxes = raw ? [] : visibleBoxes();
  return `<div class="imgframe"><img src="${pic(im.id)}" draggable="false" alt="${esc(short(im.path))}">${boxes
    .map((b) => {
      const [x, y, r, q] = b.bbox;
      const desc = boxCode(b) + " " + b.label;
      return `<button type="button" data-box="${b.id}" aria-label="${esc(desc + "，" + b.state)}" aria-pressed="${bid === b.id}" title="${esc(desc + " · " + b.state)}"
    class="bbox ${bid === b.id ? "chosen" : ""}" style="${styleFor(b.label)};left:${(100 * x) / im.w}%;top:${(100 * y) / im.h}%;width:${(100 * (r - x)) / im.w}%;height:${(100 * (q - y)) / im.h}%"><span>${esc(desc)}</span></button>`;
    })
    .join("")}</div>`;
}
// 依照实际显示尺寸排版角标。紧贴边缘时移回图内，拥挤时优先显示所选目标。
let frameObserver;
function fitLabels() {
  frameObserver?.disconnect();
  const frame = $(".imgframe");
  if (!frame || raw) return;
  frameObserver = new ResizeObserver(() => {
    const { width: w, height: h, left, top } = frame.getBoundingClientRect();
    if (!w || !h) return;
    const labels = $$(".imgframe .bbox")
      .sort((a, b) => Number(b.dataset.box == bid) - Number(a.dataset.box == bid))
      .map((btn) => {
        const badge = btn.firstElementChild;
        badge.style.maxWidth = Math.min(w, 200) + "px";
        const rect = btn.getBoundingClientRect();
        return {
          btn,
          badge,
          x: rect.left - left,
          y: rect.top - top,
          r: rect.right - left,
          q: rect.bottom - top,
          tw: badge.offsetWidth,
          th: badge.offsetHeight,
        };
      });
    const used = [];
    const overlap = (a, b) =>
      Math.max(0, Math.min(a.r, b.r) - Math.max(a.x, b.x)) *
      Math.max(0, Math.min(a.q, b.q) - Math.max(a.y, b.y));
    for (const { btn, badge, x, y, r, q, tw, th } of labels) {
      const positions = [];
      for (const t of [y - th, q, y, q - th])
        for (const l of [x, r - tw]) {
          const px = Math.max(0, Math.min(l, w - tw)),
            py = Math.max(0, Math.min(t, h - th));
          const cand = { x: px, y: py, r: px + tw, q: py + th };
          cand.score =
            used.reduce((n, k) => n + overlap(cand, k) * 30, 0) +
            labels.reduce((n, k) => n + overlap(cand, k), 0);
          positions.push(cand);
        }
      const best = positions.sort((a, b) => a.score - b.score)[0];
      used.push(best);
      badge.style.left = best.x - x - btn.clientLeft + "px";
      badge.style.top = best.y - y - btn.clientTop + "px";
    }
  });
  frameObserver.observe(frame);
}
function legendDialog() {
  const counts = new Map();
  for (const b of visibleBoxes()) counts.set(b.label, (counts.get(b.label) || 0) + 1);
  const labels = [...new Set([...D.categories, ...counts.keys()])];
  dialog(
    "固废类别图例",
    `<table class="keyTable"><thead><tr><th>类别</th><th>标注框</th><th>本图数量</th></tr></thead><tbody>
  ${labels.map((name) => `<tr><td>${keyFor(name)}</td><td><span class="sample" style="${styleFor(name)}">示例</span></td><td>${counts.get(name) || 0}</td></tr>`).join("")}</tbody></table>
  <p class="help">框色代表标注类别。白色外沿标出当前选择。已排除的标注仅保留在复核记录中。计数按框统计，历史别名保留原名。</p>`,
  );
}
function fullPhoto(im) {
  const url = pic(im.id, 0);
  const marked = url + "&mark=true";
  let marks = !raw && visibleBoxes().length > 0;
  dialog(
    short(im.path) + "　" + im.w + " × " + im.h,
    `<div class="between"><div class="row"><button type="button" id="flipView"></button>
  <button type="button" id="trueSize">原始尺寸</button></div>
  <a class="link" href="${marked}" download="marked_${im.id}.jpg">${ic("download")} 保存标注图</a></div><div class="inspect"><img alt="巡检影像" id="detailImage"></div>`,
    "",
    null,
    true,
  );
  modal.classList.add("photoDialog");
  function refresh() {
    $("#detailImage").src = marks ? marked : url;
    $("#flipView").textContent = marks ? "查看原图" : "查看标注";
  }
  refresh();
  on("#flipView", () => {
    marks = !marks;
    refresh();
  });
  on("#trueSize", () => {
    const big = $(".inspect").classList.toggle("actual");
    $("#trueSize").textContent = big ? "适应窗口" : "原始尺寸";
  });
}
function stepPhoto(increment) {
  const list = photos();
  const j = list.findIndex((t) => t.id === imgid);
  if (list[j + increment]) showImage(list[j + increment].id);
}
function selectBox(v) {
  bid = +v;
  iid = box()?.issue || 0;
  raw = false;
  if (page === 0 && iid) choose(iid);
  else if (page === 1) {
    showPhoto();
    $$(".boxrow").forEach((n) => n.classList.toggle("sel", +n.dataset.pick === bid));
    $(".boxrow.sel")?.scrollIntoView({ block: "nearest" });
  } else {
    showPhoto();
    foot();
    issueList();
    viewer?.highlight(0);
  }
}
function showPhoto() {
  const im = photo(),
    b = box(),
    list = photos(),
    index = list.indexOf(im);
  const entries = new Map();
  for (const item of visibleBoxes()) entries.set(item.label, (entries.get(item.label) || 0) + 1);
  const pending = new Set(queue().map((e) => e.image));
  $("#photo").innerHTML = `<div class="ch">
    <h3>${ic("image")}巡检影像${im ? `<small class="filename" title="${esc(im.path)}">${esc(short(im.path))}<span>${im.w} × ${im.h}</span></small>` : ""}</h3>
    ${
      im
        ? `<div class="row photoTools"><div class="row pager">
    <button id="prevImg" aria-label="上一张" title="上一张 (←)" ${index === 0 ? "disabled" : ""}>${ic("chevron-left")}</button>
    <span>${index + 1} / ${list.length}</span>
    <button id="nextImg" aria-label="下一张" title="下一张 (→)" ${index === list.length - 1 ? "disabled" : ""}>${ic("chevron-right")}</button></div>
    <span class="sep"></span><button class="textBtn" id="raw">${ic(raw ? "eye" : "eye-off")}${raw ? "显示标注" : "隐藏标注"}</button>
    <button id="full" class="square" title="大图核查" aria-label="大图核查">${ic("maximize")}</button></div>`
        : ""
    }
  </div>
  <div class="photowrap">${imageMarkup()}</div>
  ${
    im
      ? `<div class="legendbar"><div class="legend">${raw ? "标注已隐藏" : [...entries].map(([name, n]) => `<span>${keyFor(name)}<b>× ${n}</b></span>`).join("") || "暂无有效标注"}</div><div class="row">${!raw && b ? chip(b.state) : ""}<button id="legendBtn" class="textBtn">类别图例${ic("chevron-right")}</button></div></div>
  <div class="film"><div class="thumbs">${list.map((i) => `<button data-img="${i.id}" title="${esc(short(i.path))}${pending.has(i.id) ? " · 待复核" : ""}" class="${i.id === imgid ? "chosen " : ""}${pending.has(i.id) ? "pending" : ""}"><img loading="lazy" src="${pic(i.id, 180)}" alt="${esc(short(i.path))}"></button>`).join("")}</div>
  <div class="paction">${btn("ai", "scan-search", "固废检测", "primary")}${btn("draw", "square-dashed", "手工标注")}${btn("review", "check-check", "复核")}</div></div>`
      : ""
  }`;
  fitLabels();
  if (!im) return;
  $("#review").disabled = !b;
  clickable("data-img", showImage);
  const thumbs = $(".thumbs");
  thumbs.scrollLeft = thumbs.querySelector(".chosen").offsetLeft - 60;
  clickable("data-box", selectBox);
  on("#prevImg", () => stepPhoto(-1));
  on("#nextImg", () => stepPhoto(1));
  on("#raw", () => {
    raw = !raw;
    showPhoto();
  });
  on("#ai", detectMenu);
  on("#legendBtn", legendDialog);
  on("#draw", () => drawBox());
  on("#review", () => reviewMenu(b));
  on("#full", () => fullPhoto(im));
}
// 索引按影像顺序遍历未排除的观测，同义词只合并颜色统计，不改写标注。
function categoryIndex() {
  const bucket = new Map(D.categories.map((name) => [name, { name, boxes: [] }]));
  const list = new Map(photos().map((i) => [i.id, []]));
  for (const b of D.boxes) if (b.state !== "已排除") list.get(b.image)?.push(b);
  for (const b of [...list.values()].flat()) {
    const category = D.swatches[b.label].category;
    if (!bucket.has(category)) bucket.set(category, { name: b.label, boxes: [] });
    bucket.get(category).boxes.push(b);
  }
  return [...bucket.values()];
}
function recognition() {
  const index = categoryIndex();
  const issueMap = new Map(D.issues.map((s) => [s.id, s]));
  const im = photo(),
    boxes = currentBoxes(),
    pending = queue().length;
  $("#content").innerHTML = `<div class="layout recog"><section class="card photo" id="photo"></section>
  <section class="card register"><div class="ch"><h3>${ic("list")}标注复核 <small>本图 ${boxes.length} 条</small></h3>
  <button type="button" class="textBtn" id="nextPending" ${pending ? "" : "disabled"}>下一条待复核 ${ic("arrow-right")}</button></div>
  ${
    im
      ? `<div class="quality"><div class="between"><b>${esc(short(im.path))}</b>${chip(im.quality)}</div>
  <div class="help">${esc(im.meta.camera || "相机型号未记录")}　亮度 ${im.meta.light}　清晰度参考 ${im.meta.sharp}</div>
  ${im.last_run ? `<div class="help">最近识别　${esc(im.last_run.source)} · ${im.last_run.count} 个目标<br>${esc(im.last_run.note)}</div>` : ""}</div>
  <div class="records">${
    boxes
      .map(
        (
          b,
        ) => `<div data-pick="${b.id}" class="boxrow ${bid === b.id ? "sel" : ""}"><div class="between">
    <button class="pickTitle" title="定位标注">#${b.id}<b>${keyFor(b.label)}</b></button>${chip(b.state)}</div>
    <p class="help">${esc(b.source)}${b.reason ? "　" + esc(b.reason) : ""}</p>
    ${b.issue && issueMap.has(b.issue) ? `<div class="evidenceVolume">关联工单 ${issueID(b.issue)}　${issueMap.get(b.issue).state === "已销号" ? "历史估算体积" : "估算体积"} <b>${volumeText(issueMap.get(b.issue))}</b></div>` : ""}
    <div class="between"><span class="row"><button data-r="${b.id}">复核</button><button data-d="${b.id}">修框</button>
    ${b.issue ? `<button data-p="${b.id}">射线投影</button>` : ""}</span></div></div>`,
      )
      .join("") || no("暂无标注，可运行固废检测或手工标注")
  }</div>
  <div class="groupIndex"><div class="between"><b>本批类别索引</b><small>按标注框计数</small></div>
    <div class="byType">${index.map(({ name, boxes }, i) => `<button data-bytype="${i}" title="${esc(name)} · ${boxes.length ? "跳转至下一条同类标注" : "本批无标注"}" ${boxes.length ? "" : "disabled"}><span>${keyFor(name)}</span><b>${boxes.length}</b></button>`).join("")}</div>
  </div>
    <div class="dl between"><a class="link" href="/api/m/${mid}/yolo.zip" download title="导出本批有效标注及来源清单">${ic("file-down")} YOLO 标签</a><a class="link" href="${pic(im.id, 0)}&mark=true" download="marked_${im.id}.jpg">${ic("download")} 下载标注图</a></div>`
      : no("请导入照片")
  }</section></div>`;
  showPhoto();
  on("#nextPending", nextPending);
  clickable("data-bytype", (i) => {
    const items = index[+i].boxes;
    const item = items[(items.findIndex((b) => b.id === bid) + 1) % items.length];
    if (item.image !== imgid) showImage(item.image);
    selectBox(item.id);
  });
  clickable("data-pick", (k, e) => {
    if (!e.target.closest("[data-r],[data-d],[data-p]")) selectBox(k);
  });

  clickable("data-r", (k) => reviewMenu(D.boxes.find((t) => t.id == k)));
  clickable("data-d", (k) => drawBox(D.boxes.find((t) => t.id == k)));
  clickable("data-p", async (k) => {
    const b = D.boxes.find((t) => t.id == k);
    const obj =
      task().assets.models.find((n) => n === model && /\.(obj|ply)$/i.test(n)) ||
      task().assets.models.find((n) => /\.(obj|ply)$/i.test(n));
    if (!obj || !task().assets.at.includes("AT/cameras.json"))
      throw Error("需 OBJ / PLY 网格和 AT/cameras.json，请查阅数据说明");
    iid = b.issue;
    if (issue().mid !== mid) throw Error("请在初查任务中投影");
    const result = await api("/api/box/" + k + "/project?model=" + encodeURIComponent(obj));
    model = obj;
    page = 0;
    render();
    placePoint(result.xyz, "射线候选复核");
    $("#msg").textContent =
      "有效射线 " +
      result.hits.length +
      " 条，最大偏离 " +
      result.max_spread +
      " 个模型单位。请核对其他视角。";
  });
}

function detectMenu() {
  if (job) throw Error("请等待当前识别任务完成");
  const n = photos().length;
  dialog(
    "固废检测",
    `
    <label>检测方式<select id="mode">
    <option value="qwen">YOLO 格式标注 · 云端检测（默认）</option>
    <option value="yolo" ${meta.yolo ? "" : "disabled"}>本地 YOLO 推理${meta.yolo ? "" : meta.yolo_weights ? " · 缺少 ultralytics" : " · 缺少 best.pt"}</option>
    <option value="color">本地色斑筛查</option></select></label>
    <p id="engine"></p>
    <label>检测范围<select id="scope"><option value="one">当前影像</option><option value="all">本批次全部 ${n} 张</option></select></label>
    <div id="cloudInfo">
      <label class="check"><input type="checkbox" id="tiled">使用 1024 像素重叠切片检测小目标</label>
      <p class="help" id="price"></p>
      <label class="check"><input type="checkbox" id="allow">我已核实影像上传权限，同意将所选影像发送至配置的千问服务并承担调用费用。</label>
    </div>
    <div id="modeHelp" class="notice"></div>
    <div class="help">可在「影像识别」下载本批 YOLO 标签，含类别表、归一化坐标及来源清单。</div>`,
    "开始检测",
    async () => {
      const ids = val("#scope") === "all" ? photos().map((i) => i.id) : [imgid];
      const mode = val("#mode");
      const r = await api("/api/m/" + mid + "/detect", {
        mode,
        images: ids,
        tiled: mode === "qwen" && $("#tiled").checked,
        allow: mode === "qwen" && $("#allow").checked,
      });
      raw = false;
      job = { id: r.id, mid, state: "排队", info: "", total: ids.length, done: 0 };
      poll();
    },
  );
  $("#mode").value = meta.default_mode;
  const advice = () => {
    const mode = val("#mode"),
      cloud = mode === "qwen";
    $("#cloudInfo").hidden = !cloud || !meta.qwen;
    $("#engine").textContent = cloud
      ? "推理模型　通义千问 · " + meta.model
      : mode === "yolo"
        ? "推理模型　本地 YOLO · weights/best.pt"
        : "筛查算法　本地 OpenCV 色彩阈值";
    const count = (n) => Math.ceil(Math.max(n - 1024, 0) / 819) + 1;
    const list = val("#scope") === "all" ? photos() : [photo()];
    const times = list.reduce((s, i) => s + ($("#tiled").checked ? count(i.w) * count(i.h) : 1), 0);
    $("#price").textContent = `预计最多请求 ${times} 次，不含失败重试。已有缓存的图像将跳过调用。`;
    $("#modeHelp").textContent = cloud
      ? meta.qwen
        ? "云端检测会移除 EXIF，照片画面仍会发送至云端。请先确认画面中无敏感信息。"
        : "尚未配置千问密钥。在 .env 中设置 DASHSCOPE_API_KEY 并重启，或切换至本地方式。"
      : mode === "yolo"
        ? "仅使用来源可信的本地权重，影像在本机处理。"
        : "色斑筛查只提示高饱和区域，无法判定垃圾类别，请人工复核。";
    $("#modal .df .primary").disabled = cloud && (!meta.qwen || !$("#allow").checked);
  };
  for (const id of ["#mode", "#scope", "#tiled", "#allow"])
    $(id).onchange = () => {
      if (id !== "#allow") $("#allow").checked = false;
      advice();
    };
  advice();
}

function showJob() {
  if ($("#job"))
    $("#job").innerHTML = job
      ? `<div class="notice">影像分析　${job.done}/${job.total}　${esc(job.state)}　${esc(job.info)}</div>`
      : "";
}
async function poll() {
  try {
    job = await api("/api/job/" + job.id);
    showJob();
    if (["排队", "运行中"].includes(job.state)) {
      setTimeout(poll, 800);
      return;
    }
    const r = job;
    job = null;
    if (mid === r.mid) await load(mid, true);
    showJob();
    toast(r.info, 6500);
  } catch (e) {
    job = null;
    showJob();
    error(e);
  }
}
function drawBox(existing) {
  const im = photo();
  let box = null,
    start = null;
  dialog(
    existing ? "拖动重画检测框" : "拖动圈出疑似固废",
    `<div class="drawArea" style="${existing ? styleFor(existing.label) : ""}"><img draggable="false" src="${pic(imgid)}"><div id="rect"></div></div>
 <p class="help">按住鼠标左键或触屏拖动，松开生成选区，可反复重画。</p>`,
    "下一步",
    () => {
      if (!box) throw Error("请先框出目标");
      reviewMenu(existing, box);
      return false;
    },
    true,
  );
  const d = $(".drawArea");
  const xy = (e) => {
    const r = d.getBoundingClientRect();
    return [
      Math.min(1, Math.max(0, (e.clientX - r.x) / r.width)),
      Math.min(1, Math.max(0, (e.clientY - r.y) / r.height)),
    ];
  };
  d.onpointerdown = (e) => {
    start = xy(e);
    d.setPointerCapture(e.pointerId);
  };
  d.onpointermove = (e) => {
    if (!start) return;
    let [a, b] = start,
      [x, y] = xy(e);
    let l = Math.min(a, x),
      t = Math.min(b, y),
      w = Math.abs(a - x),
      h = Math.abs(b - y);
    $("#rect").style.cssText =
      `display:block;left:${l * 100}%;top:${t * 100}%;width:${w * 100}%;height:${h * 100}%`;
    box = w * h > 0.000001 ? [l * im.w, t * im.h, (l + w) * im.w, (t + h) * im.h].map(Math.round) : null;
  };
  d.onpointerup = (e) => {
    d.onpointermove(e);
    start = null;
  };
}
function reviewMenu(b, rectangle) {
  const options = openIssues()
    .map((s) => opt(s.id, issueID(s.id) + " " + s.label, b?.issue))
    .join("");
  const coords = rectangle || b?.bbox;
  dialog(
    "人工复核",
    `<p class="help">原图像素　${esc(coords.join(", "))}</p>
 <label>目标类别<input id="label" maxlength="60" list="categories" value="${esc(b?.label || "未知固废")}"></label>
 <datalist id="categories">${D.categories.map((n) => opt(n, n)).join("")}</datalist>
 <div class="choices">${D.categories.map((n, i) => `<button data-category="${i}" type="button">${keyFor(n)}</button>`).join("")}</div>
 <label>复核结论<select id="reviewAction"><option>确认</option><option>待查</option><option>排除</option></select></label>
 <label id="linkRow">同一堆体归入同一问题<select id="bind"><option value="">新建一个问题</option>${options}</select></label>
 ${field("依据或修订原因", "note", "", "如，另一视角确认与 W-001 相同")}
 <label class="check" id="goWorkRow"><input type="checkbox" id="goWork">保存后直接办理工单</label><p class="help">新建将单独计数。若将仅有一张证据的问题改绑或排除，原问题会保留撤回记录。</p>`,
    "保存复核",
    async () => {
      const req = {
        actor,
        label: val("#label"),
        note: val("#note"),
        action: val("#reviewAction"),
        link: val("#reviewAction") === "确认" ? +val("#bind") || null : null,
        bbox: coords,
      };
      if (!req.label) throw Error("需要填写类别");
      const r = await api(b ? "/api/box/" + b.id : "/api/img/" + imgid + "/box", req);
      iid = r.issue || 0;
      bid = r.box;
      raw = false;
      const follow = r.issue && $("#goWork").checked;
      await load(mid, true);
      if (follow) {
        history(r.issue, "复核已保存。");
        return false;
      }
      toast(r.issue ? `复核已保存，已关联工单 ${issueID(r.issue)}` : "复核已保存");
    },
  );
  const sync = () =>
    $$("[data-category]").forEach((el) =>
      el.setAttribute("aria-pressed", D.categories[el.dataset.category] === val("#label")),
    );
  clickable("data-category", (i) => {
    $("#label").value = D.categories[+i];
    sync();
  });
  $("#label").oninput = sync;
  sync();
  $("#reviewAction").onchange = () => {
    $("#goWorkRow").hidden = $("#linkRow").hidden = val("#reviewAction") !== "确认";
  };
}
function archive() {
  const p = D.pit;
  $("#content").innerHTML =
    `<div class="layout archive"><section class="card"><div class="ch"><h3>天坑主档</h3>${btn("editPit", "pencil-line", "编辑")}</div>
 <div class="pad"><h2>${esc(p.title)}</h2><p>${esc(p.id)}　${esc(p.region || "区域待补充")}</p><p>管护单位　${esc(p.owner || "未填写")}</p>
 <p class="help">${esc(p.note)}</p></div><div class="ch"><h3>巡检批次</h3>${btn("newBatch", "plus", "新建")}</div>
 ${D.history
   .map(
     (
       h,
     ) => `<button class="archiveRow ${h.id === mid ? "sel" : ""}" data-m="${h.id}"><b>${esc(h.batch)}</b>
 ${esc(h.meta.note || "巡检记录")} <small>${D.images.filter((i) => i.mid === h.id && i.active).length} 张影像 ${h.active ? "" : "· 已移出"}</small></button>`,
   )
   .join("")}</section>
 <section class="card"><div class="ch"><h3>成果核查</h3>${btn("details", "folder-open", "目录说明")}</div><div class="pad">${fileList()}</div></section></div>
 <section class="card"><div class="ch"><h3>全坑问题与历史档案</h3></div>${issueTable(D.issues)}</section>`;
  bindIssues();
  clickable("data-m", (i) => load(i));
  on("#newBatch", () => newBatch(true));
  on("#details", manage);
  on("#editPit", () =>
    dialog("编辑主档", pitFields(p), "保存", async () => {
      await api("/api/pit/" + p.id, pitValues(), "PUT");
      await load(mid, true);
    }),
  );
}
function fileList() {
  const a = task().assets;
  return (
    `<code>data/${esc(D.pit.id)}/${esc(task().batch)}/</code><p class="help">${esc(task().meta.note)}　${esc(task().meta.device)}　${esc(task().meta.crs)}</p>` +
    [
      ["原始影像", photos().map((i) => i.path)],
      ["三维模型", a.models],
      ["地理图层", a.maps],
      ["几何数据", a.geometry],
      ["相机与空三", a.at],
    ]
      .map(
        ([k, v]) =>
          `<details><summary>${k}　${v.length} 个</summary><p>${esc(v.join(" / "))}</p></details>`,
      )
      .join("") +
    task()
      .warnings.map((t) => `<p class="notice">${esc(t)}</p>`)
      .join("")
  );
}

function orderContext() {
  return {
    D,
    mid,
    esc,
    ic,
    issueID,
    chip,
    keyFor,
    opt,
    clickable,
    $,
    $$,
    no,
    open: history,
    val,
    btn,
    field,
    pic,
    where,
    actor,
    on,
    dialog,
    api,
    toast,
    reload: async () => {
      await load(mid, true);
      return D;
    },
    go: async (s, related) => {
      modal.close();
      page = 0;
      await load(s.mid);
      const current = related.find((b) => photos().some((i) => i.id === b.image));
      if (current) {
        imgid = current.image;
        bid = current.id;
      }
      iid = s.id;
      raw = false;
      if (s.point) model = s.point.model;
      render();
    },
  };
}
function orders() {
  mountOrders(orderContext());
}
function history(id, notice = "") {
  openOrder(orderContext(), id, notice);
}
function stats() {
  const count = (k) =>
    activeIssues().reduce((d, s) => {
      const a = s[k];
      d.set(a, (d.get(a) || 0) + 1);
      return d;
    }, new Map());
  const bars = (title, map) =>
    `<section class="card"><div class="ch"><h3>${title}</h3></div><div class="pad">${[...map.entries()].map(([k, n]) => `<div class="bar"><span>${esc(k)}</span><div><i style="${title === "全坑固废类别" ? `background:${D.swatches[k].color};` : ""}width:${(100 * n) / Math.max(...map.values(), 1)}%"></i></div><b>${n} 处</b></div>`).join("") || no("暂无确认记录")}</div></section>`;
  $("#content").innerHTML =
    volumeSummary(D.issues) +
    `<div class="layout equal">${bars("全坑固废类别", count("label"))}${bars("处置进度", count("stage"))}</div>
 <section class="card"><div class="ch"><h3>按首次发现批次统计</h3></div><div class="scroll"><table><thead><tr><th>批次</th><th>估算体积</th><th>已估量 / 新增问题</th><th>影像数</th><th>待复核框</th></tr></thead><tbody>
 ${D.history
   .map((h) => {
     const imgs = D.images.filter((i) => i.active && i.mid === h.id),
       cases = activeIssues().filter((s) => s.mid === h.id),
       vol = volumeTotals(cases);
     return `<tr><td>${esc(h.batch)}</td><td class="volumeCell">${vol.text}</td><td>${vol.valid} / ${cases.length}</td><td>${imgs.length}</td><td>${D.boxes.filter((b) => b.state === "待复核" && imgs.some((i) => i.id === b.image)).length}</td></tr>`;
   })
   .join("")}</tbody></table></div>
 <div class="pad help">本页以唯一问题编号计数。历史已估量包含已销号问题，不代表当前残留量。未估量不计入体积合计。</div></section>`;
}
function pitFields(p = {}) {
  return (
    field("天坑名称", "title", p.title) +
    field("所在区域", "region", p.region) +
    field("管护单位", "owner", p.owner) +
    field("备注与授权范围", "note", p.note)
  );
}
function pitValues() {
  return { title: val("#title"), region: val("#region"), owner: val("#owner"), note: val("#note") };
}
function newBatch(existing = false) {
  const date = new Date();
  const today = new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  dialog(
    existing ? "新增巡检批次" : "新建天坑档案",
    field("天坑编号", "pid", existing ? D.pit.id : "", "如 TK-002") +
      field("巡检批次（使用可排序的日期编号）", "date", today) +
      (existing ? "" : pitFields()) +
      field("巡检说明", "mn", "", "如坑底复查") +
      '<p class="help">将自动建立 images、models、kml、geometry 和 AT 目录。DEMO 是独立教学样区。</p>',
    "建立目录",
    async () => {
      if (!existing && meta.pits.some((p) => p.id.toLowerCase() === val("#pid").toLowerCase()))
        throw Error("该编号已存在，请到一坑一档新增批次");
      const r = await api("/api/new", {
        pit: val("#pid"),
        batch: val("#date"),
        ...(existing ? { title: D.pit.title } : pitValues()),
        mission_note: val("#mn"),
      });
      page = 0;
      await load(r.id);
      manage();
      return false;
    },
  );
  if (existing) $("#pid").disabled = true;
}
function manage() {
  dialog(
    "数据管理",
    `<div class="row wrap">${btn("scan", "refresh-cw", "扫描 data 目录", "primary")}${btn("newPit", "plus", "新建天坑")}${D && D.pit.id !== "DEMO" ? btn("newMission", "calendar-days", "新增批次") : ""}</div>
 <p class="help">进入项目的 data 文件夹，按天坑编号和巡检批次存放原始数据。大文件直接复制，完成后重新扫描。请保留原始文件，不要覆盖历史批次。</p>
 <code>data/TK-001/2026-01-01/</code>
 <ul><li>images　无人机 JPG、PNG、WebP 或 TIFF</li><li>models　完整 3D Tiles 目录，或 OBJ 和纹理、PLY、GLB</li>
 <li>geometry　surface.csv / .las 等当期表面，base.csv 为可选底面</li><li>kml　KML、KMZ 作业区或航线</li><li>AT　空三文件及标准化 cameras.json</li></ul>
 ${
   D
     ? `<hr><h3>当前任务</h3>${fileList()}<p>向上述批次补充照片或 KML，已有同名文件将跳过。</p>
 <input id="up" type="file" multiple accept=".jpg,.jpeg,.tif,.tiff,.png,.webp,.kml,.kmz">
 <p>${btn("upload", "upload", "上传到当前批次")}</p>`
     : ""
 }`,
  );
  on("#newPit", () => newBatch());
  on("#newMission", () => newBatch(true));
  on("#scan", async () => {
    $("#scan").disabled = true;
    $("#scan").textContent = "正在扫描…";
    try {
      const r = await api("/api/scan", {});
      let m = r.pits.find((p) => p.id !== "DEMO" && p.missions.some((m) => m.active));
      await load((!D || D.pit.id === "DEMO") && m ? defaultMid(m) : mid);
      modal.close();
      toast("目录已更新");
    } finally {
      if ($("#scan")) $("#scan").disabled = false;
    }
  });
  on("#upload", async () => {
    const files = [...$("#up").files];
    if (!files.length) throw Error("请选择影像或边界文件");
    let form = new FormData();
    files.forEach((f) => form.append("files", f));
    let r = await api("/api/m/" + mid + "/upload", form);
    await load(mid, true);
    modal.close();
    toast("已保存 " + r.saved.length + " 个文件，跳过 " + r.skipped.length + " 个");
  });
}
function exportMenu() {
  dialog(
    "导出档案",
    `<p>${esc(D.pit.title)}　包含全部巡检批次及历史处置记录。</p>
 ${[
   ["pdf", "file-text", "PDF 巡护报告", "含初查与复查图"],
   ["xlsx", "file-spreadsheet", "Excel 台账", "主档、问题、观测、工单及修订"],
   ["json", "file-json", "JSON 数据", "结构化记录与文件索引"],
 ]
   .map(
     ([ext, icon, t, sub]) =>
       `<a class="export" href="/api/m/${mid}/export/${ext}" download>${ic(icon)}<b>${t}</b><small>${sub}</small>${ic("download")}</a>`,
   )
   .join("")}
 <p class="help">以上全坑档案同时保存至 outputs。文件可能包括真实坐标与敏感影像，请按授权使用。</p>
 <a class="export" href="/api/m/${mid}/yolo.zip" download>${ic("file-down")}<b>本批 YOLO 标签</b><small>${esc(task().batch)} · 含待复核框、类别表及来源清单</small>${ic("download")}</a>`,
  );
}
load(localStorage.mid);
