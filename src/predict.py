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
COMP_NAME = {"CL": "Champions League", "EL": "Europa League", "ECL": "Conference League"}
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
        p = model.predict(ev["home"], ev["away"])
        return p and p["1X2".index(sel)]
    mp = model.market_probs(ev["home"], ev["away"])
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
    prices = {}
    for eid, bk, mk, sel, pt, price in con.execute(
            "SELECT event_id, bookmaker, market, selection, point, price FROM prices WHERE bookmaker IN (?,?)",
            (BOOK, SHARP)):
        prices.setdefault(eid, {}).setdefault((mk, pt), {}).setdefault(bk, {})[sel] = price

    matches = []
    for ev in sorted(events.values(), key=lambda x: x["kickoff"]):
        ko = datetime.fromisoformat(ev["kickoff"].replace("Z", "+00:00"))
        if ko < now - timedelta(hours=3) or ko > now + timedelta(days=8):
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
                    if sig:
                        con.execute("""INSERT OR IGNORE INTO picks (event_id, comp, kickoff, home, away, market,
                            selection, point, odds, fair_p, model_p, edge, signal, stake, first_seen,
                            close_odds, close_fair_p, last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                    (ev["id"], ev["comp"], ev["kickoff"], ev["home"], ev["away"], mk, s_, pt,
                                     o, fp[i], mp, edge, sig, rows[-1]["stake"], now.isoformat(),
                                     o, fp[i], now.isoformat()))
                        # uppgradera till stark om den blivit det
                        if sig == "stark":
                            con.execute("UPDATE picks SET signal='stark' WHERE event_id=? AND market=? "
                                        "AND selection=? AND point=?", (ev["id"], mk, s_, pt))
            markets.append({"market": mk, "point": pt, "rows": rows})
        if markets:
            matches.append(dict(ev, started=started, markets=markets))
    con.commit()

    history = []
    for r in con.execute(
            "SELECT p.kickoff, p.comp, p.home, p.away, p.market, p.selection, p.point, p.odds, p.signal, "
            "p.stake, p.close_fair_p, r.home_goals, r.away_goals FROM picks p JOIN results r USING (event_id) "
            "WHERE r.home_goals IS NOT NULL ORDER BY p.kickoff DESC"):
        ko, comp, h, a, mk, s_, pt, o, sig, st, cfp, hg, ag = r
        if mk == "h2h":
            won = s_ == ("1" if hg > ag else "2" if hg < ag else "X")
        elif mk == "totals":
            won = (hg + ag > pt) if s_ == "Over" else (hg + ag < pt)
        else:
            won = (hg > 0 and ag > 0) == (s_ == "Yes")
        clv = o * cfp - 1 if cfp else None
        history.append({"kickoff": ko, "comp": comp, "home": h, "away": a,
                        "label": sel_label({"home": h, "away": a}, mk, s_, pt), "odds": o, "signal": sig,
                        "score": f"{hg}-{ag}", "won": won, "profit": (o - 1) if won else -1.0, "clv": clv})
    return {"generated": now.isoformat(), "matches": matches, "history": history}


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


def render(data):
    gen = datetime.fromisoformat(data["generated"]).astimezone(TZ)
    sections = []
    for comp in ("CL", "EL", "ECL"):
        cards = []
        for m in (x for x in data["matches"] if x["comp"] == comp):
            ko = datetime.fromisoformat(m["kickoff"].replace("Z", "+00:00")).astimezone(TZ)
            allrows = [dict(r, market=mk["market"]) for mk in m["markets"] for r in mk["rows"]]
            sig_rows = [] if m["started"] else sorted((r for r in allrows if r["signal"]),
                                                      key=lambda r: (r["signal"] != "stark", -r["edge"]))
            best = sig_rows[0] if sig_rows else None
            if m["started"]:
                badge = '<span class="tag muted">Har startat</span>'
            elif best:
                badge = (f'<span class="tag {best["signal"]}">{"Stark" if best["signal"] == "stark" else "Svag"} '
                         f'signal</span>')
            else:
                badge = '<span class="tag muted">Inget spel</span>'
            h2h = next((mk for mk in m["markets"] if mk["market"] == "h2h"), None)
            boxes = ""
            if h2h:
                boxes = '<div class="odds">' + "".join(
                    f'<div class="o{" hl" if r["signal"] and not m["started"] else ""}">'
                    f'<span class="lbl">{r["sel"]} · {html.escape(r["label"])}</span><b>{sv(r["odds"])}</b>'
                    f'<span class="sub">chans {pct(r["fair_p"])}</span></div>' for r in h2h["rows"]) + "</div>"
            plays = "".join(
                f'<li><span class="dot {r["signal"]}"></span><b>{html.escape(r["label"])}</b> @ {sv(r["odds"])}'
                f' <span class="sub-i">chans {pct(r["fair_p"])} · {"stark" if r["signal"] == "stark" else "svag"}'
                f' signal</span><br><span class="stake" data-p="{r["stake"]:.4f}" data-o="{r["odds"]:.2f}">'
                f'Insats {sv(r["stake"] * 100)[:-1]} % av kassan</span></li>' for r in sig_rows)
            plays = f'<ul class="plays">{plays}</ul>' if plays else ""
            cards.append(f'<article class="match"><div class="head"><div><div class="when">{ko:%a %d/%m %H:%M}</div>'
                         f'<div class="teams">{html.escape(m["home"])} – {html.escape(m["away"])}</div></div>{badge}</div>'
                         f'{boxes}{plays}<p class="why">{explain(m, best)}</p></article>')
        if cards:
            n_sig = sum(1 for m in data["matches"] if m["comp"] == comp and not m["started"]
                        and any(r["signal"] for mk in m["markets"] for r in mk["rows"]))
            sections.append(f'<h2>{COMP_NAME[comp]}</h2><p class="lead">{len(cards)} matcher, '
                            f'{n_sig} med spel som har värde.</p>' + "".join(cards))
    hist = data["history"]
    n = len(hist)
    profit = sum(h["profit"] for h in hist)
    clvs = [h["clv"] for h in hist if h["clv"] is not None]
    hrows = "".join(
        f'<tr><td>{h["kickoff"][:10]}</td><td>{html.escape(h["home"])} – {html.escape(h["away"])}</td>'
        f'<td>{html.escape(h["label"])} @ {sv(h["odds"])}</td><td>{h["score"]}</td>'
        f'<td>{"–" if h["clv"] is None else ("✓ ja" if h["clv"] > 0 else "✗ nej")}</td>'
        f'<td class="num {"pos" if h["won"] else "neg"}">{h["profit"]:+.2f} kr</td></tr>' for h in hist)
    if n:
        summary = (f"{n} spel rättade, {sum(h['won'] for h in hist)} vinster. Med 1 kr per spel: "
                   f"<b>{profit:+.2f} kr ({profit / n * 100:+.1f} %)</b>.")
        if clvs:
            summary += (f" ATG-oddset vi fick var bättre än slutoddset i <b>{sum(c > 0 for c in clvs)} av "
                        f"{len(clvs)}</b> spel. Det är det bästa tecknet på att förslagen håller, "
                        f"eftersom vinst och förlust svänger mycket på få spel.")
    else:
        summary = "Inga rättade spel än. Historiken fylls på efter varje speldag."
    return TEMPLATE.format(
        generated=f"{gen:%Y-%m-%d %H:%M}",
        sections="".join(sections) or '<p class="empty">Inga matcher de närmaste dagarna.</p>',
        summary=summary, hrows=hrows, edge=round(MIN_EDGE * 100), strong=round(STRONG_EDGE * 100),
        maxst=round(MAX_STAKE * 100), minkr=MIN_STAKE_KR)


TEMPLATE = """<!DOCTYPE html>
<html lang="sv"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Värdespel på ATG</title>
<meta name="claude:search" content="Kommande Champions League-, Europa League- och Conference League-matcher med ATG-odds, chans i procent och förslag på värdespel i 1X2, över/under och båda lagen gör mål, med insatsförslag och en enkel förklaring per match. Visar också en historik över tidigare förslag med vinst, förlust och slutodds. Liknar en oddsjämförelse eller tipsguide.">
<style>
:root {{ color-scheme:light dark; --bg:#f7f7f5; --card:#fff; --ink:#1d1d1f; --mute:#64646a; --line:#e4e4e0;
        --good:#1a7f4b; --goodbg:#e3f3ea; --weak:#8a5a00; --weakbg:#fbf0d9; --bad:#b3261e; }}
@media (prefers-color-scheme: dark) {{ :root:not([data-theme=light]) {{ --bg:#141416; --card:#1d1d20; --ink:#ececec;
        --mute:#a0a0a6; --line:#2c2c30; --good:#5fd394; --goodbg:#16301f; --weak:#f2c46b; --weakbg:#33290f; --bad:#ff8a80; }} }}
:root[data-theme=dark] {{ --bg:#141416; --card:#1d1d20; --ink:#ececec; --mute:#a0a0a6; --line:#2c2c30;
        --good:#5fd394; --goodbg:#16301f; --weak:#f2c46b; --weakbg:#33290f; --bad:#ff8a80; }}
* {{ box-sizing:border-box; min-width:0 }}
body {{ margin:0; font:16px/1.5 -apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--ink) }}
main {{ max-width:860px; margin:0 auto; padding:24px 16px 48px }}
h1 {{ font-size:24px; margin:0 0 4px }} h2 {{ font-size:19px; margin:32px 0 4px }}
.lead {{ color:var(--mute); margin:0 0 14px }}
.bank {{ display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin:0 0 16px }}
.banksum {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; margin:0 0 16px }}
.banksum b {{ font-size:18px }}
.stake {{ font-weight:600; color:var(--ink) }}
.bank input {{ font:16px inherit; width:140px; padding:8px 10px; border:1px solid var(--line); border-radius:8px;
        background:var(--card); color:var(--ink); min-height:44px }}
details.how {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; margin:0 0 8px }}
details.how summary {{ font-weight:600; cursor:pointer; min-height:28px }}
details.how li {{ margin:6px 0 }}
.match {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; margin:0 0 12px }}
.head {{ display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap; align-items:flex-start }}
.when {{ font-size:13px; color:var(--mute) }} .teams {{ font-weight:700; font-size:17px }}
.odds {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; margin:12px 0 8px }}
.o {{ border:1px solid var(--line); border-radius:10px; padding:8px 10px }}
.o b {{ display:block; font-size:18px }} .o.hl {{ background:var(--goodbg); border-color:var(--good) }}
.lbl {{ display:block; font-size:12px; color:var(--mute); white-space:nowrap; overflow:hidden; text-overflow:ellipsis }}
.sub {{ display:block; font-size:13px; color:var(--mute) }} .sub-i {{ font-size:13px; color:var(--mute) }}
.plays {{ list-style:none; padding:0; margin:8px 0 }} .plays li {{ margin:4px 0 }}
.dot {{ display:inline-block; width:9px; height:9px; border-radius:50%; margin-right:8px; background:var(--weak) }}
.dot.stark {{ background:var(--good) }}
.why {{ margin:0; font-size:15px }}
.tag {{ display:inline-block; padding:4px 10px; border-radius:999px; font-weight:600; font-size:14px }}
.tag.stark {{ background:var(--goodbg); color:var(--good) }} .tag.svag {{ background:var(--weakbg); color:var(--weak) }}
.tag.muted {{ color:var(--mute); border:1px solid var(--line) }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; overflow-x:auto }}
table {{ width:100%; border-collapse:collapse }}
th,td {{ padding:10px 12px; border-bottom:1px solid var(--line); text-align:left }}
th {{ font-size:13px; color:var(--mute); font-weight:600 }} tr:last-child td {{ border-bottom:0 }}
.num {{ text-align:right; white-space:nowrap }}
.pos {{ color:var(--good) }} .neg {{ color:var(--bad) }} .empty {{ color:var(--mute) }}
.note {{ font-size:14px; color:var(--mute); margin-top:24px }}
</style></head><body><main>
<h1>Spel med värde på ATG</h1>
<p class="lead">Champions League, Europa League och Conference League. Uppdaterad {generated}.
Uppdateras varje morgon och ca 1 h före avspark på matchdagar.</p>
<div class="bank"><label for="bank">Din spelkassa (kr):</label><input id="bank" type="number" min="0" step="100"
 inputmode="numeric" placeholder="t.ex. 1000"></div>
<div class="banksum" id="banksum" aria-live="polite"></div>
<details class="how"><summary>Så funkar det</summary><ul>
<li><b>Chans</b> är hur ofta något borde hända, enligt Pinnacle: det spelbolag som brukar sätta de mest träffsäkra oddsen.</li>
<li><b>Värde</b> finns när ATG betalar mer än chansen är värd. Exempel: om något händer 1 gång av 3 (33 %) är oddset 3,00 rättvist. Betalar ATG 3,30 är det ett bra spel.</li>
<li>Därför kan sidan föreslå ett lag som <b>inte</b> är favorit. Det spelet förlorar ofta, men över många spel ska det gå plus.</li>
<li>Vi kollar <b>1X2</b>, <b>över/under mål</b> och <b>båda lagen gör mål</b> (det sista bara i Champions League), när både ATG och Pinnacle har spelet.</li>
<li><b>Stark signal</b>: ATG betalar minst {strong} % för mycket och vår egen modell håller med. <b>Svag signal</b>: minst {edge} % för mycket, eller så tvekar modellen.</li>
<li><b>Insats</b> är en försiktig andel av spelkassan: större ju större värdet är, hälften så stor vid svag signal och aldrig mer än {maxst} %. Lägsta insats är {minkr} kr. Fyll i din kassa ovan så visas insats och möjlig vinst i kronor.</li>
<li><b>Slutodds</b>: i historiken ser du om oddset vi fick var bättre än Pinnacles sista odds före avspark. Händer det oftast håller förslagen, även när ett enskilt spel förlorar.</li>
</ul></details>
{sections}
<h2>Historik</h2>
<p class="lead">{summary}</p>
<div class="card"><table>
<thead><tr><th>Datum</th><th>Match</th><th>Spel</th><th>Resultat</th><th>Slog slutodds</th><th class="num">+/- (1 kr)</th></tr></thead>
<tbody>{hrows}</tbody></table></div>
<p class="note">Förslagen bygger på sannolikheter, inte garantier. Även bra spel förlorar ofta.
Spela bara för pengar du har råd att förlora. Stöd och hjälp: stodlinjen.se.</p>
</main>
<script>
{{
  const inp = document.getElementById('bank');
  let saved = null;
  try {{ saved = localStorage.getItem('bank'); }} catch (e) {{}}
  if (saved) inp.value = saved;
  const sum = document.getElementById('banksum');
  const MIN = {minkr};
  const kr = (x) => Math.round(x).toLocaleString('sv-SE') + ' kr';
  const draw = () => {{
    const b = parseFloat(String(inp.value).replace(',', '.'));
    const els = [...document.querySelectorAll('.stake')];
    let tot = 0, win = 0, raised = 0;
    for (const el of els) {{
      const p = parseFloat(el.dataset.p), o = parseFloat(el.dataset.o);
      let st = b > 0 ? Math.round(p * b) : MIN;
      if (st < MIN) {{ st = MIN; raised++; }}
      tot += st; win += st * o;
      el.innerHTML = 'Insats <b>' + kr(st) + '</b> \u2192 du får tillbaka <b>' + kr(st * o) + '</b> om det går in' +
        ' (vinst +' + kr(st * (o - 1)) + ')' + (b > 0 ? '' : ' <span class="sub-i">· fyll i kassan för rätt insats</span>');
    }}
    if (!els.length) {{
      sum.innerHTML = 'Just nu finns <b>inga spel med värde</b>, så det finns inget att satsa på. ' +
        'När ett spel dyker upp visas insats och möjlig vinst här och vid matchen.';
      return;
    }}
    let t = (b > 0 ? 'Med en kassa på ' + kr(b) + ': ' : '') + '<b>' + els.length + ' spel, total insats ' + kr(tot) +
      '</b>. Om ' + (els.length === 1 ? 'spelet går' : 'alla går') + ' in får du tillbaka ' + kr(win) + '.';
    if (raised) t += ' Lägsta insats är ' + MIN + ' kr, så ' + (raised === 1 ? 'ett spel har' : raised + ' spel har') +
      ' höjts till ' + MIN + ' kr fast värdet egentligen motiverar mindre.';
    if (b > 0 && MIN > b * 0.03) t += ' <b>Obs:</b> med en så liten kassa är ' + MIN + ' kr en stor del per spel (över 3 %). ' +
      'Det ökar risken att kassan tar slut.';
    if (!(b > 0)) t += ' Fyll i din kassa ovan för insatser anpassade efter den.';
    sum.innerHTML = t;
  }};
  inp.addEventListener('input', () => {{ try {{ localStorage.setItem('bank', inp.value); }} catch (e) {{}} draw(); }});
  draw();
}}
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
