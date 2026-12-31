// 热点、政策、持仓、回测、账本、学习、设置
import { store, api, attempt, toast, go, goBack, canBack, useLoad, fmt } from "./core.js";
import { equity, grouped } from "./charts.js";
import { TERMS } from "./terms.js";

const { pct } = fmt;

export const Hot = {
  setup() {
    const s = useLoad(() => api("concepts"));
    const tab = Vue.ref("heat"), sort = Vue.ref("heat"), text = Vue.ref("");
    const one = useLoad(() => (store.arg ? api("concept?name=" + encodeURIComponent(store.arg)) : Promise.resolve(null)), [() => store.arg]);
    const list = (d) => [...d.rows].filter((x) => x.concept.includes(text.value.trim())).sort((a, b) => b[sort.value] - a[sort.value]);
    const COLS = [["heat", "热度"], ["ret1", "今日"], ["ret5", "5 日"], ["ret20", "20 日"], ["excess5", "5 日超额"], ["limit_up", "涨停"], ["height", "最高连板"], ["amount_ratio", "成交占比变化"]];
    const cell = (k, v) => (["ret1", "ret5", "ret20", "excess5"].includes(k) ? fmt.chg(v) : k === "amount_ratio" ? fmt.num(v) + " 倍" : fmt.num(v, 0));
    return { s, tab, sort, one, list, COLS, cell, store, text, go, goBack, canBack, ...fmt };
  },
  template: `<div class="page">
  <template v-if="store.arg"><div class="head"><button class="btn sm" @click="canBack() ? goBack() : go('hot')">← 返回</button><h1>{{ store.arg }}</h1><span class="muted" v-if="one.data">{{ one.data.rows.length }} 只成分股</span></div>
    <load :s="one" v-slot="{ d }"><div class="card"><div class="table-wrap"><table><thead><tr><th>股票</th><th>行业</th><th class="r">收盘</th><th class="r">今日</th><th class="r">5 日</th><th class="r">20 日</th><th class="r">连板</th><th class="r">成交额</th><th class="r">综合得分超过</th></tr></thead><tbody>
    <tr v-for="x in d.rows" :key="x.code" class="click" @click="go('stock', x.code)"><td><stock :code="x.code" :name="x.name"/></td><td>{{ x.industry }}</td><td class="r">{{ num(x.close) }}</td><td class="r" :class="tone(x.pct)">{{ chg(x.pct) }}</td><td class="r" :class="tone(x.ret5)">{{ chg(x.ret5) }}</td><td class="r" :class="tone(x.ret20)">{{ chg(x.ret20) }}</td><td class="r">{{ x.streak || '—' }}</td><td class="r">{{ money(x.amount) }}</td><td class="r">{{ x.top === null ? '不参与' : pct(x.top, 0) }}</td></tr></tbody></table></div></div></load></template>
  <template v-else><div class="head"><h1>热点概念</h1><seg v-model="tab" :options="[['heat', '热度排行'], ['flow', '资金流向']]"/><input type="search" v-if="tab === 'heat'" v-model="text" placeholder="查找概念" aria-label="查找概念"></div>
  <load :s="s" v-slot="{ d }">
    <div class="note info">热度高表示最近已经涨过，不等于接下来会涨。概念名单只有 {{ d.asof }} 的版本，无法对历史做可靠检验，所以不参与选股打分。</div>
    <div class="card" v-if="tab === 'heat'"><div class="table-wrap"><table><thead><tr><th>概念<tip k="概念热度"/></th><th style="width:90px"></th><th class="r" v-for="c in COLS" :key="c[0]"><button @click="sort = c[0]">{{ c[1] }}{{ sort === c[0] ? ' ↓' : '' }}</button></th><th>领涨</th><th>提醒</th></tr></thead><tbody>
      <tr v-for="x in list(d)" :key="x.concept" class="click" @click="go('hot', x.concept)"><td><b style="font-weight:600">{{ x.concept }}</b> <span class="muted small">{{ x.n }} 只</span></td><td><div class="bar"><i :style="{width: x.heat + '%'}"></i></div></td><td class="r" v-for="c in COLS" :key="c[0]" :class="['ret1','ret5','ret20','excess5'].includes(c[0]) ? tone(x[c[0]]) : ''">{{ cell(c[0], x[c[0]]) }}</td><td><template v-for="k in x.leaders.slice(0, 2)" :key="k.code"><stock :code="k.code" :name="k.name"/><span v-if="k.streak > 1" class="tag" style="margin-left:4px">{{ k.streak }} 连板</span>　</template></td><td><span class="tag warn" v-if="x.warn">⚠ {{ x.warn }}</span></td></tr></tbody></table></div><p class="empty" v-if="!list(d).length">没有找到</p></div>
    <div class="card" v-else><p class="muted small" style="margin-bottom:8px">同花顺概念当日资金流。只有软件更新过的日子才有记录，已保存 {{ d.flows[0]?.saved || 0 }} 天，连续流入天数从那时算起。</p><div class="table-wrap" v-if="d.flows.length"><table><thead><tr><th>概念</th><th class="r">今日</th><th class="r">净流入</th><th class="r">占成交</th><th class="r">连续流入</th><th>领涨</th></tr></thead><tbody>
      <tr v-for="x in d.flows" :key="x.concept"><td>{{ x.concept }}</td><td class="r" :class="tone(x.pct)">{{ chg(x.pct / 100) }}</td><td class="r" :class="tone(x.net)">{{ money(x.net) }}</td><td class="r">{{ x.amount ? pct(x.net / x.amount) : '—' }}</td><td class="r">{{ x.days ? x.days + ' 天' : '—' }}</td><td>{{ x.leader }}</td></tr></tbody></table></div><p class="empty" v-else>还没有保存过资金流数据，更新后会有。</p></div>
  </load></template></div>`,
};

