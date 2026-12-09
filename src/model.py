"""Steg 2: modell som ger 1/X/2-sannolikheter.

1. Elo-styrka för varje lag, uppdaterad efter varje liga- och CL-match.
   Ligorna har olika startnivå (Premier League starkast osv.); CL-matcherna
   flyttar sedan styrka mellan ligorna.
2. Varje lag har också en "målnivå" (hur många mål det brukar bli i deras matcher).
3. Elo-skillnad -> förväntad målskillnad, målnivå -> förväntat antal mål.
   En Poisson-målmodell ger sedan 1/X/2. Färre förväntade mål = större chans till oavgjort.
"""
import json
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

EURO = {"CL", "EL", "ECL"}

DEFAULT = dict(k=12.0, k_cl=45.0, k_league=3.0, home=75.0, home_cl=80.0, spread=1.4,
               lr_mkt=0.2, k_sot=10.0, lr_home=1.0, k_el_mult=1.0, lr_tempo=0.03, compress=0.0)  # valda med src/backtest.py


PARAMS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "params.json")


def current_params():
    """Den version som vunnit självträningen (data/params.json), annars DEFAULT."""
    try:
        with open(PARAMS_FILE) as f:
            return {**DEFAULT, **json.load(f)["params"]}
    except (OSError, ValueError, KeyError):
        return dict(DEFAULT)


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
    # Årets resultat i CL/EL/ECL (från The Odds API) tills openfootball har säsongen
    try:
        seen = {(d, h, a) for d, _, h, a, *_ in rows}
        for ko, comp, h, a, hg, ag in con.execute(
                "SELECT e.kickoff, e.comp, e.home, e.away, r.home_goals, r.away_goals "
                "FROM results r JOIN events e USING (event_id) WHERE r.home_goals IS NOT NULL"):
            d, h, a = ko[:10], canon(h), canon(a)
            if comp not in EURO:
                continue  # ligamatcher kommer från football-data.co.uk (med odds)
            if (d, h, a) not in seen:
                rows.append((d, comp, h, a, hg, ag, "live" if comp == "CL" else None))
    except sqlite3.OperationalError:
        pass
    # Europa League / Conference League: används för att lära Elo, men testas inte på
    try:
        rows += [(d, comp, h, a, hg, ag, None) for d, comp, h, a, hg, ag in con.execute(
            "SELECT date, comp, home, away, home_goals, away_goals FROM euro_matches")]
    except sqlite3.OperationalError:
        pass
    rows.sort(key=lambda r: (r[0], r[1] != "CL"))
    return rows


def gd_mult(gd):
    gd = abs(gd)
    return 1.0 if gd <= 1 else 1.5 if gd == 2 else (11 + gd) / 8


