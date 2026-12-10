"""Matchvakt: hämtar ATG/Pinnacle-odds ca 25 min före varje avspark och publicerar sidan.

GitHubs schemalagda körningar kan starta 1-2 timmar sent, så i stället startar vakten
några timmar i förväg och väntar själv in varje avspark (ett jobb får vara igång i 6 h).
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
RUN_FOR = timedelta(minutes=int(os.environ.get("WATCH_MINUTES", "335")))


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


def main():
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        print("ODDS_API_KEY saknas")
        return
    stop_at = now() + RUN_FOR
    done = set()  # (comp, avspark) som redan hämtats
    while now() < stop_at:
        events = {}
        for comp, sport in SPORTS.items():
            try:
                evs, left, _ = get(f"{API}{sport}/events?apiKey={key}")  # gratis
            except (urllib.error.URLError, OSError) as err:
                print(f"{comp}: {err}")
                continue
            events[comp] = evs
        # kommande avsparkar som hinner hämtas innan vakten slutar
        slots = sorted({(ko_of(e), comp) for comp, evs in events.items() for e in evs
                        if now() + LATE < ko_of(e) <= stop_at + LEAD and (comp, ko_of(e)) not in done})
        if not slots:
            print("Inga fler matcher inom vaktens tid")
            break
        first = slots[0][0]
        wait = (first - LEAD - now()).total_seconds()
        if wait > 0:
            if now() + timedelta(seconds=wait) > stop_at:
                break
            print(f"Väntar {wait / 60:.0f} min till {first - LEAD:%H:%M} UTC (avspark {first:%H:%M})", flush=True)
            time.sleep(min(wait, 3600))
            continue  # läs om matchlistan efter väntan (tider kan ändras)
        batch = [(k, c) for k, c in slots if k <= first + GROUP]
        comps = sorted({c for _, c in batch})
        con = sqlite3.connect(DB)
        setup(con)
        left = None
        for comp in comps:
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
                    if c != comp:
                        continue
                    for e in events[comp]:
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
        done.update((c, k) for k, c in batch)
        publish()
    print("Vakten slutar", flush=True)


if __name__ == "__main__":
    main()