export const Policy = {
  setup() {
    const s = useLoad(() => api("policy"));
    const tab = Vue.ref("theme"), q = Vue.reactive({ kind: "", text: "", mine: false }), ai = Vue.reactive({ busy: false, data: null });
    const word = Vue.ref("");
    const n = useLoad(() => api(`notices?kind=${encodeURIComponent(q.kind)}&text=${encodeURIComponent(q.text)}&mine=${q.mine}`), [q]);
    const write = async () => { ai.busy = true; const d = await attempt(() => api("ai/policy", {})); if (d) ai.data = d; ai.busy = false; };
    const open = (d) => (store.arg ? [...d.themes].sort((a, b) => (b.theme === store.arg) - (a.theme === store.arg)) : d.themes);
    return { s, tab, q, n, ai, write, word, open, store, go, goBack, canBack, ...fmt };
  },
  template: `<div class="page"><div class="head"><button class="btn sm" v-if="store.arg && canBack()" @click="goBack">← 返回</button><h1>政策与公告</h1><seg v-model="tab" :options="[['theme', '政策主题'], ['notice', '公司公告']]"/><span class="gap"></span><button class="btn" v-if="tab === 'theme' && store.settings?.ai_ready" :disabled="ai.busy" @click="write">{{ ai.busy ? '正在写……' : '用大模型概括' }}</button></div>
  <load v-if="tab === 'theme'" :s="s" v-slot="{ d }">
    <p class="muted">近 {{ d.days }} 天的政策新闻按主题归类，按发布级别和时间加权排序<tip k="政策热度"/>。来源为新闻联播文字稿和财经快讯，点标题看原文。</p>
    <div class="card" v-if="ai.data"><p class="prose">{{ ai.data.text }}</p><details style="margin-top:8px"><summary>引用的新闻</summary><ul class="news"><li v-for="x in ai.data.links" :key="x.n"><time>[{{ x.n }}]</time><a-link :url="x.url">{{ x.title }}</a-link></li></ul></details><p class="muted small" style="margin-top:6px">由你设置的大模型根据标题概括，可能有错，以原文为准。</p></div>
    <p class="empty" v-if="!d.themes.length">近两周没有收到政策新闻。</p>
    <div class="cols"><div class="card c6" v-for="t in open(d)" :key="t.theme"><div class="head"><h2>{{ t.theme }}</h2><span class="muted small">热度 {{ num(t.heat, 1) }}，{{ t.count }} 条</span></div>
      <ul class="news"><li v-for="x in t.items" :key="x.url + x.title"><time>{{ x.time.slice(5, 10) }}</time><a-link :url="x.url">{{ x.title }}</a-link><span class="tag" :class="{info: x.level === '中央'}">{{ x.level }}</span></li></ul>
      <div class="tags" style="margin-top:8px" v-if="t.concepts.length"><span class="muted small">相关概念</span><button class="tag" v-for="c in t.concepts" :key="c" @click="go('hot', c)">{{ c }}</button></div>
      <p v-if="t.mine.length" style="margin-top:8px"><b>你的自选和持仓：</b><template v-for="m in t.mine" :key="m.code"><stock :code="m.code" :name="m.name"/>　</template></p></div></div></load>
  <template v-else><div class="card form"><label>类别<select v-model="q.kind"><option value="">全部重要公告</option><option v-for="k in n.data?.kinds || []" :key="k.name" :value="k.name">{{ k.name }}（{{ k.n }}）</option></select></label><label>标题或股票<input type="search" v-model="word" @change="q.text = word" placeholder="输入后按回车"></label><label style="flex-direction:row;align-items:center;gap:6px;color:var(--ink);font-size:14px"><input type="checkbox" v-model="q.mine">只看自选和持仓</label></div>
  <load :s="n" v-slot="{ d }"><div class="card"><p class="muted small" v-if="d.rows.length">近 5 天，共 {{ num(d.count, 0) }} 条{{ d.count > d.rows.length ? '，显示最新 ' + d.rows.length + ' 条' : '' }}。“偏利好、偏利空”只按公告类型判断，影响大小请看原文。</p><div class="table-wrap"><table><tbody><tr v-for="x in d.rows" :key="x.url"><td class="muted num">{{ x.time.slice(5, 10) }}</td><td><stock :code="x.code" :name="x.name"/></td><td><span class="tag">{{ x.kind }}</span></td><td><tone :t="x.tone"/></td><td class="wrap"><a-link :url="x.url">{{ x.title }}</a-link></td></tr></tbody></table></div><p class="empty" v-if="!d.rows.length">没有符合条件的公告</p></div></load></template></div>`,
};