def run_elo(rows, p=DEFAULT, team_country=None, record=None, extra=None):
    """Går igenom matcherna. Lagets styrka = egen rating (inom ligan) + ligans nivå.
    Ligamatcher flyttar bara egen rating. CL-matcher flyttar både lagen och,
    lite grand, hela ligans nivå, så att t.ex. starka resultat för portugisiska
    lag lyfter hela Portugal.
    Returnerar (styrka per lag, lista med CL-matcher och Elo-diff före avspark)."""
    team_country = team_country or {}
    first = rows[0][0] if rows else "2011-07-01"
    late_after = f"{int(first[:4])}-10-01"
    r, league_of = {}, {}
    off = {lg: 1500 + (v - 1500) * p["spread"] for lg, v in LEAGUE_INIT.items()}
    cl = []

    def scale(lg):
        # I svagare ligor är skillnaderna mellan topp och botten större i Elo-enheter,
        # vilket överskattar ligornas topplag i Europa. "compress" krymper dem.
        base_lg = LEAGUE_INIT.get(lg)
        if base_lg is None or not p.get("compress"):
            return 1.0
        return 1 - p["compress"] * (1700 - base_lg) / 300

    def eff(t):
        lg = league_of[t]
        return off[lg] + r[t] * (scale(lg) if lg in LEAGUE_INIT else 1.0)

    home = {}  # hemmafördel per liga, justeras löpande (den har minskat de senaste åren)
    tempo, base = {}, {}  # målnivå: per lag (avvikelse) och per liga/CL (snitt mål per match)
    for d, lg, h, a, hg, ag, season in rows:  # för ligamatcher är 'season' marknadens förväntan
        for t in (h, a):
            if t not in league_of:
                if lg in EURO:
                    league_of[t] = "C:" + team_country.get(t, t)
                    off.setdefault(league_of[t], CL_ONLY_INIT)
                    r[t] = 0.0
                else:
                    league_of[t] = lg
                    r[t] = -PROMOTED_PENALTY if d > late_after else 0.0
            elif lg not in EURO and league_of[t] != lg and league_of[t].startswith("C:"):
                league_of[t] = lg   # laget hittades först i CL, nu vet vi ligan
        eh = eff(h)
        ea = eff(a)
        home_adv = p["home_cl"] if lg in EURO else home.setdefault(lg, p["home"])
        diff = eh + home_adv - ea
        b = base.setdefault(lg, 2.8)
        total = max(b + tempo.get(h, 0.0) + tempo.get(a, 0.0), 1.0)
        if lg == "CL":
            cl.append((d, season, h, a, hg, ag, diff, total))
        elif record is not None:
            record.append((d, lg, h, a, hg, ag, diff, total))
        err = (hg + ag) - total
        lr_t = p.get("lr_tempo", 0.03)
        tempo[h] = tempo.get(h, 0.0) + lr_t * err / 2
        tempo[a] = tempo.get(a, 0.0) + lr_t * err / 2
        base[lg] = b + 0.005 * err
        exp = 1 / (1 + 10 ** (-diff / 400))
        score = 1.0 if hg > ag else 0.0 if hg < ag else 0.5
        m = gd_mult(hg - ag) * (score - exp)
        if lg not in EURO:
            mk0 = season[0]
            # Lär hemmafördelen av marknaden om odds finns, annars av resultatet
            home[lg] += p.get("lr_home", 0) * ((mk0 - diff) / 400 if mk0 is not None else (score - exp))
        mkt, sot = season if lg not in EURO else (None, None)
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
        if lg in EURO:
            kc = p["k_cl"] * (1 if lg == "CL" else p.get("k_el_mult", 0.8))
            r[h] += kc * m
            r[a] -= kc * m
            if league_of[h] != league_of[a]:
                off[league_of[h]] += p["k_league"] * m
                off[league_of[a]] -= p["k_league"] * m
        elif False:
            r[h] += p["k_cl"] * m
            r[a] -= p["k_cl"] * m
            if league_of[h] != league_of[a]:
                off[league_of[h]] += p["k_league"] * m
                off[league_of[a]] -= p["k_league"] * m
        else:
            r[h] += p["k"] * m
            r[a] -= p["k"] * m
    if extra is not None:
        extra["home"], extra["base"] = home, base
    return {t: eff(t) for t in r}, cl, (tempo, base.get("CL", 2.8))


def sigmoid(x):
    return 1 / (1 + math.exp(-x))


def probs(diff, beta, cut):
    x = diff / 400
    ph = sigmoid(beta * x - cut)
    pa = sigmoid(-beta * x - cut)
    return ph, 1 - ph - pa, pa


def score_matrix(lh, la, rho, n=11):
    """Sannolikhet för varje resultat i-j (Poisson med Dixon-Coles-justering)."""
    ph, pa = [math.exp(-lh)], [math.exp(-la)]
    for k in range(1, n):
        ph.append(ph[-1] * lh / k)
        pa.append(pa[-1] * la / k)
    m = [[ph[i] * pa[j] for j in range(n)] for i in range(n)]
    m[0][0] *= 1 - lh * la * rho
    m[0][1] *= 1 + lh * rho
    m[1][0] *= 1 + la * rho
    m[1][1] *= 1 - rho
    t = sum(map(sum, m))
    return [[x / t for x in row] for row in m]


