"""Testar värdestrategin på ligamatcher 2024/25–2025/26, där vi har historiska odds.

(CL-odds bakåt i tiden finns inte gratis, så ligamatcherna är vårt bästa test.)
Strategi: spela 1 kr när modellens % gånger oddset ger ett förväntat överskott
större än tröskeln. "Snittodds" används som ersättare för ATG.
Kör: python src/value_backtest.py
"""
import math
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402
from model import DEFAULT, countries, fit_logit, load, log_loss, outcome, probs, run_elo  # noqa: E402


def main():
    con = sqlite3.connect(DB)
    rec = []
    run_elo(load(con), DEFAULT, countries(con), rec)
    odds = {(d, h, a): (oh, od, oa, ph, pd, pa) for d, h, a, oh, od, oa, ph, pd, pa in con.execute(
        "SELECT date, home, away, odds_h, odds_d, odds_a, pin_h, pin_d, pin_a FROM league_matches")}
    train = [(diff, outcome(hg, ag)) for d, lg, h, a, hg, ag, diff in rec if "2022-07" <= d < "2024-07"]
    beta, cut = fit_logit(train)
    test = [(r, odds.get((r[0], r[2], r[3]))) for r in rec if r[0] >= "2024-07"]
    test = [(r, o) for r, o in test if o and all(o)]
    n = len(test)
    m_ll = log_loss([(r[6], outcome(r[4], r[5])) for r, _ in test], beta, cut)
    p_ll = 0.0
    for r, o in test:
        inv = [1 / x for x in o[3:]]
        p_ll -= math.log(inv[outcome(r[4], r[5])] / sum(inv))
    print(f"{n} ligamatcher 2024-07 och framåt")
    print(f"  log loss modell {m_ll:.3f}  vs Pinnacle {p_ll / n:.3f}  (lägre = bättre)")
    print("\n  Värdespel mot snittodds (insats 1 per spel):")
    for thr in [0.0, 0.05, 0.10, 0.15, 0.20]:
        bets = ret = 0
        for r, o in test:
            p = probs(r[6], beta, cut)
            res = outcome(r[4], r[5])
            for i in range(3):
                if p[i] * o[i] - 1 > thr:
                    bets += 1
                    ret += o[i] if i == res else 0
        roi = (ret - bets) / bets if bets else 0
        print(f"   tröskel {thr:4.0%}: {bets:5d} spel, avkastning {roi:+.1%}")
    # Samma sak men modellen blandad med Pinnacle (marknaden): vanligt sätt att
    # bara spela där modellen och marknaden tillsammans ser värde.
    print("\n  Blandning 50/50 modell + Pinnacle, värdespel mot snittodds:")
    for thr in [0.0, 0.03, 0.05, 0.10]:
        bets = ret = 0
        for r, o in test:
            p = probs(r[6], beta, cut)
            inv = [1 / x for x in o[3:]]
            mk = [x / sum(inv) for x in inv]
            res = outcome(r[4], r[5])
            for i in range(3):
                q = 0.5 * p[i] + 0.5 * mk[i]
                if q * o[i] - 1 > thr:
                    bets += 1
                    ret += o[i] if i == res else 0
        roi = (ret - bets) / bets if bets else 0
        print(f"   tröskel {thr:4.0%}: {bets:5d} spel, avkastning {roi:+.1%}")


if __name__ == "__main__":
    main()
