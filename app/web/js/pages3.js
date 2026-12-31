// 推演复盘：拖动 K 线看“当时的预期”和“后来的实际”，以及按规则买卖的模拟账户
import { store, api, attempt, useLoad, go, fmt, css, num, chg, pct } from "./core.js";
import { base, esc } from "./ui.js";
import { equity, grouped } from "./charts.js";

const PARAMS = [["vol5_60", "5/60 日放量", (x) => num(x) + " 倍"], ["turnover20", "20 日换手率", (x) => pct(x)], ["winner", "获利筹码", (x) => pct(x, 0)], ["cost_dist", "比平均成本", (x) => chg(x)],
  ["high250", "离一年最高", (x) => chg(x)], ["low250", "离一年最低", (x) => chg(x)], ["vol", "年化波动率", (x) => pct(x, 0)]];
const axis = (b, dates) => ({ ...b.x, type: "category", data: dates, axisLabel: { ...b.x.axisLabel, alignMinLabel: "left" } });
const candle = (solid) => ({ color: solid ? css("--up") : css("--surface"), borderColor: css("--up"), color0: css("--down"), borderColor0: css("--down"), borderWidth: 1.2 });

/** 推演图：竖线左边是当时看得到的 K 线，右边是预期（中线和范围）与后来的真实 K 线。 */
function fan(d, i, show) {
  const b = base(), at = d.bars.dates.indexOf(d.days[i]), from = Math.max(0, at - 79), n = 20;
  const seen = d.bars.dates.slice(from, at + 1), later = d.bars.dates.slice(at + 1, at + 1 + n);
  const dates = [...seen, ...later, ...Array.from({ length: n - later.length }, (_, k) => `之后第 ${later.length + k + 1} 天`)];
  const row = (k) => [d.bars.open[k], d.bars.close[k], d.bars.low[k], d.bars.high[k]], none = ["-", "-", "-", "-"];
  const pad = Array(seen.length - 1).fill(null), px = d.price[i], line = (v) => [...pad, px, ...v];
  const past = [...seen.map((_, k) => row(from + k)), ...Array(n).fill(none)];
  const real = [...seen.map(() => none), ...later.map((_, k) => (show ? row(at + 1 + k) : none)), ...Array(n - later.length).fill(none)];
  const blue = css("--s1"), low = line(d.low[i]), high = line(d.high[i]), mid = line(d.mid[i]);
  return {
    grid: { outerBoundsMode: "none", left: 8, right: 60, top: 14, bottom: 26 },
    xAxis: axis(b, dates), yAxis: { ...b.y, type: "value", scale: true, position: "right", axisLabel: { ...b.font, formatter: (v) => num(v, px > 100 ? 0 : 2) } },
    tooltip: { ...b.tooltip, trigger: "axis", axisPointer: { lineStyle: { color: b.muted, type: "solid" } }, formatter(ps) {
      const k = ps[0].dataIndex, j = from + k, f = k - seen.length + 1;
      let t = `<b>${esc(dates[k])}</b>`;
      if (j < d.bars.dates.length && (f <= 0 || show)) t += `<br>收盘 ${num(d.bars.close[j])}`;
      if (f > 0) t += `<br>预期 ${num(mid[k])}（${chg(mid[k] / px - 1)}）<br>范围 ${num(low[k])}–${num(high[k])}` + (show && j < d.bars.dates.length ? `<br>实际 ${chg(d.bars.close[j] / px - 1)}` : "");
      return t;
    } },
    series: [
      { type: "line", name: "下沿", data: low, stack: "band", stackStrategy: "all", showSymbol: false, lineStyle: { width: 0 }, silent: true },
      { type: "line", name: "范围", data: high.map((v, k) => (v === null ? null : v - low[k])), stack: "band", stackStrategy: "all", showSymbol: false, lineStyle: { width: 0 }, areaStyle: { color: blue, opacity: 0.16 }, silent: true },
      { type: "candlestick", name: "当时看到的", data: past, itemStyle: candle(false), barMaxWidth: 12, markLine: { silent: true, symbol: "none", label: { show: true, formatter: "推演日", color: b.muted, position: "insideEndTop" }, lineStyle: { color: b.muted, type: "dashed", width: 1 }, data: [{ xAxis: d.days[i] }] } },
      { type: "candlestick", name: "后来的实际", data: real, itemStyle: { ...candle(true), opacity: 0.75 }, barMaxWidth: 12 },
      { type: "line", name: "预期", data: mid, showSymbol: false, lineStyle: { width: 2, color: blue }, itemStyle: { color: blue } },
    ],
  };
}