def poisson_probs(diff, total, s, rho):
    """1/X/2 från förväntade mål. Elo-diff -> målskillnad (s mål per 400 Elo),
    lagens målnivå -> totalt antal mål. rho > 0 ger fler 0-0/1-1 (Dixon-Coles)."""
    sup = s * diff / 400
    lh = max((total + sup) / 2, 0.05)
    la = max((total - sup) / 2, 0.05)
    ph = [math.exp(-lh)]
    pa = [math.exp(-la)]
    for k in range(1, 11):
        ph.append(ph[-1] * lh / k)
        pa.append(pa[-1] * la / k)
    w = d = l = 0.0
    for i in range(11):
        for j in range(11):
            q = ph[i] * pa[j]
            if i == 0 and j == 0:
                q *= 1 - lh * la * rho
            elif i == 0 and j == 1:
                q *= 1 + lh * rho
            elif i == 1 and j == 0:
                q *= 1 + la * rho
            elif i == 1 and j == 1:
                q *= 1 - rho
            if i > j:
                w += q
            elif i == j:
                d += q
            else:
                l += q
    t = w + d + l
    return w / t, d / t, l / t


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


def fit_poisson(samples):
    """Väljer s (mål per 400 Elo) och rho på historiska CL-matcher."""
    best = None
    for s in [x / 10 for x in range(12, 31)]:
        for rho in [x / 100 for x in range(-10, 16, 5)]:
            ll = -sum(math.log(max(poisson_probs(d, t, s, rho)[o], 1e-9))
                      for (d, t), o in samples) / len(samples)
            if best is None or ll < best[0]:
                best = (ll, s, rho)
    return best[1], best[2]


class Model:
    def __init__(self, con=None, params=None, train_seasons=None):
        con = con or sqlite3.connect(DB)
        params = params or current_params()
        self.params = params
        self.extra = {}
        self.ratings, self.cl, (self.tempo, self.cl_base) = run_elo(load(con), params, countries(con),
                                                                    extra=self.extra)
        train = [((diff, tot), outcome(hg, ag)) for d, s, h, a, hg, ag, diff, tot in self.cl
                 if s >= "2013-14" and (train_seasons is None or s in train_seasons)]
        self.s, self.rho = fit_poisson(train)

    def rating(self, team):
        return self.ratings.get(canon(team))

    def _ctx(self, league, neutral):
        """Hemmafördel och målnivå: CL-värden, eller ligans egna för ligamatcher (t.ex. "N1")."""
        if league and league not in EURO:
            h = self.extra.get("home", {}).get(league, self.params["home"])
            b = self.extra.get("base", {}).get(league, self.cl_base)
        else:
            h, b = self.params["home_cl"], self.cl_base
        return (0 if neutral else h), b

    def goals(self, home, away, neutral=False, league=None):
        """Förväntade mål (hemma, borta) för en match."""
        rh, ra = self.rating(home), self.rating(away)
        if rh is None or ra is None:
            return None
        hadv, b = self._ctx(league, neutral)
        diff = rh - ra + hadv
        total = max(b + self.tempo.get(canon(home), 0) + self.tempo.get(canon(away), 0), 1.0)
        sup = self.s * diff / 400
        return max((total + sup) / 2, 0.05), max((total - sup) / 2, 0.05)

    def market_probs(self, home, away, league=None):
        """Modellens chans för över/under-gränser och båda lagen gör mål."""
        g = self.goals(home, away, league=league)
        if not g:
            return None
        m = score_matrix(g[0], g[1], self.rho)
        n = len(m)
        out = {"btts": sum(m[i][j] for i in range(1, n) for j in range(1, n))}
        for line in (0.5, 1.5, 2.5, 3.5, 4.5):
            out[("over", line)] = sum(m[i][j] for i in range(n) for j in range(n) if i + j > line)
        return out

    def predict(self, home, away, neutral=False, league=None):
        rh, ra = self.rating(home), self.rating(away)
        if rh is None or ra is None:
            return None
        hadv, b = self._ctx(league, neutral)
        diff = rh - ra + hadv
        total = max(b + self.tempo.get(canon(home), 0) + self.tempo.get(canon(away), 0), 1.0)
        return poisson_probs(diff, total, self.s, self.rho)


if __name__ == "__main__":
    m = Model()
    print(f"s={m.s:.2f} rho={m.rho:.2f}")
    top = sorted(m.ratings.items(), key=lambda x: -x[1])[:20]
    for t, v in top:
        print(f"{v:7.0f}  {t}")
