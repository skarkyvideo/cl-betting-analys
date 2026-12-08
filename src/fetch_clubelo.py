"""Hämtar Elo-historik från ClubElo (gratis, inget konto) för alla lag i databasen,
plus ClubElos lista med kommande matcher.

ClubElo räknar in alla matcher (hemmaliga + Europa), så den väger upp att ett lag
bara spelar ett fåtal CL-matcher per säsong.
Kör: python src/fetch_clubelo.py   (kräver nätåtkomst till api.clubelo.com)
"""
import csv
import io
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from build_db import DB  # noqa: E402

API = "http://api.clubelo.com/"
SINCE = "2021-01-01"


def get_csv(path, tries=4):
    url = API + urllib.parse.quote(path)
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return list(csv.DictReader(io.StringIO(r.read().decode("utf-8"))))
        except Exception as e:
            print(f"  {url}: försök {i + 1} misslyckades ({e})")
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"Kunde inte hämta {url}")


def main():
    con = sqlite3.connect(DB)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS clubelo_fixtures (
      date TEXT, country TEXT, home TEXT, away TEXT,
      p_home REAL, p_draw REAL, p_away REAL,
      PRIMARY KEY (date, home, away));
    """)
    clubs = sorted({r[0] for r in con.execute(
        "SELECT home FROM matches UNION SELECT away FROM matches")})
    missing = []
    for club in clubs:
        rows = get_csv(club.replace(" ", "").replace("/", ""))
        rows = [r for r in rows if r.get("To", "") >= SINCE and r.get("Elo")]
        if not rows:
            missing.append(club)
            continue
        con.executemany("INSERT OR REPLACE INTO elo VALUES (?,?,?,?,?)",
                        [(club, r["Country"], float(r["Elo"]), r["From"], r["To"]) for r in rows])
        time.sleep(0.3)
    con.commit()
    print(f"Elo hämtad för {len(clubs) - len(missing)} av {len(clubs)} lag")
    if missing:
        print("SAKNAS hos ClubElo (rätta namnet i src/teams.py):", ", ".join(missing))

    # Kommande matcher. ClubElo ger sannolikheter per målskillnad (GD=n),
    # som vi summerar till 1/X/2. Används som jämförelse till vår egen modell.
    fx = get_csv("Fixtures")
    n = 0
    for r in fx:
        ph = sum(float(v) for k, v in r.items() if k.startswith("GD=") and int(k[3:]) > 0 or k == "GD>5")
        pa = sum(float(v) for k, v in r.items() if k.startswith("GD=") and int(k[3:]) < 0 or k == "GD<-5")
        pd = float(r.get("GD=0", 0) or 0)
        con.execute("INSERT OR REPLACE INTO clubelo_fixtures VALUES (?,?,?,?,?,?,?)",
                    (r["Date"], r["Country"], r["Home"], r["Away"], ph, pd, pa))
        n += 1
    con.commit()
    print(f"{n} kommande matcher från ClubElo; länder: "
          f"{sorted({r['Country'] for r in fx})}")


if __name__ == "__main__":
    main()
