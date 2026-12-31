// 今日、选股、个股
import { store, api, attempt, toast, go, goBack, canBack, useLoad, fmt, axisMoney } from "./core.js";
import { MA, kline, bars } from "./charts.js";

const { pct, money } = fmt;

export const Today = {
  setup() {
    const s = useLoad(() => (store.status?.empty ? Promise.resolve({ first: true }) : api("today")), [() => store.status?.empty]);
    return { s, store, ...fmt };
  },
  template: `<div class="page"><div class="head"><h1>今日看板</h1><span class="muted" v-if="s.data?.day">{{ s.data.day }} 收盘</span></div>
  <load :s="s" v-slot="{ d }">
  <div v-if="d.first" class="card"><h2>第一次使用，按顺序做这三步</h2>
    <div class="steps">
      <div><h3>1　更新数据</h3><p class="muted">从公开网站下载全市场行情、财务和公告。首次要 1.5–2 小时，需要约 6 GB 硬盘，期间可以关闭，下次接着下载。以后每天几分钟。</p><button class="btn main-btn" :disabled="store.job?.state === '进行中'" @click="$root.update()">{{ store.job?.state === '进行中' ? '正在更新……' : '开始更新' }}</button></div>
      <div><h3>2　看选股</h3><p class="muted">更新完成后，“选股”页会列出今天可以买什么、买多少股；市场不好时会告诉你不要买。</p></div>
      <div><h3>3　看个股</h3><p class="muted">点股票名称，看 K 线、筹码、业绩、公告和得分原因。</p></div>
    </div></div>
  <template v-else>
    <div class="cols">
      <div class="card c8"><gate :g="d.gate"/></div>
      <div class="card c4" style="display:flex;flex-direction:column;justify-content:center;gap:8px">
        <div v-if="d.gate.exposure <= 0"><b>今天不开新仓。</b><span class="muted">大盘处在弱势，{{ d.watch }} 只排名靠前的股票先放在观察清单。</span></div>
        <div v-else-if="d.buy"><b>今天有 {{ d.buy }} 只可以买。</b><span class="muted">明天开盘按建议股数买入，总仓位不超过 {{ pct(d.gate.exposure, 0) }}。</span></div>
        <div v-else><b>今天没有要买的。</b><span class="muted">名额或仓位已满。</span></div>
        <div><button class="btn main-btn" @click="go('pick')">查看选股</button></div>
      </div>
    </div>
    <div class="note bad" v-if="d.sell.length"><b>持仓里有 {{ d.sell.length }} 只建议卖出：</b> <template v-for="h in d.sell" :key="h.id"><stock :code="h.code" :name="h.name"/> {{ h.advice.replace('卖出：', '') }}　</template></div>
    <div class="card"><div class="kvs">
      <div class="kv"><span>上涨家数占比</span><b>{{ pct(d.market.up_ratio, 0) }}</b></div>
      <div class="kv"><span>个股涨跌中位数</span><b :class="tone(d.market.median_pct)">{{ chg(d.market.median_pct) }}</b></div>
      <div class="kv"><span>涨停 / 跌停<tip k="涨跌停"/></span><b>{{ num(d.market.limit_up, 0) }} / {{ num(d.market.limit_down, 0) }}</b></div>
      <div class="kv"><span>最高连板<tip k="连板"/></span><b>{{ num(d.market.max_streak, 0) }}</b></div>
      <div class="kv"><span>站上 20 日线<tip k="均线"/></span><b>{{ pct(d.market.above_ma20, 0) }}</b></div>
      <div class="kv"><span>成交额</span><b>{{ money(d.market.amount) }}</b></div>
      <div class="kv"><span>与近期相比</span><b>{{ num(d.market.amount_ratio) }} 倍</b></div>
    </div></div>
    <div class="cols">
      <div class="card c7"><div class="head"><h2>{{ d.gate.exposure > 0 && d.buy ? '可以买入' : '排名靠前（观察）' }}</h2><span class="gap"></span><button class="btn link" @click="go('pick')">全部</button></div>
        <div class="table-wrap"><table><thead><tr><th class="r">排名</th><th>股票</th><th>行业</th><th class="r">收盘</th><th class="r">今日</th><th>加分项</th></tr></thead><tbody>
        <tr v-for="x in d.top" :key="x.code" class="click" @click="go('stock', x.code)"><td class="r">{{ x.rank }}</td><td><stock :code="x.code" :name="x.name"/></td><td>{{ x.industry }}</td><td class="r">{{ num(x.close) }}</td><td class="r" :class="tone(x.pct)">{{ chg(x.pct) }}</td><td class="muted wrap">{{ x.good.join('、') }}</td></tr></tbody></table></div></div>
      <div class="card c5"><div class="head"><h2>热点概念<tip k="概念热度"/></h2><span class="gap"></span><button class="btn link" @click="go('hot')">全部</button></div>
        <table><thead><tr><th>概念</th><th></th><th class="r">热度</th><th class="r">5 日涨幅</th></tr></thead><tbody><tr v-for="x in d.concepts.slice(0, 6)" :key="x.concept" class="click" @click="go('hot', x.concept)"><td>{{ x.concept }}</td><td style="width:34%"><div class="bar"><i :style="{width: x.heat + '%'}"></i></div></td><td class="r">{{ x.heat }}</td><td class="r" :class="tone(x.ret5)">{{ chg(x.ret5) }}</td></tr></tbody></table></div>
      <div class="card c7"><div class="head"><h2>政策动向<tip k="政策热度"/></h2><span class="gap"></span><button class="btn link" @click="go('policy')">全部</button></div>
        <ul class="news"><li v-for="t in d.themes" :key="t.theme"><span class="tag info">{{ t.theme }}</span><a-link :url="t.items[0].url">{{ t.items[0].title }}</a-link><time>{{ t.items[0].time.slice(5, 10) }}</time></li></ul></div>
      <div class="card c5"><div class="head"><h2>自选和持仓的公告</h2></div>
        <ul class="news" v-if="d.notices.length"><li v-for="n in d.notices.slice(0, 8)" :key="n.url"><tone :t="n.tone"/><a-link :url="n.url">{{ n.name }}：{{ n.title }}</a-link></li></ul>
        <p class="empty" v-else>近几天没有需要留意的公告。在个股页点“加自选”，这里会显示它们的重要公告。</p></div>
    </div></template></load></div>`,
};