/** 每天推演的 20 日涨跌和实际涨跌。 */
function track(d, i) {
  const b = base(), s = (name, data, color) => ({ type: "line", name, data, showSymbol: false, lineStyle: { width: 2, color: css(color) }, itemStyle: { color: css(color) } });
  const o = {
    grid: { outerBoundsMode: "none", left: 8, right: 56, top: 14, bottom: 24 }, xAxis: { ...axis(b, d.days), boundaryGap: false, axisLine: { onZero: true, lineStyle: { color: b.line } } },
    yAxis: { ...b.y, type: "value", position: "right", splitNumber: 4, axisLabel: { ...b.font, formatter: (v) => chg(v, 0) } },
    tooltip: { ...b.tooltip, trigger: "axis", axisPointer: { lineStyle: { color: b.muted, type: "solid" } }, formatter: (ps) => `<b>${ps[0].axisValue} 推演</b><br>` + ps.map((p) => `${p.marker}${p.seriesName} ${chg(p.value)}`).join("<br>") },
    series: [s("实际", d.actual, "--s2"), s("预期", d.expect, "--s1")],
  };
  o.series[0].markLine = { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: b.muted, type: "dashed", width: 1 }, data: [{ xAxis: d.days[i] }] };
  return o;
}

const Projection = {
  setup() {
    const code = Vue.ref(store.arg?.code || "sh000300"), days = Vue.ref(250), i = Vue.ref(0), show = Vue.ref(true), playing = Vue.ref(false);
    const q = Vue.ref(""), list = Vue.ref([]);
    const s = useLoad(() => api(`project/${code.value}?days=${days.value}`), [code, days]), a = useLoad(() => api("accuracy"));
    Vue.watch(() => s.data, (d) => { if (d) i.value = Math.max(0, d.days.length - 21); });
    let timer, wait;
    const stop = () => { clearInterval(timer); playing.value = false; };
    const play = () => {
      if (playing.value) return stop();
      if (i.value >= s.data.days.length - 1) i.value = 0;
      playing.value = true;
      timer = setInterval(() => (i.value >= s.data.days.length - 1 ? stop() : i.value++), 180);
    };
    Vue.onBeforeUnmount(stop);
    Vue.watch(code, stop);
    Vue.watch(q, () => {
      clearTimeout(wait);
      const t = q.value.trim();
      if (!t) { list.value = []; return; }
      wait = setTimeout(async () => { const d = await attempt(() => api("search?q=" + encodeURIComponent(t))); if (d && t === q.value.trim()) list.value = d.slice(0, 8); }, 150);
    });
    const choose = (x) => { if (x) { code.value = x.code; q.value = ""; list.value = []; } };
    const verdict = Vue.computed(() => {
      const d = s.data, k = i.value;
      if (!d || d.actual[k] === null) return "";
      const lo = d.low[k][19] / d.price[k] - 1, hi = d.high[k][19] / d.price[k] - 1;
      return d.actual[k] < lo ? "跌破范围" : d.actual[k] > hi ? "涨出范围" : "在范围内";
    });
    const skill = (x) => 1 - x.error / x.still;
    const group = () => grouped(a.data.score.groups.预期.map((_, k) => (k === 0 ? "最低一成" : k === 9 ? "最高一成" : k + 1)), [{ name: "预期（2019–2025）", data: a.data.score.groups.预期, color: "--s1" }, { name: "实际（2026）", data: a.data.score.groups.实际, color: "--s2" }], (v) => chg(v, 1));
    return { s, a, code, days, i, show, playing, play, stop, q, list, choose, verdict, skill, PARAMS, chart: () => fan(s.data, i.value, show.value), line: () => track(s.data, i.value), group, go, ...fmt };
  },
  template: `<div class="card"><div class="head"><seg v-model="code" :options="[['sh000300', '沪深300'], ['sh000001', '上证指数'], ['sz399006', '创业板指']]"/>
      <div class="search"><input type="search" v-model="q" placeholder="换一只股票" aria-label="选择要推演的股票" @keydown.enter="choose(list[0])"><div class="drop" v-if="list.length"><button v-for="x in list" :key="x.code" @mousedown.prevent="choose(x)"><span>{{ x.name }}</span><span class="muted num">{{ x.code.slice(2) }}</span></button></div></div>
      <seg v-model="days" :options="[[250, '近 1 年'], [500, '近 2 年']]"/><span class="gap"></span><label class="small"><input type="checkbox" v-model="show"> 显示后来的实际走势</label></div>
    <p class="muted" v-if="s.loading && code.startsWith('sh000') === false && code !== 'sz399006'">正在推演。第一次用要先整理全市场的历史走势，约 1–2 分钟，以后几秒钟。</p>
    <load :s="s" v-slot="{ d }"><div class="head" style="margin-top:6px"><h2>{{ d.name }}</h2><span class="muted">站在 <b class="num" style="color:var(--ink)">{{ d.days[i] }}</b> 收盘后，往后推演 20 个交易日</span><span class="gap"></span><div class="legend"><span><i style="background:var(--s1)"></i>预期走势</span><span><i class="box" style="background:var(--s1);opacity:.25"></i>八成可能的范围</span><span>实心 K 线为后来的实际</span></div></div>
      <chart :make="chart" :dep="[d, i, show]" :height="380" :label="d.name + ' 推演图'"/>
      <div class="slide"><button class="btn" @click="play">{{ playing ? '暂停' : '▶ 播放' }}</button><button class="btn sm" :disabled="!i" @click="stop(); i--">前一天</button><input type="range" min="0" :max="d.days.length - 1" v-model.number="i" @pointerdown="stop" aria-label="推演日期" :aria-valuetext="d.days[i]"><button class="btn sm" :disabled="i >= d.days.length - 1" @click="stop(); i++">后一天</button></div>
      <div class="kvs" style="margin-top:12px"><div class="kv"><span>预期 20 日涨跌</span><b :class="tone(d.expect[i])">{{ chg(d.expect[i]) }}</b></div><div class="kv"><span>可能的范围</span><b>{{ chg(d.low[i][19] / d.price[i] - 1, 0) }} ~ {{ chg(d.high[i][19] / d.price[i] - 1, 0) }}</b></div><div class="kv"><span>相似时刻后来上涨的比例</span><b>{{ pct(d.up[i], 0) }}</b></div>
        <template v-if="show"><div class="kv"><span>实际 20 日涨跌</span><b :class="tone(d.actual[i])">{{ d.actual[i] === null ? '还没走完' : chg(d.actual[i]) }}</b></div><div class="kv" v-if="d.actual[i] !== null"><span>差距</span><b>{{ num(Math.abs(d.actual[i] - d.expect[i]) * 100, 1) }} 个百分点</b></div><div class="kv" v-if="verdict"><span>结果</span><b>{{ verdict }}</b></div></template></div>
      <div class="cols" style="margin-top:14px"><div class="c5"><h3>当时用到的参数</h3><div class="tags" style="margin-top:6px"><template v-for="[k, name, f] in PARAMS" :key="k"><span class="tag" v-if="d.params[k]">{{ name }}　{{ f(d.params[k][i]) }}</span></template><span class="tag">近 60 日 K 线形状</span></div></div>
        <div class="c7"><h3>最像的几个历史时刻</h3><div class="tags" style="margin-top:6px"><span class="tag" v-for="x in d.like[i]" :key="x.code + x.day">{{ x.name }} {{ x.day }}，后来 20 日 {{ chg(x.later) }}</span></div><p class="muted small" style="margin-top:6px">共取 200 个，涨跌已按波动大小换算。</p></div></div></load></div>
  <div class="card" v-if="s.data"><div class="head"><h2>每天的预期和实际差多少</h2><div class="legend"><span><i style="background:var(--s1)"></i>预期 20 日涨跌</span><span><i style="background:var(--s2)"></i>实际 20 日涨跌</span></div></div><chart :make="line" :dep="[s.data, i]" :height="220" label="每天预期的和实际的 20 日涨跌"/>
    <p v-if="s.data.accuracy['20'].n">这段时间推演 {{ s.data.accuracy['20'].n }} 次：平均差 <b>{{ num(s.data.accuracy['20'].error * 100, 1) }}</b> 个百分点；如果每次都猜“不涨不跌”，平均差 <b>{{ num(s.data.accuracy['20'].still * 100, 1) }}</b>。实际落在范围内的占 <b>{{ pct(s.data.accuracy['20'].cover, 0) }}</b>（理想是 80%）。</p></div>
  <load :s="a" v-slot="{ d }"><div class="card"><h2>推演到底准不准：全市场检验</h2><div class="note" style="margin:8px 0"><b>结论：具体涨跌多少推不准，只有大致范围可以参考。</b>预期走势几乎是一条平线，是因为历史上相似的时刻后来有涨有跌，互相抵消。不要拿预期走势当买卖依据。</div>
      <div class="table-wrap"><table><thead><tr><th>推演 20 个交易日后</th><th class="r">次数</th><th class="r">平均误差</th><th class="r">猜不涨不跌的误差</th><th class="r">改善</th><th class="r">涨跌猜对</th><th class="r">一直猜多数方向</th><th class="r">落在八成范围</th></tr></thead><tbody><tr v-for="[k, name] in [['2019–2025', '全市场抽样 2019–2025'], ['2026', '全市场抽样 2026'], ['沪深300 2019–2025', '沪深300 2019–2025'], ['沪深300 2026', '沪深300 2026']]" :key="k"><td>{{ name }}</td><td class="r">{{ num(d[k]['20'].n, 0) }}</td><td class="r">{{ pct(d[k]['20'].error) }}</td><td class="r">{{ pct(d[k]['20'].still) }}</td><td class="r">{{ chg(skill(d[k]['20'])) }}</td><td class="r">{{ pct(d[k]['20'].direction) }}</td><td class="r">{{ pct(Math.max(d[k]['20'].rise, 1 - d[k]['20'].rise)) }}</td><td class="r">{{ pct(d[k]['20'].cover, 0) }}</td></tr></tbody></table></div></div>
    <div class="card" v-if="d.score"><div class="head"><h2>综合得分排名：预期和实际基本一致</h2><div class="legend"><span><i class="box" style="background:var(--s1)"></i>预期（2019–2025 逐年向前）</span><span><i class="box" style="background:var(--s2)"></i>实际（2026）</span></div></div><p class="muted small">按得分把股票分成十组，看每组 20 日收益比全市场平均高多少。</p><chart :make="group" :dep="d" :height="230" label="十组股票的预期和实际超额收益"/>
      <p>得分越高的后来越好，2026 年依旧成立。排序相关：回头拟合 {{ d.score.fit.toFixed(3) }}，逐年向前检验 {{ d.score.forward.toFixed(3) }}，2026 年实际 {{ d.score.real.toFixed(3) }}。实际没有比拟合差，说明没有明显的过度拟合。所以软件选股用的是<b>排名</b>，不是推演出来的价格。</p></div></load>`,
};

