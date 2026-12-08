"""Steg 1: bygger data/cl.sqlite med CL-matcher för de senaste säsongerna.

Källa: openfootball/champions-league (fri data, CC0).
Kör: python src/build_db.py
"""
import os
import sqlite3
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from parse_openfootball import parse  # noqa: E402
from teams import COUNTRY_LEAGUE, auto_canon, canon  # noqa: E402

FIRST_YEAR = 2011  # träningsdata från 2011/12; sidan och analysen fokuserar på de senaste säsongerna
SEASONS = [f"{y}-{(y + 1) % 100:02d}" for y in range(FIRST_YEAR, 2027)]
BASE = "https://raw.githubusercontent.com/openfootball/champions-league/master/{}/{}.txt"
URL = BASE.replace("{}/{}", "{}/cl")
EURO = {"el": "EL", "conf": "ECL"}  # Europa League, Conference League
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "cl.sqlite")

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
  season TEXT, date TEXT, stage TEXT,
  home TEXT, away TEXT, home_country TEXT, away_country TEXT,
  home_goals INTEGER, away_goals INTEGER,  -- efter 90 min, NULL = ej spelad
  result TEXT,                              -- '1', 'X', '2' eller NULL
  source TEXT,
  PRIMARY KEY (date, home, away)
);
CREATE TABLE IF NOT EXISTS euro_matches (
  comp TEXT, season TEXT, date TEXT, home TEXT, away TEXT,
  home_country TEXT, away_country TEXT, home_goals INTEGER, away_goals INTEGER,
  PRIMARY KEY (date, home, away)
);
"""


def teams_by_league(con):
    by_league = {}
    try:
        for t, lg in con.execute("SELECT DISTINCT home, league FROM league_matches"):
            by_league.setdefault(lg, []).append(t)
    except sqlite3.OperationalError:
        pass  # ligadatan är inte hämtad än
    return by_league


def fetch(season, comp="cl"):
    try:
        with urllib.request.urlopen(BASE.format(season, comp), timeout=30) as r:
            return r.read().decode("utf-8")
    except Exception as e:  # säsongen finns inte (än)
        print(f"  {season}: hoppar över ({e})")
        return None


def result(hg, ag):
    if hg is None:
        return None
    return "1" if hg > ag else "2" if ag > hg else "X"


def main():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    con.execute("DELETE FROM matches")
    by_league = teams_by_league(con)
    for s in SEASONS:
        text = fetch(s)
        if not text:
            continue
        rows = parse(text, s)
        for m in rows:
            con.execute(
                "INSERT OR REPLACE INTO matches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (m["season"], m["date"], m["stage"],
                 auto_canon(m["home"], m["home_country"], by_league),
                 auto_canon(m["away"], m["away_country"], by_league),
                 m["home_country"], m["away_country"], m["home_goals"], m["away_goals"],
                 result(m["home_goals"], m["away_goals"]), "openfootball"))
        print(f"  {s}: {len(rows)} matcher")
    con.commit()
    print(con.execute("SELECT result, COUNT(*) FROM matches GROUP BY result").fetchall())
    fetch_euro(con)


def fetch_euro(con):
    """Europa League och Conference League: fler matcher mellan ligor, så modellen
    lär sig bättre hur starka ligorna är mot varandra."""
    by_league = teams_by_league(con)
    unmatched = set()
    con.execute("DELETE FROM euro_matches")
    for s in SEASONS:
        for comp, code in EURO.items():
            text = fetch(s, comp)
            if not text:
                continue
            for m in parse(text, s):
                if m["home_goals"] is None:
                    continue
                h = auto_canon(m["home"], m["home_country"], by_league)
                a = auto_canon(m["away"], m["away_country"], by_league)
                for orig, new, c in ((m["home"], h, m["home_country"]), (m["away"], a, m["away_country"])):
                    if orig == new and new not in by_league.get(COUNTRY_LEAGUE.get(c), []) and c in ("ENG", "ESP", "GER", "ITA", "FRA", "NED", "POR", "BEL", "TUR"):
                        unmatched.add(f"{orig} ({c})")
                con.execute("INSERT OR REPLACE INTO euro_matches VALUES (?,?,?,?,?,?,?,?,?)",
                            (code, s, m["date"], h, a, m["home_country"], m["away_country"],
                             m["home_goals"], m["away_goals"]))
    con.commit()
    print("Europa/Conference:", con.execute("SELECT comp, COUNT(*) FROM euro_matches GROUP BY comp").fetchall())
    if unmatched:
        print("Ej kopplade till ligadata:", ", ".join(sorted(unmatched)))


if __name__ == "__main__":
    main()