export const Mine = {
  setup() {
    const s = useLoad(() => api("holdings"));
    const today = new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 10);
    const blank = () => ({ id: null, code: "", shares: null, cost: null, day: today, note: "" });
    const f = Vue.reactive(blank()), open = Vue.ref(false), sure = Vue.ref(null), w = Vue.ref("");
    if (store.arg) { f.code = store.arg; open.value = true; }
    const save = () => attempt(async () => {
      if (!f.code.trim() || !f.shares || !f.cost) throw new Error("请填写代码、股数和成本价");
      await api("holding", { ...f }); toast("已保存"); Object.assign(f, blank()); open.value = false; s.reload();
    });
    const edit = (x) => { Object.assign(f, { id: x.id, code: x.code, shares: x.shares, cost: x.cost, day: x.day, note: x.note }); open.value = true; };
    const drop = (x) => attempt(async () => { await api("holding/" + x.id, undefined, "DELETE"); sure.value = null; s.reload(); });
    const add = () => attempt(async () => { await api("watch", { code: w.value }); w.value = ""; s.reload(); });
    const cancel = () => { Object.assign(f, blank()); open.value = false; };
    const mute = (x) => attempt(async () => { await api(`holding/${x.id}/mute/${!x.muted}`, {}); toast(x.muted ? "已恢复提醒" : "这条规则不再提醒；触发别的规则时仍会提醒"); s.reload(); });
    const quiet = Vue.computed(() => {
      const x = store.settings;
      return !x?.auto?.supported ? "" : !x.auto.on ? "没有开启每天自动更新，只有点“更新数据”时才会检查和提醒。" : !x.notify && !x.push ? "桌面通知和手机推送都没有开，只在这里显示。" : "";
    });
    return { s, f, open, save, edit, drop, add, w, sure, cancel, today, go, mute, quiet, store, ...fmt };
  },
  template: `<div class="page"><div class="head"><h1>自选与持仓</h1><span class="muted small">只保存在这台电脑上{{ store.settings?.push ? '。手机推送开着，该卖时会把股票名称和原因发到你的' + store.settings.push + '群' : '，不会发送出去' }}</span><span class="gap"></span><button class="btn main-btn" @click="open = !open">＋ 记一笔持仓</button></div>
  <div class="card" v-if="open"><h2>{{ f.id ? '修改持仓' : '记一笔持仓' }}</h2><form class="form" style="margin-top:8px" @submit.prevent="save"><label>股票代码<input type="text" v-model="f.code" placeholder="600519" style="width:120px"></label><label>股数<input type="number" min="1" v-model.number="f.shares" style="width:110px"></label><label>成本价（元）<input type="number" min="0.001" step="any" v-model.number="f.cost" style="width:110px"></label><label>买入日期<input type="date" v-model="f.day" :max="today"></label><label>备注<input type="text" v-model="f.note" maxlength="200"></label><button class="btn main-btn">保存</button><button type="button" class="btn" @click="cancel">取消</button></form></div>
  <load :s="s" v-slot="{ d }">
    <div class="note" v-if="quiet && d.holdings.length">{{ quiet }} <button class="btn sm" @click="go('settings')">去设置</button></div>
    <div class="card"><div class="head"><h2>持仓</h2><template v-if="d.holdings.length"><span class="muted small">市值 {{ num(d.value, 0) }} 元，占设定资金 {{ pct(d.value / d.capital, 0) }}（今天上限 {{ pct(d.exposure, 0) }}）</span><span class="num" :class="tone(d.profit)">盈亏 {{ d.profit > 0 ? '+' : '' }}{{ num(d.profit, 0) }} 元</span></template></div>
      <div class="table-wrap" v-if="d.holdings.length"><table><thead><tr><th>股票</th><th class="r">股数</th><th class="r">成本</th><th class="r">现价</th><th class="r">盈亏</th><th class="r">持有</th><th>建议</th><th>近期公告</th><th></th></tr></thead><tbody>
      <tr v-for="x in d.holdings" :key="x.id"><td><stock :code="x.code" :name="x.name"/></td><td class="r">{{ num(x.shares, 0) }}</td><td class="r">{{ num(x.cost) }}</td><td class="r">{{ num(x.price) }}</td><td class="r" :class="tone(x.profit)">{{ x.profit === null ? '—' : num(x.profit, 0) + ' 元' }}<br><span class="small">{{ chg(x.gain) }}</span></td><td class="r">{{ x.age }} 日</td><td class="wrap"><span class="tag" :class="x.action === '卖出' ? 'bad' : 'good'">{{ x.action }}</span> {{ x.advice.replace(/^继续持有：/, '') }}<template v-if="x.action === '卖出'"> <span class="muted small" v-if="x.muted">（已关闭提醒）</span><button class="btn link" @click="mute(x)">{{ x.muted ? '恢复提醒' : '不再提醒' }}</button></template><br v-if="x.note"><span class="muted small">{{ x.note }}</span></td><td class="wrap small"><div v-for="n in x.notices" :key="n.url"><tone :t="n.tone"/> <a-link :url="n.url">{{ n.title }}</a-link></div><span class="muted" v-if="!x.notices.length">—</span></td>
        <td><button class="btn link" @click="edit(x)">改</button><button class="btn link" v-if="sure !== x.id" @click="sure = x.id">删</button><button class="btn sm" v-else style="color:var(--bad)" @click="drop(x)">确认删除</button></td></tr></tbody></table></div>
      <p class="empty" v-else>还没有记录。买入后点“记一笔持仓”，每次更新后会检查该不该卖，该卖时弹出桌面通知。</p></div>
    <div class="card"><div class="head"><h2>自选</h2><span class="gap"></span><form class="form" @submit.prevent="add"><input type="text" v-model="w" placeholder="股票代码" aria-label="股票代码" style="width:130px"><button class="btn sm">添加</button></form></div>
      <div class="table-wrap" v-if="d.watch.length"><table><thead><tr><th>股票</th><th class="r">现价</th><th class="r">今日</th><th class="r">综合得分超过</th><th>近期公告</th><th></th></tr></thead><tbody>
      <tr v-for="x in d.watch" :key="x.code"><td><stock :code="x.code" :name="x.name"/></td><td class="r">{{ num(x.price) }}</td><td class="r" :class="tone(x.pct)">{{ chg(x.pct) }}</td><td class="r">{{ x.top === null ? (x.why || '不参与') : pct(x.top, 0) }}</td><td class="wrap small"><div v-for="n in x.notices" :key="n.url"><tone :t="n.tone"/> <a-link :url="n.url">{{ n.title }}</a-link></div><span class="muted" v-if="!x.notices.length">—</span></td><td><star :code="x.code" :on="true" @change="s.reload"/></td></tr></tbody></table></div>
      <p class="empty" v-else>在个股页点“加自选”，或在右上角输入代码。</p></div>
  </load></div>`,
};

