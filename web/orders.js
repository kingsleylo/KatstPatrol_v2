import { volumeSummary, volumeText, volumeTotals, volumeDetails } from "./volume.js";
// 所有可办动作由后端给出。页面只负责收集当前动作需要的表单字段。
const labels = {
  派单: "派单",
  改派: "调整派单",
  提交处置: "提交处置",
  补拍: "要求补拍",
  补交影像: "补交影像",
  通过: "复查销号",
  退回: "退回整改",
  更名: "修订类别",
  派单飞手: "派单飞手",
  改派飞手: "改派飞手",
  飞手接单: "飞手接单",
  飞手拒单: "飞手拒单",
  撤回指派: "撤回指派",
  飞手撤回提交: "飞手撤回提交",
  工单重开: "工单重开",
  删除协同工单: "删除协同工单",
};
const stages = ["全部", "待派单", "待处置", "待整改", "待复查", "待补拍", "已销号", "已撤回"];
const prefs = { pit: null, search: "", tab: "全部", scope: "all", late: false };
const activePilotOrderStatuses = ["PENDING_DISPATCH", "ASSIGNED", "IN_PROGRESS", "REJECTED"];
function canDispatchPilot(s) {
  if (["已销号", "已撤回"].includes(s.state) || ["已销号", "已撤回"].includes(s.stage)) return false;
  const order = s.pilot_order;
  if (order) return activePilotOrderStatuses.includes(order.status);
  return ["待派单", "待处置", "待整改"].includes(s.stage);
}
function pilotCell(s, esc) {
  const order = s.pilot_order;
  if (!order) return `<small class="pilotState muted">未派单飞手</small>`;
  if (!order.pilot_name) return `<small class="pilotState muted">未派单 · ${esc(order.status_label)}</small>`;
  return `<b>${esc(order.pilot_name)}</b><small class="pilotState">${esc(order.status_label)}</small>`;
}
function dateAfter(days = 0) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return [
    d.getFullYear(),
    String(d.getMonth() + 1).padStart(2, "0"),
    String(d.getDate()).padStart(2, "0"),
  ].join("-");
}
function overdue(s) {
  return ["待处置", "待整改"].includes(s.stage) && s.due && s.due < dateAfter();
}
export const nextAction = (s) => {
  const order = s.pilot_order;
  if (order && order.pilot_id) {
    if (order.status === "PENDING_REVIEW") return "复查销号";
    if (order.status === "CLOSED") return "查看记录";
    return "查看协同进度";
  }
  return labels[s.actions[0]] || "查看记录";
};
function logsMarkup(list, { esc, issueID, no, pic, D }) {
  return (
    list
      .map((l) => {
        const image = D.images.find((i) => i.id === l.extra.image && i.active);
        const ownerInfo = l.extra.owner ? [l.extra.owner, l.extra.due].filter(Boolean).join(" · ") : "";
        const pilotInfo = l.extra.pilot_name
          ? `指派 ${l.extra.pilot_name}${
              l.extra.from_pilot_name && l.extra.from_pilot_name !== l.extra.pilot_name
                ? `（由 ${l.extra.from_pilot_name} 改派）`
                : ""
            }${l.extra.order_code ? ` · ${l.extra.order_code}` : ""}`
          : "";
        const info = l.extra.pilot_name
          ? [pilotInfo, ownerInfo].filter(Boolean).join(" · ")
          : l.op === "更名"
            ? l.extra.label
            : ownerInfo;
        return `<div class="log"><small>${esc(l.at.slice(0, 16).replace("T", " "))}</small><b>${issueID(l.issue)}　${esc(labels[l.op] || l.op)}</b><span>${esc(l.actor)}</span><span>${esc(info)} ${esc(l.note)}</span>
 ${image ? `<a class="link" target="_blank" rel="noopener" href="${pic(image.id, 0)}">查看原图</a>` : ""}</div>`;
      })
      .join("") || no("暂无操作")
  );
}
function confirmDeleteIssue(ctx, sid) {
  const { D, dialog, api, reload, toast, esc, issueID, ic } = ctx;
  const s = D.issues.find((x) => x.id === sid);
  if (!s) {
    toast("处置工单不存在或已删除，正在刷新", 3600);
    reload();
    return;
  }
  const linked = s.pilot_order
    ? `该工单关联协同工单 ${s.pilot_order.code}，删除时会一并删除其派单、提交记录和现场照片。`
    : "该工单当前没有关联协同工单。";
  const boxCount = D.boxes.filter((b) => b.issue === sid).length;
  const boxNote = boxCount ? `涉及的 ${boxCount} 个影像标注框会回到「待复核」，可重新核实建单。` : "";
  dialog(
    "删除处置工单",
    `<p>确认删除 <b>${esc(issueID(s.id))}</b>（${esc(s.label || "疑似固废")}）吗？</p>
 <p>删除后该工单的办理记录和证据关联将永久移除，<b>不可恢复</b>。${esc(linked)}${esc(boxNote)}</p>`,
    "确认删除",
    async () => {
      const res = await api("/api/issue/" + s.id, null, "DELETE");
      await reload();
      toast(res.message || `已删除处置工单 ${issueID(s.id)}`, 4200);
      return true;
    },
  );
}
export function mountOrders(ctx) {
  const { D, mid, esc, ic, issueID, chip, keyFor, opt, clickable, $, no, open } = ctx;
  if (prefs.pit !== D.pit.id)
    Object.assign(prefs, { pit: D.pit.id, tab: "全部", search: "", scope: "all", late: false });
  const batches = new Map(D.history.map((h) => [h.id, h.batch]));
  $("#content").innerHTML =
    volumeSummary(D.issues) +
    `<section class="card ledger"><div class="ch">
 <h3>${ic("clipboard-check")}处置工单</h3>
 <div class="row wrap">
 <input type="search" id="orderSearch" aria-label="搜索工单" placeholder="编号、类别、责任单位或飞手" value="${esc(prefs.search)}">
 <select id="orderScope" aria-label="工单范围">${opt("all", "全坑工单", prefs.scope)}${opt("current", "本批初查", prefs.scope)}</select>
 </div></div>
 <div id="orderTabs"></div><div id="orders"></div>
 <div class="ledgerFoot between"><span id="orderTotal"></span><span>已逾期工单优先排列</span></div></section>
 <section class="card"><div class="ch"><h3>${ic("clock-3")}全坑办理记录 <small>最近 12 条</small></h3></div><div class="orderEvents">${logsMarkup(D.logs.slice(0, 12), ctx)}</div></section>`;
  function update() {
    prefs.search = $("#orderSearch").value;
    prefs.scope = $("#orderScope").value;
    const q = prefs.search.trim().toLowerCase();
    const items = D.issues.filter(
      (s) =>
        (prefs.scope === "all" || s.mid === mid) &&
        [issueID(s.id), s.label, s.owner, s.pilot_order?.pilot_name, s.pilot_order?.code]
          .join(" ")
          .toLowerCase()
          .includes(q),
    );
    const matches = (s, t) => t === "全部" || s.stage === t;
    $("#orderTabs").innerHTML =
      `<div class="stageTabs">${stages.map((t) => `<button data-stage="${t}" aria-pressed="${prefs.tab === t && !prefs.late}">${t} <b>${items.filter((s) => matches(s, t)).length}</b></button>`).join("")}</div>
   <button id="lateOnly" aria-pressed="${prefs.late}">${ic("clock-3")} 已逾期 ${items.filter(overdue).length}</button>`;
    clickable("data-stage", (t) => {
      prefs.tab = t;
      prefs.late = false;
      update();
    });
    $("#lateOnly").onclick = () => {
      prefs.late = !prefs.late;
      prefs.tab = "全部";
      update();
    };
    const rows = items.filter((s) => (prefs.late ? overdue(s) : matches(s, prefs.tab)));
    const rank = (s) => (overdue(s) ? 0 : !s.actions.length ? 3 : s.stage === "待派单" ? 1 : 2);
    rows.sort((a, b) => rank(a) - rank(b) || (a.due || "").localeCompare(b.due || "") || b.id - a.id);
    const totals = volumeTotals(rows);
    $("#orderTotal").textContent =
      `共 ${rows.length} 条　筛选结果估算体积 ${totals.text}（已估 ${totals.valid} 处，不含撤回）`;
    $("#orders").innerHTML = rows.length
      ? `<div class="scroll"><table><thead><tr>
   <th>工单编号</th><th>固废类别</th><th>估算体积</th><th>初查批次</th><th>责任单位</th><th>飞手 / 协同状态</th><th>处置期限</th><th>办理阶段</th><th>最近更新</th><th>下一步</th></tr></thead>
   <tbody>${rows
     .map(
       (s) => `<tr data-issue="${s.id}">
   <td><b>${issueID(s.id)}</b></td><td>${keyFor(s.label)}</td><td class="volumeCell">${volumeText(s)}</td><td>${esc(batches.get(s.mid))}</td>
   <td>${esc(s.owner || "—")}</td><td>${pilotCell(s, esc)}</td><td class="${overdue(s) ? "overdue" : ""}">${esc(s.due || "—")} ${overdue(s) ? "· 逾期" : ""}</td>
   <td>${chip(s.stage)}</td><td>${esc(s.updated.slice(0, 16).replace("T", " "))}</td>
   <td class="orderActions"><button type="button" data-history="${s.id}" class="textBtn">${nextAction(s)} ${ic("chevron-right")}</button>${
     canDispatchPilot(s)
       ? `<button type="button" data-dispatch="${s.id}" class="textBtn pilotBtn">${ic("send-horizontal")}${s.pilot_order?.pilot_id ? "改派飞手" : "派单飞手"}</button>`
       : ""
   }<button type="button" data-delete="${s.id}" class="textBtn orderDeleteBtn" title="删除处置工单" aria-label="删除处置工单 ${issueID(s.id)}">${ic("trash-2")}删除</button></td></tr>`,
     )
     .join("")}</tbody></table></div>`
      : no(items.length ? "没有符合条件的工单" : "暂无匹配工单。确认影像中的新问题后会自动建单。");
    clickable("data-issue", (v) => open(+v));
    clickable("data-dispatch", (v, e) => {
      e?.stopPropagation();
      open(+v);
      setTimeout(() => {
        const sel = $("#dispatchPilot");
        if (sel) {
          sel.scrollIntoView({ block: "center", behavior: "smooth" });
          sel.focus({ preventScroll: true });
        }
      }, 80);
    });
    clickable("data-delete", (v, e) => {
      e?.stopPropagation();
      confirmDeleteIssue(ctx, +v);
    });
  }
  $("#orderSearch").oninput = update;
  $("#orderScope").onchange = update;
  update();
}
function progress(stage) {
  const i = { 待派单: 0, 待处置: 1, 待整改: 1, 待复查: 2, 待补拍: 2, 已销号: 3 }[stage];
  if (i == null) return "";
  return `<ol class="steps">${["派单", stage === "待整改" ? "整改" : "处置", stage === "待补拍" ? "补拍" : "复查", "销号"].map((name, k) => `<li class="${k < i ? "complete" : k === i ? "here" : ""}"><b>${k + 1}</b>${name}</li>`).join("")}</ol>`;
}
const promptFor = {
  派单: ["派单说明（选填）", "填写清理范围、作业要求等"],
  改派: ["调整说明（选填）", "说明变更原因"],
  更名: ["修订说明（选填）", "说明修订依据"],
  提交处置: ["处置结果或凭证编号", "记录清理情况、去向或凭证编号"],
  通过: ["复查结论", "说明点位对比和清理情况"],
  退回: ["退回原因", "指出未完成事项及整改要求"],
  补拍: ["补拍要求", "说明需要补拍的位置、角度或范围"],
  补交影像: ["补拍说明（选填）", "填写补拍位置或说明"],
};
export function openOrder(ctx, id, notice = "") {
  const {
    D,
    $,
    $$,
    val,
    issueID,
    esc,
    ic,
    btn,
    field,
    opt,
    pic,
    chip,
    where,
    actor,
    clickable,
    on,
    dialog,
    api,
    reload,
    open,
    go,
  } = ctx;
  const s = D.issues.find((x) => x.id === id),
    first = D.history.find((m) => m.id === s.mid);
  const logs = D.logs.filter((l) => l.issue === id),
    last = logs.find((l) => ["补交影像", "通过", "退回", "补拍", "提交处置"].includes(l.op));
  const initial = D.boxes.filter((b) => b.issue === id);
  const indexed = new Map(D.images.map((i) => [i.id, i]));
  const images = [...new Set(initial.map((b) => b.image))].map((k) => indexed.get(k)).filter(Boolean);
  const existing = images
    .filter((i) => i.active)
    .sort((a, b) => Number(b.mid === s.mid) - Number(a.mid === s.mid));
  const banned = new Set(images.map((i) => i.sha));
  for (const e of logs)
    if (["补拍", "退回"].includes(e.op) && e.extra.image) banned.add(indexed.get(e.extra.image)?.sha);
  const done = logs.find((l) => l.op === "通过");
  const reviewing = ["待复查", "待补拍"].includes(s.stage);
  const writable = s.actions.length > 0;
  const pilotOrder = s.pilot_order || null;
  const pilotLocked = !!(pilotOrder && pilotOrder.pilot_id);
  const collabSubmission = pilotOrder?.latest_submission || null;
  const collabEvidence = collabSubmission?.evidence || [];
  const showCollabReview = !!(pilotLocked && pilotOrder.status === "PENDING_REVIEW" && writable);
  const canDispatch = canDispatchPilot(s);
  const pilots = Array.isArray(D.pilots) ? D.pilots : [];
  const showLegacyForm = writable && !pilotLocked;
  const currentPilotId = pilotOrder?.pilot_id || 0;
  const availablePilots = pilots.filter((p) => p.id != currentPilotId);
  const dispatchableIssues = D.issues.filter(canDispatchPilot);
  const categoryCounts = new Map();
  for (const item of dispatchableIssues) {
    const cat = item.label || "未分类";
    categoryCounts.set(cat, (categoryCounts.get(cat) || 0) + 1);
  }
  const scopeOptions = [
    { scope: "single", category: "", label: `仅当前区域（${issueID(s.id)} · ${s.label || "未分类"}）` },
    ...Array.from(categoryCounts.entries()).map(([cat, count]) => ({
      scope: "category",
      category: cat,
      label: `单个类别：${cat}（${count} 处）`,
    })),
    { scope: "all", category: "", label: `所有垃圾识别区域（${dispatchableIssues.length} 处）` },
  ];
  const pilotOptions = availablePilots.length
    ? availablePilots
        .map(
          (p) =>
            `<option value="${p.id}">${esc(p.display_name)}（${esc(p.username)}${
              p.online ? " · 在线" : " · 离线"
            }${p.active_count ? ` · 在办 ${p.active_count}` : ""}）</option>`,
        )
        .join("")
    : `<option value="" disabled>${pilotLocked ? "暂无其他可改派飞手" : "暂无可用飞手"}</option>`;
  const pilotPanel =
    pilotOrder || canDispatch
      ? `<div class="pilotPanel" id="pilotPanel">
 <div class="pilotPanelHd"><h4>${ic("send-horizontal")}派单飞手 <small>${
   pilotOrder
     ? `协同工单 ${esc(pilotOrder.code)} · ${esc(pilotOrder.status_label)}`
     : "派单后自动生成协同工单，飞手端实时收到任务提醒"
 }</small></h4>${
   pilotOrder?.pilot_name
     ? `<span class="pilotBadge">${ic("user-round")}${esc(pilotOrder.pilot_name)} · ${esc(pilotOrder.status_label)}</span>`
     : `<span class="pilotBadge off">${ic("user-round")}暂未派单飞手</span>`
 }</div>
 ${
   canDispatch
     ? `<div class="pilotForm">
 <label>派单范围<select id="dispatchScope" aria-label="派单范围">${scopeOptions
   .map((opt, idx) => `<option value="${idx}">${esc(opt.label)}</option>`)
   .join("")}</select></label>
 <label>选择飞手<select id="dispatchPilot"><option value="">${pilotLocked ? "改派给其他飞手…" : "请选择飞手"}</option>${pilotOptions}</select></label>
 <label>派单说明（选填）<input id="dispatchNote" maxlength="300" placeholder="${
   pilotLocked ? "改派原因（默认：处置工单改派）" : "清理范围、到场时间或注意事项"
 }"></label>
 <button type="button" class="primary" id="dispatchPilotBtn" ${availablePilots.length ? "" : "disabled"}>${ic("send-horizontal")}${
   pilotLocked ? "改派飞手" : "派单飞手"
 }</button>
 </div>`
     : ""
 }
 ${
   pilotLocked
     ? `<p class="pilotHint">${ic("info")}<span>${
         pilotOrder.status === "CLOSED"
           ? "该工单已由飞手完成清理，管理员复核通过并销号。"
           : pilotOrder.status === "PENDING_REVIEW"
             ? "该工单已进入飞手协同流程（待复核）。请在下方对照初查与飞手清理照片后直接「复查销号」或「退回整改」，操作会同步协同工单。"
             : `该工单已进入飞手协同流程（${esc(pilotOrder.status_label)}）。飞手接单、上传清理照片和提交复核请在协同工作台完成，管理员复核销号可在此或协同工作台办理。`
       }</span></p>`
     : ""
 }
 </div>`
      : "";
  let op = s.actions[0],
    uploading = false;
  const tip = logs.find((l) => l.op === "提交处置");
  const lastPhoto = last?.extra.image || "";
  const candidates = (data) =>
    data.images.filter((i) => i.active && i.batch > first.batch && !banned.has(i.sha));
  const proofLink = (i) =>
    `<a class="proofView" href="${pic(i.id, 0)}" target="_blank" rel="noopener" title="打开原图"><img src="${pic(i.id, 750)}" alt="${esc(i.path)}"></a>`;
  const collabProofMarkup = (evidence) =>
    `<div class="collabEvidence">${evidence
      .map(
        (e) =>
          `<a class="proofView" href="${esc(e.url)}" target="_blank" rel="noopener" title="打开清理后原图"><img src="${esc(e.url)}" alt="${esc(e.original_name || "清理后照片")}"></a>`,
      )
      .join("")}</div>`;
  const extra = showCollabReview
    ? `<div class="proof collabReview">
 <h4>飞手清理回传${collabSubmission ? ` <small>第 ${collabSubmission.attempt_no} 次提交 · ${esc(String(collabSubmission.submitted_at || "").slice(0, 16).replace("T", " "))}</small>` : ""}</h4>
 ${collabSubmission?.note ? `<p class="notice">飞手说明　${esc(collabSubmission.note)}</p>` : ""}
 ${collabEvidence.length ? collabProofMarkup(collabEvidence) : `<p class="help">本次提交没有可用的清理后照片，不能直接销号，请退回整改。</p>`}
 <label class="notes"><span>复查结论（确认销号时选填，退回整改时必填）</span><textarea id="collabReviewNote" maxlength="600" rows="2" placeholder="说明前后对比情况，或填写退回整改要求"></textarea></label>
 <label class="check"><input type="checkbox" id="collabConfirmed">已对照初查图与飞手清理照片，确认原点位清晰可见且清理完成，同意销号</label>
 <div class="row collabReviewActions"><button type="button" id="collabReject">退回整改</button><button type="button" class="primary" id="collabApprove">确认销号</button></div>
 <div class="form-error" id="collabReviewMsg" hidden></div>
</div>`
    : reviewing || done
      ? `<div class="proof">
 <h4>复查影像</h4>
 ${
   done
     ? collabEvidence.length
       ? collabProofMarkup(collabEvidence) +
         "<small>" +
         esc((collabSubmission?.submitted_at || "").slice(0, 16).replace("T", " ")) +
         "</small>"
       : indexed.get(lastPhoto)?.active
         ? proofLink(indexed.get(lastPhoto)) +
           "<small>" +
           esc(indexed.get(lastPhoto).batch + " / " + indexed.get(lastPhoto).path) +
           "</small>"
         : "原图已移出，详见办理记录"
     : `<select aria-label="选择复查照片" id="afterImage"></select><div id="after"></div>
 <details id="uploadPanel"><summary>上传复查照片</summary>
 <label>复查批次<input id="evidenceBatch" maxlength="64" value="${dateAfter()}" placeholder="晚于初查的批次编号"></label>
 <input type="file" aria-label="复查照片" id="evidenceFile" accept=".jpg,.jpeg,.png,.webp,.tif,.tiff">
 <p class="help">上传后将照片存入本坑相应批次。新批次会自动建立，关闭工单仍保留已上传照片。</p>
 ${btn("uploadProof", "upload", "上传并选用")}</details>`
 }</div>`
      : "";
  dialog(
    issueID(s.id) + "　" + s.label,
    `
 ${notice ? `<div class="saved" role="status">${ic("check")}${esc(notice)}</div>` : ""}
 <div class="between summaryLine"><span>${chip(s.stage)}　${esc(D.pit.title)}　·　初查 ${esc(first.batch)}</span>
 <span>${esc(s.owner || "尚未派单")}　${s.due ? "期限 " + esc(s.due) : ""}${
   pilotOrder?.pilot_name ? `　当前飞手 ${esc(pilotOrder.pilot_name)}（${esc(pilotOrder.status_label)}）` : ""
 }　<button type="button" class="textBtn orderDeleteBtn" id="deleteIssueBtn" title="删除处置工单">${ic("trash-2")}删除工单</button></span></div>
 ${progress(s.stage)}
 ${volumeDetails(s, esc)}
 ${s.instruction ? `<p class="notice">${s.stage === "待整改" ? "整改要求" : "补拍要求"}　${esc(s.instruction)}</p>` : ""}
 ${reviewing && tip ? `<p class="lastResult">处置记录　${esc(tip.note)}</p>` : ""}
 <div class="caseBody">
 ${pilotPanel}
 <div class="proof"><h4>初查及关联证据 <small>${images.length} 张</small></h4>
 ${reviewing ? `<select id="selectBefore" aria-label="选择初查证据">${existing.map((i, k) => opt(k, i.batch + " / " + i.path)).join("") || "<option>原图已移出</option>"}</select>` : ""}
 <div class="beforeTarget"></div>
 <div class="thumbs" ${reviewing ? "hidden" : ""}>${existing.map((i, j) => `<button type="button" data-evid="${j}" aria-label="查看证据 ${j + 1}"><img src="${pic(i.id, 300)}&mark=true" alt="${esc(i.path)}"></button>`).join("")}</div>
 <small>${esc(where(s))}</small>
 ${btn("gotoIssue", "map-pin", "查看初查任务", "textBtn")}</div>
 ${extra}
 ${
   showLegacyForm
     ? `<div class="caseForm ${reviewing ? "reviewForm" : ""}">
 <div class="actionTabs">${s.actions.map((k) => `<button data-op="${k}" type="button">${labels[k]}</button>`).join("")}</div>
 <div id="assign"><label>责任单位<input id="owner" list="units" value="${esc(s.owner || D.pit.owner)}" maxlength="100" placeholder="输入或选择责任单位"></label>
 <datalist id="units">${[...new Set(D.issues.map((t) => t.owner).concat(D.pit.owner))]
   .filter(Boolean)
   .map((n) => opt(n, n))
   .join("")}</datalist>
 <label>处置期限<input type="date" id="due" value="${esc(s.due)}"></label>
 <div class="row quickDays">${[3, 7, 14].map((n) => `<button type="button" data-days="${n}">${n} 天后</button>`).join("")}</div></div>
 <div id="rename">${field("修订类别", "newLabel", s.label)}</div>
 <label class="notes"><span id="noteLabel"></span><textarea id="opNote" maxlength="800" rows="2"></textarea></label>
 <label class="check" id="visibleRow"><input type="checkbox" id="visible">已对照两期影像，确认原点位清晰可见且清理完成，同意销号</label>
 </div>`
     : ""
 }
 </div>
 <details class="audit" ${showLegacyForm ? "" : "open"}><summary>办理记录（${logs.length}）</summary>${logsMarkup(logs, ctx)}</details>`,
    showLegacyForm ? nextAction(s) : "",
    showLegacyForm
      ? async () => {
          if (uploading) throw Error("请等待照片上传完成");
          const request = { op, actor: val("#caseActor"), revision: s.revision, note: val("#opNote") };
          if (!request.actor) throw Error("请填写操作人");
          if (["派单", "改派"].includes(op))
            Object.assign(request, { owner: val("#owner"), due: val("#due") });
          if (op === "更名") request.label = val("#newLabel");
          if (reviewing) request.image = val("#afterImage");
          if (op === "通过") request.visible = $("#visible").checked;
          await api("/api/issue/" + id + "/state", request);
          await reload();
          open(
            id,
            {
              派单: "派单已登记。完成清理后可提交处置结果。",
              改派: "已更新派单信息。",
              更名: "已更新工单类别。",
              提交处置: "处置已提交，请核对复查影像。",
              通过: "复查通过，工单已销号。",
              退回: "已退回，整改完成后请重新提交。",
              补拍: "已登记补拍要求。",
              补交影像: "照片已提交，请复查。",
            }[op],
          );
          return false;
        }
      : null,
    true,
  );
  const modal = $("#modal");
  modal.classList.add("orderDialog");
  modal.classList.toggle("inspecting", reviewing);
  modal.scrollTop = 0;
  function before(j) {
    const i = existing[j];
    $(".beforeTarget").innerHTML = i
      ? `<a class="proofView" href="${pic(i.id, 0)}&mark=true" target="_blank" rel="noopener"><img id="before" alt="${esc(i.path)}" src="${pic(i.id, 750)}&mark=true"></a>`
      : "原始证据暂不可用";
    $$("[data-evid]").forEach((b) => b.classList.toggle("chosen", b.dataset.evid == j));
  }
  before(0);
  if ($("#selectBefore")) $("#selectBefore").onchange = (e) => before(Number(e.target.value));
  clickable("data-evid", (j) => before(+j));
  on("#gotoIssue", () => go(s, initial));
  const dispatchBtn = $("#dispatchPilotBtn");
  if (dispatchBtn) {
    const showErr = (err) => {
      const box = $("#msg");
      if (box) {
        box.textContent = err?.message || String(err);
        box.scrollIntoView({ block: "nearest" });
      }
    };
    const sendDispatch = async () => {
      const pilotId = Number(val("#dispatchPilot"));
      if (!pilotId) throw Error("请选择要派单的飞手");
      const chosenScope = scopeOptions[Number(val("#dispatchScope"))] || scopeOptions[0];
      const payload = { pilot_id: pilotId, note: val("#dispatchNote") };
      if (chosenScope.scope !== "single") {
        payload.scope = chosenScope.scope;
        if (chosenScope.scope === "category") payload.category = chosenScope.category;
      }
      dispatchBtn.disabled = true;
      try {
        const res = await api("/api/issue/" + id + "/pilot", payload);
        await reload();
        open(id, res.message || "已派单飞手");
      } catch (err) {
        showErr(err);
        dispatchBtn.disabled = false;
      }
    };
    dispatchBtn.onclick = () => {
      sendDispatch().catch(showErr);
    };
    const noteInput = $("#dispatchNote");
    if (noteInput)
      noteInput.onkeydown = (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          sendDispatch().catch(showErr);
        }
      };
  }
  if (showCollabReview) {
    const box = $("#collabReviewMsg");
    const showCollabErr = (text) => {
      if (!box) return;
      box.textContent = text || "";
      box.hidden = !text;
    };
    let busy = false;
    const approveBtn = $("#collabApprove"),
      rejectBtn = $("#collabReject");
    const submitReview = async (action) => {
      if (busy) return;
      const comment = val("#collabReviewNote");
      if (action === "REJECT" && !comment) {
        showCollabErr("请填写退回整改原因");
        return;
      }
      if (action === "APPROVE_CLOSE" && !$("#collabConfirmed").checked) {
        showCollabErr("请先勾选确认已对照清理前后照片并清理完成");
        return;
      }
      busy = true;
      if (approveBtn) approveBtn.disabled = true;
      if (rejectBtn) rejectBtn.disabled = true;
      showCollabErr("");
      try {
        const idem = `studio-${pilotOrder.id}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
        await api(`/api/collab/orders/${pilotOrder.id}/actions`, {
          action,
          expected_version: pilotOrder.version,
          idempotency_key: idem,
          payload: action === "APPROVE_CLOSE" ? { confirmed_clean: true, comment } : { comment },
        });
        await reload();
        open(
          id,
          action === "APPROVE_CLOSE"
            ? "复查通过，协同工单已销号，处置工单已同步为已销号。"
            : "已退回整改，飞手可在协同工作台补充照片后重新提交。",
        );
      } catch (err) {
        busy = false;
        if (approveBtn?.isConnected) approveBtn.disabled = false;
        if (rejectBtn?.isConnected) rejectBtn.disabled = false;
        showCollabErr(err?.message || String(err));
      }
    };
    if (approveBtn) approveBtn.onclick = () => submitReview("APPROVE_CLOSE");
    if (rejectBtn) rejectBtn.onclick = () => submitReview("REJECT");
  }
  const deleteIssueBtn = $("#deleteIssueBtn");
  if (deleteIssueBtn) deleteIssueBtn.onclick = () => confirmDeleteIssue(ctx, id);
  if (!showLegacyForm) return;
  $("#cancel").textContent = "关闭";
  $(".df").insertAdjacentHTML(
    "afterbegin",
    `<label>操作人<input id="caseActor" maxlength="50" value="${esc(actor)}"></label>`,
  );
  const drafts = {};
  function selectAction(action) {
    if (op !== action) {
      drafts[op] = val("#opNote");
      $("#opNote").value = drafts[action] || "";
      $("#visible").checked = false;
    }
    op = action;
    $("#msg").textContent = "";
    $$("[data-op]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.op === op));
    $("#assign").hidden = !["派单", "改派"].includes(op);
    $("#rename").hidden = op !== "更名";
    $("#visibleRow").hidden = op !== "通过";
    $("#noteLabel").textContent = promptFor[op][0];
    $("#opNote").placeholder = promptFor[op][1];
    $(".orderDialog .df .primary").textContent = op === "通过" ? "确认销号" : labels[op];
  }
  clickable("data-op", selectAction);
  clickable("data-days", (d) => {
    $("#due").value = dateAfter(+d);
  });
  selectAction(op);
  if (!reviewing) return;
  let available = [];
  function refreshPhoto() {
    $("#visible").checked = false;
    const i = available.find((a) => a.id === val("#afterImage"));
    $("#after").innerHTML = i
      ? proofLink(i)
      : `<p class="help">${available.length ? "选择一张后续批次影像与初查图对照。" : "暂无可用的后续影像，可直接上传或登记补拍要求。"}</p>`;
  }
  function populate(data, selected) {
    available = candidates(data);
    $("#afterImage").innerHTML =
      '<option value="">选择后续批次照片</option>' +
      available.map((i) => opt(i.id, i.batch + " / " + i.path, selected)).join("");
    $("#uploadPanel").open = !available.length;
    refreshPhoto();
  }
  populate(D, last?.op === "补交影像" ? lastPhoto : "");
  $("#afterImage").onchange = refreshPhoto;
  on("#uploadProof", async () => {
    const file = $("#evidenceFile").files[0],
      batch = val("#evidenceBatch");
    if (!file || !batch) throw Error("请填写批次并选择照片");
    const form = new FormData();
    form.append("file", file);
    const button = $("#uploadProof"),
      save = $(".orderDialog .df .primary");
    button.disabled = save.disabled = uploading = true;
    try {
      const r = await api("/api/issue/" + id + "/evidence?batch=" + encodeURIComponent(batch), form);
      const fresh = await reload();
      if (!button.isConnected || !modal.open) return;
      populate(fresh, r.image);
      $("#msg").textContent = "";
      $("#afterImage").focus();
    } finally {
      button.disabled = save.disabled = uploading = false;
    }
  });
}
