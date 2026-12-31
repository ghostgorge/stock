"""走势推演和 Kronos 的对比。规则和结果见 docs/Kronos对比.md。

Kronos 只用于研究，不随软件安装。先另建环境装 torch、einops、safetensors、huggingface_hub，下载
https://github.com/shiyu-coder/Kronos 的代码，以及 huggingface.co/NeoQuasar 的模型，模型放成
<目录>/w/{mini,small,base,tok-mini,tok-small,tok-base}。然后：

    python -m tools.kronos_test export <目录>                              # 本软件的环境
    PYTHONPATH=<Kronos 代码>:. python -m tools.kronos_test run <目录> dev small 90 0.6   # 装了 torch 的环境，可中断续跑
    python -m tools.kronos_test scores <目录>                              # 本软件的环境，取当时的综合得分
    python -m tools.kronos_test score <目录> dev                           # 本软件的环境
"""

import os
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

LOOK, AHEAD, PATHS, BATCH, CHUNK = 400, 20, 50, 16, 240
SPANS = {"dev": ("2024-07-01", "2025-11-28"), "test": ("2026-01-01", "2026-12-30")}  # Kronos 的训练数据截止到 2024 年 6 月


# ---------- 导出同一批题 ----------


class Bars(dict):
    """每只的后复权日线，用到时才读：（日期, [开, 高, 低, 收, 量, 额]）。"""

    def __init__(self, con, sql: str):
        self.con, self.sql = con, sql

    def __missing__(self, code: str):
        d = self.con.execute(self.sql, [code]).df()
        self[code] = d["date"].to_numpy("datetime64[D]"), d.iloc[:, 1:].to_numpy("float64")
        return self[code]


def export(root: Path) -> None:
    from datetime import date

    import duckdb

    from app import config
    from app.backtest import forecast as F
    from app.backtest.panel import load_panel

    con = duckdb.connect(str(config.data_dir() / "market.duckdb"), read_only=True)
    cal = con.execute("SELECT date FROM calendar ORDER BY 1").df()["date"].to_numpy("datetime64[D]")

    def grab(name: str, s, lib, step: int, n, bars: Bars, seed: int = 0) -> None:
        rng = np.random.default_rng(seed)
        a, b = np.searchsorted(s.days, [np.datetime64(x) + k for x, k in zip(SPANS[name.split("_")[0]], (0, 1))])
        out: dict[str, list] = {k: [] for k in ("x", "n", "xd", "yd", "p", "day", "code", "mid", "low", "high", "mean", "actual")}
        for t in range(a, b, step):
            c = s.usable(t) if isinstance(n, int) else n
            c = rng.choice(c, n, False) if isinstance(n, int) and len(c) > n else c
            f = F.run(s, lib, t, c)
            for k in ("mid", "low", "high", "mean", "actual"):
                out[k].extend(f[k])
            i = np.searchsorted(cal, s.days[t], side="right")
            for code in s.codes[c]:
                d, v = bars[code]
                e = np.searchsorted(d, s.days[t], side="right")
                m = min(LOOK, e - e % 20)
                v, x, z = v[e - m:e], np.zeros((LOOK, 6), "float32"), np.zeros(LOOK, "datetime64[D]")
                x[-m:], z[-m:] = (v - v.mean(0)) / (v.std(0) + 1e-5), d[e - m:e]
                for k, y in (("x", x), ("n", m), ("xd", z), ("yd", cal[i:i + AHEAD]), ("p", (v[-1, 3], v[:, 3].mean(), v[:, 3].std() + 1e-5)),
                             ("day", s.days[t]), ("code", str(code))):
                    out[k].append(y)
        np.savez(root / f"{name}.npz", **{k: np.array(v) for k, v in out.items()})
        print(name, len(out["x"]), flush=True)

    p = load_panel(date(2016, 1, 1), date.fromisoformat(SPANS["test"][1]), unseal=True)
    s = F.stocks(p)
    lib = F.library(s)
    b = Bars(con, "SELECT date, open*hfq, high*hfq, low*hfq, close*hfq, volume/hfq, amount FROM kline "
                  "WHERE code = ? AND volume > 0 AND date >= '2014-01-01' ORDER BY date")
    grab("dev", s, lib, 5, 40, b, seed=7)
    grab("test", s, lib, 5, 150, b)
    i = F.indexes(con.execute("SELECT code, date, close FROM index_daily WHERE date >= '2005-01-01' AND code <> 'bj899050'").df())
    lib, k = F.library(i, step=2), np.flatnonzero(i.codes == "sh000300")
    b = Bars(con, "SELECT date, open, high, low, close, volume, amount FROM index_daily WHERE code = ? ORDER BY date")
    grab("dev_hs300", i, lib, 2, k, b)
    grab("test_hs300", i, lib, 1, k, b)


