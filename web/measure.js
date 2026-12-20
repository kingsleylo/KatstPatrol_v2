import { volumeDetails } from "./volume.js";
// XY plan view for delineating a footprint. The server always computes on full data.
export function measureDialog({ s, m, api, dialog, actor, load, on, esc, btn, opt, toast }) {
  const files = m.assets.geometry,
    prior = s.volume || {};
  let polygon = (prior.polygon || []).map((pt) => [...pt]),
    pointData,
    draw,
    convert,
    version = 0,
    valid = null;
  const $ = (q) => document.querySelector(q);
  const opts = (picked) => files.map((f) => opt(f, f, picked)).join("");
  const surface = prior.surface || files.find((f) => /surface/i.test(f)) || files[0];
  const base = prior.base ?? files.find((f) => /base/i.test(f) && f !== surface);
  dialog(
    "堆积体积估算　" + s.label,
    `
 ${s.volume ? `<div class="previousEstimate">上次保存的估量结果</div>${volumeDetails(s, esc)}` : ""}
 <div class="grid2"><label>当期表面<select id="surface">${opts(surface)}</select></label>
 <label>底面<select id="base"><option value="">周边裸地拟合</option>${opts(base)}</select></label>
 <label>网格步长（米）<input type="number" id="step" min=".001" step="any" value="${prior.grid || 0.1}"></label>
 <label>高程容差（米）<input type="number" id="noise" min=".001" step="any" value="${prior.noise || 0.05}"></label></div>
 <p class="help">俯视图，向右为 X 正向，向上为 Y 正向。依次单击圈选堆体，自动闭合。仅适用于底面可信、连续且无悬挑的区域。</p>
 <canvas id="plan" width="960" height="418"></canvas><div class="between"><small id="hint">正在加载点云…</small>
 <div class="row">${btn("back", "undo", "撤销")}${btn("clear", "rotate-ccw", "清空")}</div></div>
 <details><summary>查看或输入精确 XY 顶点</summary><textarea id="xy" rows="3"></textarea>${btn("apply", "check", "应用顶点")}</details>
 <label class="check"><input id="cert" type="checkbox">已确认 XY 和高程单位均为米，坐标与底面已对齐，选区符合估量条件</label>
 <div class="row">${btn("calc", "ruler", "试算", "primary")}<span id="result" class="help"></span></div>`,
    "保存本次结果",
    async () => {
      if (!valid || JSON.stringify(payload()) !== valid) throw Error("请先按当前参数试算");
      await api("/api/issue/" + s.id + "/measure", { ...payload(), save: true });
      await load();
      toast("已保存估量记录");
    },
    true,
  );
  const canvas = $("#plan"),
    ctx = canvas.getContext("2d");
  function payload() {
    return {
      actor,
      polygon,
      surface: $("#surface").value,
      base: $("#base").value,
      step: +$("#step").value,
      noise: +$("#noise").value,
      certified: $("#cert").checked,
    };
  }
  function update() {
    valid = null;
    $("#result").textContent = "";
    $("#msg").textContent = "";
    $("#xy").value = JSON.stringify(polygon);
    if (draw) draw();
  }
  async function fetchPoints() {
    const key = ++version;
    draw = null;
    convert = null;
    ctx.clearRect(0, 0, 960, 418);
    $("#hint").textContent = "正在加载…";
    pointData = await api("/api/m/" + m.id + "/points?path=" + encodeURIComponent($("#surface").value));
    if (key !== version || !canvas.isConnected) return;
    const { origin, low, high, n, xyz } = pointData;
    const scale = Math.min(
      896 / Math.max(1e-6, high[0] - low[0]),
      370 / Math.max(1e-6, high[1] - low[1]),
    );
    const screen = ([x, y]) => [480 + (x - origin[0]) * scale, 209 - (y - origin[1]) * scale];
    convert = (x, y) =>
      [origin[0] + (x - 480) / scale, origin[1] + (209 - y) / scale].map((v) => +v.toFixed(5));
    const size = Math.min(17, Math.max(2, Math.sqrt(340000 / xyz.length) * 1.25));
    ctx.fillStyle = "#e8f1ed";
    ctx.fillRect(0, 0, 960, 418);
    for (const [x, y, z] of xyz) {
      const ratio = (origin[2] + z - low[2]) / Math.max(0.0001, high[2] - low[2]);
      ctx.fillStyle = "hsl(" + (178 - ratio * 145) + ",52%," + (37 + 17 * ratio) + "%)";
      ctx.fillRect(480 + x * scale - size / 2, 209 - y * scale - size / 2, size, size);
    }
    const img = ctx.getImageData(0, 0, 960, 418);
    draw = () => {
      ctx.putImageData(img, 0, 0);
      ctx.beginPath();
      polygon.forEach((p, i) => {
        let [x, y] = screen(p);
        i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      });
      ctx.closePath();
      ctx.fillStyle = "rgba(255,248,210,.28)";
      ctx.fill();
      ctx.lineWidth = 4;
      ctx.strokeStyle = "#feeee4";
      ctx.stroke();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#932d18";
      ctx.stroke();
      for (const p of polygon) {
        const [x, y] = screen(p);
        ctx.beginPath();
        ctx.arc(x, y, 5, 0, 7);
        ctx.fillStyle = "#fff";
        ctx.fill();
        ctx.stroke();
      }
      $("#hint").textContent =
        n +
        " 点 · " +
        polygon.length +
        " 个顶点 · 高程 " +
        low[2].toFixed(2) +
        " 至 " +
        high[2].toFixed(2) +
        " m";
    };
    update();
  }
  canvas.onclick = (e) => {
    if (!convert) return;
    const r = canvas.getBoundingClientRect();
    polygon = [
      ...polygon,
      convert((960 * (e.clientX - r.left)) / r.width, (418 * (e.clientY - r.top)) / r.height),
    ];
    update();
  };
  $("#surface").onchange = () => {
    polygon = [];
    fetchPoints();
  };
  on("#back", () => {
    polygon = polygon.slice(0, -1);
    update();
  });
  on("#clear", () => {
    polygon = [];
    update();
  });
  on("#apply", () => {
    const a = JSON.parse($("#xy").value);
    if (
      !Array.isArray(a) ||
      !a.every((t) => Array.isArray(t) && t.length === 2 && t.every(Number.isFinite))
    )
      throw Error("格式为 [[x,y],[x,y],…]");
    polygon = a;
    update();
  });
  on("#calc", async () => {
    $("#msg").textContent = "";
    const req = payload();
    valid = null;
    const v = await api("/api/issue/" + s.id + "/measure", req);
    valid = JSON.stringify(req);
    $("#result").textContent =
      v.volume == null
        ? "无法估算 · " + v.reason
        : "面积 " +
          v.area +
          " m²，估量 " +
          v.volume +
          " m³，覆盖 " +
          (v.coverage * 100).toFixed(1) +
          "%，敏感性范围 " +
          v.range.join(" — ") +
          " m³";
  });
  fetchPoints();
}
