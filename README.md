# CL-betting-analys

Analyserar Champions League-matcher, räknar ut chans i % för 1/X/2 och föreslår
bara spel där modellen ser värde jämfört med Bethards odds.

## Plan
1. **Databas**: CL-resultat för de 5 senaste säsongerna (openfootball) + ligaresultat och odds för lagstyrka (football-data.co.uk) + kommande CL-matcher med odds från ATG och Pinnacle (The Odds API). *Klart*
2. **Modell**: 1/X/2 i %, testad på gamla säsonger. *Klart, version 2*
   - Elo-styrka från liga- och CL-matcher (`src/model.py`). Lär sig också av
     Pinnacles ligaodds, andel skott på mål och hemmafördel per liga.
   - Test på 378 CL-matcher 2024/25–2025/26 som modellen inte sett (`src/backtest.py`):
     log loss 0,913 (version 1: 0,926, bara hemmalag: 1,013).
   - Mot marknaden (`src/value_backtest.py`, ~5 000 ligamatcher med odds): modellen
     0,967 mot Pinnacle 0,959. Värdespel enligt modellen gav fortfarande förlust
     (-6 till -13 %), så modellen slår inte marknaden på egen hand.
3. **Odds och värdefilter**: visa bara spel där modellens % är tydligt högre än oddsens.
4. **Webbsida**: kommande matcher med %, odds och rekommendation.

## Kör
```
python src/build_db.py      # CL-resultat -> data/cl.sqlite
python src/fetch_leagues.py # ligaresultat + odds (football-data.co.uk)
```
Datan uppdateras även automatiskt varje dag av GitHub Actions (`.github/workflows/update-data.yml`).

Resultat räknas efter 90 minuter (det som gäller för 1X2-spel), även när matchen gick till förlängning.

Spela ansvarsfullt. Modellen ger sannolikheter, inga garantier.
