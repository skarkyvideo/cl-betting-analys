# CL-betting-analys

Analyserar Champions League-matcher, räknar ut chans i % för 1/X/2 och föreslår
bara spel där modellen ser värde jämfört med Bethards odds.

## Plan
1. **Databas**: CL-resultat för de 5 senaste säsongerna (openfootball) + ligaresultat och odds för lagstyrka (football-data.co.uk). *Pågår*
2. **Modell**: 1/X/2 i %, testad på gamla säsonger.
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