/** 日净值合成每周一根 K 线。 */
function weekly(d) {
  const out = [];
  let key, prev = 1;
  d.dates.forEach((x, i) => {
    const t = new Date(x + "T00:00:00Z"), w = Math.floor((t / 864e5 + 3) / 7), v = d.equity[i] * d.cash;
    if (w !== key) { out.push({ day: x, o: prev * d.cash, c: v, l: Math.min(prev * d.cash, v), h: Math.max(prev * d.cash, v) }); key = w; }
    const k = out.at(-1);
    Object.assign(k, { day: x, c: v, l: Math.min(k.l, v), h: Math.max(k.h, v) });
    prev = d.equity[i];
  });
  return out;
}
function account(d) {
  const b = base(), k = weekly(d);
  return {
    grid: { outerBoundsMode: "none", left: 8, right: 64, top: 14, bottom: 26 }, xAxis: axis(b, k.map((x) => x.day)),
    yAxis: { ...b.y, type: "value", scale: true, position: "right", axisLabel: { ...b.font, formatter: (v) => num(v / 1e4, 1) + " 万" } },
    tooltip: { ...b.tooltip, trigger: "axis", axisPointer: { lineStyle: { color: b.muted, type: "solid" } }, formatter: ([p]) => { const x = k[p.dataIndex]; return `<b>${x.day} 所在的一周</b><br>周初 ${num(x.o, 0)}<br>最高 ${num(x.h, 0)}<br>最低 ${num(x.l, 0)}<br>周末 ${num(x.c, 0)}（${chg(x.c / x.o - 1)}）`; } },
    series: [{ type: "candlestick", data: k.map((x) => [x.o, x.c, x.l, x.h]), itemStyle: candle(false), barMaxWidth: 12, markLine: { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: b.muted, type: "dashed", width: 1 }, data: [{ yAxis: d.cash }] } }],
  };
}
function trade(d, x) {
  const b = base(), mark = (day, text, color, v, up) => ({ coord: [day, v], value: text, symbol: "pin", symbolSize: 40, symbolRotate: up ? 180 : 0, itemStyle: { color: css(color) }, label: { color: "#fff", fontSize: 12, offset: up ? [0, 8] : [0, 0] } });
  const at = (day) => d.dates.indexOf(day);
  return {
    grid: { outerBoundsMode: "none", left: 8, right: 60, top: 40, bottom: 26 }, xAxis: axis(b, d.dates),
    yAxis: { ...b.y, type: "value", scale: true, position: "right", axisLabel: { ...b.font, formatter: (v) => num(v) }, boundaryGap: ["12%", "8%"] },
    tooltip: { ...b.tooltip, trigger: "axis", axisPointer: { lineStyle: { color: b.muted, type: "solid" } }, formatter: ([p]) => { const i = p.dataIndex; return `<b>${d.dates[i]}</b><br>开 ${num(d.open[i])}　收 ${num(d.close[i])}<br>高 ${num(d.high[i])}　低 ${num(d.low[i])}`; } },
    series: [{ type: "candlestick", data: d.dates.map((_, i) => [d.open[i], d.close[i], d.low[i], d.high[i]]), itemStyle: candle(false), barMaxWidth: 12,
      markPoint: { silent: true, data: [mark(x.buy, "买", "--s1", d.low[at(x.buy)], true), mark(x.sell, "卖", "--s7", d.high[at(x.sell)], false)] }, markArea: { silent: true, itemStyle: { color: css("--s1"), opacity: 0.06 }, data: [[{ xAxis: x.buy }, { xAxis: x.sell }]] } }],
  };
}

