"""Hämtar kommande matcher och odds (ATG + Pinnacle) från The Odds API för
Champions League, Europa League och Conference League.

Spar på gratiskrediterna (500/månad):
- Listan med matcher (/events) är gratis. Odds hämtas bara för turneringar som har
  en match inom WINDOW_H timmar.
- Vi frågar bara efter två bolag (atg_se, pinnacle), vilket räknas som en region:
  1 kredit per spelform och turnering.
- "Båda lagen gör mål" finns bara per match och kostar 1 kredit per match, så den
  hämtas bara för CL-matcher som startar inom BTTS_H timmar.
Kräver ODDS_API_KEY.
"""
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB, teams_by_league  # noqa: E402
from teams import auto_canon, canon  # noqa: E402

API = "https://api.the-odds-api.com/v4/sports/"
SPORTS = {"CL": "soccer_uefa_champs_league", "EL": "soccer_uefa_europa_league",
          "ECL": "soccer_uefa_europa_conference_league",
          "NL": "soccer_netherlands_eredivisie", "BE": "soccer_belgium_first_div"}
# Ligor: lagnamnen kopplas mot ligans lag hos football-data.co.uk
LEAGUE_COUNTRY = {"NL": "NED", "BE": "BEL"}
LEAGUE_WINDOW_H = 12  # ligor: bara matcher inom 12 h (helgkörningarna täcker dem)
MIN_CREDITS_LEAGUES = 60  # spara krediter åt CL/EL/ECL om det börjar ta slut
BOOKS = "atg_se,pinnacle"
WINDOW_H = 30
BTTS_H = 2.5
BTTS_COMPS = {"CL"}


