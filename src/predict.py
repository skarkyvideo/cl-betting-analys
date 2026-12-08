"""Steg 3: värdefilter + logg, och data till webbsidan.

Värde = ATG betalar mer än Pinnacles "rättvisa" sannolikhet motsvarar.
Pinnacle har marknadens skarpaste odds; när ATG:s odds ligger över dem är spelet
värt mer än det kostar (i snitt, över många spel). Modellens % visas bredvid.

Varje förslag sparas (senaste odds före avspark) och rättas när resultatet finns,
så att vi över tid ser om förslagen faktiskt går plus.
Kör: python src/predict.py  -> site/index.html
"""
import html
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB, ROOT  # noqa: E402
from model import Model  # noqa: E402
from teams import canon  # noqa: E402

BOOK = "atg_se"
SHARP = "pinnacle"
MIN_EDGE = 0.02      # ATG ska betala minst 2 % mer än rättvist pris
OUT = ["1", "X", "2"]
SITE = os.path.join(ROOT, "site", "index.html")


def fair(odds):
    inv = [1 / o for o in odds]
    return [x / sum(inv) for x in inv]


def build(con, now=None):
    now = now or datetime.now(timezone.utc)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS suggestions (
      event_id TEXT, kickoff TEXT, home TEXT, away TEXT, outcome TEXT,
      atg_odds REAL, fair_p REAL, model_p REAL, edge REAL, model_edge REAL, updated TEXT,
      PRIMARY KEY (event_id, outcome));
    CREATE TABLE IF NOT EXISTS results (
      event_id TEXT PRIMARY KEY, home_goals INTEGER, away_goals INTEGER);
    """)
    model = Model(con)
    events = {}
    for eid, ko, h, a, bk, oh, od, oa in con.execute(
            "SELECT event_id, kickoff, home, away, bookmaker, odds_h, odds_d, odds_a FROM odds "
            "WHERE bookmaker IN (?, ?)", (BOOK, SHARP)):
        e = events.setdefault(eid, {"id": eid, "kickoff": ko, "home": canon(h), "away": canon(a)})
        if oh and od and oa:
            e[bk] = [oh, od, oa]
    matches = []
    for e in sorted(events.values(), key=lambda x: x["kickoff"]):
        ko = datetime.fromisoformat(e["kickoff"].replace("Z", "+00:00"))
        if ko < now - timedelta(hours=3) or ko > now + timedelta(days=10):
            continue
        if BOOK not in e or SHARP not in e:
            continue
        fp = fair(e[SHARP])
        mp = model.predict(e["home"], e["away"])
        atg = e[BOOK]
        picks = []
        for i in range(3 if ko > now else 0):  # efter avspark är oddsen live-odds: inga förslag
            edge = fp[i] * atg[i] - 1
            medge = mp[i] * atg[i] - 1 if mp else None
            if edge >= MIN_EDGE:
                picks.append({"outcome": OUT[i], "odds": atg[i], "fair_p": fp[i],
                              "model_p": mp[i] if mp else None, "edge": edge, "model_edge": medge})
                if True:  # loggas med senaste oddsen före avspark
                    con.execute("INSERT OR REPLACE INTO suggestions VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
                        e["id"], e["kickoff"], e["home"], e["away"], OUT[i], atg[i], fp[i],
                        mp[i] if mp else None, edge, medge, now.isoformat()))
            else:
                # Värdet försvann innan avspark: ta bort förslaget
                con.execute("DELETE FROM suggestions WHERE event_id=? AND outcome=?", (e["id"], OUT[i]))
        matches.append({"kickoff": e["kickoff"], "home": e["home"], "away": e["away"],
                        "started": ko <= now, "atg": atg, "fair": fp, "model": mp, "picks": picks})
    con.commit()

    history = []
    for eid, ko, h, a, o, odds, fp, mp, edge, hg, ag in con.execute(
            "SELECT s.event_id, kickoff, home, away, outcome, atg_odds, fair_p, model_p, edge, "
            "r.home_goals, r.away_goals FROM suggestions s JOIN results r USING (event_id) "
            "ORDER BY kickoff DESC"):
        res = "1" if hg > ag else "2" if hg < ag else "X"
        history.append({"kickoff": ko, "home": h, "away": a, "outcome": o, "odds": odds,
                        "score": f"{hg}-{ag}", "won": res == o,
                        "profit": (odds - 1) if res == o else -1.0})
    return {"generated": now.isoformat(), "matches": matches, "history": history,
            "min_edge": MIN_EDGE}


def pct(x):
    return "–" if x is None else f"{round(x * 100)}%"


def sv(x):
    return f"{x:.2f}".replace(".", ",")


def name_of(m, o):
    return {"1": m["home"], "X": "oavgjort", "2": m["away"]}[o]


def signal(best):
    """Stark: ATG betalar minst 5 % för mycket och modellen håller med. Svag: annars."""
    if not best:
        return None
    agree = best["model_edge"] is not None and best["model_edge"] > 0
    return "stark" if best["edge"] >= 0.05 and agree else "svag"


def explain(m, best):
    fav = max(range(3), key=lambda i: m["fair"][i])
    fav_txt = (f"{html.escape(name_of(m, OUT[fav]))} vinner troligast ({pct(m['fair'][fav])})."
               if OUT[fav] != "X" else f"Oavgjort är troligast ({pct(m['fair'][fav])}).")
    if m["started"]:
        return fav_txt
    if not best:
        return fav_txt + " ATG:s odds är inte högre än chansen på något utfall, så inget spel."
    pick = html.escape(name_of(m, best["outcome"]))
    pick_txt = "oavgjort" if best["outcome"] == "X" else f"vinst för {pick}"
    need = 1 / best["fair_p"]
    txt = ""
    if OUT[fav] == best["outcome"]:
        txt = (f"{fav_txt} Dessutom betalar ATG bra på det: {sv(best['odds'])} i odds, "
               f"fast {sv(need)} hade räckt för chansen.")
    else:
        txt = (f"{fav_txt} Men ATG betalar för lite på det. På {pick_txt} betalar ATG "
               f"{sv(best['odds'])}, fast chansen ({pct(best['fair_p'])}) bara är värd {sv(need)}. "
               f"Därför är det spelet som har värde, även om det oftast inte går in.")
    mp = best["model_p"]
    if mp is not None:
        txt += (f" Vår egen modell ger {pct(mp)}, och " +
                ("håller med." if best["model_edge"] and best["model_edge"] > 0 else "är mer tveksam."))
    return txt


def render(data):
    gen = datetime.fromisoformat(data["generated"]).astimezone(timezone(timedelta(hours=1)))
    cards = []
    for m in data["matches"]:
        ko = datetime.fromisoformat(m["kickoff"].replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=1)))
        best = max(m["picks"], key=lambda p: p["edge"]) if m["picks"] else None
        sig = None if m["started"] else signal(best)
        if m["started"]:
            badge = '<span class="tag muted">Har startat</span>'
        elif sig:
            badge = (f'<span class="tag {sig}">{"Stark" if sig == "stark" else "Svag"} signal: '
                     f'spela {html.escape(name_of(m, best["outcome"]))} @ {sv(best["odds"])}</span>')
        else:
            badge = '<span class="tag muted">Inget spel</span>'
        cells = []
        for i, o in enumerate(OUT):
            hl = " hl" if sig and best["outcome"] == o else ""
            cells.append(f'<div class="o{hl}"><span class="lbl">{o} · {html.escape(name_of(m, o))}</span>'
                         f'<b>{sv(m["atg"][i])}</b><span class="sub">chans {pct(m["fair"][i])}</span></div>')
        cards.append(f'<article class="match"><div class="head"><div><div class="when">{ko:%a %d/%m %H:%M}</div>'
                     f'<div class="teams">{html.escape(m["home"])} – {html.escape(m["away"])}</div></div>{badge}</div>'
                     f'<div class="odds">{"".join(cells)}</div><p class="why">{explain(m, best)}</p></article>')
    hist = data["history"]
    n = len(hist)
    profit = sum(h["profit"] for h in hist)
    hrows = "".join(
        f'<tr><td>{h["kickoff"][:10]}</td><td>{html.escape(h["home"])} – {html.escape(h["away"])}</td>'
        f'<td>{h["outcome"]} @ {sv(h["odds"])}</td><td>{h["score"]}</td>'
        f'<td class="num {"pos" if h["won"] else "neg"}">{h["profit"]:+.2f} kr</td></tr>' for h in hist)
    summary = (f"{n} spel rättade, {sum(h['won'] for h in hist)} vinster. Med 1 kr per spel: "
               f"{profit:+.2f} kr ({profit / n * 100:+.1f} %)." if n
               else "Inga rättade spel än. Historiken fylls på efter varje speldag.")
    return TEMPLATE.format(
        generated=f"{gen:%Y-%m-%d %H:%M}",
        rows="".join(cards) or '<p class="empty">Inga CL-matcher de närmaste 10 dagarna.</p>',
        summary=summary, hrows=hrows, edge=round(data["min_edge"] * 100))


TEMPLATE = """<!DOCTYPE html>
<html lang="sv"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CL-värdespel</title>
<meta name="claude:search" content="Kommande Champions League-matcher med ATG-odds, chans i procent och förslag på värdespel med en enkel förklaring per match. Visar också en historik över tidigare förslag med vinst och förlust. Liknar en oddsjämförelse eller tipsguide.">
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
h1 {{ font-size:24px; margin:0 0 4px }} h2 {{ font-size:18px; margin:32px 0 8px }}
.lead {{ color:var(--mute); margin:0 0 16px }}
details.how {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; margin:0 0 20px }}
details.how summary {{ font-weight:600; cursor:pointer }}
details.how li {{ margin:6px 0 }}
.match {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; margin:0 0 12px }}
.head {{ display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap; align-items:flex-start }}
.when {{ font-size:13px; color:var(--mute) }} .teams {{ font-weight:700; font-size:17px }}
.odds {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; margin:12px 0 8px }}
.o {{ border:1px solid var(--line); border-radius:10px; padding:8px 10px }}
.o b {{ display:block; font-size:18px }} .o.hl {{ background:var(--goodbg); border-color:var(--good) }}
.lbl {{ display:block; font-size:12px; color:var(--mute); white-space:nowrap; overflow:hidden; text-overflow:ellipsis }}
.sub {{ display:block; font-size:13px; color:var(--mute) }}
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
<h1>Champions League: spel med värde på ATG</h1>
<p class="lead">Uppdaterad {generated}. Uppdateras varje morgon och ca 1 h före avspark på matchdagar.</p>
<details class="how" open><summary>Så funkar det</summary><ul>
<li><b>Chans</b> är hur ofta utfallet borde inträffa, enligt Pinnacle: det spelbolag som brukar sätta de mest träffsäkra oddsen.</li>
<li><b>Värde</b> finns när ATG betalar mer än chansen är värd. Exempel: om något händer 1 gång av 3 (33 %) är oddset 3,00 rättvist. Betalar ATG 3,30 är det ett bra spel.</li>
<li>Därför kan sidan föreslå ett lag som <b>inte</b> är favorit. Det spelet förlorar ofta, men över många spel ska det gå plus.</li>
<li><b>Stark signal</b>: ATG betalar minst 5 % för mycket och vår egen modell håller med. <b>Svag signal</b>: minst {edge} % för mycket, eller så tvekar modellen. <b>Inget spel</b>: ATG betalar inte tillräckligt på något utfall.</li>
<li>Historiken längst ner visar hur förslagen har gått på riktigt.</li>
</ul></details>
{rows}
<h2>Historik</h2>
<p class="lead">{summary}</p>
<div class="card"><table>
<thead><tr><th>Datum</th><th>Match</th><th>Spel</th><th>Resultat</th><th class="num">+/-</th></tr></thead>
<tbody>{hrows}</tbody></table></div>
<p class="note">Förslagen bygger på sannolikheter, inte garantier. Även bra spel förlorar ofta.
Spela bara för pengar du har råd att förlora. Stöd och hjälp: stodlinjen.se.</p>
</main></body></html>
"""


def main():
    con = sqlite3.connect(DB)
    data = build(con)
    os.makedirs(os.path.dirname(SITE), exist_ok=True)
    with open(SITE, "w", encoding="utf-8") as f:
        f.write(render(data))
    with open(os.path.join(ROOT, "site", "data.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    picks = sum(1 for m in data["matches"] for _ in m["picks"])
    print(f"{len(data['matches'])} matcher, {picks} värdespel -> {SITE}")


if __name__ == "__main__":
    main()
