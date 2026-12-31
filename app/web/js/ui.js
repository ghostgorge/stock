// 小组件
import { BY } from "./terms.js";
import { store, api, go, openUrl, css, attempt, toast, fmt } from "./core.js";

/** 名词解释。点一下或键盘聚焦都能看。 */
export const Tip = {
  props: { k: String },
  setup(p) {
    const box = Vue.ref(null), at = Vue.ref(null);
    const show = (e) => {
      const r = e.currentTarget.getBoundingClientRect();
      const low = r.bottom > innerHeight - 190;
      at.value = { left: Math.max(8, Math.min(r.left - 20, innerWidth - 310)) + "px", ...(low ? { bottom: innerHeight - r.top + 6 + "px" } : { top: r.bottom + 6 + "px" }) };
    };
    return { term: BY[p.k], box, at, show, hide: () => (at.value = null) };
  },
  template: `<span class="tip" v-if="term"><button type="button" :aria-label="k + '是什么意思'" @mouseenter="show" @mouseleave="hide" @focus="show" @blur="hide" @click.stop="show" @keydown.esc="hide">?</button>
    <span class="tip-box" role="tooltip" v-if="at" :style="at"><b>{{ term.k }}</b>{{ term.t }}<span v-if="term.w" class="muted"><br>注意：{{ term.w }}</span></span></span>`,
};

export const Stock = {
  props: { code: String, name: String },
  setup: () => ({ go }),
  template: `<button class="stock" @click.stop="go('stock', code)">{{ name || code }}<small>{{ code.slice(2) }}</small></button>`,
};
export const Link = {
  props: { url: String },
  setup: () => ({ openUrl }),
  template: `<a :href="url" @click.prevent="openUrl(url)"><slot/></a>`,
};
/** 加载、出错、内容三种状态。 */
export const Load = {
  props: { s: Object },
  template: `<div v-if="s.error && !s.data" class="card"><div class="note bad">{{ s.error }}</div><p style="margin-top:10px"><button class="btn" @click="s.reload()">重试</button></p></div>
    <div v-else-if="!s.data" class="empty"><span class="spin" style="display:inline-block;vertical-align:-2px;margin-right:8px"></span>正在读取……</div>
    <template v-else><div v-if="s.error" class="note">{{ s.error }}（下面是上次读到的内容）</div><slot :d="s.data"/></template>`,
};
export const Seg = {
  props: { modelValue: null, options: Array },
  emits: ["update:modelValue"],
  template: `<span class="seg" role="group"><button v-for="o in options" type="button" :key="o[0]" :aria-pressed="o[0] === modelValue" @click="$emit('update:modelValue', o[0])">{{ o[1] }}</button></span>`,
};
export const Dims = {
  props: { dims: Object, scale: { type: Number, default: 0.35 } },
  setup: (p) => ({ order: ["业绩", "估值", "技术", "筹码", "资金", "量能", "风险"].filter((k) => k in p.dims), w: (x) => Math.min(50, (Math.abs(x) / p.scale) * 50) + "%" }),
  template: `<div class="dims"><template v-for="k in order" :key="k"><span>{{ k }}</span><span class="axis"><i :class="dims[k] >= 0 ? 'pos' : 'neg'" :style="{width: w(dims[k])}"></i></span><span class="num" style="text-align:right">{{ dims[k] >= 0 ? '+' : '' }}{{ dims[k].toFixed(2) }}</span></template></div>`,
};
export const Gate = {
  props: { g: Object, brief: Boolean },
  setup: () => fmt,
  template: `<div class="gate"><div><div class="muted small">市场闸门<tip k="市场闸门"/></div><div class="level">{{ g.level }}</div></div>
    <div><div class="muted small">仓位上限<tip k="仓位上限"/></div><div class="level num">{{ pct(g.exposure, 0) }}</div></div>
    <div class="checks" v-if="g.checks.length" style="flex:1;min-width:260px"><span v-for="c in g.checks" :key="c.name"><i :style="{color: c.ok ? 'var(--good)' : 'var(--bad)'}">{{ c.ok ? '✓' : '✗' }}</i>{{ c.name.replace('日线上方', '日线' + (c.ok ? '上方' : '下方')).replace(' 在 ', ' ') }}</span><span>波动率 {{ pct(g.vol, 0) }}</span></div></div>`,
};
export const Tone = {
  props: { t: String },
  template: `<span class="tag" :class="{偏利好: 'good', 偏利空: 'bad'}[t]">{{ t }}</span>`,
};
export const Star = {
  props: { code: String, on: Boolean },
  emits: ["change"],
  setup(p, { emit }) {
    const flip = () => attempt(async () => {
      if (p.on) await api("watch/" + p.code, undefined, "DELETE"); else await api("watch", { code: p.code });
      toast(p.on ? "已移出自选" : "已加入自选"); emit("change");
    });
    return { flip };
  },
  template: `<button class="btn" @click="flip" :aria-pressed="on">{{ on ? '★ 已自选' : '☆ 加自选' }}</button>`,
};

/** ECharts 包装：跟随大小和深浅色变化。make 返回配置。 */
export const Chart = {
  props: { make: Function, height: { type: Number, default: 260 }, label: String, dep: null },
  setup(p) {
    const el = Vue.ref(null);
    let c, ro;
    const draw = () => c && c.setOption({ animation: false, ...p.make() }, true);
    Vue.onMounted(() => {
      c = echarts.init(el.value, null, { renderer: "canvas" });
      draw();
      ro = new ResizeObserver(() => c.resize());
      ro.observe(el.value);
      addEventListener("theme", draw);
    });
    Vue.onBeforeUnmount(() => { ro?.disconnect(); removeEventListener("theme", draw); c?.dispose(); });
    Vue.watch(() => [p.dep, p.make], draw);
    return { el };
  },
  template: `<div class="chart" ref="el" role="img" :aria-label="label" :style="{height: height + 'px'}"></div>`,
};
/** 图表公用样式。 */
export function base() {
  const ink = css("--ink"), muted = css("--muted"), grid = css("--grid"), line = css("--line");
  const font = { color: muted, fontSize: 12, fontFamily: getComputedStyle(document.body).fontFamily };
  return {
    ink, muted, grid, line, font,
    tooltip: { backgroundColor: css("--raised"), borderColor: line, textStyle: { ...font, color: ink, fontSize: 13 }, confine: true },
    x: { axisLine: { lineStyle: { color: line } }, axisTick: { show: false }, axisLabel: { ...font, hideOverlap: true }, splitLine: { show: false } },
    y: { axisLine: { show: false }, axisTick: { show: false }, axisLabel: font, splitLine: { lineStyle: { color: grid } } },
  };
}
export const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
