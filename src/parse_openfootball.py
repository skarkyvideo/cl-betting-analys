"""Läser openfootball:s cl.txt-filer och ger en lista med matcher.

Resultatet i 1X2-mening är ställningen efter 90 minuter, så för matcher
som gick till förlängning/straffar används första ställningen inom parentes.
"""
import re
import sys
from datetime import date

MONTHS = {m: i for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1)}

DATE_RE = re.compile(r"^\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\w{3}) (\d{1,2})(?: (\d{4}))?\s*$")
MATCH_RE = re.compile(
    r"^\s+(?:\d{2}:\d{2}\s+)?(?P<home>.+?) \((?P<hc>[A-Z]{3})\)\s+v\s+"
    r"(?P<away>.+?) \((?P<ac>[A-Z]{3})\)\s+(?P<rest>.*)$")
SCORE_RE = re.compile(r"(\d+)-(\d+)")


def parse(text, season):
    start_year = int(season[:4])
    stage = None
    cur = None
    out = []
    for line in text.splitlines():
        if line.startswith("▪"):
            stage = line[1:].strip()
            continue
        m = DATE_RE.match(line)
        if m:
            mon = MONTHS[m.group(1)]
            year = int(m.group(3)) if m.group(3) else (start_year if mon >= 7 else start_year + 1)
            cur = date(year, mon, int(m.group(2)))
            continue
        m = MATCH_RE.match(line)
        if not m or cur is None:
            continue
        rest = m.group("rest").strip()
        scores = SCORE_RE.findall(rest)
        if not scores:
            hg = ag = None  # ej spelad
        elif "a.e.t." in rest or "pen." in rest:
            paren = rest[rest.index("("):]
            hg, ag = map(int, SCORE_RE.search(paren).groups())
        else:
            hg, ag = map(int, scores[0])
        out.append(dict(season=season, date=cur.isoformat(), stage=stage,
                        home=m.group("home").strip(), home_country=m.group("hc"),
                        away=m.group("away").strip(), away_country=m.group("ac"),
                        home_goals=hg, away_goals=ag))
    return out


if __name__ == "__main__":
    import json
    path, season = sys.argv[1], sys.argv[2]
    with open(path, encoding="utf-8") as f:
        print(json.dumps(parse(f.read(), season), ensure_ascii=False, indent=1))
