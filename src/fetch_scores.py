"""Hämtar slutresultat från The Odds API, så att loggade förslag kan rättas och
modellen lär sig av årets matcher. Anropar bara turneringar som haft en match de
senaste 2 dygnen (2 krediter per anrop)."""
import json
import os
import sqlite3
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402
from fetch_odds import LEAGUE_COUNTRY, API, SPORTS  # noqa: E402


def main():
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        print("ODDS_API_KEY saknas, hoppar över resultat")
        return
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS results (
      event_id TEXT PRIMARY KEY, home_goals INTEGER, away_goals INTEGER)""")
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for comp, sport in SPORTS.items():
        # Ligaresultat behövs bara för facit: hämtas i morgonkörningen (sparar krediter)
        if comp in LEAGUE_COUNTRY and now.hour >= 9 and os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
            continue
        try:
            n_open = con.execute(
                "SELECT COUNT(*) FROM events e LEFT JOIN results r USING (event_id) "
                "WHERE e.comp=? AND e.kickoff BETWEEN ? AND ? AND r.event_id IS NULL",
                (comp, since, now.strftime("%Y-%m-%dT%H:%M:%SZ"))).fetchone()[0]
        except sqlite3.OperationalError:
            n_open = 1
        if not n_open:
            continue
        with urllib.request.urlopen(f"{API}{sport}/scores?daysFrom=2&apiKey={key}", timeout=60) as r:
            events = json.load(r)
        n = 0
        for e in events:
            if not e.get("completed") or not e.get("scores"):
                continue
            sc = {s["name"]: int(s["score"]) for s in e["scores"]}
            con.execute("INSERT OR REPLACE INTO results VALUES (?,?,?)",
                        (e["id"], sc.get(e["home_team"]), sc.get(e["away_team"])))
            n += 1
        print(f"{comp}: {n} färdigspelade matcher sparade")
    con.commit()


if __name__ == "__main__":
    main()
