"""Värdefilter, insatsförslag, logg/facit, Slack-notis och webbsidan.

Värde = ATG betalar mer än Pinnacles "rättvisa" sannolikhet motsvarar.
Pinnacle har marknadens skarpaste odds; när ATG:s odds ligger över dem är spelet
värt mer än det kostar (i snitt, över många spel). Modellens % visas bredvid.

Spelformer: 1X2, över/under mål och båda lagen gör mål (när ATG och Pinnacle har dem).
Varje förslag sparas med oddset när det först dök upp och rättas när resultatet finns.
Vi sparar också sista oddset före avspark ("slutoddset"): slår ATG-oddset vi fick
Pinnacles slutodds är det ett bra tecken, även när spelet förlorar.
Kör: python src/predict.py  -> site/index.html
"""
import html
import math
import json
import os
import sqlite3
from urllib.parse import urlparse
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB, ROOT  # noqa: E402
from model import Model  # noqa: E402

BOOK = "atg_se"
SHARP = "pinnacle"
MIN_EDGE = 0.02       # ATG ska betala minst 2 % mer än rättvist pris
STRONG_EDGE = 0.05    # stark signal: minst 5 % och modellen håller med
KELLY = 0.25          # försiktig bråkdels-Kelly
MAX_STAKE = 0.03      # aldrig mer än 3 % av spelkassan på ett spel
MIN_STAKE_KR = 10     # minsta insats i kronor (räknas i webbläsaren)
COMP_NAME = {"CL": "Champions League", "EL": "Europa League", "ECL": "Conference League",
             "NL": "Eredivisie", "BE": "Belgiska ligan"}
MATCH_MIN = 115  # en match är slut ungefär så här många minuter efter avspark
ATG_FALLBACK = "https://www.atg.se/sport/football"
COMP_LEAGUE = {"NL": "N1", "BE": "B1"}  # ligakod hos football-data.co.uk
SITE = os.path.join(ROOT, "site", "index.html")
TZ = timezone(timedelta(hours=1))


def sv(x):
    return f"{x:.2f}".replace(".", ",")


def pct(x):
    return "–" if x is None else f"{round(x * 100)}%"


def fair(prices):
    inv = [1 / p for p in prices]
    return [x / sum(inv) for x in inv]


def sel_label(m, market, sel, point):
    if market == "h2h":
        return {"1": m["home"], "X": "Oavgjort", "2": m["away"]}[sel]
    if market == "totals":
        return f"{'Över' if sel == 'Over' else 'Under'} {sv(point).rstrip('0').rstrip(',')} mål"
    return "Båda lagen gör mål" if sel == "Yes" else "Inte båda lagen gör mål"


def _pois_cdf(lam, k):
    t = term = math.exp(-lam)
    for i in range(1, k + 1):
        term *= lam / i
        t += term
    return t


def _over_prob(lam, line):
    """Chans att ett över-spel vinner på en (ev. asiatisk) mållinje, givet förväntat antal mål."""
    q = round(line * 4) / 4
    if q % 0.5 == 0.25:  # kvartslinje = hälften på varje närliggande linje
        return (_over_prob(lam, q - 0.25) + _over_prob(lam, q + 0.25)) / 2
    if q == int(q):  # hel linje: lika = pengarna tillbaka
        k = int(q)
        p_eq = _pois_cdf(lam, k) - (_pois_cdf(lam, k - 1) if k > 0 else 0)
        return (1 - _pois_cdf(lam, k)) / max(1 - p_eq, 1e-9)
    return 1 - _pois_cdf(lam, int(q))


def totals_fair_at(line_p, over_p, line_t):
    """Räknar om Pinnacles chans på deras mållinje till ATG:s linje."""
    lo, hi = 0.1, 9.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if _over_prob(mid, line_p) < over_p:
            lo = mid
        else:
            hi = mid
    o = _over_prob((lo + hi) / 2, line_t)
    return [o, 1 - o]


def stake(edge, odds):
    return max(0.0, min(MAX_STAKE, KELLY * edge / (odds - 1)))


