"""综合得分的排序能力：回头拟合、逐年向前检验、2026 年实际，三者的差距就是拟合的水分。写进 forecast_2026.json。

    python -m tools.score_test
"""

import json
from datetime import date

import numpy as np
import pandas as pd

from app.backtest.outcomes import Rule, outcomes
from app.backtest.panel import load_panel, risk_flags
from app.strategy.gate import market
from app.strategy.score import load_model
from app.strategy.train import table, walk_forward
from app.strategy.universe import AVOID
from tools.forecast_test import OUT


def main() -> None:
    p = load_panel(date(2016, 1, 1), market()["date"].iloc[-1].date(), unseal=True)
    f = risk_flags(p)
    p.universe = p.universe & ~np.logical_or.reduce([f[k] for k in AVOID])
    t, m = table(p, workers=2), load_model()
    ret, year = outcomes(p, Rule(20)).ret, p.days.astype("datetime64[Y]").astype(int) + 1970
    fit = t.scores(np.array([m.weights[n] for n in t.names], "float32"), np.arange(len(p.days)), p.shape)
    forward, _ = walk_forward(t, ret, p)
    out = []
    for d in range(4, len(p.days), 5):
        for kind, s in (("回头拟合", fit[d]), ("逐年向前", forward[d])):
            ok = np.isfinite(ret[d]) & np.isfinite(s)
            if ok.sum() >= 200:
                a, b = pd.Series(s[ok]).rank(pct=True), pd.Series(ret[d][ok])
                out.append({"year": int(year[d]), "kind": kind, "ic": a.corr(b, method="spearman"), **(b.groupby(np.minimum((a * 10).astype(int), 9)).mean() - b.mean()).to_dict()})
    d = pd.DataFrame(out)
    old = d[d["year"].between(2019, 2025)]
    r = {"years": [{"year": int(y), "回头拟合": float(g.loc[g["kind"] == "回头拟合", "ic"].mean()), "逐年向前": float(g.loc[g["kind"] == "逐年向前", "ic"].mean()) if y < 2026 else None}
                   for y, g in d[d["year"] >= 2019].groupby("year")],
         "fit": float(old.loc[old["kind"] == "回头拟合", "ic"].mean()), "forward": float(old.loc[old["kind"] == "逐年向前", "ic"].mean()),
         "real": float(d.loc[d["year"] == 2026, "ic"].mean()),
         "groups": {"预期": old.loc[old["kind"] == "逐年向前", list(range(10))].mean().tolist(), "实际": d.loc[d["year"] == 2026, list(range(10))].mean().tolist()}}
    print(json.dumps(r, ensure_ascii=False, indent=1))
    OUT.write_text(json.dumps(json.loads(OUT.read_text(encoding="utf-8")) | {"score": r}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