const Table = {
  props: { rows: Array, buy: Boolean },
  setup: (p) => ({ go, why: Vue.computed(() => p.rows.some((x) => x.note && !x.note.startsWith("市场闸门关闭"))), ...fmt }),
  template: `<div class="table-wrap"><table><thead><tr><th class="r">排名</th><th>股票</th><th>行业</th><th class="r">收盘</th><th class="r">今日</th><template v-if="buy"><th class="r">买多少</th><th class="r">约需</th><th class="r">占资金</th></template><th>加分项</th><th>扣分项</th><th v-if="why">{{ buy ? '提醒' : '为什么不买' }}</th></tr></thead><tbody>
  <tr v-for="x in rows" :key="x.code" class="click" @click="go('stock', x.code)"><td class="r">{{ x.rank }}</td><td><stock :code="x.code" :name="x.name"/></td><td>{{ x.industry }}</td><td class="r">{{ num(x.close) }}</td><td class="r" :class="tone(x.pct)">{{ chg(x.pct) }}</td>
  <template v-if="buy"><td class="r"><b>{{ num(x.shares, 0) }} 股</b></td><td class="r">{{ num(x.amount, 0) }} 元</td><td class="r">{{ pct(x.weight) }}</td></template><td class="muted wrap">{{ x.good.join('、') }}</td><td class="muted wrap">{{ x.bad.join('、') || '—' }}</td><td class="wrap" v-if="why">{{ x.note || '—' }}</td></tr></tbody></table></div>`,
};