def setup(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS picks (
      event_id TEXT, comp TEXT, kickoff TEXT, home TEXT, away TEXT,
      market TEXT, selection TEXT, point REAL,
      odds REAL, fair_p REAL, model_p REAL, edge REAL, signal TEXT, stake REAL, first_seen TEXT,
      close_odds REAL, close_fair_p REAL, last_seen TEXT, notified INTEGER DEFAULT 0,
      PRIMARY KEY (event_id, market, selection, point));
    CREATE TABLE IF NOT EXISTS results (
      event_id TEXT PRIMARY KEY, home_goals INTEGER, away_goals INTEGER);
    CREATE TABLE IF NOT EXISTS preds (
      event_id TEXT PRIMARY KEY, comp TEXT, kickoff TEXT,
      m1 REAL, mx REAL, m2 REAL, p1 REAL, px REAL, p2 REAL, updated TEXT);
    """)
    # Flytta över förslag från första versionen (bara 1X2)
    try:
        con.execute("""INSERT OR IGNORE INTO picks (event_id, comp, kickoff, home, away, market,
            selection, point, odds, fair_p, model_p, edge, signal, stake, first_seen, close_odds,
            close_fair_p, last_seen, notified)
            SELECT event_id, 'CL', kickoff, home, away, 'h2h', outcome, 0, atg_odds, fair_p, model_p,
            edge, 'svag', 0, updated, atg_odds, fair_p, updated, 1 FROM suggestions""")
    except sqlite3.OperationalError:
        pass


def model_p(model, ev, market, sel, point):
    if market == "h2h":
        p = model.predict(ev["home"], ev["away"], league=COMP_LEAGUE.get(ev["comp"]))
        return p and p["1X2".index(sel)]
    mp = model.market_probs(ev["home"], ev["away"], league=COMP_LEAGUE.get(ev["comp"]))
    if not mp:
        return None
    if market == "btts":
        return mp["btts"] if sel == "Yes" else 1 - mp["btts"]
    over = mp.get(("over", point))
    if over is None:
        return None
    return over if sel == "Over" else 1 - over


def build(con, now=None):
    now = now or datetime.now(timezone.utc)
    setup(con)
    model = Model(con)
    events = {r[0]: {"id": r[0], "comp": r[1], "kickoff": r[2], "home": r[3], "away": r[4]}
              for r in con.execute("SELECT event_id, comp, kickoff, home, away FROM events")}
    try:
        for eid, link in con.execute("SELECT event_id, atg FROM links"):
            if eid in events and link and urlparse(link).hostname in ("atg.se", "www.atg.se"):
                events[eid]["atg"] = link
    except sqlite3.OperationalError:
        pass  # inga länkar hämtade än
    prices = {}
    for eid, bk, mk, sel, pt, price in con.execute(
            "SELECT event_id, bookmaker, market, selection, point, price FROM prices WHERE bookmaker IN (?,?)",
            (BOOK, SHARP)):
        prices.setdefault(eid, {}).setdefault((mk, pt), {}).setdefault(bk, {})[sel] = price

    matches = []
    for ev in sorted(events.values(), key=lambda x: x["kickoff"]):
        ko = datetime.fromisoformat(ev["kickoff"].replace("Z", "+00:00"))
        if ko < now - timedelta(minutes=MATCH_MIN) or ko > now + timedelta(days=8):
            continue
        started = ko <= now
        markets = []
        evp = prices.get(ev["id"], {})
        sharp_tot = [(pt, b[SHARP]) for (mk, pt), b in evp.items()
                     if mk == "totals" and "Over" in b.get(SHARP, {}) and "Under" in b.get(SHARP, {})]
        for (mk, pt), books in sorted(evp.items()):
            sels = ["1", "X", "2"] if mk == "h2h" else ["Over", "Under"] if mk == "totals" else ["Yes", "No"]
            if not all(s_ in books.get(BOOK, {}) for s_ in sels):
                continue
            derived = False
            if all(s_ in books.get(SHARP, {}) for s_ in sels):
                fp = fair([books[SHARP][s_] for s_ in sels])
            elif mk == "totals" and sharp_tot:
                # Pinnacle har en annan mållinje: räkna om deras chans till ATG:s linje
                spt, sb = min(sharp_tot, key=lambda x: abs(x[0] - pt))
                if abs(spt - pt) > 1.0:
                    continue
                fp = totals_fair_at(spt, fair([sb["Over"], sb["Under"]])[0], pt)
                derived = True
            else:
                continue
            if mk == "h2h" and not started and not derived:
                # modellens och Pinnacles chans före avspark, för poängtavlan
                mps = [model_p(model, ev, mk, s_, pt) for s_ in sels]
                if None not in mps:
                    con.execute("INSERT OR REPLACE INTO preds VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (ev["id"], ev["comp"], ev["kickoff"], *mps, *fp, now.isoformat()))
            rows = []
            for i, s_ in enumerate(sels):
                o = books[BOOK][s_]
                mp = model_p(model, ev, mk, s_, pt)
                edge = fp[i] * o - 1
                medge = mp * o - 1 if mp is not None else None
                sig = None
                if edge >= MIN_EDGE:
                    sig = "stark" if edge >= STRONG_EDGE and medge is not None and medge > 0 else "svag"
                if derived and sig:
                    sig = "svag"  # omräknad chans är lite osäkrare: aldrig stark signal
                rows.append({"sel": s_, "label": sel_label(ev, mk, s_, pt), "odds": o, "fair_p": fp[i],
                             "model_p": mp, "edge": edge, "model_edge": medge, "signal": sig,
                             "stake": stake(edge, o) * (1 if sig == "stark" else 0.5) if sig else 0})
                if not started:
                    # slutodds: senaste före avspark, för alla loggade förslag
                    con.execute("UPDATE picks SET close_odds=?, close_fair_p=?, last_seen=? WHERE event_id=? "
                                "AND market=? AND selection=? AND point=?",
                                (o, fp[i], now.isoformat(), ev["id"], mk, s_, pt))
                    if sig == "stark":  # uppgradera ett loggat förslag om det blivit starkt
                        con.execute("UPDATE picks SET signal='stark' WHERE event_id=? AND market=? "
                                    "AND selection=? AND point=?", (ev["id"], mk, s_, pt))
            markets.append({"market": mk, "point": pt, "rows": rows})
        if not markets:
            # Inga odds än (de hämtas ca 25 min före avspark): visa matchen med modellens chans
            if not started and ko <= now + timedelta(days=3):
                mp = model.predict(ev["home"], ev["away"], league=COMP_LEAGUE.get(ev["comp"]))
                matches.append(dict(ev, started=False, markets=[], preview=mp, pick=None, fetched=None))
            continue
        pick = con.execute("SELECT market, selection, point FROM picks WHERE event_id=? ORDER BY first_seen "
                           "LIMIT 1", (ev["id"],)).fetchone()
        if pick is None and not started:
            # Ett förslag per match: det bästa över alla spelformer (stark före svag, sedan störst värde)
            cands = [(mk_["market"], mk_["point"], r) for mk_ in markets for r in mk_["rows"] if r["signal"]]
            if cands:
                mk, pt, r = min(cands, key=lambda c: (c[2]["signal"] != "stark", -c[2]["edge"]))
                con.execute("""INSERT OR IGNORE INTO picks (event_id, comp, kickoff, home, away, market,
                    selection, point, odds, fair_p, model_p, edge, signal, stake, first_seen,
                    close_odds, close_fair_p, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (ev["id"], ev["comp"], ev["kickoff"], ev["home"], ev["away"], mk, r["sel"], pt,
                             r["odds"], r["fair_p"], r["model_p"], r["edge"], r["signal"], r["stake"],
                             now.isoformat(), r["odds"], r["fair_p"], now.isoformat()))
                pick = (mk, r["sel"], pt)
        fetched = con.execute("SELECT MAX(fetched) FROM prices WHERE event_id=? AND bookmaker=?",
                              (ev["id"], BOOK)).fetchone()[0]
        matches.append(dict(ev, started=started, markets=markets, pick=pick, fetched=fetched))
    con.commit()

    history = []
    for r in con.execute(
            "SELECT p.event_id, p.kickoff, p.comp, p.home, p.away, p.market, p.selection, p.point, p.odds, p.signal, "
            "p.stake, p.close_fair_p, r.home_goals, r.away_goals FROM picks p JOIN results r USING (event_id) "
            "WHERE r.home_goals IS NOT NULL ORDER BY p.kickoff DESC"):
        eid, ko, comp, h, a, mk, s_, pt, o, sig, st, cfp, hg, ag = r
        if mk == "h2h":
            won = s_ == ("1" if hg > ag else "2" if hg < ag else "X")
        elif mk == "totals":
            won = (hg + ag > pt) if s_ == "Over" else (hg + ag < pt)
        else:
            won = (hg > 0 and ag > 0) == (s_ == "Yes")
        clv = o * cfp - 1 if cfp else None
        history.append({"id": eid, "kickoff": ko, "comp": comp, "home": h, "away": a,
                        "label": sel_label({"home": h, "away": a}, mk, s_, pt), "odds": o, "signal": sig,
                        "score": f"{hg}-{ag}", "won": won, "profit": (o - 1) if won else -1.0, "clv": clv})
    return {"generated": now.isoformat(), "matches": matches, "history": history, "duel": duel(con),
            "improve": improve_status()}


BLEND = 0.15  # hur mycket av modellen som blandas in i Pinnacles chans i testet


def duel(con):
    """Poängtavla: vem gav högst chans till det som faktiskt hände, modellen eller Pinnacle?"""
    n = mw = 0
    ll = {"model": 0.0, "pin": 0.0, "blend": 0.0}
    for m1, mx, m2, p1, px, p2, hg, ag in con.execute(
            "SELECT m1, mx, m2, p1, px, p2, r.home_goals, r.away_goals FROM preds JOIN results r "
            "USING (event_id) WHERE r.home_goals IS NOT NULL"):
        o = 0 if hg > ag else 1 if hg == ag else 2
        m, p = (m1, mx, m2)[o], (p1, px, p2)[o]
        b = (1 - BLEND) * p + BLEND * m
        n += 1
        mw += m > p
        ll["model"] -= math.log(max(m, 1e-9))
        ll["pin"] -= math.log(max(p, 1e-9))
        ll["blend"] -= math.log(max(b, 1e-9))
    return {"n": n, "model_wins": mw, **{k: v / n for k, v in ll.items()}} if n else {"n": 0}


def improve_status():
    base = os.path.join(ROOT, "data")
    out = {}
    try:
        with open(os.path.join(base, "improve_log.json")) as f:
            log = json.load(f)
        out["last"] = log[-1]
        out["runs"] = len(log)
        out["adopted"] = sum(e["adopted"] for e in log)
    except (OSError, ValueError, IndexError):
        pass
    try:
        with open(os.path.join(base, "params.json")) as f:
            out["since"] = json.load(f).get("since")
    except (OSError, ValueError):
        pass
    return out


def notify(con, data):
    """Skickar nya starka signaler till Slack (en gång per spel)."""
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        return
    rows = con.execute(
        "SELECT event_id, market, selection, point, comp, kickoff, home, away, odds, edge, stake FROM picks "
        "WHERE signal='stark' AND notified=0 AND kickoff > ?",
        (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),)).fetchall()
    for eid, mk, s_, pt, comp, ko, h, a, o, edge, st in rows:
        t = datetime.fromisoformat(ko.replace("Z", "+00:00")).astimezone(TZ)
        label = sel_label({"home": h, "away": a}, mk, s_, pt)
        text = (f":soccer: *Stark signal* ({COMP_NAME.get(comp, comp)}, {t:%a %d/%m %H:%M})\n"
                f"*{h} – {a}*: spela *{label}* @ {sv(o)} på ATG\n"
                f"ATG betalar {edge * 100:.0f} % mer än chansen är värd. "
                f"Förslag: {st * 100:.1f} % av spelkassan (minst {MIN_STAKE_KR} kr). "
                f"10 kr ger {sv(10 * o)} kr om det går in.\n"
                f"<https://skarkyvideo.github.io/cl-betting-analys/|Öppna sidan>")
        req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=20)
            con.execute("UPDATE picks SET notified=1 WHERE event_id=? AND market=? AND selection=? AND point=?",
                        (eid, mk, s_, pt))
            print("Slack:", h, "-", a, label)
        except Exception as e:
            print("Slack-fel:", e)
    con.commit()


