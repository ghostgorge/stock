import { store, api, attempt, toast, go } from "./core.js";
import * as ui from "./ui.js";
import { Welcome } from "./welcome.js";
import { Today, Pick, Screen, StockPage } from "./pages1.js";
import { Replay } from "./pages3.js";
import { Hot, Policy, Mine, Backtest, Book, Learn, Settings } from "./pages2.js";

const PAGES = [["today", "今日看板", Today], ["pick", "选股", Pick], ["stock", "个股诊断", StockPage], ["hot", "热点概念", Hot], ["policy", "政策与公告", Policy],
  ["mine", "自选与持仓", Mine], ["backtest", "回测", Backtest], ["replay", "推演复盘", Replay], ["ledger", "跟踪账本", Book], ["learn", "学习中心", Learn], ["settings", "设置", Settings]];

const Search = {
  setup() {
    const q = Vue.ref(""), list = Vue.ref([]), on = Vue.ref(0), open = Vue.ref(false);
    let t;
    Vue.watch(q, () => {
      clearTimeout(t);
      const text = q.value.trim();
      if (!text) { list.value = []; return; }
      t = setTimeout(async () => {
        const d = await attempt(() => api("search?q=" + encodeURIComponent(text)));
        if (d && text === q.value.trim()) { list.value = d; on.value = 0; open.value = true; }
      }, 150);
    });
    const pick = (x) => { if (x) { go("stock", x.code); q.value = ""; list.value = []; } };
    const key = (e) => {
      if (e.key === "ArrowDown") on.value = Math.min(on.value + 1, list.value.length - 1);
      else if (e.key === "ArrowUp") on.value = Math.max(on.value - 1, 0);
      else if (e.key === "Enter") pick(list.value[on.value]);
      else if (e.key === "Escape") open.value = false;
      else return;
      e.preventDefault();
    };
    return { q, list, on, open, pick, key, later: () => setTimeout(() => (open.value = false), 150) };
  },
  template: `<div class="search"><input type="search" v-model="q" placeholder="股票代码或名称" aria-label="搜索股票" @keydown="key" @focus="open = true" @blur="later"><div class="drop" v-if="open && list.length"><button v-for="(x, i) in list" :key="x.code" :class="{on: i === on}" @mousedown.prevent="pick(x)"><span>{{ x.name }}</span><span class="muted num">{{ x.code.slice(2) }}</span></button></div></div>`,
};

const App = {
  components: { SearchBox: Search, Welcome },
  setup() {
    const start = Vue.ref(null);
    const log = Vue.ref(false), scroll = Vue.ref(null), box = Vue.ref(null);
    const refresh = () => attempt(async () => { store.status = await api("status"); });
    let polling = false;
    const poll = async () => {
      if (polling) return;
      polling = true;
      while (true) {
        try { store.job = await api("job"); } catch { /* 下一秒再试 */ }
        Vue.nextTick(() => box.value && (box.value.scrollTop = box.value.scrollHeight));
        if (store.job?.state !== "进行中") break;
        await new Promise((r) => setTimeout(r, 1000));
      }
      polling = false;
    };
    const update = async () => {
      if (!(await attempt(() => api("update", {})))) return;
      await poll();
      await refresh();
      store.version++;
      const j = store.job;
      toast(j.state === "完成" ? "更新完成" : j.state === "部分失败" ? "更新结束，有些内容没有取到，点“查看过程”了解" : "更新失败：" + j.error);
      if (j.state !== "完成") log.value = true;
    };
    Vue.onMounted(async () => {
      start.value = await attempt(() => api("start")) || { agreed: "?" };
      await refresh();
      const s = await attempt(() => api("settings"));
      if (s) { store.settings = s; window.setTheme(s.theme); }
      await attempt(async () => { store.job = await api("job"); });
      if (store.job?.state === "进行中") poll();
    });
    Vue.watch(() => [store.page, store.arg], () => scroll.value && (scroll.value.scrollTop = 0));
    setInterval(refresh, 10 * 60e3); // 换了日期或后台自动更新后，能及时发现
    Vue.watch(() => store.status?.day, (a, b) => { if (b && a !== b) store.version++; });
    const view = Vue.computed(() => PAGES.find((p) => p[0] === store.page)[2]);
    const dataNote = Vue.computed(() => {
      const s = store.status;
      return !s ? "" : s.empty ? "还没有数据" : `数据截至 ${s.day}` + (!s.ready ? "，体检未通过" : s.stale ? `，应有 ${s.want}` : "");
    });
    const agreed = async (download) => {
      start.value = { agreed: "1" };
      if (download) update();
      store.settings = await attempt(() => api("settings"));
    };
    const doing = Vue.computed(() => {
      const j = store.job, p = j?.progress;
      if (!p) return "";
      const time = (m) => (m < 1 ? "不到 1 分钟" : m < 60 ? `${Math.round(m)} 分钟` : `${Math.floor(m / 60)} 小时 ${Math.round(m % 60)} 分钟`);
      return `第 ${p.step}/${p.steps} 步　${p.name}` + (p.total ? `　${p.done}/${p.total}` : "") + (p.left !== null ? `　这一步还要约 ${time(p.left)}` : "") + `　已用 ${time(p.minutes)}`;
    });
    return { start, agreed, store, PAGES, view, go, update, log, scroll, box, dataNote, doing };
  },
  template: `<div class="boot" v-if="!start">正在打开……</div><welcome v-else-if="!start.agreed" :d="start" @done="agreed"/><div class="shell" v-else><nav class="side" aria-label="页面"><div class="brand">A 股投研</div><button v-for="p in PAGES" :key="p[0]" :aria-current="store.page === p[0] ? 'page' : null" @click="go(p[0])">{{ p[1] }}</button><p class="foot">仅供学习参考，不构成投资建议。结果来自历史统计，不保证将来有效。</p></nav>
  <div class="main"><header class="top"><search-box/><span class="gap"></span><span class="small" :class="store.status?.stale || store.status?.ready === false ? 'tag warn' : 'muted'">{{ dataNote }}</span><button class="btn" :class="{'main-btn': store.status?.stale}" :disabled="store.job?.state === '进行中'" @click="update">{{ store.job?.state === '进行中' ? '更新中……' : '更新数据' }}</button></header>
  <div class="progress" v-if="store.job?.state === '进行中' || log" role="status"><span class="spin" v-if="store.job?.state === '进行中'"></span><span class="text">{{ store.job?.state === '进行中' ? doing || '开始更新' : '上次更新：' + store.job?.state }}</span><progress v-if="store.job?.progress" :value="store.job.progress.total ? store.job.progress.done / store.job.progress.total : null" aria-label="这一步的进度"></progress><button class="btn sm" @click="log = !log">{{ log ? '收起' : '查看过程' }}</button></div>
  <pre class="log" ref="box" v-if="log">{{ store.job?.lines.join('\\n') }}</pre>
  <div class="scroll" ref="scroll"><component :is="view" :key="store.page"/></div></div>
  </div><div class="toast" v-if="store.toast" role="status">{{ store.toast }}</div>`,
};

const app = Vue.createApp(App);
for (const [k, v] of Object.entries({ Tip: ui.Tip, Stock: ui.Stock, "a-link": ui.Link, Load: ui.Load, Seg: ui.Seg, Dims: ui.Dims, Gate: ui.Gate, Tone: ui.Tone, Star: ui.Star, Chart: ui.Chart, Screen })) app.component(k, v);
app.config.errorHandler = (e) => { console.error(e); toast("页面出错：" + e.message); };
app.mount("#app");
