"""Testar modellen på gamla CL-säsonger.

Parametrar väljs på 2022/23–2023/24 (2021/22 är uppvärmning) och
modellen bedöms sedan på 2024/25–2025/26, som den inte har sett.
Vid varje match används bara information från före avspark.
Kör: python src/backtest.py
"""
import itertools
import math
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402
from model import DEFAULT, countries, fit_logit, load, log_loss, outcome, probs, run_elo  # noqa: E402

TUNE = {"2022-23", "2023-24"}
TEST = {"2024-25", "2025-26"}


def samples(cl, seasons):
    return [(diff, outcome(hg, ag)) for d, s, h, a, hg, ag, diff in cl if s in seasons]


def evaluate(smp, beta, cut):
    ll = log_loss(smp, beta, cut)
    hit = sum(max(range(3), key=lambda i: probs(d, beta, cut)[i]) == o for d, o in smp) / len(smp)
    brier = sum(sum((probs(d, beta, cut)[i] - (o == i)) ** 2 for i in range(3)) for d, o in smp) / len(smp)
    return ll, hit, brier


def main():
    con = sqlite3.connect(DB)
    rows, ctry = load(con), countries(con)
    grid = dict(k=[12], k_cl=[30, 45], k_league=[0], lr_mkt=[0.2], k_sot=[10], lr_home=[1.0],
                home=[75], home_cl=[80], spread=[1.0, 1.4, 1.8])
    best = None
    keys = list(grid)
    for vals in itertools.product(*grid.values()):
        p = dict(zip(keys, vals))
        _, cl = run_elo(rows, p, ctry)
        tune = samples(cl, TUNE)
        b, c = fit_logit(tune)
        ll = log_loss(tune, b, c)
        if best is None or ll < best[0]:
            best = (ll, p, b, c)
    ll, p, b, c = best
    print("Bästa parametrar:", p, f"beta={b:.2f} cut={c:.3f}")
    _, cl = run_elo(rows, p, ctry)
    test = samples(cl, TEST)
    # Logit anpassas på all data före testperioden
    b, c = fit_logit(samples(cl, TUNE))
    n = len(test)
    base = [sum(o == i for _, o in samples(cl, TUNE)) / len(samples(cl, TUNE)) for i in range(3)]
    base_ll = -sum(math.log(base[o]) for _, o in test) / n
    base_hit = sum(o == 0 for _, o in test) / n
    m_ll, m_hit, m_brier = evaluate(test, b, c)
    print(f"\nTest på {n} CL-matcher 2024/25–2025/26:")
    print(f"  Modell:          log loss {m_ll:.3f}  träffsäkerhet {m_hit:.1%}  brier {m_brier:.3f}")
    print(f"  Bara hemmalag:   log loss {base_ll:.3f}  träffsäkerhet {base_hit:.1%}")
    # Kalibrering: när modellen säger X %, händer det X % av gångerna?
    print("\n  Kalibrering (hemmavinst):")
    bins = {}
    for d, o in test:
        ph = probs(d, b, c)[0]
        k = min(int(ph * 10), 9)
        bins.setdefault(k, []).append((ph, o == 0))
    for k in sorted(bins):
        v = bins[k]
        print(f"   modell {sum(x for x, _ in v) / len(v):5.0%}  utfall {sum(y for _, y in v) / len(v):5.0%}  ({len(v)} matcher)")
    return p, b, c


if __name__ == "__main__":
    main()