def explain(m, best):
    if m.get("markets") == [] and not m["started"]:
        return ("ATG-odds hämtas ca 25 minuter före avspark, och då visas om det finns ett spel med värde. "
                + ("Siffrorna ovan är vår modells chans." if m.get("preview") else ""))
    h2h = next((mk for mk in m["markets"] if mk["market"] == "h2h"), None)
    fav_txt = ""
    if h2h:
        f = max(h2h["rows"], key=lambda r: r["fair_p"])
        fav_txt = (f"{html.escape(f['label'])} vinner troligast ({pct(f['fair_p'])}). " if f["sel"] != "X"
                   else f"Oavgjort är troligast ({pct(f['fair_p'])}). ")
    if m["started"]:
        return fav_txt
    if not best:
        return fav_txt + "ATG betalar inte mer än chansen är värd på något spel, så inget spel."
    need = 1 / best["fair_p"]
    lab = html.escape(best["label"])
    txt = fav_txt
    if best["market"] == "h2h" and h2h and best["fair_p"] < max(r["fair_p"] for r in h2h["rows"]):
        txt += "Men ATG betalar för lite på favoriten. "
    txt += (f"På <b>{lab}</b> betalar ATG {sv(best['odds'])}, fast chansen ({pct(best['fair_p'])}) "
            f"bara är värd {sv(need)}. ")
    if best["fair_p"] < 0.5:
        txt += "Spelet går oftast inte in, men över många sådana spel ska det gå plus. "
    if best["model_p"] is not None:
        txt += f"Vår egen modell ger {pct(best['model_p'])} och " + (
            "håller med." if best["model_edge"] and best["model_edge"] > 0 else "är mer tveksam.")
    return txt


SV_DAYS = ["mån", "tis", "ons", "tor", "fre", "lör", "sön"]
COMP_CLASS = {"CL": "cl", "EL": "el", "ECL": "ecl", "NL": "nl", "BE": "be"}
COMP_SHORT = {"CL": "CL", "EL": "EL", "ECL": "ECL", "NL": "NED", "BE": "BEL"}


def esc(x):
    return html.escape(str(x))