export const Backtest = {
  setup() {
    const s = useLoad(() => api("backtest"));
    const range = Vue.reactive({ a: "", b: "" });
    Vue.watch(() => s.data, (d) => { if (d && !range.a) { range.a = d.dates[0]; range.b = d.dates.at(-1); } });
    const cut = Vue.computed(() => {
      const d = s.data;
      if (!d || !range.a) return null;
      let i = d.dates.findIndex((x) => x >= range.a), j = d.dates.findLastIndex((x) => x <= range.b);
      if (i < 0 || j - i < 20) return null;
      const part = (c) => { const v = c.slice(i, j + 1); return v.map((x) => x / v[0]); };
      const stat = (v) => { let top = 0, dd = 0; for (const x of v) { top = Math.max(top, x); dd = Math.min(dd, x / top - 1); } return { total: v.at(-1) - 1, annual: v.at(-1) ** (244 / (v.length - 1)) - 1, dd }; };
      const lines = [{ name: "策略", data: part(d.curve), color: "--s1" }];
      if (d.hs300) lines.push({ name: "沪深300", data: part(d.hs300), color: "--s2" });
      lines.push({ name: "全市场等权", data: part(d.ew), color: "--s7" });
      return { dates: d.dates.slice(i, j + 1), lines, stats: lines.map((l) => ({ name: l.name, color: l.color, ...stat(l.data) })) };
    });
    const year = () => grouped(s.data.yearly.map((x) => x.year), [["策略", "--s1"], ["沪深300", "--s2"], ["全市场等权", "--s7"]].map(([k, c]) => ({ name: k, data: s.data.yearly.map((x) => x[k]), color: c })), (v) => fmt.chg(v, 0));
    const month = () => grouped(s.data.sealed.months.map((x) => Number(x.month.slice(5)) + " 月"), [["策略", "--s1"], ["沪深300", "--s2"], ["全市场等权", "--s7"]].map(([k, c]) => ({ name: k, data: s.data.sealed.months.map((x) => x[k]), color: c })), (v) => fmt.chg(v, 0));
    const val = (x) => (/盈亏比|t 值|信号/.test(x.item) ? fmt.num(x.value, /信号/.test(x.item) ? 0 : 2) : pct(x.value));
    const line = (x) => (x.op === ">=" ? "≥ " : "≤ ") + (/盈亏比|t 值/.test(x.item) ? fmt.num(x.line, 1) : /信号/.test(x.item) ? fmt.num(x.line, 0) : pct(x.line, 0));
    return { s, range, cut, curve: () => equity(cut.value.dates, cut.value.lines), year, month, val, line, ...fmt };
  },
  template: `<div class="page"><div class="head"><h1>回测</h1><span class="muted" v-if="s.data">策略 {{ s.data.name }} {{ s.data.version }}，2019–2025 逐年向前检验<tip k="回测"/></span></div><load :s="s" v-slot="{ d }">
    <div class="note"><b>状态：{{ d.state }}。</b>{{ d.verdict.length }} 条合格线过了 {{ d.verdict.filter(x => x.pass).length }} 条，没过的是“{{ d.verdict.filter(x => !x.pass).map(x => x.item).join('、') }}”。策略明显好于沪深300，回撤也小，但比“全市场每只都买一点”没有多赚多少。过去的结果不代表将来。</div>
    <div class="card" v-if="d.sealed"><div class="head"><h2>2026 年封存检验：{{ d.sealed.conclusion }}</h2><div class="legend"><span><i class="box" style="background:var(--s1)"></i>策略</span><span><i class="box" style="background:var(--s2)"></i>沪深300</span><span><i class="box" style="background:var(--s7)"></i>全市场等权</span></div></div>
      <p class="muted">定策略时从没看过 2026 年的数据，所以这一年最可信。全年策略 {{ chg(d.sealed.total.策略) }}，沪深300 {{ chg(d.sealed.total.沪深300) }}，全市场等权 {{ chg(d.sealed.total.全市场等权) }}。胜率 {{ pct(d.sealed.base.win) }}，同期随机 {{ pct(d.sealed.base.base_win) }}。{{ d.sealed.verdict.length }} 条合格线过了 {{ d.sealed.verdict.filter(x => x.pass).length }} 条，没过的是{{ d.sealed.verdict.filter(x => !x.pass).map(x => x.item + ' ' + val(x) + '（要求 ' + line({ ...x, op: '>=' }) + '）').join('、') }}。</p>
      <chart :make="month" :dep="d" :height="210" label="2026 年每月收益对比"/><p class="muted small">9 月起大盘走弱，闸门把仓位降到两成以下直至空仓，躲过了后面的下跌；5、6 月仓位在九成左右，亏得比大盘多。只有一年，仍可能有运气成分。</p></div>
    <div class="card"><div class="head"><h2>净值（起点为 1）</h2><div class="legend"><span v-for="l in cut?.lines || []" :key="l.name"><i :style="{background: 'var(' + l.color + ')'}"></i>{{ l.name }}</span></div><span class="gap"></span><span class="form"><input type="date" v-model="range.a" :min="d.dates[0]" :max="d.dates.at(-1)" aria-label="开始日期"><span>至</span><input type="date" v-model="range.b" :min="d.dates[0]" :max="d.dates.at(-1)" aria-label="结束日期"></span></div>
      <template v-if="cut"><chart :make="curve" :dep="cut" :height="300" label="策略、沪深300 和全市场等权的净值曲线"/><table><thead><tr><th>所选区间</th><th class="r">总收益</th><th class="r">年化<tip k="年化收益"/></th><th class="r">最大回撤<tip k="最大回撤"/></th></tr></thead><tbody><tr v-for="x in cut.stats" :key="x.name"><td>{{ x.name }}</td><td class="r">{{ chg(x.total) }}</td><td class="r">{{ chg(x.annual) }}</td><td class="r">{{ pct(x.dd) }}</td></tr></tbody></table><p class="muted small" style="margin-top:6px">“策略”是 {{ d.repeats }} 遍模拟（每遍随机漏掉一部分候选股）的平均，所以比实际操作平滑；单独一遍的平均最大回撤是 {{ pct(d.variants[0].max_drawdown) }}，最差 {{ pct(d.variants[0].worst_drawdown) }}。“全市场等权”指每只股票都买一样多，不计费用，实际很难做到。</p></template><p class="empty" v-else>区间太短，请至少选一个月。</p></div>
    <div class="cols"><div class="card c5"><h2>逐条对照合格线</h2><table><thead><tr><th>要求</th><th class="r">合格线</th><th class="r">结果</th><th></th></tr></thead><tbody><tr v-for="x in d.verdict" :key="x.item"><td>{{ x.item }}</td><td class="r">{{ line(x) }}</td><td class="r">{{ val(x) }}</td><td><span class="tag" :class="x.pass ? 'good' : 'bad'">{{ x.pass ? '✓ 达到' : '✗ 未达到' }}</span></td></tr></tbody></table></div>
    <div class="card c7"><div class="head"><h2>每年收益</h2><div class="legend"><span><i class="box" style="background:var(--s1)"></i>策略</span><span><i class="box" style="background:var(--s2)"></i>沪深300</span><span><i class="box" style="background:var(--s7)"></i>全市场等权</span></div></div><chart :make="year" :dep="d" :height="230" label="每年收益对比"/>
      <table><thead><tr><th>年份</th><th class="r">策略</th><th class="r">沪深300</th><th class="r">全市场等权</th></tr></thead><tbody><tr v-for="x in d.yearly" :key="x.year"><td>{{ x.year }}</td><td class="r" :class="tone(x.策略)">{{ chg(x.策略) }}</td><td class="r" :class="tone(x.沪深300)">{{ chg(x.沪深300) }}</td><td class="r" :class="tone(x.全市场等权)">{{ chg(x.全市场等权) }}</td></tr></tbody></table></div></div>
    <div class="card"><h2>换一换条件还行不行</h2><p class="muted small">把关键参数上下调 20%、滑点加倍，看结果会不会垮掉。</p><div class="table-wrap"><table><thead><tr><th>条件</th><th class="r">胜率<tip k="胜率"/></th><th class="r">同期随机<tip k="同期随机"/></th><th class="r">每笔平均</th><th class="r">盈亏比<tip k="盈亏比"/></th><th class="r">持有天数</th><th class="r">年化</th><th class="r">最大回撤</th></tr></thead><tbody><tr v-for="x in d.variants" :key="x.variant"><td>{{ x.variant === '波段' ? '原策略' : x.variant }}</td><td class="r">{{ pct(x.win) }}</td><td class="r">{{ pct(x.base_win) }}</td><td class="r">{{ chg(x.mean) }}</td><td class="r">{{ num(x.payoff) }}</td><td class="r">{{ num(x.held, 0) }}</td><td class="r">{{ chg(x.annual) }}</td><td class="r">{{ pct(x.max_drawdown) }}</td></tr></tbody></table></div></div>
  </load></div>`,
};

