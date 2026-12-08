"""Hämtar xG (förväntade mål) per match från Understat för de största ligorna.

xG mäter hur bra chanser lagen skapade, vilket säger mer om lagens styrka än
själva resultatet. Finns för England, Spanien, Tyskland, Italien, Frankrike, Ryssland.
Kör: python src/fetch_xg.py
"""
import codecs
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB, teams_by_league  # noqa: E402
from teams import auto_canon  # noqa: E402

LEAGUES = {"EPL": "ENG", "La_liga": "ESP", "Bundesliga": "GER", "Serie_A": "ITA",
           "Ligue_1": "FRA", "RFPL": "RUS"}
HDR = {"User-Agent": "Mozilla/5.0 (cl-betting-analys)", "X-Requested-With": "XMLHttpRequest"}


def get(url):
    req = urllib.request.Request(url, headers=HDR)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8")


def season_matches(league, year):
    """Prova Understats JSON-anrop först, annars den inbäddade datan på ligasidan."""
    try:
        data = json.loads(get(f"https://understat.com/getLeagueData/{league}/{year}"))
        return data["dates"]
    except Exception as e:
        print(f"  getLeagueData {league} {year}: {e}")
    html = get(f"https://understat.com/league/{league}/{year}")
    m = re.search(r"datesData\s*=\s*JSON\.parse\('(.*?)'\)", html)
    if not m:
        raise RuntimeError("hittade ingen match-data på sidan")
    return json.loads(codecs.decode(m.group(1), "unicode_escape"))


def main():
    con = sqlite3.connect(DB)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS xg (
      date TEXT, home TEXT, away TEXT, home_xg REAL, away_xg REAL,
      PRIMARY KEY (date, home, away));
    """)
    by_league = teams_by_league(con)
    n = 0
    unmatched = set()
    for lg, country in LEAGUES.items():
        for year in range(2014, 2027):
            try:
                ms = season_matches(lg, year)
            except Exception as e:
                print(f"  {lg} {year}: hoppar över ({e})")
                continue
            for m in ms:
                if not m.get("isResult"):
                    continue
                h = auto_canon(m["h"]["title"], country, by_league)
                a = auto_canon(m["a"]["title"], country, by_league)
                for orig, new in ((m["h"]["title"], h), (m["a"]["title"], a)):
                    if orig == new:
                        unmatched.add(f"{orig} ({country})")
                con.execute("INSERT OR REPLACE INTO xg VALUES (?,?,?,?,?)", (
                    m["datetime"][:10], h, a, float(m["xG"]["h"]), float(m["xG"]["a"])))
                n += 1
            time.sleep(1)
    con.commit()
    print(f"{n} matcher med xG")
    if unmatched:
        print("Namn som kanske inte kopplats:", ", ".join(sorted(unmatched)))


if __name__ == "__main__":
    main()
