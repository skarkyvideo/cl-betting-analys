"""Engångskoll: hur kopplas lagnamnen från The Odds API till ligadatan? (/events är gratis)"""
import json, os, sqlite3, sys, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from build_db import DB  # noqa: E402
from fetch_odds import API, SPORTS, team  # noqa: E402
con = sqlite3.connect(DB)
key = os.environ["ODDS_API_KEY"]
for comp in ("NL", "BE"):
    with urllib.request.urlopen(f"{API}{SPORTS[comp]}/events?apiKey={key}", timeout=30) as r:
        evs = json.load(r)
    names = sorted({n for e in evs for n in (e["home_team"], e["away_team"])})
    lg = {"NL": "N1", "BE": "B1"}[comp]
    known = {t for (t,) in con.execute("SELECT DISTINCT home FROM league_matches WHERE league=? AND date>='2025-07-01'", (lg,))}
    for n in names:
        c = team(con, comp, n)
        print(f"{comp}: {n!r} -> {c!r} {'OK' if c in known else 'SAKNAS'}")
