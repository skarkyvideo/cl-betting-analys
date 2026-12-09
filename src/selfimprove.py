"""Självträning: utmanare mot nuvarande modellversion (körs varje vecka).

Provar justerade varianter av nuvarande parametrar. En utmanare tar bara över om den
är bättre på träningssäsongerna OCH inte sämre på testsäsongerna + årets matcher, som
den inte har valts på. Resultatet loggas i data/improve_log.json och visas på sidan.
Kör: python src/selfimprove.py [antal utmanare]
"""
import json
import math
import os
import random
import sqlite3
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402
from model import PARAMS_FILE, countries, current_params, fit_poisson, load, outcome, poisson_probs, run_elo  # noqa: E402

TUNE = {f"{y}-{(y + 1) % 100:02d}" for y in range(2013, 2024)}
TEST = {"2024-25", "2025-26", "2026-27", "live"}
LOG_FILE = os.path.join(os.path.dirname(PARAMS_FILE), "improve_log.json")
TUNABLE = {"k": (2, 40), "k_cl": (10, 120), "k_league": (0, 15), "home": (20, 120), "home_cl": (20, 140),
           "lr_mkt": (0, 0.8), "k_sot": (0, 30), "lr_home": (0, 3), "k_el_mult": (0.3, 1.5),
           "lr_tempo": (0, 0.1)}


def score(rows, ctry, params):
    _, cl, _ = run_elo(rows, params, ctry)
    tune = [((d, t), outcome(hg, ag)) for _, s, h, a, hg, ag, d, t in cl if s in TUNE]
    test = [((d, t), outcome(hg, ag)) for _, s, h, a, hg, ag, d, t in cl if s in TEST]
    s, rho = fit_poisson(tune)
    ll = lambda sm: -sum(math.log(max(poisson_probs(d, t, s, rho)[o], 1e-9)) for (d, t), o in sm) / len(sm)
    return ll(tune), ll(test), len(test)


def mutate(p, rnd):
    q = dict(p)
    for k in rnd.sample(sorted(TUNABLE), rnd.randint(1, 3)):
        lo, hi = TUNABLE[k]
        v = q[k] * math.exp(rnd.gauss(0, 0.25)) if q[k] > 0 else rnd.uniform(lo, hi) * 0.2
        q[k] = round(min(hi, max(lo, v)), 4)
    return q


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    con = sqlite3.connect(DB)
    rows, ctry = load(con), countries(con)
    champ = current_params()
    c_tune, c_test, n_test = score(rows, ctry, champ)
    print(f"Nuvarande: träning {c_tune:.4f}  test {c_test:.4f} ({n_test} matcher)")
    rnd = random.Random(datetime.now(timezone.utc).strftime("%Y-%W"))
    best = None
    for i in range(n):
        cand = mutate(champ if best is None or rnd.random() < 0.5 else best[2], rnd)
        t, te, _ = score(rows, ctry, cand)
        print(f"  utmanare {i + 1}: träning {t:.4f}  test {te:.4f}")
        if best is None or t < best[0]:
            best = (t, te, cand)
    adopted = best[0] < c_tune - 0.0005 and best[1] <= c_test
    if adopted:
        with open(PARAMS_FILE, "w") as f:
            json.dump({"params": best[2], "since": datetime.now(timezone.utc).date().isoformat(),
                       "tune_ll": round(best[0], 4), "test_ll": round(best[1], 4)}, f, indent=1)
    try:
        with open(LOG_FILE) as f:
            log = json.load(f)
    except (OSError, ValueError):
        log = []
    log.append({"date": datetime.now(timezone.utc).date().isoformat(), "tried": n,
                "champ_tune": round(c_tune, 4), "champ_test": round(c_test, 4),
                "best_tune": round(best[0], 4), "best_test": round(best[1], 4), "adopted": adopted})
    with open(LOG_FILE, "w") as f:
        json.dump(log[-52:], f, indent=1)
    print("Ny version tar över" if adopted else "Nuvarande version behålls (ingen utmanare var bättre på båda)")


if __name__ == "__main__":
    main()