export const Book = {
  setup() {
    const s = useLoad(() => api("ledger"));
    const res = (r) => (!r ? "未到期" : r.status !== "已结束" ? r.status : fmt.chg(r.ret));
    return { s, res, go, ...fmt };
  },
  template: `<div class="page"><div class="head"><h1>跟踪账本<tip k="跟踪账本"/></h1></div><load :s="s" v-slot="{ d }">
    <p class="muted">每次更新后，当天的选股自动存档，以后不能修改；到期后自动填上真实结果。这是检验策略在新行情里是否有效的唯一办法。</p>
    <div class="note bad" v-if="d.broken !== null"><b>第 {{ d.broken }} 条记录被改动过，</b>账本不再可信。请从备份恢复。</div>
    <div class="card"><div class="kvs"><div class="kv"><span>已记录</span><b>{{ d.days }} 天{{ d.late ? "（" + d.late + " 天补记）" : "" }}</b></div><div class="kv"><span>选股</span><b>{{ num(d.total, 0) }} 条</b></div><div class="kv"><span>完整性</span><b>{{ d.broken === null ? '✓ 未被改动' : '✗ 有改动' }}</b></div></div></div>
    <div class="card"><h2>真实结果</h2><div class="table-wrap" v-if="d.summary.length"><table><thead><tr><th>策略</th><th>卖出方式</th><th class="r">已结束</th><th class="r">买不进</th><th class="r">胜率</th><th class="r">每笔平均</th><th class="r">同期随机</th><th class="r">盈亏比</th></tr></thead><tbody><tr v-for="x in d.summary" :key="x.策略 + x.卖出方式"><td>{{ x.策略 }}</td><td>{{ x.卖出方式 }}</td><td class="r">{{ x.已结束 }}</td><td class="r">{{ x.买不进 }}</td><td class="r">{{ pct(x.胜率) }}</td><td class="r">{{ chg(x.每笔平均) }}</td><td class="r">{{ chg(x.同期随机) }}</td><td class="r">{{ num(x.盈亏比) }}</td></tr></tbody></table><p class="muted small" style="margin-top:6px">少于 100 笔时，胜率和随机没有区别，先别下结论。</p></div><p class="empty" v-else>还没有到期的选股。最早的结果在 5 个交易日后出来。</p></div>
    <div class="card"><h2>选股记录</h2><div class="table-wrap"><table><thead><tr><th>日期</th><th class="r">排名</th><th>股票</th><th class="r">当日收盘</th><th>建议</th><th class="r">5 日</th><th class="r">10 日</th><th class="r">20 日</th><th class="r">按规则卖出</th></tr></thead><tbody><tr v-for="x in d.picks" :key="x.day + x.code + x.version"><td class="num">{{ x.day }}</td><td class="r">{{ x.rank }}</td><td><stock :code="x.code" :name="x.name"/></td><td class="r">{{ num(x.close) }}</td><td>{{ x.bought ? '买入' : '观察' }}</td><td class="r" v-for="h in [5, 10, 20, 0]" :key="h" :class="tone(x.results[h]?.ret)">{{ res(x.results[h]) }}</td></tr></tbody></table></div><p class="empty" v-if="!d.picks.length">还没有记录</p></div>
  </load></div>`,
};

