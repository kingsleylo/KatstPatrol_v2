// 体积由 Python 几何估量产生。只按已建档的问题计数，不按照片、标注框或工单事件累加。
export const measured = (s) => Number.isFinite(s?.volume?.volume);
export function volumeText(s) {
  if (measured(s)) return s.volume.volume + " m³";
  return s?.volume ? "无法估量" : "未估量";
}
export function areaText(s) {
  return Number.isFinite(s?.volume?.area) ? s.volume.area + " m²" : "—";
}

export function volumeTotals(issues) {
  const active = [...new Map(issues.filter((s) => s.state !== "已撤回").map((s) => [s.id, s])).values()];
  const ok = active.filter(measured);
  const amount = Number(ok.reduce((sum, s) => sum + s.volume.volume, 0).toFixed(4));
  return { count: active.length, valid: ok.length, text: ok.length ? amount + " m³" : "—" };
}

export function volumeSummary(issues) {
  const all = volumeTotals(issues);
  const working = volumeTotals(issues.filter((s) => s.state !== "已销号"));
  return `<div class="metrics quantities" aria-label="全坑固废体积汇总">
    <div class="caseCounts"><span>全坑问题 <strong>${all.count}</strong> 处</span><span>在办 <strong>${working.count}</strong> 处</span><span>已销号 <strong>${all.count - working.count}</strong> 处</span></div>
    <span class="sumOpen" title="仅汇总未销号且有有效估量的问题，不代表实际剩余体积">在办问题估算体积 <strong>${working.text}</strong> <small>已估 ${working.valid}/${working.count} 处</small></span>
    <span class="sumAll" title="按问题编号汇总，含已销号记录，不含已撤回和未估量记录">历史估算体积 <strong>${all.text}</strong> <small>已估 ${all.valid}/${all.count} 处，含已销号</small></span>
  </div>`;
}

export function volumeDetails(s, esc) {
  const v = s.volume;
  const caption = s.state === "已销号" || s.state === "已撤回" ? "历史估算体积" : "估算体积";
  const facts = [["投影面积", areaText(s)]];
  if (v?.method) facts.push(["估量方法", v.method]);
  if (Number.isFinite(v?.coverage)) facts.push(["有效覆盖率", (v.coverage * 100).toFixed(1) + "%"]);
  if (v?.range?.length === 2 && v.range.every(Number.isFinite))
    facts.push(["敏感性范围", v.range.join(" – ") + " m³"]);
  return `<section class="volumeDetails" aria-label="固废体积信息">
    <div><span>${caption} <b>${volumeText(s)}</b></span>${facts.map(([title, value]) => `<span>${title} <b>${esc(value)}</b></span>`).join("")}</div>
    ${v?.reason ? `<small>${esc(v.reason)}</small>` : ""}
  </section>`;
}
