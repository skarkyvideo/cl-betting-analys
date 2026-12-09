"""Engångskoll: vilka ligor har både ATG och Pinnacle i The Odds API, och hur ofta ger ATG värde?"""
import json, os, time, urllib.request
KEY = os.environ["ODDS_API_KEY"]
B = "https://api.the-odds-api.com/v4/sports"
CAND = ["soccer_uefa_champs_league", "soccer_netherlands_eredivisie", "soccer_austria_bundesliga", "soccer_switzerland_superleague",
        "soccer_denmark_superliga", "soccer_poland_ekstraklasa"]
def get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r), r.headers.get("x-requests-remaining")
sports, _ = get(f"{B}?apiKey={KEY}")
active = {s["key"] for s in sports if s["key"].startswith("soccer")}
print("Aktiva fotbollsligor:", len(active))
for k in CAND:
    time.sleep(3)
    if k not in active:
        print(f"{k}: inte aktiv just nu"); continue
    ev, _ = get(f"{B}/{k}/events?apiKey={KEY}")
    if not ev:
        print(f"{k}: inga matcher"); continue
    time.sleep(2)
    data, left = get(f"{B}/{k}/odds?apiKey={KEY}&regions=se,eu&markets=h2h&bookmakers=atg_se,pinnacle&oddsFormat=decimal")
    both, marg, sel, val = 0, [], 0, 0
    for e in data:
        bk = {b["key"]: {o["name"]: o["price"] for o in b["markets"][0]["outcomes"]} for b in e["bookmakers"] if b["markets"]}
        if "atg_se" in bk and "pinnacle" in bk and set(bk["atg_se"]) == set(bk["pinnacle"]):
            both += 1
            a, p = bk["atg_se"], bk["pinnacle"]
            marg.append(sum(1 / x for x in a.values()) - 1)
            s = sum(1 / x for x in p.values())
            for n in a:
                sel += 1
                val += (1 / p[n] / s) * a[n] - 1 >= 0.02
    m = f"{sum(marg) / len(marg) * 100:.1f}%" if marg else "-"
    print(f"{k}: matcher {len(ev)}, med ATG+Pinnacle {both}, ATG-marginal {m}, utfall med >=2% värde {val}/{sel}, krediter kvar {left}")
