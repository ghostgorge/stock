// 三张主要图表的配置
import { css, pct, chg, num, money, axisMoney } from "./core.js";
import { base, esc } from "./ui.js";

export const MA = { 20: "--s1", 60: "--s2", 250: "--s7" };

/** K 线 + 均线 + 成交额，右侧筹码分布与 K 线共用同一价格刻度。 */
export function kline(d) {
  const b = base(), up = css("--up"), down = css("--down"), surface = css("--surface"), c = d.chips;
  const rise = d.dates.map((_, i) => d.close[i] >= d.open[i]);
  let lo = Math.min(...d.low), hi = Math.max(...d.high);
  if (c) { lo = Math.min(lo, Math.max(c.low90, lo * 0.6)); hi = Math.max(hi, Math.min(c.high90, hi * 1.6)); }
  const pad = (hi - lo) * 0.04;
  lo = Math.max(0, lo - pad); hi += pad;
  const right = c ? "23%" : 58, price = d.close.at(-1);
  const y = { ...b.y, type: "value", min: lo, max: hi, position: "right" };
  const grids = [{ outerBoundsMode: "none", left: 8, right, top: 12, height: "68%" }, { outerBoundsMode: "none", left: 8, right, top: "78%", bottom: 24 }];
  const o = {
    axisPointer: { link: [{ xAxisIndex: [0, 1] }], lineStyle: { color: b.muted, type: "solid", width: 1 } },
    grid: grids,
    xAxis: [0, 1].map((i) => ({ ...b.x, type: "category", data: d.dates, gridIndex: i, axisLabel: { ...b.x.axisLabel, show: i === 1, alignMinLabel: "left" } })),
    yAxis: [{ ...y, axisLabel: { ...b.font, formatter: (v) => num(v, hi > 100 ? 0 : 2), showMinLabel: false, showMaxLabel: false } },
      { ...b.y, gridIndex: 1, position: "right", splitNumber: 2, axisLabel: { ...b.font, formatter: axisMoney, showMinLabel: false } }],
    tooltip: {
      ...b.tooltip, trigger: "axis",
      formatter(ps) {
        const p = ps.find((x) => x.axisIndex < 2) || ps[0];
        if (!p || p.seriesName === "筹码") return "";
        const i = p.dataIndex;
        const row = (k, v) => `<div style="display:flex;justify-content:space-between;gap:20px"><span style="color:${b.muted}">${k}</span><span>${v}</span></div>`;
        return `<b>${d.dates[i]}</b>` + row("开", num(d.open[i])) + row("高", num(d.high[i])) + row("低", num(d.low[i])) + row("收", `${num(d.close[i])}（${chg(d.pct[i])}）`)
          + Object.keys(MA).map((n) => row(n + " 日线", num(d.ma[n][i]))).join("") + row("成交额", money(d.amount[i])) + row("换手", pct(d.turnover[i]));
      },
    },
    series: [
      { type: "candlestick", name: "K 线", data: d.dates.map((_, i) => [d.open[i], d.close[i], d.low[i], d.high[i]]), barMaxWidth: 14,
        itemStyle: { color: surface, borderColor: up, color0: down, borderColor0: down, borderWidth: 1.2 },
        markLine: { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: b.muted, type: "dashed", width: 1 }, data: [{ yAxis: price }] } },
      ...Object.entries(MA).map(([n, v]) => ({ type: "line", name: n + " 日线", data: d.ma[n], showSymbol: false, lineStyle: { width: 1.6, color: css(v) }, itemStyle: { color: css(v) }, emphasis: { disabled: true } })),
      { type: "bar", name: "成交额", xAxisIndex: 1, yAxisIndex: 1, data: d.amount.map((v, i) => ({ value: v, itemStyle: { color: rise[i] ? up : down, opacity: 0.6 } })), barMaxWidth: 14 },
    ],
  };
  if (c) {
    o.grid.push({ outerBoundsMode: "none", left: "82%", right: 10, top: 12, height: "68%" });
    o.xAxis.push({ type: "value", gridIndex: 2, show: false, min: 0, max: Math.max(...c.share) * 1.03, axisPointer: { show: false } });
    o.yAxis.push({ ...y, gridIndex: 2, axisLabel: { show: false }, splitLine: { show: false }, axisPointer: { show: false } });
    const win = css("--s4"), lose = b.muted;
    o.series.push({
      type: "custom", name: "筹码", xAxisIndex: 2, yAxisIndex: 2, clip: true, encode: { x: 1, y: 0 },
      data: c.price.map((p, i) => [p, c.share[i]]), tooltip: { trigger: "item" },
      renderItem(_, a) {
        const p = a.value(0), w = a.value(1), [x0, y0] = a.coord([0, p + c.step / 2]), [x1, y1] = a.coord([w, p - c.step / 2]);
        return { type: "rect", shape: { x: x0, y: y0 + 0.5, width: Math.max(0, x1 - x0), height: Math.max(1, y1 - y0 - 1), r: [0, 2, 2, 0] }, style: { fill: p <= price ? win : lose } };
      },
      markLine: { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: b.muted, type: "dashed", width: 1 }, data: [{ yAxis: price }] },
    });
  }
  return o;
}

