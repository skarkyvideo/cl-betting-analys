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
from teams import canon  # noqa: E402

SEASONS = ["2021-22", "2022-23", "2023-24", "2024-25", "2025-26", "2026-27"]
URL = "https://raw.githubusercontent.com/openfootball/champions-league/master/{}/cl.txt"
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
CREATE TABLE IF NOT EXISTS elo (
  club TEXT, country TEXT, elo REAL, valid_from TEXT, valid_to TEXT,
  PRIMARY KEY (club, valid_from)
);
"""


def fetch(season):
    try:
        with urllib.request.urlopen(URL.format(season), timeout=30) as r:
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
    for s in SEASONS:
        text = fetch(s)
        if not text:
            continue
        rows = parse(text, s)
        for m in rows:
            con.execute(
                "INSERT OR REPLACE INTO matches VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (m["season"], m["date"], m["stage"], canon(m["home"]), canon(m["away"]),
                 m["home_country"], m["away_country"], m["home_goals"], m["away_goals"],
                 result(m["home_goals"], m["away_goals"]), "openfootball"))
        print(f"  {s}: {len(rows)} matcher")
    con.commit()
    print(con.execute("SELECT result, COUNT(*) FROM matches GROUP BY result").fetchall())


if __name__ == "__main__":
    main()
