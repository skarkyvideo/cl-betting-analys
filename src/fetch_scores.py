"""Hämtar slutresultat för spelade CL-matcher (senaste 3 dagarna) från The Odds API,
så att loggade förslag kan rättas. Kostar 2 krediter per körning."""
import json
import os
import sqlite3
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402

URL = ("https://api.the-odds-api.com/v4/sports/soccer_uefa_champs_league/scores"
       "?daysFrom=3&apiKey={}")


def main():
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        print("ODDS_API_KEY saknas, hoppar över resultat")
        return
    with urllib.request.urlopen(URL.format(key), timeout=60) as r:
        events = json.load(r)
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS results (
      event_id TEXT PRIMARY KEY, home_goals INTEGER, away_goals INTEGER)""")
    n = 0
    for e in events:
        if not e.get("completed") or not e.get("scores"):
            continue
        sc = {s["name"]: int(s["score"]) for s in e["scores"]}
        con.execute("INSERT OR REPLACE INTO results VALUES (?,?,?)",
                    (e["id"], sc.get(e["home_team"]), sc.get(e["away_team"])))
        n += 1
    con.commit()
    print(f"{n} färdigspelade CL-matcher sparade")


if __name__ == "__main__":
    main()