export const Pick = {
  components: { PickTable: Table },
  setup() {
    const s = useLoad(() => api("pick"));
    const tab = Vue.ref(store.page === "pick" && store.arg === "screen" ? "screen" : "pick");
    const save = () => attempt(async () => toast("已导出到 " + (await api("export/pick", {})).path));
    return { s, tab, save, go, ...fmt };
  },
  template: `<div class="page"><div class="head"><h1>选股</h1><seg v-model="tab" :options="[['pick', '策略选股'], ['screen', '自定义筛选']]"/><span class="gap"></span><button v-if="tab === 'pick' && s.data" class="btn" @click="save">导出 Excel</button></div>
  <screen v-if="tab === 'screen'"/>
  <load v-else :s="s" v-slot="{ d }">
    <div class="card"><gate :g="d.gate"/></div>
    <div class="note" v-if="d.gate.exposure <= 0"><b>闸门关闭，今天不建议买入任何股票。</b>下面是排名靠前的股票，仅供观察。大盘重新站上均线后，这里会给出买入数量。</div>
    <div class="card" v-if="d.buy.length"><div class="head"><h2>可以买入（{{ d.buy.length }} 只）</h2><span class="muted small">按总资金 {{ num(d.capital, 0) }} 元计算，下一个交易日开盘买入</span><button class="btn link small" @click="go('settings')">改资金</button></div><pick-table :rows="d.buy" buy/></div>
    <div class="card"><div class="head"><h2>观察清单（{{ d.watch.length }} 只）<tip k="观察清单"/></h2></div><pick-table :rows="d.watch"/></div>
    <div class="cols"><div class="card c6"><h2>这套规则怎么买卖</h2><ul style="margin:8px 0 0;padding-left:20px"><li>每天在全市场打分<tip k="综合得分"/>，前 30 名里选，最多同时持有 {{ d.rules.slots }} 只，同行业不超过 {{ d.rules.per_industry }} 只</li><li>得分跌出前 {{ pct(1 - d.rules.exit, 0) }}、触发一票否决<tip k="一票否决"/>，或买入满 {{ d.rules.hold }} 个交易日，就卖出</li><li>{{ d.rules.stop ? '跌 ' + pct(d.rules.stop, 0) + ' 止损' : '不设固定止损：检验中加止损反而降低了收益，风险靠分散和市场闸门控制' }}</li><li>策略 {{ d.strategy }}，状态：<b>{{ d.state }}</b>。检验结果见<button class="btn link" style="padding:0 2px" @click="go('backtest')">回测</button></li></ul></div>
    <div class="card c6"><h2>今天 {{ num(d.total, 0) }} 只股票，{{ num(d.scored, 0) }} 只参与排名</h2><p class="muted small" style="margin:4px 0 8px">其余因为下面的原因被剔除（一只股票只计第一条）</p><div class="tags"><span class="tag" v-for="x in d.excluded" :key="x.why">{{ x.why }}　{{ x.n }}</span></div></div></div>
  </load></div>`,
};