const Account = {
  components: {},
  setup() {
    const s = useLoad(() => api("replay")), on = Vue.ref(null), k = Vue.ref(null), view = Vue.ref("line");
    const open = async (x) => { on.value = x; k.value = null; const d = await attempt(() => api(`trade/${x.code}?buy=${x.buy}&sell=${x.sell}`)); if (on.value === x) k.value = d || null; };
    Vue.watch(() => s.data, (d) => d?.trades.length && open(d.trades[0]));
    const sum = Vue.computed(() => {
      const d = s.data;
      if (!d) return null;
      const t = d.trades, w = t.filter((x) => x.pnl > 0), l = t.filter((x) => x.pnl <= 0), add = (v) => v.reduce((a, x) => a + x.pnl, 0), avg = (v) => v.reduce((a, x) => a + x.ret, 0) / (v.length || 1);
      let top = 0, dd = 0;
      for (const v of d.equity) { top = Math.max(top, v); dd = Math.min(dd, v / top - 1); }
      return { n: t.length, w: w.length, l: l.length, won: add(w), lost: add(l), aw: avg(w), al: avg(l), end: d.equity.at(-1), dd, full: t.filter((x) => x.reason.startsWith("买入满")), early: t.filter((x) => x.reason.startsWith("得分")) };
    });
    const mean = (v) => v.reduce((a, x) => a + x.ret, 0) / (v.length || 1);
    const curve = () => (view.value === "week" ? account(s.data) : equity(s.data.dates, [{ name: "模拟账户", data: s.data.equity, color: "--s1" }, { name: "沪深300", data: s.data.hs300, color: "--s2" }, { name: "全市场等权", data: s.data.ew, color: "--s7" }]));
    return { s, on, k, open, sum, mean, view, curve, detail: () => trade(k.value, on.value), go, ...fmt };
  },
  template: `<p class="muted" v-if="s.loading && !s.data">正在按规则重演每一天的买卖，约 1 分钟。</p><load :s="s" v-slot="{ d }"><template v-if="sum">
    <div class="card"><div class="head"><h2>从 {{ d.start }} 起，{{ num(d.cash, 0) }} 元本金，完全照软件的规则买卖</h2></div><div class="kvs"><div class="kv"><span>到 {{ d.end }}</span><b>{{ num(d.cash * sum.end, 0) }} 元</b></div><div class="kv"><span>总收益</span><b :class="tone(sum.end - 1)">{{ chg(sum.end - 1) }}</b></div><div class="kv"><span>同期沪深300</span><b :class="tone(d.hs300.at(-1) - 1)">{{ chg(d.hs300.at(-1) - 1) }}</b></div><div class="kv"><span>最大回撤<tip k="最大回撤"/></span><b>{{ pct(-sum.dd) }}</b></div><div class="kv"><span>赚 / 亏</span><b>{{ sum.w }} 笔 / {{ sum.l }} 笔</b></div><div class="kv"><span>赚的合计</span><b class="up">{{ num(sum.won, 0) }}</b></div><div class="kv"><span>亏的合计</span><b class="down">{{ num(sum.lost, 0) }}</b></div><div class="kv"><span>平均赚 / 平均亏</span><b>{{ chg(sum.aw) }} / {{ chg(sum.al) }}</b></div></div>
      <p style="margin-top:8px">赢在哪：全市场平均 {{ chg(d.ew.at(-1) - 1) }} → 用同样的仓位买全市场 {{ chg(d.timing) }}（闸门减仓的作用）→ 换成软件选的股票 {{ chg(sum.end - 1) }}（选股的作用，已扣费用）。</p><p class="muted small" style="margin-top:4px">已扣佣金、印花税和滑点。这是“每次都照单全买”的一种走法；随机漏掉一部分候选股再模拟 8 遍，总收益在 {{ chg(d.low.at(-1) - 1) }} 到 {{ chg(d.high.at(-1) - 1) }} 之间，平均 {{ chg(d.mean.at(-1) - 1) }}。规则和权重只用 2025 年及以前的数据定出，2026 年起的行情没有参与。</p></div>
    <div class="card"><div class="head"><seg v-model="view" :options="[['line', '净值对比'], ['week', '账户周 K 线']]"/><div class="legend" v-if="view === 'line'"><span><i style="background:var(--s1)"></i>模拟账户</span><span><i style="background:var(--s2)"></i>沪深300</span><span><i style="background:var(--s7)"></i>全市场等权</span></div><span class="muted small" v-else>每根代表一周，虚线为本金</span></div><chart :make="curve" :dep="[d, view]" :height="300" label="模拟账户走势"/></div>
    <div class="card" v-if="d.open.length"><h2>现在持有</h2><div class="table-wrap"><table><thead><tr><th>股票</th><th>买入日</th><th class="r">持有天数</th><th class="r">股数</th><th class="r">市值</th><th class="r">盈亏</th></tr></thead><tbody><tr v-for="x in d.open" :key="x.code"><td><stock :code="x.code" :name="x.name"/></td><td class="num">{{ x.buy_day }}</td><td class="r">{{ x.days }}</td><td class="r">{{ num(x.shares, 0) }}</td><td class="r">{{ num(x.value, 0) }}</td><td class="r" :class="tone(x.ret)">{{ chg(x.ret) }}</td></tr></tbody></table></div></div>
    <div class="card" v-if="on"><div class="head"><h2>{{ on.name }}</h2><span class="muted">{{ on.buy }} 买入，{{ on.sell }} 卖出，持有 {{ on.days }} 个交易日</span><b class="num" :class="tone(on.ret)">{{ chg(on.ret) }}（{{ num(on.pnl, 0) }} 元）</b><span class="gap"></span><span class="muted small">卖出原因：{{ on.reason }}</span></div><chart v-if="k" :make="detail" :dep="k" :height="300" :label="on.name + ' 买卖点'"/><p class="empty" v-else>正在读取 K 线……</p></div>
    <div class="card"><div class="head"><h2>每一笔买卖</h2><span class="muted small">点一行，在上方看 K 线和买卖点</span></div><div class="table-wrap"><table><thead><tr><th>股票</th><th>买入日</th><th class="r">买入价</th><th>卖出日</th><th class="r">卖出价</th><th class="r">股数</th><th class="r">持有天数</th><th class="r">收益</th><th class="r">盈亏（元）</th><th class="r">期间最高</th><th class="r">期间最低</th><th>卖出原因</th></tr></thead><tbody><tr v-for="x in d.trades" :key="x.code + x.buy" class="click" :class="{ picked: x === on }" @click="open(x)"><td><stock :code="x.code" :name="x.name"/></td><td class="num">{{ x.buy }}</td><td class="r">{{ num(x.buy_price) }}</td><td class="num">{{ x.sell }}</td><td class="r">{{ num(x.sell_price) }}</td><td class="r">{{ num(x.shares, 0) }}</td><td class="r">{{ x.days }}</td><td class="r" :class="tone(x.ret)">{{ chg(x.ret) }}</td><td class="r" :class="tone(x.pnl)">{{ num(x.pnl, 0) }}</td><td class="r">{{ chg(x.best) }}</td><td class="r">{{ chg(x.worst) }}</td><td>{{ x.reason }}</td></tr></tbody></table></div>
      <p style="margin-top:8px">因得分下降提前卖出的 {{ sum.early.length }} 笔，平均 {{ chg(mean(sum.early)) }}；拿满期限才卖的 {{ sum.full.length }} 笔，平均 {{ chg(mean(sum.full)) }}。<span class="muted" v-if="mean(sum.early) > 0 && mean(sum.full) < 0">涨得快的股票得分会下降、很快卖掉；不涨的往往一直拿到期满，亏损主要来自这一类。用 2019–2025 年的数据试过 14 种早卖规则，都没有达到采用标准，所以不改。</span></p></div>
  </template></load>`,
};

export const Replay = {
  components: { Projection, Account },
  setup: () => ({ tab: Vue.ref(store.arg?.tab || "account") }),
  template: `<div class="page"><div class="head"><h1>推演复盘<tip :k="tab === 'account' ? '模拟账户' : '走势推演'"/></h1><seg v-model="tab" :options="[['account', '模拟账户'], ['project', '走势推演']]"/></div><account v-if="tab === 'account'"/><projection v-else/></div>`,
};
