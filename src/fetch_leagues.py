"""Hämtar ligaresultat (med odds) från football-data.co.uk (gratis CSV).

Ligamatcherna används för att räkna lagstyrka (Elo), eftersom ett lag bara spelar
ett fåtal CL-matcher per säsong. Oddsen (snitt av bolag + Pinnacle) används
senare för att testa modellen mot marknaden.
Kör: python src/fetch_leagues.py   (kräver nätåtkomst till football-data.co.uk)
"""
import csv
import io
import os
import sqlite3
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402

BASE = "https://www.football-data.co.uk/"
SEASONS = [f"{y % 100:02d}{(y + 1) % 100:02d}" for y in range(2011, 2027)]
# Huvudligor (en fil per säsong)
MAIN = ["E0", "SP1", "D1", "I1", "F1", "N1", "P1", "B1", "T1", "SC0", "G1"]
# Övriga ligor (en fil med alla säsonger)
EXTRA = ["AUT", "DNK", "NOR", "SWZ", "SWE", "POL", "ROU", "RUS"]


def get(url):
    for i in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "cl-betting-analys"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8-sig", errors="replace")
        except Exception as e:
            print(f"  {url}: försök {i + 1} ({e})")
            time.sleep(3)
    return None


def to_iso(d):
    dd, mm, yy = d.strip().split("/")
    return f"{2000 + int(yy) if len(yy) == 2 else int(yy)}-{int(mm):02d}-{int(dd):02d}"


def f(row, *keys):
    for k in keys:
        v = (row.get(k) or "").strip()
        if v:
            try:
                return float(v)
            except ValueError:
                pass
    return None


def main():
    con = sqlite3.connect(DB)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS league_matches (
      league TEXT, date TEXT, home TEXT, away TEXT,
      home_goals INTEGER, away_goals INTEGER,
      odds_h REAL, odds_d REAL, odds_a REAL,       -- snitt av bolagen
      pin_h REAL, pin_d REAL, pin_a REAL,          -- Pinnacle (skarpaste oddsen)
      PRIMARY KEY (date, home, away));
    """)
    cols = {r[1] for r in con.execute("PRAGMA table_info(league_matches)")}
    for c in ("home_sot", "away_sot"):  # skott på mål (finns för huvudligorna)
        if c not in cols:
            con.execute(f"ALTER TABLE league_matches ADD COLUMN {c} INTEGER")
    rows = []
    for lg in MAIN:
        for s in SEASONS:
            text = get(f"{BASE}mmz4281/{s}/{lg}.csv")
            if text:
                rows += [(lg, r) for r in csv.DictReader(io.StringIO(text))]
    for lg in EXTRA:
        text = get(f"{BASE}new/{lg}.csv")
        if text:
            rows += [(lg, r) for r in csv.DictReader(io.StringIO(text))]
    n = 0
    for lg, r in rows:
        try:
            d = to_iso(r["Date"])
        except Exception:
            continue
        if d < "2011-07-01":
            continue
        home = (r.get("HomeTeam") or r.get("Home") or "").strip()
        away = (r.get("AwayTeam") or r.get("Away") or "").strip()
        hg, ag = f(r, "FTHG", "HG"), f(r, "FTAG", "AG")
        if not home or hg is None:
            continue
        hst, ast = f(r, "HST"), f(r, "AST")
        con.execute("INSERT OR REPLACE INTO league_matches VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            lg, d, home, away, int(hg), int(ag),
            f(r, "AvgH", "BbAvH"), f(r, "AvgD", "BbAvD"), f(r, "AvgA", "BbAvA"),
            f(r, "PSH", "PH", "PSCH"), f(r, "PSD", "PD", "PSCD"), f(r, "PSA", "PA", "PSCA"),
            int(hst) if hst is not None else None, int(ast) if ast is not None else None))
        n += 1
    con.commit()
    print(f"{n} ligamatcher sparade")
    print(con.execute("SELECT league, COUNT(*), MIN(date), MAX(date) FROM league_matches "
                      "GROUP BY league").fetchall())


if __name__ == "__main__":
    main()