export const Learn = {
  setup() {
    const q = Vue.ref("");
    const groups = Vue.computed(() => {
      const t = q.value.trim().toLowerCase(), m = new Map();
      for (const x of TERMS) if (!t || (x.k + x.t).toLowerCase().includes(t)) m.set(x.g, [...(m.get(x.g) || []), x]);
      return [...m];
    });
    return { q, groups };
  },
  template: `<div class="page"><div class="head"><h1>学习中心</h1><input type="search" v-model="q" placeholder="查找名词" aria-label="查找名词"></div>
  <div class="card" v-if="!q"><h2>每天怎么用</h2><ol style="margin:8px 0 0;padding-left:22px"><li>晚上 9 点以后点右上角“更新数据”，或在设置里打开每天自动更新。</li><li>看今日看板：先看市场闸门，再看持仓有没有卖出提醒。</li><li>闸门开着时，到选股页看可以买什么、买多少股；点进个股，看公告和体检里有没有你不能接受的风险。</li><li>第二天开盘买入后，在“自选与持仓”里记一笔，之后每天会提示继续持有还是卖出。</li><li>隔一段时间看跟踪账本，用真实结果判断这套方法值不值得继续用。</li></ol></div>
  <template v-for="[g, xs] in groups" :key="g"><h2>{{ g }}</h2><div class="terms"><div class="card" v-for="x in xs" :key="x.k"><h3>{{ x.k }}</h3><p>{{ x.t }}</p><p class="muted" v-if="x.w">注意：{{ x.w }}</p></div></div></template><p class="empty" v-if="!groups.length">没有找到这个名词</p></div>`,
};

