"""Hämtar kommande CL-matcher och 1X2-odds från The Odds API.

Kräver miljövariabeln ODDS_API_KEY (GitHub-hemlighet). Gratisnivån ger 500
krediter/månad; ett anrop med två regioner kostar 2, så en gång per dag räcker gott.
Spelbolaget vi lägger spel hos är ATG; Pinnacle används som marknadens referens.
"""
import json
import os
import sqlite3
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402
from teams import canon  # noqa: E402

URL = ("https://api.the-odds-api.com/v4/sports/soccer_uefa_champs_league/odds"
       "?regions=se,eu&markets=h2h&oddsFormat=decimal&apiKey={}")


def main():
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        print("ODDS_API_KEY saknas, hoppar över odds")
        return
    with urllib.request.urlopen(URL.format(key), timeout=60) as r:
        events = json.load(r)
        print("Krediter kvar:", r.headers.get("x-requests-remaining"))
    con = sqlite3.connect(DB)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS odds (
      event_id TEXT, kickoff TEXT, home TEXT, away TEXT, bookmaker TEXT,
      odds_h REAL, odds_d REAL, odds_a REAL, fetched TEXT,
      PRIMARY KEY (event_id, bookmaker));
    """)
    books = {}
    for e in events:
        home, away = canon(e["home_team"]), canon(e["away_team"])
        for b in e.get("bookmakers", []):
            m = next((m for m in b["markets"] if m["key"] == "h2h"), None)
            if not m:
                continue
            p = {o["name"]: o["price"] for o in m["outcomes"]}
            con.execute("INSERT OR REPLACE INTO odds VALUES (?,?,?,?,?,?,?,?,?)", (
                e["id"], e["commence_time"], home, away, b["key"],
                p.get(e["home_team"]), p.get("Draw"), p.get(e["away_team"]), b["last_update"]))
            books[b["key"]] = books.get(b["key"], 0) + 1
    con.commit()
    print(f"{len(events)} kommande CL-matcher")
    print("Bolag (antal matcher):", dict(sorted(books.items(), key=lambda x: -x[1])))
    print("Lag i API:t:", sorted({canon(e['home_team']) for e in events} | {canon(e['away_team']) for e in events}))


if __name__ == "__main__":
    main()
