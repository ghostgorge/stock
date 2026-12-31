// 公用：请求、格式化、全局状态
const token = document.querySelector('meta[name="token"]').content;
export const store = Vue.reactive({ page: "today", arg: null, version: 0, status: null, job: null, settings: null, toast: "" });

export async function api(path, body, method) {
  const r = await fetch("/api/" + path, {
    method: method || (body !== undefined ? "POST" : "GET"),
    headers: { "x-token": token, ...(body !== undefined ? { "content-type": body instanceof Blob ? "application/octet-stream" : "application/json" } : {}) },
    body: body instanceof Blob ? body : body !== undefined ? JSON.stringify(body) : undefined,
  }).catch(() => { throw new Error("连不上软件后台，请重新打开软件"); });
  const d = await r.json().catch(() => ({ error: "后台返回的内容看不懂" }));
  if (!r.ok) throw new Error(d.error || "出错了");
  return d;
}

let timer;
export function toast(text) {
  store.toast = text;
  clearTimeout(timer);
  timer = setTimeout(() => (store.toast = ""), 6000);
}
/** 出错时弹提示，返回 undefined。 */
export async function attempt(fn) {
  try { return await fn(); } catch (e) { toast(e.message); }
}

const back = [];
export function go(page, arg = null, keep = true) {
  if (keep) back.push([store.page, store.arg]);
  store.page = page;
  store.arg = arg;
}
export const canBack = () => back.length > 0;
export function goBack() { const x = back.pop(); if (x) go(x[0], x[1], false); }

export function openUrl(url) {
  if (window.pywebview?.api) window.pywebview.api.open_url(url);
  else window.open(url, "_blank", "noopener,noreferrer");
}

const zero = (s) => s.replace(/^-(0(\.0+)?)$/, "$1"); // 不显示 -0.0
const no = (x) => x === null || x === undefined || Number.isNaN(x);
export const pct = (x, n = 1) => (no(x) ? "—" : zero((x * 100).toFixed(n)) + "%");
export const chg = (x, n = 1) => {
  if (no(x)) return "—";
  const v = zero((x * 100).toFixed(n));
  return (Number(v) > 0 ? "+" : "") + v + "%";
};
export const num = (x, n = 2) => (no(x) ? "—" : Number(x).toLocaleString("zh-CN", { minimumFractionDigits: n, maximumFractionDigits: n }));
export const money = (x) => {
  if (no(x)) return "—";
  const a = Math.abs(x);
  return a >= 1e12 ? (x / 1e12).toFixed(2) + " 万亿" : a >= 1e8 ? (x / 1e8).toFixed(a >= 1e10 ? 0 : 1) + " 亿" : a >= 1e4 ? (x / 1e4).toFixed(a >= 1e6 ? 0 : 1) + " 万" : num(x, 0);
};
export const axisMoney = (x) => money(x).replace(/\.0+(?= )/, "").replace(/\.0+$/, "");
export const tone = (x) => (no(x) || x === 0 ? "" : x > 0 ? "up" : "down");
export const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
export const fmt = { pct, chg, num, money, tone, go, openUrl };

/** 页面取数：出错和加载状态统一处理，数据更新后自动重取。 */
export function useLoad(fn, watch = []) {
  const s = Vue.reactive({ data: null, error: "", loading: true });
  let n = 0;
  const load = async () => {
    const me = ++n;
    s.loading = true;
    try {
      const d = await fn();
      if (me === n) { s.data = d; s.error = ""; }
    } catch (e) { if (me === n) s.error = e.message; }
    if (me === n) s.loading = false;
  };
  Vue.watch([() => store.version, ...watch], load);
  load();
  s.reload = load;
  return s;
}