def scores(root: Path) -> None:
    """同一批题当时的综合得分。2025 年及以前用逐年向前的权重，2026 年用已经定好的权重。"""
    from datetime import date

    from app.backtest.outcomes import Rule, outcomes
    from app.backtest.panel import load_panel, risk_flags
    from app.strategy.score import load_model
    from app.strategy.train import table, walk_forward
    from app.strategy.universe import AVOID

    p = load_panel(date(2016, 1, 1), date.fromisoformat(SPANS["test"][1]), unseal=True)
    f = risk_flags(p)
    p.universe = p.universe & ~np.logical_or.reduce([f[k] for k in AVOID])
    t, m = table(p, workers=2), load_model()
    fit = t.scores(np.array([m.weights[n] for n in t.names], "float32"), np.arange(len(p.days)), p.shape)
    forward, _ = walk_forward(t, outcomes(p, Rule(20)).ret, p)
    for name, s in (("dev", forward), ("test", fit)):
        d = np.load(root / f"{name}.npz")
        at = {c: i for i, c in enumerate(p.codes)}
        np.save(root / f"{name}_score.npy", s[np.searchsorted(p.days, d["day"]), [at[c] for c in d["code"]]])


# ---------- Kronos 推演：历史只算一遍，多条路径共用 ----------


def rope(x, inv, pos):
    import torch

    a = pos[:, None] * inv[None]
    a, h = torch.cat([a, a], -1), x.shape[-1] // 2
    return x * a.cos() + torch.cat([-x[..., h:], x[..., :h]], -1) * a.sin()


def heads(f, x, n):
    return f(x).unflatten(-1, (n, -1)).transpose(1, 2)


def attend(q, k, v, ok, ov):
    """q [批, 头, 路径, 维]；k、v 是共用的历史；ok、ov 是各路径自己走出来的几步 [批, 头, 路径, 步, 维]。"""
    import torch

    n = k.shape[2]
    w = (torch.cat([q @ k.transpose(-1, -2), (ok @ q[..., None])[..., 0]], -1) * q.shape[-1] ** -0.5).softmax(-1)
    return w[..., :n] @ v + (w[..., None, n:] @ ov)[..., 0, :]


class Cache:
    """若干层自注意力。先读历史 [批, 天, 维]，再让每条路径一步步往前走 [批, 路径, 维]。"""

    def __init__(self, layers, x, paths: int):
        import torch
        import torch.nn.functional as nnf

        self.layers, self.n, self.mem = layers, x.shape[1], []
        pos = torch.arange(self.n, dtype=torch.float32)
        for y in layers:
            a, z = y.self_attn, y.norm1(x)
            q, k, v = (heads(f, z, a.n_heads) for f in (a.q_proj, a.k_proj, a.v_proj))
            q, k = rope(q, a.rotary.inv_freq, pos), rope(k, a.rotary.inv_freq, pos)
            x = x + a.out_proj(nnf.scaled_dot_product_attention(q, k, v, is_causal=True).transpose(1, 2).flatten(2))
            x = x + y.ffn(y.norm2(x))
            own = k.new_empty(k.shape[0], k.shape[1], paths, 0, k.shape[3])
            self.mem.append((k, v, own, own.clone()))
        self.out = x

    def step(self, x):
        import torch

        pos = torch.tensor([self.n], dtype=torch.float32)
        for i, y in enumerate(self.layers):
            a, z = y.self_attn, y.norm1(x)
            q, k, v = (heads(f, z, a.n_heads) for f in (a.q_proj, a.k_proj, a.v_proj))
            q, k = rope(q, a.rotary.inv_freq, pos), rope(k, a.rotary.inv_freq, pos)
            pk, pv, ok, ov = self.mem[i]
            ok, ov = torch.cat([ok, k[..., None, :]], 3), torch.cat([ov, v[..., None, :]], 3)
            self.mem[i] = pk, pv, ok, ov
            x = x + a.out_proj(attend(q, pk, pv, ok, ov).transpose(1, 2).flatten(2))
            x = x + y.ffn(y.norm2(x))
        self.n += 1
        return x


