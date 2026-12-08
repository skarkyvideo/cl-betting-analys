"""Testar modellen på gamla CL-säsonger.

Modellens parametrar anpassas på 2013/14–2023/24 (2011–2013 är uppvärmning) och
modellen bedöms på 2024/25–2025/26, som den inte har sett.
Vid varje match används bara information från före avspark.
Kör: python src/backtest.py
"""
import math
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402
from model import (DEFAULT, countries, fit_logit, fit_poisson, load, log_loss,  # noqa: E402
                   outcome, poisson_probs, run_elo)

TUNE = {f"{y}-{(y + 1) % 100:02d}" for y in range(2013, 2024)}
TEST = {"2024-25", "2025-26"}


def samples(cl, seasons):
    return [((diff, tot), outcome(hg, ag)) for d, s, h, a, hg, ag, diff, tot in cl if s in seasons]


def main():
    con = sqlite3.connect(DB)
    _, cl, _ = run_elo(load(con), DEFAULT, countries(con))
    tune, test = samples(cl, TUNE), samples(cl, TEST)
    s, rho = fit_poisson(tune)
    pr = [poisson_probs(d, t, s, rho) for (d, t), _ in test]
    out = [o for _, o in test]
    n = len(test)
    ll = -sum(math.log(p[o]) for p, o in zip(pr, out)) / n
    hit = sum(max(range(3), key=lambda i: p[i]) == o for p, o in zip(pr, out)) / n
    b, c = fit_logit([(d, o) for (d, _), o in tune])
    ll_v1 = log_loss([(d, o) for (d, _), o in test], b, c)
    base = [sum(o == i for _, o in tune) / len(tune) for i in range(3)]
    base_ll = -sum(math.log(base[o]) for o in out) / n
    print(f"Målmodell: s={s:.2f} rho={rho:.2f}")
    print(f"Test på {n} CL-matcher 2024/25–2025/26 (lägre log loss = bättre):")
    print(f"  Målmodell (v3):        log loss {ll:.3f}  rätt utfall {hit:.1%}")
    print(f"  Elo + logit (v2):      log loss {ll_v1:.3f}")
    print(f"  Bara historiska snitt: log loss {base_ll:.3f}")
    for i, name in enumerate(["Hemmavinst", "Oavgjort", "Bortavinst"]):
        print(f"\n  Kalibrering {name.lower()}:")
        bins = {}
        for p, o in zip(pr, out):
            bins.setdefault(min(int(p[i] * 5), 4), []).append((p[i], o == i))
        for k in sorted(bins):
            v = bins[k]
            print(f"   modell {sum(x for x, _ in v) / len(v):5.0%}  utfall "
                  f"{sum(y for _, y in v) / len(v):5.0%}  ({len(v)} matcher)")


if __name__ == "__main__":
    main()
