"""Gemensamma lagnamn. Kanoniskt namn = namnet i football-data.co.uk:s ligafiler,
så att CL-matcher och ligamatcher kan kopplas ihop. Lag från ligor som inte
finns där (t.ex. Tjeckien, Kroatien, Ukraina) behåller sitt eget namn."""

ALIASES = {
    "FC Red Bull Salzburg": "Salzburg", "RB Salzburg": "Salzburg",
    "SK Sturm Graz": "Sturm Graz",
    "Qarabağ Ağdam FK": "Karabakh Agdam",
    "Club Brugge KV": "Club Brugge", "Royal Antwerp FC": "Antwerp",
    "Royale Union Saint-Gilloise": "St. Gilloise",
    "Dinamo Zagreb": "Dinamo Zagreb", "GNK Dinamo Zagreb": "Dinamo Zagreb",
    "Paphos FC": "Paphos",
    "AC Sparta Praha": "Sparta Praha", "SK Slavia Praha": "Slavia Praha",
    "Viktoria Plzeň": "Plzen",
    "FC København": "FC Copenhagen",
    "Arsenal FC": "Arsenal", "Aston Villa FC": "Aston Villa", "Chelsea FC": "Chelsea",
    "Liverpool FC": "Liverpool", "Manchester City": "Man City", "Manchester City FC": "Man City",
    "Manchester United": "Man United", "Manchester United FC": "Man United",
    "Newcastle United FC": "Newcastle", "Tottenham Hotspur": "Tottenham",
    "Tottenham Hotspur FC": "Tottenham",
    "Athletic Club": "Ath Bilbao", "Atlético Madrid": "Ath Madrid",
    "Club Atlético de Madrid": "Ath Madrid", "FC Barcelona": "Barcelona",
    "Girona FC": "Girona", "Real Madrid CF": "Real Madrid",
    "Real Sociedad de Fútbol": "Sociedad", "Sevilla FC": "Sevilla", "Villarreal CF": "Villarreal",
    "Lille OSC": "Lille", "Olympique Marseille": "Marseille", "Olympique de Marseille": "Marseille",
    "Paris Saint-Germain": "Paris SG", "Paris Saint-Germain FC": "Paris SG",
    "Racing Club de Lens": "Lens", "Stade Brestois 29": "Brest",
    "1. FC Union Berlin": "Union Berlin", "Bayer 04 Leverkusen": "Leverkusen",
    "Bayer Leverkusen": "Leverkusen", "Bayern München": "Bayern Munich",
    "FC Bayern München": "Bayern Munich", "Borussia Dortmund": "Dortmund",
    "Eintracht Frankfurt": "Ein Frankfurt", "VfB Stuttgart": "Stuttgart", "VfL Wolfsburg": "Wolfsburg",
    "PAE Olympiakos SFP": "Olympiakos", "Maccabi Haifa": "Maccabi Haifa",
    "AC Milan": "Milan", "Atalanta BC": "Atalanta", "Bologna FC 1909": "Bologna",
    "FC Internazionale Milano": "Inter", "Juventus FC": "Juventus",
    "SS Lazio": "Lazio", "SSC Napoli": "Napoli",
    "FK Kairat": "Kairat", "AS Monaco FC": "Monaco", "FC Sheriff": "Sheriff Tiraspol",
    "AFC Ajax": "Ajax", "PSV": "PSV Eindhoven", "Feyenoord Rotterdam": "Feyenoord",
    "FK Bodø/Glimt": "Bodo/Glimt",
    "FC Porto": "Porto", "SL Benfica": "Benfica", "Sport Lisboa e Benfica": "Benfica",
    "Sporting CP": "Sp Lisbon", "Sporting Clube de Portugal": "Sp Lisbon",
    "Sporting Clube de Braga": "Sp Braga",
    "Zenit St. Petersburg": "Zenit", "Celtic FC": "Celtic", "Rangers FC": "Rangers",
    "FK Crvena Zvezda": "Crvena Zvezda", "BSC Young Boys": "Young Boys",
    "ŠK Slovan Bratislava": "Slovan Bratislava", "Malmö FF": "Malmo FF",
    "Beşiktaş": "Besiktas", "Galatasaray SK": "Galatasaray",
    "Dinamo Kiev": "Dynamo Kyiv", "FK Shakhtar Donetsk": "Shakhtar",
    "Shakhtar Donetsk": "Shakhtar",
    # Namn från The Odds API
    "AEK Athens": "AEK", "AS Roma": "Roma", "Bodø/Glimt": "Bodo/Glimt",
    "Inter Milan": "Inter", "Paris Saint Germain": "Paris SG", "RC Lens": "Lens",
    "Real Betis": "Betis", "Sporting Lisbon": "Sp Lisbon",
}