def generate(tok, model, x, xs, ys, paths: int, t: float, top_p: float = 0.9, pick=None):
    """x [批, 天, 6] 已标准化；xs、ys 是日期特征。返回 [批, 路径, 往后几天, 6]。"""
    import torch
    from model.kronos import sample_from_logits

    pick = pick or (lambda z: sample_from_logits(z, temperature=t, top_k=0, top_p=top_p))
    a1, a2 = tok.encode(x.clip(-5, 5), half=True)
    main = Cache(model.transformer, model.embedding([a1, a2]) + model.time_emb(xs), paths)
    h, ca = model.norm(main.out), model.dep_layer.cross_attn
    ck, cv = heads(ca.k_proj, h, ca.n_heads), heads(ca.v_proj, h, ca.n_heads)
    ok = ck.new_empty(len(x), ca.n_heads, paths, 0, ca.head_dim)
    ov, last, steps = ok.clone(), h[:, -1:].expand(-1, paths, -1), []
    for i in range(ys.shape[1]):
        s1 = pick(model.head(last).flatten(0, 1)).view(len(x), paths)
        q = heads(ca.q_proj, model.embedding.emb_s1(s1), ca.n_heads)
        z = model.dep_layer.norm(last + ca.out_proj(attend(q, ck, cv, ok, ov).transpose(1, 2).flatten(2)))
        s2 = pick(model.head.cond_forward(z).flatten(0, 1)).view(len(x), paths)
        steps.append((s1, s2))
        if i + 1 < ys.shape[1]:
            last = model.norm(main.step(model.embedding([s1, s2]) + model.time_emb(ys[:, i:i + 1])))
            ok, ov = (torch.cat([o, heads(f, last, ca.n_heads)[..., None, :]], 3) for o, f in ((ok, ca.k_proj), (ov, ca.v_proj)))
    dec = Cache(tok.decoder, tok.post_quant_embed(tok.indices_to_bits([a1, a2], True)), paths)
    return torch.stack([tok.head(dec.step(tok.post_quant_embed(tok.indices_to_bits(s, True)))) for s in steps], 2)


def run(root: Path, name: str, size: str, look: int, t: float) -> None:
    import torch
    from model.kronos import Kronos, KronosTokenizer

    tok, model = KronosTokenizer.from_pretrained(f"{root}/w/tok-{size}").eval(), Kronos.from_pretrained(f"{root}/w/{size}").eval()
    d = dict(np.load(root / f"{name}.npz"))
    out = root / "out" / f"{name}-{size}-{look}-{t}"
    out.mkdir(parents=True, exist_ok=True)

    def stamp(z: np.ndarray):
        i = pd.DatetimeIndex(z.astype("datetime64[ns]").ravel())
        return torch.tensor(np.stack([0 * i.day, 0 * i.day, i.day_of_week, i.day, i.month], 1).reshape(*z.shape, 5), dtype=torch.float32)

    n, start, done = np.minimum(d["n"], look), time.time(), 0
    for a in range(0, len(n), CHUNK):
        f = out / f"{a:05d}.npy"
        if f.exists():
            continue
        idx = np.arange(a, min(a + CHUNK, len(n)))
        res = np.empty((len(idx), PATHS, AHEAD), "float32")
        for m in np.unique(n[idx]):
            w = idx[n[idx] == m]
            for j in (w[b:b + BATCH] for b in range(0, len(w), BATCH)):
                x = torch.from_numpy(d["x"][j][:, -m:].astype("float64"))
                mu, sd = x.mean(1, True), x.std(1, correction=0, keepdim=True)  # 按实际看的那段重新标准化
                torch.manual_seed(int(j[0]) + 1)
                with torch.inference_mode():
                    z = generate(tok, model, ((x - mu) / (sd + 1e-5)).float(), stamp(d["xd"][j][:, -m:]), stamp(d["yd"][j]), PATHS, t)
                now, mean, std = (torch.from_numpy(d["p"][j][:, i])[:, None, None] for i in range(3))
                close = z[..., 3].double() * (sd[:, None, :, 3] + 1e-5) + mu[:, None, :, 3]
                res[j - a] = ((close * std + mean) / now - 1).numpy()
        np.save(tmp := out / "tmp.npy", res)
        os.replace(tmp, f)
        done += len(idx)
        print(out.name, a + len(idx), "/", len(n), f"每次 {(time.time() - start) / done:.2f} 秒", flush=True)


# ---------- 打分 ----------


def loss(f: dict[str, np.ndarray]) -> np.ndarray:
    """综合误差：第 10、50、90 百分位的分位损失，5、10、20 天平均。"""
    v = []
    for h in (4, 9, 19):
        for k, q in (("low", 0.1), ("mid", 0.5), ("high", 0.9)):
            e = f["actual"][:, h] - f[k][:, h]
            v.append(2 * np.maximum(q * e, (q - 1) * e))
    return np.mean(v, 0)


