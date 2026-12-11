"""Matchvakt: sköter all uppdatering, dygnet runt.

- ca 25 min före varje avspark: hämtar ATG/Pinnacle-odds och publicerar sidan
- ca 2 h efter avspark: hämtar resultat (facit) och publicerar
- en gång per dygn efter 06:00 svensk tid: ny liga-data, resultat, självträning (måndagar)
GitHubs schemalagda körningar startar ofta timmar sent eller inte alls, så vakten är
självgående: när ett jobb närmar sig GitHubs gräns på 6 h startar det nästa vakt.
Kostar 1-2 krediter per turnering och avsparkstid (plus 1 per CL-match för båda lagen gör mål).
Kör: python src/watch.py   (i GitHub Actions, se .github/workflows/watch.yml)
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
import sqlite3  # noqa: E402
from build_db import DB  # noqa: E402
from fetch_odds import API, BOOKS, BTTS_COMPS, LEAGUE_COUNTRY, SPORTS, get, setup, store  # noqa: E402

LEAD = timedelta(minutes=25)      # hämta så här långt före avspark
LATE = timedelta(minutes=3)       # senare än så före avspark är det ingen idé
GROUP = timedelta(minutes=20)     # avsparkar inom 20 min hämtas i samma vända
MIN_CREDITS = 40
RUN_FOR = timedelta(minutes=int(os.environ.get("WATCH_MINUTES", "330")))
RESULT_AFTER = timedelta(minutes=125)  # en match är slut ca 2 h efter avspark
DAILY_HOUR_UTC = 5


def now():
    return datetime.now(timezone.utc)


def ko_of(e):
    return datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))


def sh(*cmd):
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False).returncode


def publish():
    sh("python", "src/predict.py")
    sh("git", "add", "data/", "site/")
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    sh("git", "commit", "-q", "-m", "Odds före avspark")
    for _ in range(3):
        if sh("git", "push", "-q") == 0:
            break
        # någon annan hann pusha: ta deras version av sidan, behåll vår databas och bygg om sidan
        sh("git", "pull", "-q", "--rebase", "-X", "theirs")
        sh("python", "src/predict.py")
        sh("git", "add", "data/", "site/")
        sh("git", "commit", "-q", "--amend", "--no-edit")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo:  # starta publiceringen (sidan på GitHub Pages)
        sh("gh", "api", "-X", "POST", f"repos/{repo}/actions/workflows/deploy.yml/dispatches", "-f", "ref=main")


def meta(con, key, value=None):
    con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    if value is not None:
        con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
        con.commit()
    r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r and r[0]


def daily(selfimprove):
    """Dagens stora uppdatering (det som update-data.yml gjorde tidigare)."""
    for script in ("fetch_leagues", "build_db", "fetch_odds", "fetch_scores"):
        sh("python", f"src/{script}.py")
    if selfimprove:
        sh("python", "src/selfimprove.py", "20")
    con = sqlite3.connect(DB)
    meta(con, "last_daily", now().date().isoformat())
    con.close()
    publish()


def fetch_slot(key, batch, events):
    con = sqlite3.connect(DB)
    setup(con)
    left = None
    for comp in sorted({c for _, c in batch}):
        recent = con.execute("SELECT MAX(p.fetched) FROM prices p JOIN events e USING (event_id) "
                             "WHERE e.comp=? AND p.bookmaker='atg_se'", (comp,)).fetchone()[0]
        if recent and datetime.fromisoformat(recent) > now() - timedelta(minutes=30):
            continue  # nyss hämtat (t.ex. av förra vakten)
        if left is not None and int(float(left)) < MIN_CREDITS:
            print(f"Bara {left} krediter kvar, hoppar över {comp}")
            break
        markets = "h2h" if comp in LEAGUE_COUNTRY else "h2h,totals"  # ligor: bara 1X2 sparar krediter
        data, left, cost = get(f"{API}{SPORTS[comp]}/odds?bookmakers={BOOKS}&markets={markets}"
                               f"&oddsFormat=decimal&includeLinks=true&apiKey={key}")
        t = now()
        store(con, comp, data, t)
        print(f"{comp}: odds för {len(data)} matcher (kostade {cost}, {left} kvar)", flush=True)
        if comp in BTTS_COMPS:
            for k, c in batch:
                for e in events.get(comp, []) if c == comp else []:
                    if ko_of(e) != k:
                        continue
                    try:
                        ev, left, _ = get(f"{API}{SPORTS[comp]}/events/{e['id']}/odds?bookmakers={BOOKS}"
                                          f"&markets=btts&oddsFormat=decimal&includeLinks=true&apiKey={key}")
                        store(con, comp, [ev], t)
                    except urllib.error.HTTPError as err:
                        print(f"  btts {e['home_team']}: {err.code}")
    con.commit()
    con.close()


def results_due(t):
    """Turneringar med matcher som borde vara slut men saknar resultat (och tidpunkt för nästa)."""
    con = sqlite3.connect(DB)
    due, nxt = set(), None
    try:
        for comp, ko in con.execute(
                "SELECT e.comp, e.kickoff FROM events e LEFT JOIN results r USING (event_id) "
                "WHERE r.event_id IS NULL AND e.kickoff BETWEEN ? AND ? "
                "AND EXISTS (SELECT 1 FROM prices p WHERE p.event_id=e.event_id)",
                ((t - timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 (t + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))):
            ready = datetime.fromisoformat(ko.replace("Z", "+00:00")) + RESULT_AFTER
            if ready <= t:
                due.add(comp)
            elif nxt is None or ready < nxt:
                nxt = ready
    except sqlite3.OperationalError:
        pass
    con.close()
    return due, nxt


def chain():
    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo and os.environ.get("WATCH_CHAIN", "1") == "1":
        print("Startar nästa vakt", flush=True)
        sh("gh", "api", "-X", "POST", f"repos/{repo}/actions/workflows/watch.yml/dispatches", "-f", "ref=main")


def main():
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        print("ODDS_API_KEY saknas")
        return
    stop_at = now() + RUN_FOR
    if os.environ.get("WATCH_FULL") == "true":
        daily(os.environ.get("WATCH_SELFIMPROVE") == "true")
    done = set()        # (comp, avspark) som redan hämtats
    tried = {}          # comp -> senaste resultatförsök
    while now() < stop_at:
        t = now()
        con = sqlite3.connect(DB)
        last_daily = meta(con, "last_daily")
        con.close()
        if t.hour >= DAILY_HOUR_UTC and last_daily != t.date().isoformat():
            daily(t.weekday() == 0)
            continue
        due, next_res = results_due(t)
        due = {c for c in due if t - tried.get(c, t - timedelta(hours=1)) >= timedelta(minutes=30)}
        if due:
            for c in due:
                tried[c] = t
            sh("python", "src/fetch_scores.py", *sorted(due))
            publish()
            continue
        events = {}
        for comp, sport in SPORTS.items():
            try:
                events[comp] = get(f"{API}{sport}/events?apiKey={key}")[0]  # gratis
            except (urllib.error.URLError, OSError) as err:
                print(f"{comp}: {err}")
        slots = sorted({(ko_of(e), comp) for comp, evs in events.items() for e in evs
                        if t + LATE < ko_of(e) and (comp, ko_of(e)) not in done})
        if slots and slots[0][0] - LEAD <= t:
            first = slots[0][0]
            batch = [(k, c) for k, c in slots if k <= first + GROUP]
            fetch_slot(key, batch, events)
            done.update((c, k) for k, c in batch)
            publish()
            continue
        # vänta till nästa uppgift
        nxt = [stop_at]
        if slots:
            nxt.append(slots[0][0] - LEAD)
        if next_res:
            nxt.append(next_res)
        daily_at = t.replace(hour=DAILY_HOUR_UTC, minute=0, second=0, microsecond=0)
        nxt.append(daily_at if daily_at > t else daily_at + timedelta(days=1))
        wake = min(nxt)
        wait = max(30.0, min((wake - t).total_seconds(), 3600))
        print(f"Väntar {wait / 60:.0f} min (nästa: {wake:%d/%m %H:%M} UTC)", flush=True)
        time.sleep(wait)
    print("Vakten slutar", flush=True)
    chain()


if __name__ == "__main__":
    main()
