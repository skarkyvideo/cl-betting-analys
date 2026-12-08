"""Steg 2: modell som ger 1/X/2-sannolikheter.

1. Elo-styrka för varje lag, uppdaterad efter varje liga- och CL-match.
   Ligorna har olika startnivå (Premier League starkast osv.); CL-matcherna
   flyttar sedan styrka mellan ligorna.
2. Skillnaden i Elo (inkl. hemmafördel) görs om till 1/X/2 med en
   "ordnad logit" vars två parametrar anpassas på historiska CL-matcher.
"""
import math
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402
from teams import canon  # noqa: E402

LEAGUE_INIT = {
    "E0": 1700, "SP1": 1680, "I1": 1660, "D1": 1660, "F1": 1620, "P1": 1590,
    "N1": 1570, "B1": 1540, "T1": 1530, "RUS": 1500, "SC0": 1500, "AUT": 1500,
    "G1": 1500, "SWZ": 1480, "DNK": 1480, "NOR": 1440, "SWE": 1420, "POL": 1420,
    "ROU": 1400,
}
CL_ONLY_INIT = 1450        # lag vars liga saknas i datan (t.ex. Tjeckien, Ukraina)
PROMOTED_PENALTY = 75      # lag som dyker upp senare har oftast gått upp en division

DEFAULT = dict(k=12.0, k_cl=45.0, k_league=0.0, home=75.0, home_cl=80.0, spread=1.4,
               lr_mkt=0.2, k_sot=10.0, lr_home=1.0)  # valda med src/backtest.py


def countries(con):
    return {t: c for t, c in con.execute(
        "SELECT home, home_country FROM matches UNION SELECT away, away_country FROM matches")}


def load(con):
    """Alla matcher i datumordning: (datum, liga/'CL', hemma, borta, hm, bm, säsong)."""
    rows = []
    for d, lg, h, a, hg, ag, ph, pd, pa, hs, as_ in con.execute(
            "SELECT date, league, home, away, home_goals, away_goals, pin_h, pin_d, pin_a, "
            "home_sot, away_sot FROM league_matches"):
        mkt = None
        if ph and pd and pa:
            inv = (1 / ph, 1 / pd, 1 / pa)
            fh, fa = inv[0] / sum(inv), inv[2] / sum(inv)
            # Marknadens styrkeskillnad (inkl. hemmafördel) i Elo-enheter,
            # genom att vända på den ordnade logiten (beta ~ 2.4).
            mkt = 400 * (math.log(fh / (1 - fh)) - math.log(fa / (1 - fa))) / (2 * 2.4)
        sot = hs / (hs + as_) if hs is not None and as_ is not None and hs + as_ > 0 else None
        rows.append((d, lg, h, a, hg, ag, (mkt, sot)))
    rows += [(d, "CL", h, a, hg, ag, s) for d, h, a, hg, ag, s in con.execute(
        "SELECT date, home, away, home_goals, away_goals, season FROM matches "
        "WHERE home_goals IS NOT NULL")]
    rows.sort(key=lambda r: (r[0], r[1] != "CL"))
    return rows


def gd_mult(gd):
    gd = abs(gd)
    return 1.0 if gd <= 1 else 1.5 if gd == 2 else (11 + gd) / 8