def score(root: Path, name: str) -> pd.DataFrame:
    from app.backtest.forecast import accuracy

    d = dict(np.load(root / f"{name}.npz"))
    close = d["x"][:, -61:, 3] * d["p"][:, 2:] + d["p"][:, 1:2]
    s = np.diff(np.log(close), axis=1).std(1)[:, None] * np.sqrt(np.arange(1, AHEAD + 1))
    zero = np.zeros_like(s)
    f = {"现在的推演": {k: d[k] for k in ("mid", "low", "high", "mean")},
         "什么都不猜": {"mid": zero, "low": np.expm1(-1.2816 * s), "high": np.expm1(1.2816 * s), "mean": zero}}
    for g in sorted((root / "out").glob(f"{name}-*")):
        p = np.concatenate([np.load(x) for x in sorted(g.glob("[0-9]*.npy"))]).astype("float64")
        if len(p) == len(s):
            lo, mid, hi = np.quantile(p, [0.1, 0.5, 0.9], axis=1)
            f[g.name[len(name) + 1:]] = {"mid": mid, "low": lo, "high": hi, "mean": p.mean(1)}
    day, rows, base = d["day"], [], None
    gap = max(1, round(AHEAD / np.median(np.diff(np.unique(day)).astype(int) / 1.45)))  # 推演期重叠，按不重叠的段数折算
    for k, v in f.items():
        v["actual"] = d["actual"]
        x = loss(v)
        ok = np.isfinite(x)
        base = x if base is None else base
        m = pd.Series((x - base)[ok]).groupby(day[ok]).mean()
        with np.errstate(invalid="ignore", divide="ignore"), warnings.catch_warnings():
            warnings.simplefilter("ignore")  # “什么都不猜”的预期全是 0，算不出相关
            a, b = accuracy(day, v, 20), accuracy(day, v, 5)
            rows.append({"用法": k, "n": a["n"], "综合误差": x[ok].mean(), "相对现在": x[ok].mean() / base[ok].mean() - 1,
                         "配对t": m.mean() / m.std() * np.sqrt(len(m) / gap), "误差20": a["error"], "不猜20": a["still"], "方向": a["direction"],
                         "上涨占比": a["rise"], "覆盖": a["cover"], "范围宽": (v["high"] - v["low"])[ok, -1].mean(), "预期": a["expect"], "实际": a["actual"],
                         "排序5": b.get("ic"), "t5": b.get("ic_t"), "排序20": a.get("ic"), "t20": a.get("ic_t")})
    return pd.DataFrame(rows)


def ranking(root: Path, name: str, h: int = AHEAD) -> pd.DataFrame:
    """同一天里的排序能力，以及扣掉综合得分以后还剩多少。"""
    d = dict(np.load(root / f"{name}.npz"))
    close = d["x"][:, :, 3] * d["p"][:, 2:] + d["p"][:, 1:2]
    sig = {"综合得分": np.load(root / f"{name}_score.npy"), "离400天均价": -d["x"][:, -1, 3], "20天反转": 1 - close[:, -1] / close[:, -21],
           "现在的推演": d["mean"][:, h - 1]}
    for g in sorted((root / "out").glob(f"{name}-*")):
        p = np.concatenate([np.load(x) for x in sorted(g.glob("[0-9]*.npy"))])
        if len(p) == len(close):
            sig[g.name[len(name) + 1:]] = p[:, :, h - 1].mean(1)
    t = pd.DataFrame(sig | {"day": d["day"], "y": d["actual"][:, h - 1]}).dropna()
    gap = max(1, round(h / np.median(np.diff(np.unique(d["day"])).astype(int) / 1.45)))
    r = t.groupby("day")[[*sig, "y"]].rank(pct=True) - 0.5
    rows = []
    for k in sig:
        a, b = r[k], r["综合得分"]
        rest = a - b * (a * b).groupby(t["day"]).transform("sum") / (b * b).groupby(t["day"]).transform("sum") if k != "综合得分" else a
        row = {"信号": k, "n": len(t), "与综合得分": pd.DataFrame({"a": a, "b": b, "d": t["day"]}).groupby("d")[["a", "b"]].apply(lambda x: x["a"].corr(x["b"])).mean()}
        for label, v in (("", a), ("扣除后", rest)):
            ic = pd.DataFrame({"v": v, "y": r["y"], "d": t["day"]}).groupby("d")[["v", "y"]].apply(lambda x: x["v"].corr(x["y"], method="spearman"))
            row |= {f"{label}排序": ic.mean(), f"{label}t": ic.mean() / ic.std() * np.sqrt(len(ic) / gap)}
        rows.append(row)
    return pd.DataFrame(rows)


if __name__ == "__main__":
    what, folder, *rest = sys.argv[1:]
    if what == "export":
        export(Path(folder))
    elif what == "run":
        run(Path(folder), rest[0], rest[1], int(rest[2]), float(rest[3]))
    elif what == "scores":
        scores(Path(folder))
    else:
        print(score(Path(folder), rest[0]).round(4).to_string(index=False))
        if (Path(folder) / f"{rest[0]}_score.npy").exists():
            print(ranking(Path(folder), rest[0]).round(3).to_string(index=False))