export const Settings = {
  setup() {
    const s = useLoad(async () => { const d = await api("settings"); store.settings = d; return d; });
    const f = Vue.reactive({ capital: 100000, ai_url: "", ai_model: "", ai_key: "", push_url: "" });
    const busy = Vue.ref(false);
    Vue.watch(() => s.data, (d) => d && Object.assign(f, { capital: d.capital, ai_url: d.ai_url, ai_model: d.ai_model, ai_key: "" }) && (store.settings = d));
    const save = (body, text) => attempt(async () => { await api("settings", body); toast(text || "已保存"); s.reload(); });
    const ai = () => save({ ai_url: f.ai_url.trim(), ai_model: f.ai_model.trim(), ...(f.ai_key ? { ai_key: f.ai_key.trim() } : {}) });
    const theme = (t) => { window.setTheme(t); save({ theme: t }, "已切换"); };
    const test = async () => { busy.value = true; const ok = await attempt(() => api("alert/test", {})); busy.value = false; if (ok) toast("已发送。屏幕角落没有出现的话，请检查 Windows 的通知设置和专注模式"); };
    const push = () => attempt(async () => { await api("settings", { push_url: f.push_url }); f.push_url = ""; s.reload(); await ping(); });
    const ping = async () => { busy.value = true; const ok = await attempt(() => api("push/test", {})); busy.value = false; if (ok) toast("已发送，请看手机"); };
    const auto = async (on) => { busy.value = true; await attempt(async () => toast((await api("schedule/" + on, {})).text)); busy.value = false; s.reload(); };
    const backup = () => attempt(async () => toast("已备份到 " + (await api("backup", {})).path));
    const restore = async (e) => {
      const file = e.target.files[0];
      e.target.value = "";
      if (!file || !confirm(`用“${file.name}”覆盖现在的账本、自选、持仓和设置？\n现在的内容会先自动备份一份。`)) return;
      const d = await attempt(() => api("restore", file));
      if (d) { toast("已恢复。原来的内容备份在 " + d.kept + (store.settings?.ai_ready || store.settings?.push ? "。换了电脑的话，大模型密钥和手机推送网址要重新填写" : "")); store.version++; s.reload(); }
    };
    return { s, f, save, ai, theme, test, push, ping, auto, backup, restore, busy, store, ...fmt };
  },
  template: `<div class="page" style="max-width:860px"><h1>设置</h1><load :s="s" v-slot="{ d }">
    <div class="card"><h2>投入股市的总资金</h2><p class="muted">用来计算每只买多少股。只保存在这台电脑上。</p><form class="form" style="margin-top:8px" @submit.prevent="save({ capital: f.capital })"><label>金额（元）<input type="number" min="1000" step="any" v-model.number="f.capital" style="width:160px"></label><button class="btn main-btn">保存</button></form></div>
    <div class="card"><h2>每天自动更新</h2><template v-if="d.auto.supported"><p class="muted">每天 21:15 在后台更新，关机错过会在开机后补上。概念名单、资金流和新闻只能当天获取，坚持每天更新，积累的数据才有用。</p><p style="margin:8px 0"><span class="tag" :class="d.auto.on ? 'good' : ''">{{ d.auto.on ? '✓ 已开启' : '未开启' }}</span></p><button class="btn" :disabled="busy" @click="auto(!d.auto.on)">{{ d.auto.on ? '关闭' : '开启' }}</button></template><p class="muted" v-else>{{ d.auto.detail }}</p></div>
    <div class="card" v-if="d.auto.supported"><h2>持仓卖出提醒</h2><p class="muted">每次更新后检查“自选与持仓”里的股票，触发卖出规则就弹出桌面通知；数据没更新成功也会通知。没卖的每个交易日提醒一次。通知里有股票名称，没有股数和金额。</p><p class="muted" v-if="!d.auto.on" style="color:var(--warn)">还没有开启上面的“每天自动更新”，只有点“更新数据”时才会检查。</p><p style="margin:8px 0"><span class="tag" :class="d.notify ? 'good' : ''">{{ d.notify ? '✓ 已开启' : '已关闭' }}</span></p><button class="btn" @click="save({ notify: !d.notify })">{{ d.notify ? '关闭' : '开启' }}</button> <button class="btn" :disabled="busy" @click="test">发一条试试</button></div>
    <div class="card"><h2>手机推送</h2><p class="muted">把同样的提醒发到你自己的飞书群或企业微信群，默认关闭。会发送股票名称、卖出原因和日期，不发送股数、成本和金额。请用只有自己的群，群里其他人也看得到。</p>
      <details style="margin:8px 0"><summary>怎么拿到网址</summary><ul style="margin:6px 0 0;padding-left:20px"><li><b>飞书</b>：在电脑版里打开只有自己的群 → 右上角“更多” → 设置 → 群机器人 → 添加机器人 → 自定义机器人 → 添加后复制 webhook 地址。安全设置建议选“自定义关键词”，填“持仓”；不要选“IP 白名单”和“签名校验”。</li><li><b>企业微信</b>：在自己的群里添加“消息推送”（旧版叫“群机器人”） → 复制 Webhook 地址。</li></ul></details>
      <form class="form" @submit.prevent="push"><label style="flex:1 1 320px">Webhook 地址<input type="password" v-model="f.push_url" autocomplete="off" :placeholder="d.push ? '已保存，要换再填' : 'https://……'"></label><button class="btn main-btn" :disabled="busy || !f.push_url">保存并测试</button></form>
      <p style="margin-top:8px"><span class="tag" :class="d.push ? 'good' : ''">{{ d.push ? '✓ 已开启：' + d.push : '未开启' }}</span> <template v-if="d.push"><button class="btn sm" :disabled="busy" @click="ping">再测一次</button> <button class="btn sm" @click="save({ push_url: '' }, '已关闭手机推送，网址已删除')">关闭</button></template></p></div>
    <div class="card"><h2>外观</h2><seg style="margin-top:8px" :model-value="d.theme" @update:model-value="theme" :options="[['auto', '跟随系统'], ['light', '浅色'], ['dark', '深色']]"/></div>
    <div class="card"><h2>备份</h2><p class="muted">包含账本、自选、持仓、设置，以及每天积累的概念名单、资金流和新闻（过期就下载不到）。行情可以重新下载，不包含在内。每周更新后会自动备份一次，保留最近 4 份；建议偶尔拷一份到别的硬盘。</p><button class="btn" style="margin-top:8px" @click="backup">立即备份</button> <label class="btn" style="display:inline-block">从备份恢复……<input type="file" accept=".zip" hidden @change="restore"></label></div>
    <div class="card"><h2>大模型（可选）</h2><p class="muted">默认关闭。填写后，可以把个股体检和政策新闻写成通顺的文字。它不选股、不改得分。使用时会把公开的行情统计、公告和新闻标题发给你填的服务商，不发送持仓和资金；费用由服务商向你收取。</p>
      <form class="form" style="margin-top:8px" @submit.prevent="ai"><label style="flex:1 1 260px">接口地址（兼容 OpenAI 格式）<input type="text" v-model="f.ai_url" placeholder="https://……/v1"></label><label>模型名<input type="text" v-model="f.ai_model"></label><label>密钥<input type="password" v-model="f.ai_key" autocomplete="off" :placeholder="d.ai_ready ? '已保存，不改可留空' : ''"></label><button class="btn main-btn">保存</button><button type="button" class="btn" v-if="d.ai_ready" @click="save({ ai_key: '' }, '已删除密钥')">删除密钥</button></form><p style="margin-top:8px"><span class="tag" :class="d.ai_ready ? 'good' : ''">{{ d.ai_ready ? '✓ 已启用' : '未启用' }}</span></p></div>
    <div class="card"><h2>数据目录</h2><p class="num" style="word-break:break-all">{{ d.folder }}</p></div>
    <div class="card"><h2>关于</h2><p><b>{{ d.disclaimer }}</b></p><p class="muted">选股结果来自历史统计，过去有效不代表将来有效。数据来自公开网站，可能有延迟或错误。买卖由自己决定，盈亏自行承担。</p><p class="muted small" style="margin-top:6px">版本 {{ store.status?.version }}　<a-link url="https://github.com/ghostgorge/stock/releases">查看新版本</a-link>　<a-link url="https://github.com/ghostgorge/stock/blob/master/docs/使用说明.md">使用说明</a-link></p></div>
  </load></div>`,
};