export const Screen = {
  setup() {
    const f = useLoad(() => api("fields"));
    const START = [{ key: "pe", min: null, max: 30 }, { key: "roe_ttm", min: 12, max: null }, { key: "profit_ded_yoy", min: 10, max: null }];
    const q = Vue.reactive({ rules: START, industry: "", concept: "", safe: true, sort: "top", down: true });
    const r = Vue.reactive({ data: null, busy: false });
    const body = () => ({ ...q, rules: q.rules.map((x) => ({ key: x.key, min: x.min === "" ? null : x.min, max: x.max === "" ? null : x.max })) });
    const run = async () => { r.busy = true; const d = await attempt(() => api("screen", body())); if (d) r.data = d; r.busy = false; };
    const sort = (k) => { q.down = q.sort === k ? !q.down : true; q.sort = k; run(); };
    const save = () => attempt(async () => toast("已导出到 " + (await api("export/screen", body())).path));
    const name = (k) => f.data?.fields.find((x) => x.key === k)?.name || k;
    const cell = (k, v) => {
      const u = f.data?.fields.find((x) => x.key === k)?.unit;
      return v === null ? "—" : u === "%" ? pct(v) : u === "亿元" ? money(v) : fmt.num(v);
    };
    const cols = Vue.computed(() => ["close", "total_mv", "pe", "pb", "roe_ttm", "profit_ded_yoy", "ret20", "top", ...(r.data?.extra || [])].filter((k, i, a) => a.indexOf(k) === i));
    const add = () => q.rules.push({ key: "ret60", min: null, max: null });
    Vue.onMounted(run);
    return { f, q, r, run, sort, save, name, cell, cols, add, go, ...fmt };
  },
  template: `<load :s="f" v-slot="{ d }"><div class="card"><div class="cols"><div class="c6">
    <div class="rule" v-for="(x, i) in q.rules" :key="i"><select v-model="x.key" aria-label="条件"><option v-for="o in d.fields" :key="o.key" :value="o.key">{{ o.name }}</option></select>
      <input type="number" step="any" v-model.number="x.min" placeholder="不限" aria-label="最小值" @keydown.enter="run">至<input type="number" step="any" v-model.number="x.max" placeholder="不限" aria-label="最大值" @keydown.enter="run"><span class="muted">{{ d.fields.find(o => o.key === x.key)?.unit }}</span><button class="btn link" @click="q.rules.splice(i, 1)">删除</button></div>
    <button class="btn sm" @click="add">＋ 添加条件</button></div>
    <div class="c6 form" style="align-content:flex-start"><label>行业<select v-model="q.industry"><option value="">全部</option><option v-for="x in d.industries" :key="x">{{ x }}</option></select></label>
    <label>概念<select v-model="q.concept"><option value="">全部</option><option v-for="x in d.concepts" :key="x">{{ x }}</option></select></label>
    <label style="flex-direction:row;align-items:center;gap:6px;color:var(--ink);font-size:14px"><input type="checkbox" v-model="q.safe">排除 ST 等高风险股</label>
    <button class="btn main-btn" :disabled="r.busy" @click="run">筛选</button><button class="btn" :disabled="!r.data" @click="save">导出 Excel</button></div></div></div>
    <div class="card" v-if="r.data"><div class="head"><h2>找到 {{ num(r.data.count, 0) }} 只</h2><span class="muted small">{{ r.data.count > r.data.rows.length ? '显示前 ' + r.data.rows.length + ' 只，' : '' }}点表头排序。自定义筛选没有经过回测，只用来找研究对象</span></div>
    <div class="table-wrap"><table><thead><tr><th>股票</th><th>行业</th><th class="r">今日</th><th class="r" v-for="k in cols" :key="k"><button @click="sort(k)">{{ name(k) }}{{ q.sort === k ? (q.down ? ' ↓' : ' ↑') : '' }}</button></th></tr></thead><tbody>
    <tr v-for="x in r.data.rows" :key="x.code" class="click" @click="go('stock', x.code)"><td><stock :code="x.code" :name="x.name"/></td><td>{{ x.industry }}</td><td class="r" :class="tone(x.pct)">{{ chg(x.pct) }}</td><td class="r" v-for="k in cols" :key="k">{{ cell(k, x[k]) }}</td></tr></tbody></table></div>
    <p class="empty" v-if="!r.data.count">没有符合条件的股票，放宽条件再试。</p></div></load>`,
};