def render(data):
    gen = datetime.fromisoformat(data["generated"]).astimezone(TZ)
    today = gen.date()
    cards, n_upcoming, n_value, n_strong = [], 0, 0, 0
    comps_present, fids = [], []
    for i, m in enumerate(sorted(data["matches"], key=lambda x: x["kickoff"])):
        ko = datetime.fromisoformat(m["kickoff"].replace("Z", "+00:00")).astimezone(TZ)
        allrows = [dict(r, market=mk["market"], point=mk["point"]) for mk in m["markets"] for r in mk["rows"]]
        # Ett förslag per match: det loggade (första bästa) spelet, med dagens odds
        pk = m.get("pick")
        prow = None if m["started"] or not pk else next(
            (r for r in allrows if r["market"] == pk[0] and r["sel"] == pk[1] and r["point"] == pk[2]), None)
        gone = prow is not None and not prow["signal"]
        best = prow if prow is not None and not gone else None
        if not m["started"]:
            n_upcoming += 1
            n_value += bool(best)
            n_strong += bool(best and best["signal"] == "stark")
        if m["comp"] not in comps_present:
            comps_present.append(m["comp"])
        if m.get("markets") == [] and not m["started"]:
            badge, state = '<span class="badge none">Odds kommer</span>', "none"
        elif m["started"]:
            badge, state = '<span class="badge live">Har startat</span>', "started"
        elif gone:
            badge, state = '<span class="badge none">Värdet borta</span>', "none"
        elif best:
            strong = best["signal"] == "stark"
            badge = f'<span class="badge {"strong" if strong else "weak"}">{"Stark" if strong else "Svag"} signal</span>'
            state = "value"
        else:
            badge, state = '<span class="badge none">Inget spel</span>', "none"
        day = "Idag" if ko.date() == today else "Imorgon" if (ko.date() - today).days == 1 else f"{SV_DAYS[ko.weekday()]} {ko:%d/%m}"
        h2h = next((mk for mk in m["markets"] if mk["market"] == "h2h"), None)
        btns = ""
        if h2h:
            for r in h2h["rows"]:
                hot = best is not None and best["market"] == "h2h" and best["sel"] == r["sel"]
                short = {"1": "1", "X": "X", "2": "2"}[r["sel"]]
                btns += (f'<div class="pick{" hot" if hot else ""}"><span class="k">{short}</span>'
                         f'<span class="odd">{sv(r["odds"])}</span>'
                         f'<span class="bar"><i style="width:{max(2, round(r["fair_p"] * 100))}%"></i></span>'
                         f'<span class="ch">{pct(r["fair_p"])}</span></div>')
            btns = f'<div class="picks">{btns}</div>'
        elif m.get("preview"):
            for k, p_ in zip("1X2", m["preview"]):
                btns += (f'<div class="pick"><span class="k">{k}</span><span class="odd">–</span>'
                         f'<span class="bar"><i style="width:{max(2, round(p_ * 100))}%"></i></span>'
                         f'<span class="ch">{pct(p_)}</span></div>')
            btns = f'<div class="picks">{btns}</div>'
        slip = ""
        got = ""
        if m.get("fetched"):
            ft = datetime.fromisoformat(m["fetched"].replace("Z", "+00:00")).astimezone(TZ)
            got = f'ATG-odds hämtade {"idag" if ft.date() == today else f"{ft:%d/%m}"} {ft:%H:%M}'
        if gone:
            slip = (f'<div class="slip gone"><div class="slip-top"><span class="what">{esc(prow["label"])}</span>'
                    f'<span class="price">{sv(prow["odds"])}</span></div><p class="mo">Oddsen har ändrats sedan förslaget, så '
                    f'värdet är borta. Spela inte om oddset inte är minst '
                    f'<b>{sv((1 + MIN_EDGE) / prow["fair_p"])}</b>.</p><p class="got">{got}</p></div>')
        for r in [best] if best else []:
            fair_odds = 1 / r["fair_p"]
            meter = min(100, round(r["edge"] / 0.10 * 100))
            slip += (f'<div class="slip {r["signal"]}"><div class="slip-top"><span class="what">{esc(r["label"])}</span>'
                     f'<span class="price">{sv(r["odds"])}</span></div>'
                     f'<div class="meter" title="Hur mycket ATG betalar över rättvist pris">'
                     f'<span>ATG {sv(r["odds"])} mot rättvist {sv(fair_odds)}</span>'
                     f'<span class="edge">+{r["edge"] * 100:.1f} %</span>'
                     f'<span class="track"><i style="width:{meter}%"></i></span></div>'
                     f'<div class="stake" data-p="{r["stake"]:.4f}" data-o="{r["odds"]:.2f}">'
                     f'Insats {sv(r["stake"] * 100)[:-1]} % av kassan</div>'
                     f'<p class="mo">Spela bara om ATG:s odds fortfarande är minst <b>{sv((1 + MIN_EDGE) / r["fair_p"])}</b>.</p>'
                     f'<p class="got">{got}</p></div>')
        cards.append(
            f'<article class="ticket {COMP_CLASS[m["comp"]]}" id="m{i}" data-comp="{m["comp"]}" data-state="{state}" '
            f'data-ko="{int(ko.timestamp() * 1000)}" data-eid="{esc(m["id"])}">'
            f'<div class="stub"><span class="day">{day}</span><span class="time">{ko:%H:%M}</span>'
            f'<span class="comp">{COMP_SHORT[m["comp"]]}</span></div>'
            f'<div class="body"><div class="row1"><h3>{esc(m["home"])} <span class="vs">–</span> {esc(m["away"])}</h3>'
            f'{badge}</div>{btns}{slip}<p class="why">{explain(m, best)}</p>'
            f'<a class="atg" href="{esc(m.get("atg") or ATG_FALLBACK)}" target="_blank" rel="noopener">'
            f'{"Spela på ATG" if best else "Öppna matchen på ATG"} <span aria-hidden="true">↗</span></a>'
            f'<button class="mine" type="button" aria-pressed="false">Markera som spelad</button>'
            f'</div></article>')
        if len(fids) < 8:
            sig = ("stark" if best["signal"] == "stark" else "svag") if best else ""
            tip = esc(best["label"]) + " @ " + sv(best["odds"]) if best else ("Pågår" if m["started"] else
                  "Odds 25 min före" if m.get("markets") == [] else "Inget spel")
            ms = int(ko.timestamp() * 1000)
            fids.append(
                f'<a class="frow {sig or ("live" if m["started"] else "")}" href="#m{i}" data-ko="{ms}">'
                f'<span class="ft">{day} {ko:%H:%M}</span>'
                f'<span class="fm"><span class="flap">{esc(m["home"])}</span> <span class="fv">–</span> '
                f'<span class="flap">{esc(m["away"])}</span></span>'
                f'<span class="fc {COMP_CLASS[m["comp"]]}">{COMP_SHORT[m["comp"]]}</span>'
                f'<span class="fs"><span class="flap">{tip}</span></span>'
                f'<span class="fcd" aria-label="Tid kvar till avspark">–</span></a>')
    hist = data["history"]
    n = len(hist)
    profit = sum(h["profit"] for h in hist)
    clvs = [h["clv"] for h in hist if h["clv"] is not None]
    roi = f"{profit / n * 100:+.1f} %".replace(".", ",") if n else "–"
    clv_share = f"{sum(c > 0 for c in clvs)}/{len(clvs)}" if clvs else "–"
    hrows = "".join(
        f'<tr data-eid="{esc(h["id"])}" data-pk="{h["profit"]:.4f}"><td>{h["kickoff"][5:10].replace("-", "/")}</td><td>{esc(h["home"])} – {esc(h["away"])}</td>'
        f'<td>{esc(h["label"])} @ {sv(h["odds"])}</td><td class="num">{h["score"]}</td>'
        f'<td>{"–" if h["clv"] is None else ("✓" if h["clv"] > 0 else "✗")}</td>'
        f'<td class="num {"pos" if h["won"] else "neg"}">{h["profit"]:+.2f}</td></tr>' for h in hist)
    hist_html = (f'<div class="scroll"><table class="stack"><thead><tr><th>Datum</th><th>Match</th><th>Spel</th>'
                 f'<th class="num">Res.</th><th>Slog slutodds</th><th class="num">+/- per kr</th></tr></thead>'
                 f'<tbody>{hrows}</tbody></table></div>' if n else
                 '<p class="empty">Inga rättade spel än. Facit fylls på efter varje speldag, och efter '
                 'ett par omgångar syns det om förslagen håller.</p>')
    f3 = lambda x: f"{x:.3f}".replace(".", ",")
    du, im = data.get("duel", {"n": 0}), data.get("improve", {})
    if du["n"]:
        better = du["blend"] < du["pin"]
        duel_html = (
            f'<div class="sumrow"><div><b>{du["n"]}</b><span>matcher där båda gav en chans före avspark</span></div>'
            f'<div><b>{du["model_wins"]} av {du["n"]}</b><span>gånger modellen trodde mer på det som hände än Pinnacle</span></div>'
            f'<div><b>{"Ja" if better else "Inte än"}</b><span>blir Pinnacle bättre av att blanda in {round(BLEND * 100)} % av modellen?</span></div></div>'
            f'<p class="fine">Poäng (log loss, lägre är bättre): modellen {f3(du["model"])}, '
            f'Pinnacle {f3(du["pin"])}, blandning {f3(du["blend"])}. '
            f'Slår blandningen Pinnacle över några hundra matcher har modellen något marknaden missar.</p>')
    else:
        duel_html = ('<p class="empty">Poängtavlan fylls på när matcherna är spelade. För varje match sparas '
                     'modellens och Pinnacles chans före avspark, och efteråt ser vi vem som låg närmast.</p>')
    if im.get("last"):
        L = im["last"]
        duel_html += (f'<p class="fine"><b>Självträning:</b> varje vecka provar modellen ett 20-tal justerade '
                      f'versioner av sig själv. Senast {L["date"][8:10]}/{L["date"][5:7]}: '
                      + ("en ny version tog över." if L["adopted"] else "ingen var bättre, nuvarande version behålls.")
                      + f' Ny version har tagit över {im["adopted"]} av {im["runs"]} veckor.</p>')
    else:
        duel_html += ('<p class="fine"><b>Självträning:</b> varje måndag provar modellen ett 20-tal justerade versioner '
                      'av sig själv på gamla matcher. En ny version tar bara över om den är bättre både på matcher den '
                      'tränats på och på matcher den inte sett.</p>')
    filters = ('<button class="chip on" data-f="all">Alla</button><button class="chip" data-f="value">Med värde</button>'
               '<button class="chip" data-f="mine">Mina spel</button>')
    filters += "".join(f'<button class="chip" data-f="{c}">{COMP_NAME[c]}</button>' for c in comps_present)
    out = TEMPLATE
    for k, v in {
        "GENERATED": f"{gen:%d/%m %H:%M}",
        "N_UP": str(n_upcoming), "N_VALUE": str(n_value), "N_STRONG": str(n_strong),
        "ROI": roi, "N_HIST": str(n), "CLV": clv_share,
        "FILTERS": filters,
        "FLAPS": "".join(fids) or '<p class="fempty">Inga matcher de närmaste dagarna.</p>',
        "CARDS": "".join(cards) or '<p class="empty">Inga matcher de närmaste dagarna.</p>',
        "HISTORY": hist_html, "DUEL": duel_html, "EDGE": str(round(MIN_EDGE * 100)), "STRONG": str(round(STRONG_EDGE * 100)),
        "MAXST": str(round(MAX_STAKE * 100)), "MATCHMIN": str(MATCH_MIN), "MINKR": str(MIN_STAKE_KR),
    }.items():
        out = out.replace("%%" + k + "%%", v)
    return out


