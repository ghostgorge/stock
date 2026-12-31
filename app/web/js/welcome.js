// 首次使用向导
import { store, api, toast } from "./core.js";

const gb = (x) => (x / 2 ** 30).toFixed(0) + " GB";

export const Welcome = {
  props: { d: Object },
  emits: ["done"],
  setup(p, { emit }) {
    const f = Vue.reactive({ ok: false, capital: p.d.capital, folder: p.d.folder, auto: false });
    const free = Vue.ref(p.d.free), busy = Vue.ref(false), error = Vue.ref("");
    const native = () => !!window.pywebview?.api;
    // 出错时写在按钮旁边，一直留着：这一页走不下去，用几秒就消失的提示会让人以为卡住了
    const guard = async (fn) => {
      error.value = "";
      try { return await fn(); } catch (e) { error.value = e.message; return false; }
    };
    const browse = () => guard(async () => { const x = await window.pywebview.api.pick_folder(); if (x) { f.folder = x; await move(); } });
    let last = Promise.resolve(); // 改完文件夹直接点按钮，会接连触发两次，要排队
    const move = () => (last = last.then(() => guard(async () => {
      if (p.d.can_move && f.folder.trim() !== p.d.folder) {
        const r = await api("location", { path: f.folder });
        free.value = r.free;
        f.folder = p.d.folder = r.folder;
      }
      return true;
    })));
    const start = async (e) => {
      busy.value = true;
      if (await move()) {
        await guard(async () => {
          if (f.auto) await api("schedule/true", {}).catch((e) => toast("自动更新没有设好：" + e.message + "。可以稍后在“设置”里打开"));
          await api("settings", { capital: f.capital, agreed: store.status?.version || "1" });
          emit("done", e.submitter?.name !== "later");
        });
      }
      busy.value = false;
    };
    return { f, free, busy, error, native, browse, move, start, gb };
  },
  template: `<div class="welcome"><form class="card" @submit.prevent="start"><h1>开始之前</h1>
    <div class="note"><b>{{ d.disclaimer }}</b><ul><li>选股结果来自历史统计，过去有效不代表将来有效，可能亏损。</li><li>数据来自公开网站，可能有延迟或错误，重要信息请核对公告原文。</li><li>软件不会替你下单，也不会上传你的持仓和资金。</li></ul></div>
    <label class="check"><input type="checkbox" v-model="f.ok"> 我已了解：只作学习参考，买卖由自己决定，盈亏自行承担</label>
    <div class="field"><label for="w-cap">投入股市的总资金（元）</label><input id="w-cap" type="number" min="1000" step="any" required v-model.number="f.capital" style="width:180px"><span class="muted small">用来计算每只买多少股，以后可以改</span></div>
    <div class="field"><label for="w-dir">数据放在哪里</label><span class="row"><input id="w-dir" type="text" v-model="f.folder" :readonly="!d.can_move" @change="move"><button type="button" class="btn" v-if="d.can_move && native()" @click="browse">选择……</button></span><span class="muted small" :style="free < 8 * 2 ** 30 ? 'color:var(--bad)' : ''">需要约 6 GB，这个盘还剩 {{ gb(free) }}{{ free < 8 * 2 ** 30 ? '，空间不够，请换一个盘' : '' }}{{ d.can_move ? '。下载后不能再换' : '' }}</span></div>
    <label class="check" v-if="d.auto"><input type="checkbox" v-model="f.auto"> 每天 21:15 自动更新（建议打开，新闻和资金流只能当天获取）</label>
    <p class="muted small">接下来会下载全部历史行情，约 1.5–2 小时，窗口上方一直显示进度。期间可以看别的页面；电脑不要睡眠，中途关闭也行，下次接着下载。</p>
    <div style="display:flex;gap:8px"><button class="btn main-btn" :disabled="!f.ok || busy">{{ busy ? '正在保存……' : '开始使用并下载数据' }}</button><button class="btn" name="later" :disabled="!f.ok || busy">先不下载</button></div>
    <div class="note bad" role="alert" :style="{ visibility: error ? 'visible' : 'hidden' }">{{ error || '　' }}</div></form></div>`,
};