def run_elo(rows, p=DEFAULT, team_country=None, record=None):
    """Går igenom matcherna. Lagets styrka = egen rating (inom ligan) + ligans nivå.
    Ligamatcher flyttar bara egen rating. CL-matcher flyttar både lagen och,
    lite grand, hela ligans nivå, så att t.ex. starka resultat för portugisiska
    lag lyfter hela Portugal.
    Returnerar (styrka per lag, lista med CL-matcher och Elo-diff före avspark)."""
    team_country = team_country or {}
    r, league_of = {}, {}
    off = {lg: 1500 + (v - 1500) * p["spread"] for lg, v in LEAGUE_INIT.items()}
    cl = []
    home = {}  # hemmafördel per liga, justeras löpande (den har minskat de senaste åren)
    for d, lg, h, a, hg, ag, season in rows:  # för ligamatcher är 'season' marknadens förväntan
        for t in (h, a):
            if t not in league_of:
                if lg == "CL":
                    league_of[t] = "C:" + team_country.get(t, t)
                    off.setdefault(league_of[t], CL_ONLY_INIT)
                    r[t] = 0.0
                else:
                    league_of[t] = lg
                    r[t] = -PROMOTED_PENALTY if d > "2021-10-01" else 0.0
            elif lg != "CL" and league_of[t] != lg and league_of[t].startswith("C:"):
                league_of[t] = lg   # laget hittades först i CL, nu vet vi ligan
        eh = r[h] + off[league_of[h]]
        ea = r[a] + off[league_of[a]]
        home_adv = p["home_cl"] if lg == "CL" else home.setdefault(lg, p["home"])
        diff = eh + home_adv - ea
        if lg == "CL":
            cl.append((d, season, h, a, hg, ag, diff))
        elif record is not None:
            record.append((d, lg, h, a, hg, ag, diff))
        exp = 1 / (1 + 10 ** (-diff / 400))
        score = 1.0 if hg > ag else 0.0 if hg < ag else 0.5
        m = gd_mult(hg - ag) * (score - exp)
        if lg != "CL":
            mk0 = season[0]
            # Lär hemmafördelen av marknaden om odds finns, annars av resultatet
            home[lg] += p.get("lr_home", 0) * ((mk0 - diff) / 400 if mk0 is not None else (score - exp))
        mkt, sot = season if lg != "CL" else (None, None)
        if sot is not None and p.get("k_sot", 0) > 0:
            # Andel skott på mål: ett mindre slumpartat mått på vem som var bäst.
            r[h] += p["k_sot"] * (sot - exp)
            r[a] -= p["k_sot"] * (sot - exp)
        if mkt is not None and p.get("lr_mkt", 0) > 0:
            # Ligamatch med Pinnacle-odds: dra lagens styrka mot vad marknaden
            # trodde före matchen (oddsen bär info om skador, form, laguppställning).
            err = mkt - diff
            r[h] += p["lr_mkt"] * err / 2
            r[a] -= p["lr_mkt"] * err / 2
        if lg == "CL":
            r[h] += p["k_cl"] * m
            r[a] -= p["k_cl"] * m
            if league_of[h] != league_of[a]:
                off[league_of[h]] += p["k_league"] * m
                off[league_of[a]] -= p["k_league"] * m
        else:
            r[h] += p["k"] * m
            r[a] -= p["k"] * m
    return {t: r[t] + off[league_of[t]] for t in r}, cl


def sigmoid(x):
    return 1 / (1 + math.exp(-x))


def probs(diff, beta, cut):
    x = diff / 400
    ph = sigmoid(beta * x - cut)
    pa = sigmoid(-beta * x - cut)
    return ph, 1 - ph - pa, pa


def outcome(hg, ag):
    return 0 if hg > ag else 2 if hg < ag else 1


def log_loss(samples, beta, cut):
    s = 0.0
    for diff, o in samples:
        s -= math.log(max(probs(diff, beta, cut)[o], 1e-9))
    return s / len(samples)


def fit_logit(samples):
    """Grovt rutnät + förfining. Två parametrar, så det räcker gott."""
    best = None
    for beta in [x / 10 for x in range(10, 61, 2)]:
        for cut in [x / 100 for x in range(10, 120, 4)]:
            ll = log_loss(samples, beta, cut)
            if best is None or ll < best[0]:
                best = (ll, beta, cut)
    _, b0, c0 = best
    for beta in [b0 + x / 100 for x in range(-20, 21, 2)]:
        for cut in [c0 + x / 1000 for x in range(-40, 41, 5)]:
            ll = log_loss(samples, beta, cut)
            if ll < best[0]:
                best = (ll, beta, cut)
    return best[1], best[2]


class Model:
    def __init__(self, con=None, params=DEFAULT, train_seasons=None):
        con = con or sqlite3.connect(DB)
        self.params = params
        self.ratings, self.cl = run_elo(load(con), params, countries(con))
        train = [(diff, outcome(hg, ag)) for d, s, h, a, hg, ag, diff in self.cl
                 if s != "2021-22" and (train_seasons is None or s in train_seasons)]
        self.beta, self.cut = fit_logit(train)

    def rating(self, team):
        return self.ratings.get(canon(team))

    def predict(self, home, away, neutral=False):
        rh, ra = self.rating(home), self.rating(away)
        if rh is None or ra is None:
            return None
        diff = rh - ra + (0 if neutral else self.params["home_cl"])
        return probs(diff, self.beta, self.cut)


if __name__ == "__main__":
    m = Model()
    print(f"beta={m.beta:.2f} cut={m.cut:.3f}")
    top = sorted(m.ratings.items(), key=lambda x: -x[1])[:20]
    for t, v in top:
        print(f"{v:7.0f}  {t}")