TEMPLATE = r"""<!DOCTYPE html>
<html lang="sv"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Värdespel på ATG</title>
<meta name="claude:search" content="Kommande Champions League-, Europa League-, Conference League-, Eredivisie- och belgiska ligamatcher med ATG-odds, chans i procent och förslag på värdespel i 1X2, över/under och båda lagen gör mål, med insats, möjlig vinst och en enkel förklaring per match. Mörkgrön planbanner med nyckeltal, matcher som biljetter med oddsknappar och ett facit över tidigare spel. Liknar en oddsjämförelse eller tipsguide.">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@600;700;800&family=Barlow:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
/* VOICE: lugn, saklig tipsguide; siffrorna i fokus, inga utrop.
   IDEA: en kupong/matchbiljett vid sidan av en grön fotbollsplan.
   PICTURE: planbanner med kritlinjer och nyckeltal som en resultattavla.
   COLOUR and TYPE: planegrön bas, kritvitt, signalgrön för värde, bärnsten för svag; Barlow Condensed + Barlow.
   LAYOUT: banner med kassa, filterchips, biljettkort med tidsstub till vänster, facit längst ner. */
:root{color-scheme:light dark;
 --bg:light-dark(#eef2ee,#0b1210);--card:light-dark(#ffffff,#131c19);--ink:light-dark(#10201a,#e8efeb);
 --mute:light-dark(#5a6b63,#93a59c);--line:light-dark(#dbe4de,#24312c);
 --pitch:#0e3d2c;--pitch2:#0a2e21;--chalk:#e9f5ee;
 --good:light-dark(#0f8a4f,#4fd28c);--goodbg:light-dark(#e2f5ea,#123222);
 --weak:light-dark(#9a6400,#f0c060);--weakbg:light-dark(#fbf1dc,#2f2610);
 --bad:light-dark(#b3261e,#ff8a80);--cl:#1f3a93;--el:#e06a00;--ecl:#0b9a6d;--nl:#c63b2b;--be:#5b3fa6}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 Barlow,system-ui,sans-serif;overflow-x:clip}
h1,h2,h3,.cond{font-family:"Barlow Condensed",Barlow,sans-serif;letter-spacing:.01em}
.wrap{max-width:1080px;margin:0 auto;padding:0 max(4vw,14px)}
/* Banner */
.hero{position:relative;background:linear-gradient(160deg,var(--pitch),var(--pitch2));color:var(--chalk);overflow:hidden}
.hero svg.lines{position:absolute;inset:0;width:100%;height:100%;opacity:.16;pointer-events:none}
.hero .wrap{position:relative;padding-top:clamp(24px,4vw,44px);padding-bottom:clamp(22px,3vw,36px)}
.hero h1{font-size:clamp(34px,5vw,52px);line-height:1.02;margin:0;font-weight:800;text-wrap:balance}
.hero p{margin:6px 0 0;color:#bfd8ca;max-width:62ch}
.board{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:22px 0 18px}
.tile{background:rgba(255,255,255,.07);border:1px solid rgba(255,255,255,.14);border-radius:12px;padding:10px 14px}
.tile b{display:block;font:700 clamp(26px,4vw,36px)/1 "Barlow Condensed",sans-serif;color:#fff}
.tile span{font-size:13px;color:#bfd8ca}
.tile.hot b{color:#7cf0b0}
.bank{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.bank label{font-weight:600}
.bank input{font:600 16px Barlow,sans-serif;width:150px;min-height:44px;padding:8px 12px;border-radius:10px;border:1px solid rgba(255,255,255,.3);background:rgba(255,255,255,.1);color:#fff}
.bank input::placeholder{color:#9fbcae}
.bank input:focus{outline:2px solid #7cf0b0;outline-offset:2px}
.banksum{margin-top:12px;background:rgba(0,0,0,.22);border-radius:10px;padding:10px 14px;color:#dcebe3;font-size:15px}
.banksum b{color:#fff}
/* Filter */
.bar-f{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--bg) 92%,transparent);backdrop-filter:blur(6px);border-bottom:1px solid var(--line)}
.chips{display:flex;gap:8px;overflow-x:auto;padding:10px 0}
.chip{flex:none;font:600 14px Barlow,sans-serif;min-height:40px;padding:6px 14px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
.chip.on{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.chip:focus-visible{outline:2px solid var(--good);outline-offset:2px}
main.wrap{padding-top:18px;padding-bottom:48px}
/* Biljetter */
.list{display:grid;gap:12px}
.ticket{display:grid;grid-template-columns:92px minmax(0,1fr);background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;box-shadow:0 1px 0 rgba(0,0,0,.03)}
.stub{position:relative;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;padding:12px 6px;background:var(--cl);color:#fff;text-align:center}
.ticket.el .stub{background:var(--el)}.ticket.ecl .stub{background:var(--ecl)}.ticket.nl .stub{background:var(--nl)}.ticket.be .stub{background:var(--be)}
.stub::after{content:"";position:absolute;right:-1px;top:8px;bottom:8px;border-right:2px dashed var(--card)}
.stub .day{font-size:12px;opacity:.85;text-transform:capitalize}
.stub .time{font:700 26px/1 "Barlow Condensed",sans-serif}
.stub .comp{font:700 12px "Barlow Condensed",sans-serif;background:rgba(255,255,255,.18);border-radius:6px;padding:1px 7px;margin-top:4px}
.body{padding:12px 16px 14px}
.row1{display:flex;justify-content:space-between;gap:10px;align-items:flex-start;flex-wrap:wrap}
.row1 h3{margin:0;font-size:22px;line-height:1.1;font-weight:700}
.vs{color:var(--mute);font-weight:600}
.badge{flex:none;font:700 13px Barlow,sans-serif;padding:4px 10px;border-radius:999px;white-space:nowrap}
.badge.strong{background:var(--goodbg);color:var(--good)}.badge.weak{background:var(--weakbg);color:var(--weak)}
.badge.none,.badge.live{color:var(--mute);border:1px solid var(--line)}
.picks{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:12px 0 4px}
.pick{border:1px solid var(--line);border-radius:10px;padding:7px 10px;display:grid;grid-template-columns:auto 1fr;grid-template-areas:"k odd" "bar bar" "ch ch";column-gap:8px;align-items:baseline}
.pick .k{grid-area:k;font:700 14px "Barlow Condensed",sans-serif;color:var(--mute)}
.pick .odd{grid-area:odd;text-align:right;font:700 22px/1.1 "Barlow Condensed",sans-serif;white-space:nowrap}
.pick .bar{grid-area:bar;height:5px;border-radius:3px;background:var(--line);margin:5px 0 3px;overflow:hidden}
.pick .bar i{display:block;height:100%;background:var(--mute);border-radius:3px}
.pick .ch{grid-area:ch;font-size:12px;color:var(--mute)}
.pick.hot{border-color:var(--good);background:var(--goodbg)}.pick.hot .odd{color:var(--good)}.pick.hot .bar i{background:var(--good)}
.slip{margin-top:10px;border:1px dashed var(--good);border-radius:10px;padding:10px 12px;background:color-mix(in srgb,var(--goodbg) 55%,transparent)}
.slip.svag{border-color:var(--weak);background:color-mix(in srgb,var(--weakbg) 55%,transparent)}
.slip-top{display:flex;justify-content:space-between;gap:10px;font-weight:700}
.slip .price{font:700 22px/1 "Barlow Condensed",sans-serif;white-space:nowrap}
.meter{display:grid;grid-template-columns:1fr auto;gap:2px 10px;font-size:13px;color:var(--mute);margin:6px 0}
.meter .edge{font-weight:700;color:var(--good);white-space:nowrap}.slip.svag .meter .edge{color:var(--weak)}
.meter .track{grid-column:1/-1;height:6px;border-radius:3px;background:var(--line);overflow:hidden}
.meter .track i{display:block;height:100%;background:var(--good)}.slip.svag .meter .track i{background:var(--weak)}
.stake{font-size:15px}.stake b{white-space:nowrap}
.slip .mo{margin:6px 0 0;font-size:14px}.slip .got{margin:2px 0 0;font-size:12px;color:var(--mute)}
.slip.gone{border-color:var(--line);background:transparent}.slip.gone .price{text-decoration:line-through;color:var(--mute)}
.mine{margin:12px 0 0 8px;min-height:44px;padding:9px 16px;border-radius:999px;border:1.5px solid var(--line);
 background:transparent;color:var(--ink);font:600 15px Barlow,sans-serif;cursor:pointer}
.mine[aria-pressed="true"]{background:var(--goodbg);border-color:var(--good);color:var(--good)}
.ticket.played{box-shadow:0 0 0 2px var(--good)}
tr.played td:first-child{box-shadow:inset 4px 0 0 var(--good)}
.mysum{margin:0 0 10px}.mysum .pos{color:var(--good)}.mysum .neg{color:var(--bad)}
.why{margin:10px 0 0;font-size:15px;color:var(--ink)}
.atg{display:inline-flex;align-items:center;gap:6px;margin-top:12px;padding:9px 16px;border-radius:999px;font-weight:700;font-size:15px;
 text-decoration:none;background:var(--ink);color:var(--card);min-height:44px}
.ticket[data-state="value"] .atg{background:var(--good);color:#fff}
.atg:hover{filter:brightness(1.12)}.atg:focus-visible{outline:3px solid var(--good);outline-offset:2px}
.why b{font-weight:700}
.ticket[data-state=started]{opacity:.62}
.hidden{display:none}
/* Så funkar det */
h2{font-size:30px;line-height:1.05;margin:40px 0 10px}
.how{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.how div{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.how .n{display:inline-grid;place-items:center;width:30px;height:30px;border-radius:50%;background:var(--pitch);color:#fff;font:700 16px "Barlow Condensed",sans-serif;margin-bottom:6px}
.how h3{margin:0 0 4px;font-size:20px}.how p{margin:0;font-size:15px;color:var(--mute)}
.fine{font-size:14px;color:var(--mute);margin:10px 0 0}
/* Facit */
.sumrow{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:0 0 12px}
.sumrow div{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 14px}
.sumrow b{display:block;font:700 28px/1.05 "Barlow Condensed",sans-serif}.sumrow span{font-size:13px;color:var(--mute)}
.scroll{overflow-x:auto;background:var(--card);border:1px solid var(--line);border-radius:12px}
table{width:100%;border-collapse:collapse;font-size:15px}
th,td{padding:9px 12px;border-bottom:1px solid var(--line);text-align:left}
th{font-size:13px;color:var(--mute);font-weight:600}tr:last-child td{border-bottom:0}
.num{text-align:right;white-space:nowrap}.pos{color:var(--good);font-weight:700}.neg{color:var(--bad)}
.empty{color:var(--mute);background:var(--card);border:1px dashed var(--line);border-radius:12px;padding:14px 16px;margin:0}
footer{border-top:1px solid var(--line);margin-top:36px;padding:18px 0 32px;font-size:14px;color:var(--mute)}
@media(max-width:720px){.board{grid-template-columns:repeat(2,minmax(0,1fr))}.how,.sumrow{grid-template-columns:1fr}}
@media(max-width:600px){
 .ticket{grid-template-columns:1fr}.stub{flex-direction:row;justify-content:flex-start;gap:10px;padding:8px 14px}
 .stub::after{display:none}.stub .time{font-size:20px}.stub .comp{margin:0 0 0 auto}
 .row1 h3{font-size:20px}.pick .odd{font-size:20px}
 table{font-size:13px}.stack thead{display:none}.stack tr{display:grid;padding-block:10px;border-bottom:1px solid var(--line)}
 .stack td{display:flow-root;border:0;padding:3px 12px;padding-inline-start:8.5em;text-align:start}
 .stack td::before{content:attr(data-l);float:inline-start;width:7.5em;margin-inline-start:-7.5em;color:var(--mute)}}
.fboard{background:#06140f;border:1px solid rgba(255,255,255,.12);border-radius:14px;padding:12px 14px 8px;margin:0 0 18px;
 box-shadow:inset 0 1px 0 rgba(255,255,255,.06),0 10px 30px rgba(0,0,0,.25);font-family:"Barlow Condensed",sans-serif}
.fhead{display:flex;align-items:center;gap:8px;color:#fff;font-size:18px;letter-spacing:.06em;text-transform:uppercase;margin-bottom:6px}
.fhead .clock{margin-left:auto;color:#ffd166;font-variant-numeric:tabular-nums;font-size:20px}
.fhead .dot{width:9px;height:9px;border-radius:50%;background:#4fd28c;box-shadow:0 0 0 0 rgba(79,210,140,.6)}
.fcols,.frow{display:grid;grid-template-columns:6.5em minmax(0,1fr) 3.2em minmax(0,.8fr) 7.5em;gap:10px;align-items:center}
.fcols{color:#7f9a8d;font-size:12px;text-transform:uppercase;letter-spacing:.08em;padding:0 8px 4px}
.frow{color:#e9f5ee;text-decoration:none;padding:7px 8px;border-top:1px solid rgba(255,255,255,.07);font-size:17px;letter-spacing:.03em;
 text-transform:uppercase;border-radius:6px;transform-origin:50% 0}
.frow:hover,.frow:focus-visible{background:rgba(255,255,255,.06)}
.frow .ft{color:#ffd166;font-variant-numeric:tabular-nums}
.frow .fm{overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.frow .fv{color:#7f9a8d}
.frow .fc{font-size:13px;font-weight:700;text-align:center;border-radius:4px;padding:1px 0;color:#fff}
.frow .fc.cl{background:var(--cl)}.frow .fc.el{background:var(--el)}.frow .fc.ecl{background:var(--ecl)}.frow .fc.nl{background:var(--nl)}.frow .fc.be{background:var(--be)}
.frow .fs{color:#93a59c;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.frow.stark .fs{color:#7cf0b0;font-weight:700}.frow.svag .fs{color:#f0c060}
.frow.live .fs{color:#ff8a80}
.frow .fcd{text-align:right;font-variant-numeric:tabular-nums;color:#fff}
.frow.soon .fcd{color:#ffd166}.frow.live .fcd{color:#ff8a80}
.fcd .d{display:inline-block}
.frow.done,.ticket.done{display:none}
.fempty{color:#bfd8ca;margin:6px 8px}
@media(max-width:640px){.fcols{display:none}
 .frow{grid-template-columns:4.6em minmax(0,1fr) 5.4em;grid-template-areas:"t m c" "t s c";row-gap:0;font-size:15px}
 .frow .ft{grid-area:t;font-size:13px}.frow .fm{grid-area:m}.frow .fs{grid-area:s;font-size:13px}
 .frow .fcd{grid-area:c}.frow .fc{display:none}}
@media (prefers-reduced-motion:no-preference){
 .frow{animation:flipin .55s cubic-bezier(.2,.7,.3,1.2) both;animation-delay:calc(var(--i,0)*90ms + 150ms)}
 .fhead .dot{animation:ping 1.8s infinite}
 .frow.live .fcd{animation:blink 1.2s steps(2) infinite}
 .fcd .d.tick{animation:tick .35s ease}}
@keyframes flipin{from{transform:perspective(500px) rotateX(-92deg);opacity:0}to{transform:none;opacity:1}}
@keyframes ping{0%{box-shadow:0 0 0 0 rgba(79,210,140,.6)}80%,100%{box-shadow:0 0 0 9px rgba(79,210,140,0)}}
@keyframes blink{50%{opacity:.35}}
@keyframes tick{from{transform:perspective(200px) rotateX(-80deg);opacity:.3}to{transform:none;opacity:1}}
@media (prefers-reduced-motion:no-preference){.meter .track i,.pick .bar i{transition:width .6s ease}}
</style></head><body>
<header class="hero">
<svg class="lines" viewBox="0 0 1200 400" preserveAspectRatio="xMidYMid slice" aria-hidden="true" fill="none" stroke="#fff" stroke-width="3">
<rect x="20" y="20" width="1160" height="360" rx="6"/><line x1="600" y1="20" x2="600" y2="380"/><circle cx="600" cy="200" r="70"/>
<circle cx="600" cy="200" r="4" fill="#fff"/><rect x="20" y="100" width="150" height="200"/><rect x="20" y="150" width="55" height="100"/>
<rect x="1030" y="100" width="150" height="200"/><rect x="1125" y="150" width="55" height="100"/>
<path d="M170 160a60 60 0 0 1 0 80M1030 160a60 60 0 0 0 0 80"/></svg>
<div class="wrap">
<h1>Spel med värde på ATG</h1>
<p>Champions League, Europa League, Conference League, Eredivisie och belgiska ligan. Vi jämför ATG:s odds med marknadens skarpaste och visar bara spel där ATG betalar för mycket. Uppdaterad %%GENERATED%%.</p>
<div class="board">
<div class="tile"><b>%%N_UP%%</b><span>kommande matcher</span></div>
<div class="tile hot"><b>%%N_VALUE%%</b><span>med värde</span></div>
<div class="tile"><b>%%N_STRONG%%</b><span>starka signaler</span></div>
<div class="tile"><b>%%ROI%%</b><span>facit, %%N_HIST%% spel</span></div>
</div>
<section class="fboard" aria-label="Nästa matcher">
<div class="fhead"><span class="dot" aria-hidden="true"></span><b>Nästa matcher</b><span class="clock" id="clock"></span></div>
<div class="fcols" aria-hidden="true"><span>Avspark</span><span>Match</span><span></span><span>Vårt spel</span><span>Startar om</span></div>
%%FLAPS%%
</section>
<div class="bank"><label for="bank">Din spelkassa</label><input id="bank" type="number" min="0" step="100" inputmode="numeric" placeholder="t.ex. 1000"><span>kr</span></div>
<div class="banksum" id="banksum" aria-live="polite"></div>
</div></header>
<nav class="bar-f" aria-label="Filter"><div class="wrap chips" id="chips">%%FILTERS%%</div></nav>
<main class="wrap">
<div class="list" id="list">%%CARDS%%</div>
<p class="empty hidden" id="nomatch">Inga matcher matchar filtret.</p>

<h2>Så funkar det</h2>
<div class="how">
<div><span class="n">1</span><h3>Chansen</h3><p>Pinnacle sätter de mest träffsäkra oddsen. Utan deras vinstmarginal blir det en chans i procent, staplarna under oddsen.</p></div>
<div><span class="n">2</span><h3>Värdet</h3><p>Betalar ATG mer än chansen är värd finns det värde. Händer något 1 gång av 3 är 3,00 rättvist. Ger ATG 3,30 är det ett bra spel, även om det inte är favorit.</p></div>
<div><span class="n">3</span><h3>Insatsen</h3><p>Större värde ger större insats, men aldrig över %%MAXST%% % av kassan och minst %%MINKR%% kr. Svag signal ger halv insats.</p></div>
</div>
<p class="fine"><b>Stark signal:</b> ATG betalar minst %%STRONG%% % för mycket och vår egen modell håller med. <b>Svag signal:</b> minst %%EDGE%% % för mycket, eller så tvekar modellen. Vi kollar 1X2, över/under mål och båda lagen gör mål (det sista bara i Champions League).</p>

<h2>Facit</h2>
<div class="sumrow">
<div><b>%%N_HIST%%</b><span>rättade spel</span></div>
<div><b>%%ROI%%</b><span>resultat med 1 kr per spel</span></div>
<div><b>%%CLV%%</b><span>slog slutoddset, det bästa tecknet på att förslagen håller</span></div>
</div>
<p class="mysum" id="mysum" aria-live="polite"></p>
%%HISTORY%%

<h2>Modellen mot Pinnacle</h2>
%%DUEL%%
</main>
<footer><div class="wrap">Förslagen bygger på sannolikheter, inte garantier. Även bra spel förlorar ofta. Spela bara för pengar du har råd att förlora. Stöd och hjälp: <a href="https://stodlinjen.se">stodlinjen.se</a>, 020-81 91 00.</div></footer>
<script>
{
  const inp = document.getElementById('bank');
  let saved = null;
  try { saved = localStorage.getItem('bank'); } catch (e) {}
  if (saved) inp.value = saved;
  const sum = document.getElementById('banksum');
  const MIN = %%MINKR%%;
  const kr = (x) => Math.round(x).toLocaleString('sv-SE') + ' kr';
  const draw = () => {
    const b = parseFloat(String(inp.value).replace(',', '.'));
    const els = [...document.querySelectorAll('.stake')];
    let tot = 0, win = 0, raised = 0;
    for (const el of els) {
      const p = parseFloat(el.dataset.p), o = parseFloat(el.dataset.o);
      let st = b > 0 ? Math.round(p * b) : MIN;
      if (st < MIN) { st = MIN; raised++; }
      tot += st; win += st * o;
      el.innerHTML = 'Insats <b>' + kr(st) + '</b> → du får tillbaka <b>' + kr(st * o) + '</b> om det går in' +
        ' (vinst +' + kr(st * (o - 1)) + ')';
    }
    if (!els.length) {
      sum.innerHTML = 'Just nu finns <b>inga spel med värde</b>, så det finns inget att satsa på. ' +
        'När ett spel dyker upp visas insats och möjlig vinst här och vid matchen.';
      return;
    }
    let t = (b > 0 ? 'Med en kassa på ' + kr(b) + ': ' : '') + '<b>' + els.length + ' spel, total insats ' + kr(tot) +
      '</b>. Om ' + (els.length === 1 ? 'spelet går' : 'alla går') + ' in får du tillbaka <b>' + kr(win) + '</b>.';
    if (raised) t += ' Lägsta insats är ' + MIN + ' kr, så ' + (raised === 1 ? 'ett spel har' : raised + ' spel har') +
      ' höjts till ' + MIN + ' kr fast värdet egentligen motiverar mindre.';
    if (b > 0 && MIN > b * 0.03) t += ' <b>Obs:</b> med en så liten kassa är ' + MIN + ' kr en stor del per spel (över 3 %). ' +
      'Det ökar risken att kassan tar slut.';
    if (!(b > 0)) t += ' Fyll i din kassa för insatser anpassade efter den.';
    sum.innerHTML = t;
  };
  inp.addEventListener('input', () => { try { localStorage.setItem('bank', inp.value); } catch (e) {} draw(); });
  draw();

  // Mina spel: sparas i den här webbläsaren (localStorage)
  let mine = {};
  try { mine = JSON.parse(localStorage.getItem('mine') || '{}'); } catch (e) {}
  // På Cloudflare (bakom inloggning) synkas markeringarna via /api/mine; annars bara lokalt
  let cloud = false;
  const saveMine = () => {
    try { localStorage.setItem('mine', JSON.stringify(mine)); } catch (e) {}
    if (cloud) fetch('api/mine', {method: 'PUT', body: JSON.stringify(mine), credentials: 'same-origin'}).catch(() => {});
  };
  fetch('api/mine', {credentials: 'same-origin'}).then((r) => r.ok ? r.json() : null).then((srv) => {
    if (!srv) return;
    cloud = true;
    let first = true;
    try { first = !localStorage.getItem('mineSynced'); localStorage.setItem('mineSynced', '1'); } catch (e) {}
    mine = first ? Object.assign({}, mine, srv) : srv;  // första gången: slå ihop med det som sparats lokalt
    saveMine(); drawMine(); apply();
  }).catch(() => {});
  const stakeOf = (t) => {
    const el = t.querySelector('.stake b');
    const v = el ? parseInt(el.textContent.replace(/\D/g, ''), 10) : NaN;
    return v > 0 ? v : MIN;
  };
  const drawMine = () => {
    for (const t of document.querySelectorAll('.ticket')) {
      const m = mine[t.dataset.eid], b = t.querySelector('.mine');
      t.classList.toggle('played', !!m);
      b.setAttribute('aria-pressed', m ? 'true' : 'false');
      b.textContent = m ? '✓ Spelad (' + kr(m.kr) + ')' : 'Markera som spelad';
    }
    let n = 0, st = 0, res = 0;
    const seen = new Set();
    for (const tr of document.querySelectorAll('tr[data-eid]')) {
      const m = mine[tr.dataset.eid], first = !seen.has(tr.dataset.eid);
      seen.add(tr.dataset.eid);
      tr.classList.toggle('played', !!m && first);
      if (m && first) { n++; st += m.kr; res += m.kr * parseFloat(tr.dataset.pk); }
    }
    const open = Object.keys(mine).length - n;
    const el = document.getElementById('mysum');
    el.innerHTML = n ? '<b>Dina spel:</b> ' + n + ' rättade, insats ' + kr(st) + ', resultat <b class="' +
      (res >= 0 ? 'pos' : 'neg') + '">' + (res >= 0 ? '+' : '') + kr(res) + '</b>' + (open > 0 ? ', ' + open + ' ospelade än.' : '.') :
      (open > 0 ? '<b>Dina spel:</b> ' + open + ' markerade, väntar på resultat.' : '');
  };
  document.addEventListener('click', (e) => {
    const b = e.target.closest('.mine'); if (!b) return;
    const t = b.closest('.ticket'), id = t.dataset.eid;
    if (mine[id]) delete mine[id]; else mine[id] = {kr: stakeOf(t), t: Date.now()};
    saveMine(); drawMine(); apply();
  });
  drawMine();
  inp.addEventListener('input', drawMine);

  const chips = document.getElementById('chips');
  const cards = [...document.querySelectorAll('.ticket')];
  const none = document.getElementById('nomatch');
  let f = 'all';
  try { f = localStorage.getItem('filter') || 'all'; } catch (e) {}
  const apply = () => {
    let shown = 0;
    for (const c of chips.querySelectorAll('.chip')) c.classList.toggle('on', c.dataset.f === f);
    for (const t of cards) {
      const ok = f === 'all' || (f === 'value' ? t.dataset.state === 'value' :
        f === 'mine' ? !!mine[t.dataset.eid] : t.dataset.comp === f);
      t.classList.toggle('hidden', !ok); shown += ok;
    }
    none.classList.toggle('hidden', shown > 0 || !cards.length);
  };
  chips.addEventListener('click', (e) => {
    const b = e.target.closest('.chip'); if (!b) return;
    f = b.dataset.f; try { localStorage.setItem('filter', f); } catch (e2) {} apply();
  });
  if (![...chips.querySelectorAll('.chip')].some(c => c.dataset.f === f)) f = 'all';
  apply();


  // Avgångstavla: nedräkning, flip och bokstavsrull
  const rows = [...document.querySelectorAll('.frow')];
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  rows.forEach((r, i) => r.style.setProperty('--i', i));
  const clock = document.getElementById('clock');
  const two = (n) => String(n).padStart(2, '0');
  const fmt = (ms) => {
    const s = Math.floor(ms / 1000), d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return d > 0 ? d + 'd ' + two(h) + 'h ' + two(m) + 'm' : two(h) + ':' + two(m) + ':' + two(s % 60);
  };
  const END = %%MATCHMIN%% * 60e3;
  const tick = () => {
    const now = Date.now();
    for (const t of document.querySelectorAll('.ticket[data-ko]'))
      t.classList.toggle('done', now - parseInt(t.dataset.ko, 10) > END);
    clock.textContent = new Date(now).toLocaleTimeString('sv-SE', {timeZone: 'Europe/Stockholm'});
    for (const r of rows) {
      const left = parseInt(r.dataset.ko, 10) - now, el = r.querySelector('.fcd');
      let txt;
      if (left < -END) { r.classList.add('done'); continue; }
      if (left <= 0) { txt = 'PÅGÅR'; r.classList.add('live'); }
      else { txt = fmt(left); r.classList.toggle('soon', left < 3 * 3600e3); }
      if (el.dataset.t === txt) continue;
      const old = el.dataset.t || '';
      el.dataset.t = txt;
      el.setAttribute('aria-label', 'Tid kvar till avspark: ' + txt);
      el.innerHTML = [...txt].map((ch, k) => '<span class="d' + (!still && old && old[k] !== ch ? ' tick' : '') + '">' +
        (ch === ' ' ? '&nbsp;' : ch) + '</span>').join('');
    }
  };
  tick(); setInterval(tick, 1000);
  if (!still) {
    const CH = 'ABCDEFGHIJKLMNOPRSTUVXYZÅÄÖ0123456789';
    document.querySelectorAll('.flap').forEach((el, n) => {
      const final = el.textContent; let step = 0;
      const row = rows.indexOf(el.closest('.frow'));
      const start = 250 + row * 90;
      setTimeout(() => {
        const iv = setInterval(() => {
          step++;
          el.textContent = [...final].map((c, k) => c === ' ' || k < step - 4 ? c : CH[Math.floor(Math.random() * CH.length)]).join('');
          if (step - 4 >= final.length) { clearInterval(iv); el.textContent = final; }
        }, 35);
      }, start);
    });
  }

  // Android: försök öppna ATG-appen, annars samma sida på atg.se
  if (/Android/i.test(navigator.userAgent)) {
    for (const a of document.querySelectorAll('a.atg')) {
      const web = a.getAttribute('href');
      a.href = 'intent://www.atg.se/sport#Intent;scheme=https;package=se.atg.atg;S.browser_fallback_url=' +
        encodeURIComponent(web) + ';end';
      a.removeAttribute('target');
    }
  }

  for (const tb of document.querySelectorAll('table.stack')) {
    const hs = [...tb.querySelectorAll('thead th')].map(h => h.textContent);
    for (const tr of tb.querySelectorAll('tbody tr')) [...tr.cells].forEach((td, i) => td.dataset.l = hs[i] || '');
  }
}
</script>
</body></html>
"""


def main():
    con = sqlite3.connect(DB)
    data = build(con)
    notify(con, data)
    os.makedirs(os.path.dirname(SITE), exist_ok=True)
    with open(SITE, "w", encoding="utf-8") as f:
        f.write(render(data))
    with open(os.path.join(ROOT, "site", "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    picks = sum(1 for m in data["matches"] if not m["started"] for mk in m["markets"] for r in mk["rows"] if r["signal"])
    print(f"{len(data['matches'])} matcher, {picks} värdespel -> {SITE}")


if __name__ == "__main__":
    main()