def canon(name):
    return ALIASES.get(name, name)


# ---- Automatisk koppling för Europa League / Conference League-lag ----
import difflib  # noqa: E402
import unicodedata  # noqa: E402

COUNTRY_LEAGUE = {
    "ENG": "E0", "ESP": "SP1", "GER": "D1", "ITA": "I1", "FRA": "F1", "NED": "N1",
    "POR": "P1", "BEL": "B1", "TUR": "T1", "SCO": "SC0", "GRE": "G1", "AUT": "AUT",
    "DEN": "DNK", "NOR": "NOR", "SUI": "SWZ", "SWE": "SWE", "POL": "POL", "ROU": "ROU",
    "RUS": "RUS",
}
_STOP = {"fc", "cf", "sc", "sk", "ac", "as", "afc", "bk", "if", "ff", "fk", "sv", "vfl", "vfb",
         "rc", "sd", "ud", "cd", "rcd", "ssc", "ss", "us", "ogc", "kaa", "krc", "kv", "rsc",
         "club", "de", "real", "1.", "1909", "1899", "1846", "04", "29", "05", "1907"}
_MANUAL = {  # där fuzzy-matchningen inte räcker
    "Fenerbahçe SK": "Fenerbahce", "İstanbul Başakşehir FK": "Buyuksehyr",
    "Real Betis Balompié": "Betis", "Olympique Lyonnais": "Lyon", "OGC Nice": "Nice",
    "Stade Rennais FC 1901": "Rennes", "AS Roma": "Roma", "ACF Fiorentina": "Fiorentina",
    "SS Lazio": "Lazio", "West Ham United FC": "West Ham", "Wolverhampton Wanderers FC": "Wolves",
    "Brighton & Hove Albion FC": "Brighton", "Nottingham Forest FC": "Nott'm Forest",
    "Rapid Wien": "SK Rapid", "SK Rapid Wien": "SK Rapid", "FK Austria Wien": "Austria Vienna",
    "FC Midtjylland": "Midtjylland", "Royal Sporting Club Anderlecht": "Anderlecht",
    "RSC Anderlecht": "Anderlecht", "KAA Gent": "Gent", "KRC Genk": "Genk",
    "AZ Alkmaar": "AZ Alkmaar", "FC Twente": "Twente", "Hearts": "Hearts",
    "Heart of Midlothian FC": "Hearts", "Hibernian FC": "Hibernian", "Aberdeen FC": "Aberdeen",
    "Panathinaikos FC": "Panathinaikos", "PAOK FC": "PAOK", "AEK Athens FC": "AEK",
    "AEK Athen": "AEK", "Rosenborg BK": "Rosenborg", "Molde FK": "Molde",
    "Djurgårdens IF": "Djurgarden", "IF Elfsborg": "Elfsborg", "BK Häcken": "Hacken",
    "Hammarby IF": "Hammarby", "AIK": "AIK", "Legia Warszawa": "Legia",
    "FCSB": "FCSB", "FC Basel 1893": "Basel", "Servette FC": "Servette",
    "Sporting Braga": "Sp Braga", "SC Braga": "Sp Braga", "Stade Rennais": "Rennes",
    "Union Saint-Gilloise": "St. Gilloise", "West Ham United": "West Ham",
    "İstanbul Başakşehir": "Buyuksehyr", "Cercle Brugge": "Cercle Brugge",
    "Cercle Brugge KSV": "Cercle Brugge", "Lazio Roma": "Lazio", "Bor. Mönchengladbach": "M'gladbach", "CSKA Moskva": "CSKA Moscow",
}


def _norm(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return " ".join(w for w in s.replace("-", " ").split() if w not in _STOP)


def auto_canon(name, country, teams_by_league):
    """Returnerar namnet i ligadatan om laget hittas där, annars canon(name)."""
    if name in ALIASES:
        return ALIASES[name]
    if name in _MANUAL:
        return _MANUAL[name]
    lg = COUNTRY_LEAGUE.get(country)
    cands = teams_by_league.get(lg, [])
    if not cands:
        return name
    n = _norm(name)
    normed = {_norm(c): c for c in cands}
    if n in normed:
        return normed[n]
    for k, c in normed.items():  # ett ord som matchar exakt (t.ex. "lazio")
        if k and (k == n or k in n.split() or n in k.split()):
            return c
    m = difflib.get_close_matches(n, list(normed), n=1, cutoff=0.75)
    return normed[m[0]] if m else name