def get(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.load(r), r.headers.get("x-requests-remaining"), r.headers.get("x-requests-last")


def setup(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS odds (
      event_id TEXT, kickoff TEXT, home TEXT, away TEXT, bookmaker TEXT,
      odds_h REAL, odds_d REAL, odds_a REAL, fetched TEXT,
      PRIMARY KEY (event_id, bookmaker));
    CREATE TABLE IF NOT EXISTS events (
      event_id TEXT PRIMARY KEY, comp TEXT, kickoff TEXT, home TEXT, away TEXT,
      api_home TEXT, api_away TEXT);
    CREATE TABLE IF NOT EXISTS links (event_id TEXT PRIMARY KEY, atg TEXT);
    CREATE TABLE IF NOT EXISTS prices (
      event_id TEXT, bookmaker TEXT, market TEXT, selection TEXT, point REAL,
      price REAL, fetched TEXT,
      PRIMARY KEY (event_id, bookmaker, market, selection, point));
    """)
    # Matcher som hämtades innan tabellerna fanns (bara CL, bara 1X2)
    con.execute("INSERT OR IGNORE INTO events SELECT DISTINCT event_id, 'CL', kickoff, home, away, "
                "home, away FROM odds")
    for eid, bk, oh, od, oa, f in con.execute(
            "SELECT event_id, bookmaker, odds_h, odds_d, odds_a, fetched FROM odds").fetchall():
        for sel, price in (("1", oh), ("X", od), ("2", oa)):
            con.execute("INSERT OR IGNORE INTO prices VALUES (?,?,?,?,?,?,?)",
                        (eid, bk, "h2h", sel, 0, price, f))


def team(con, comp, name):
    if comp in LEAGUE_COUNTRY:
        return auto_canon(name, LEAGUE_COUNTRY[comp], teams_by_league(con))
    return canon(name)


def store(con, comp, events, now):
    for e in events:
        con.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?)", (
            e["id"], comp, e["commence_time"], team(con, comp, e["home_team"]), team(con, comp, e["away_team"]),
            e["home_team"], e["away_team"]))
        for b in e.get("bookmakers", []):
            if b["key"] == "atg_se":
                link = b.get("link") or next((m.get("link") for m in b["markets"] if m.get("link")), None)
                if link and link.startswith("https://"):
                    con.execute("INSERT OR REPLACE INTO links VALUES (?,?)", (e["id"], link))
            for m in b["markets"]:
                for o in m["outcomes"]:
                    name = o["name"]
                    if m["key"] == "h2h":
                        name = "1" if name == e["home_team"] else "2" if name == e["away_team"] else "X"
                    con.execute("INSERT OR REPLACE INTO prices VALUES (?,?,?,?,?,?,?)", (
                        e["id"], b["key"], m["key"], name, o.get("point", 0) or 0, o["price"],
                        now.isoformat()))
                if m["key"] == "h2h":  # behåll den gamla tabellen för 1X2 (modellen läser den)
                    p = {o["name"]: o["price"] for o in m["outcomes"]}
                    con.execute("INSERT OR REPLACE INTO odds VALUES (?,?,?,?,?,?,?,?,?)", (
                        e["id"], e["commence_time"], canon(e["home_team"]), canon(e["away_team"]),
                        b["key"], p.get(e["home_team"]), p.get("Draw"), p.get(e["away_team"]),
                        b["last_update"]))


def main():
    key = os.environ.get("ODDS_API_KEY")
    if not key:
        print("ODDS_API_KEY saknas, hoppar över odds")
        return
    now = datetime.now(timezone.utc)
    con = sqlite3.connect(DB)
    setup(con)
    left = None
    for comp, sport in SPORTS.items():
        events, left, _ = get(f"{API}{sport}/events?apiKey={key}")
        soon = [e for e in events if now - timedelta(minutes=5) <=
                datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00")) <= now + timedelta(
                    hours=LEAGUE_WINDOW_H if comp in LEAGUE_COUNTRY else WINDOW_H)]
        print(f"{comp}: {len(events)} kommande matcher, {len(soon)} inom {WINDOW_H} h")
        # spara matchlistan (gratis) så att sidan visar kommande matcher även innan oddsen hämtats
        store(con, comp, [e for e in events if datetime.fromisoformat(
            e["commence_time"].replace("Z", "+00:00")) <= now + timedelta(days=3)], now)
        if not soon:
            continue
        last = con.execute("SELECT MAX(p.fetched) FROM prices p JOIN events e USING (event_id) "
                           "WHERE e.comp=? AND p.bookmaker='atg_se'", (comp,)).fetchone()[0]
        if last and datetime.fromisoformat(last) > now - timedelta(hours=3) and os.environ.get(
                "GITHUB_EVENT_NAME") == "schedule":
            print(f"  odds hämtade {last[11:16]} UTC, hoppar över (extra schemalagd körning)")
            continue
        if comp in LEAGUE_COUNTRY and left is not None and int(float(left)) < MIN_CREDITS_LEAGUES:
            print(f"  hoppar över ({left} krediter kvar)")
            continue
        try:
            data, left, cost = get(f"{API}{sport}/odds?bookmakers={BOOKS}&markets=h2h,totals"
                                   f"&oddsFormat=decimal&includeLinks=true&apiKey={key}")
        except urllib.error.HTTPError as err:
            print(f"  h2h+totals gick inte ({err.code}), hämtar bara 1X2")
            data, left, cost = get(f"{API}{sport}/odds?bookmakers={BOOKS}&markets=h2h"
                                   f"&oddsFormat=decimal&includeLinks=true&apiKey={key}")
        store(con, comp, data, now)
        print(f"  odds för {len(data)} matcher (kostade {cost})")
        if comp in BTTS_COMPS:
            for e in soon:
                ko = datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))
                if ko > now + timedelta(hours=BTTS_H):
                    continue
                try:
                    ev, left, cost = get(f"{API}{sport}/events/{e['id']}/odds?bookmakers={BOOKS}"
                                         f"&markets=btts&oddsFormat=decimal&includeLinks=true&apiKey={key}")
                    store(con, comp, [ev], now)
                    print(f"  btts {e['home_team']}-{e['away_team']} (kostade {cost})")
                except urllib.error.HTTPError as err:
                    print(f"  btts {e['home_team']}: {err.code}")
    con.commit()
    print("Krediter kvar:", left)


if __name__ == "__main__":
    main()