export const StockPage = {
  setup() {
    const days = Vue.ref(120), ai = Vue.reactive({ busy: false, text: "" });
    const s = useLoad(() => (store.arg ? api(`stock/${store.arg}?days=${days.value}`) : Promise.resolve({ none: true })), [() => store.arg, days]);
    Vue.watch(() => store.arg, () => { ai.text = ""; s.data = null; });
    const write = async () => { ai.busy = true; const d = await attempt(() => api("ai/stock/" + store.arg, {})); if (d) ai.text = d.text; ai.busy = false; };
    const q = (d) => d.slice(2, 4) + "Q" + Math.ceil(+d.slice(5, 7) / 3);
    const fin = (k, name) => () => bars(s.data.finance.map((x) => q(x.report_date)), s.data.finance.map((x) => x[k]), name, axisMoney);
    return { s, days, ai, write, kline: () => kline(s.data.chart), MA, rev: fin("q_revenue", "单季营收"), profit: fin("q_profit", "单季扣非净利润"), q, goBack, canBack, go, store, ...fmt };
  },
  template: `<div class="page"><load :s="s" v-slot="{ d }">
  <div v-if="d.none" class="card empty">在上方搜索框输入代码或名称，或从选股页点一只股票。</div><template v-else>
  <div class="head"><button class="btn sm" v-if="canBack()" @click="goBack">← 返回</button><h1>{{ d.name }}</h1><span class="muted num">{{ d.code }}　{{ d.industry }}　{{ d.board }}</span><b class="num" style="font-size:20px">{{ num(d.close) }}</b><span class="num" :class="tone(d.pct)">{{ chg(d.pct, 2) }}</span><span class="muted small">{{ d.day }}</span><span class="gap"></span><star :code="d.code" :on="d.watched" @change="s.reload"/><button class="btn" @click="go('replay', { tab: 'project', code: d.code })">推演走势</button><button class="btn" @click="go('mine', d.code)">记一笔持仓</button></div>
  <div class="card"><div class="head"><seg v-model="days" :options="[[60, '3 个月'], [120, '半年'], [250, '1 年'], [500, '2 年']]"/>
      <div class="legend"><span v-for="(v, n) in MA" :key="n"><i :style="{background: 'var(' + v + ')'}"></i>{{ n }} 日线</span><template v-if="d.chart.chips"><span><i class="box" style="background:var(--s4)"></i>获利筹码</span><span><i class="box" style="background:var(--muted)"></i>套牢筹码</span></template><span>虚线为现价</span></div><span class="gap"></span>
      <span class="muted small" v-if="d.chart.chips">获利比例 {{ pct(d.chart.chips.winner, 0) }}<tip k="获利比例"/>　平均成本 {{ num(d.chart.chips.cost) }}<tip k="平均成本"/>　90% 筹码在 {{ num(d.chart.chips.low90) }}–{{ num(d.chart.chips.high90) }}<tip k="筹码分布"/></span></div>
    <chart :make="kline" :dep="d.chart" :height="430" :label="d.name + ' K 线与筹码分布'"/></div>
  <div class="cols">
    <div class="card c4"><h2>综合得分<tip k="综合得分"/></h2>
      <template v-if="d.score !== null"><div class="kvs" style="margin:6px 0 12px"><div class="kv"><span>排名</span><b>{{ num(d.rank, 0) }} / {{ num(d.scored, 0) }}</b></div><div class="kv"><span>超过</span><b>{{ pct(d.top, 0) }}</b></div></div><dims :dims="d.dims"/>
      <details style="margin-top:12px"><summary>每个指标加了多少分</summary><table class="small"><thead><tr><th>指标</th><th class="r">超过</th><th class="r">得分</th></tr></thead><tbody><tr v-for="f in d.factors" :key="f.name"><td>{{ f.name }}</td><td class="r">{{ pct(f.pct, 0) }}</td><td class="r">{{ f.score > 0 ? '+' : '' }}{{ f.score.toFixed(3) }}</td></tr></tbody></table></details></template>
      <div class="note" v-else style="margin-top:8px">没有参与排名：{{ d.why }}</div>
      <p style="margin-top:12px"><b>如果已经持有：</b>{{ d.advice }}</p>
      <p v-if="d.size" style="margin-top:4px"><b>如果现在要买：</b>{{ d.size.shares ? '最多 ' + num(d.size.shares, 0) + ' 股，约 ' + num(d.size.amount, 0) + ' 元（受“' + d.size.reason + '”限制）' : d.size.reason }}</p></div>
    <div class="card c8"><div class="head"><h2>体检</h2><span class="gap"></span><button class="btn sm" v-if="store.settings?.ai_ready" :disabled="ai.busy" @click="write">{{ ai.busy ? '正在写……' : '用大模型写成报告' }}</button></div>
      <ul class="lines"><li v-for="x in d.sections" :key="x.name"><b>{{ x.name }}</b><div><p v-for="l in x.lines" :key="l">{{ l }}</p></div></li></ul>
      <div v-if="ai.text" class="note info" style="margin-top:12px"><p class="prose">{{ ai.text }}</p><p class="muted small" style="margin-top:6px">由你设置的大模型根据上面的内容改写，不参与打分，可能有错。</p></div></div>
    <div class="card c6" v-if="d.finance.length"><h2>单季营收</h2><chart :make="rev" :dep="d.finance" :height="190" label="单季营收柱状图"/></div>
    <div class="card c6" v-if="d.finance.length"><h2>单季扣非净利润<tip k="扣非净利润"/></h2><chart :make="profit" :dep="d.finance" :height="190" label="单季扣非净利润柱状图"/></div>
    <div class="card c12" v-if="d.finance.length"><details><summary>财务数据表</summary><div class="table-wrap"><table><thead><tr><th>报告期</th><th>公布日</th><th class="r">单季营收</th><th class="r">同比</th><th class="r">单季扣非净利润</th><th class="r">同比</th><th class="r">净资产收益率（年内累计）</th><th class="r">毛利率</th><th class="r">负债率</th></tr></thead><tbody>
      <tr v-for="f in [...d.finance].reverse()" :key="f.report_date"><td>{{ q(f.report_date) }}</td><td>{{ f.notice_date || '—' }}</td><td class="r">{{ money(f.q_revenue) }}</td><td class="r">{{ f.rev_yoy === null ? '—' : num(f.rev_yoy, 1) + '%' }}</td><td class="r">{{ money(f.q_profit) }}</td><td class="r">{{ f.profit_yoy === null ? '—' : num(f.profit_yoy, 1) + '%' }}</td><td class="r">{{ num(f.roe, 1) }}%</td><td class="r">{{ f.gross_margin === null ? '—' : num(f.gross_margin, 1) + '%' }}</td><td class="r">{{ num(f.debt_ratio, 1) }}%</td></tr></tbody></table></div></details></div>
    <div class="card c7"><h2>近两周公告</h2><ul class="news" v-if="d.notices.length"><li v-for="n in d.notices" :key="n.url"><time>{{ n.time.slice(5, 10) }}</time><tone v-if="n.key" :t="n.tone"/><a-link :url="n.url">{{ n.title }}</a-link></li></ul><p class="empty" v-else>没有公告</p>
      <p v-if="d.unlock.length" style="margin-top:8px"><b>待解禁：</b><span v-for="u in d.unlock" :key="u.date + u.kind">{{ u.date }}，占流通股 {{ pct(u.ratio, 1) }}（{{ u.kind }}）　</span></p></div>
    <div class="card c5"><h2>所属概念</h2><div class="tags" style="margin-top:8px"><button class="tag" v-for="c in d.concepts" :key="c.name" @click="go('hot', c.name)" :title="c.warn">{{ c.name }}<template v-if="c.heat !== null">　{{ num(c.heat, 0) }}</template></button><span class="muted" v-if="!d.concepts.length">没有归入概念</span></div>
      <h2 style="margin-top:14px">沾边的政策主题</h2><div class="tags" style="margin-top:8px"><button class="tag info" v-for="t in d.themes" :key="t.name" @click="go('policy', t.name)">{{ t.name }}　{{ num(t.heat, 0) }}</button><span class="muted" v-if="!d.themes.length">近两周没有相关政策新闻</span></div>
      <p class="muted small" style="margin-top:10px">概念和政策只供参考，不参与打分。数字是热度。</p></div>
  </div></template></load></div>`,
};