/** 净值曲线。base 都从 1 开始。 */
export function equity(dates, lines) {
  const b = base();
  return {
    grid: { outerBoundsMode: "none", left: 8, right: 58, top: 14, bottom: 26 },
    xAxis: { ...b.x, type: "category", data: dates, boundaryGap: false, axisLabel: { ...b.x.axisLabel, alignMinLabel: "left", alignMaxLabel: "right" } },
    yAxis: { ...b.y, type: "value", scale: true, position: "right", axisLabel: { ...b.font, formatter: (v) => v.toFixed(1) } },
    tooltip: { ...b.tooltip, trigger: "axis", axisPointer: { lineStyle: { color: b.muted, type: "solid" } }, formatter: (ps) => `<b>${ps[0].axisValue}</b><br>` + ps.map((p) => `${p.marker}${esc(p.seriesName)} ${num(p.value)}（${chg(p.value - 1, 0)}）`).join("<br>") },
    series: lines.map((l) => ({ type: "line", name: l.name, data: l.data, showSymbol: false, lineStyle: { width: 2, color: css(l.color) }, itemStyle: { color: css(l.color) } })),
  };
}

/** 单系列柱状图，负值也用同一颜色，靠位置区分。 */
export function bars(labels, values, name, format, color = "--s1") {
  const b = base();
  return {
    grid: { outerBoundsMode: "none", left: 8, right: 64, top: 10, bottom: 24 },
    xAxis: { ...b.x, type: "category", data: labels, axisLine: { onZero: true, lineStyle: { color: b.line } }, axisLabel: { ...b.x.axisLabel } },
    yAxis: { ...b.y, type: "value", position: "right", splitNumber: 3, axisLabel: { ...b.font, formatter: format } },
    tooltip: { ...b.tooltip, trigger: "axis", axisPointer: { type: "none" }, formatter: (p) => `<b>${esc(p[0].axisValue)}</b><br>${esc(name)} ${format(p[0].value)}` },
    series: [{ type: "bar", name, data: values.map((v) => ({ value: v, itemStyle: { color: css(color), borderRadius: v >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4] } })), barMaxWidth: 26 }],
  };
}

export function grouped(labels, sets, format) {
  const b = base();
  return {
    grid: { outerBoundsMode: "none", left: 8, right: 56, top: 10, bottom: 24 },
    xAxis: { ...b.x, type: "category", data: labels },
    yAxis: { ...b.y, type: "value", position: "right", splitNumber: 4, axisLabel: { ...b.font, formatter: format } },
    tooltip: { ...b.tooltip, trigger: "axis", axisPointer: { type: "shadow", shadowStyle: { color: b.grid, opacity: 0.5 } }, formatter: (ps) => `<b>${esc(ps[0].axisValue)}</b><br>` + ps.map((p) => `${p.marker}${esc(p.seriesName)} ${format(p.value)}`).join("<br>") },
    series: sets.map((s) => ({ type: "bar", name: s.name, data: s.data.map((v) => ({ value: v, itemStyle: { borderRadius: v >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4] } })), itemStyle: { color: css(s.color) }, barMaxWidth: 22, barGap: "12%" })),
  };
}
