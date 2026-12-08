# CL-betting-analys

Analyserar Champions League-matcher, räknar ut chans i % för 1/X/2 och föreslår
bara spel där modellen ser värde jämfört med Bethards odds.

## Plan
1. **Databas**: CL-resultat för de 5 senaste säsongerna (openfootball) + ligaresultat och odds för lagstyrka (football-data.co.uk) + kommande CL-matcher med odds från ATG och Pinnacle (The Odds API). *Klart*
2. **Modell**: 1/X/2 i %, testad på gamla säsonger. *Klart, version 3*
   - Elo-styrka från liga-, CL-, Europa League- och Conference League-matcher
     (`src/model.py`). Lär sig också av Pinnacles ligaodds, andel skott på mål och
     hemmafördel per liga.
   - Målmodell: varje lag har en målnivå; Elo-skillnad + målnivå ger förväntade mål,
     och en Poisson-modell ger 1/X/2.
   - Test på 378 CL-matcher 2024/25–2025/26 som modellen inte sett (`src/backtest.py`),
     log loss (lägre = bättre): v1 0,926 → v2 0,913 → v3 0,895. Bara historiska snitt: 1,013.
   - Mot marknaden (`src/value_backtest.py`, ~5 000 ligamatcher med odds): modellen är
     fortfarande något sämre än Pinnacle, och modellens värdespel gav förlust.
   - Modellen värderar lag som dominerar svagare ligor (Porto, Sporting, Brugge, PSV)
     högre än marknaden gör. Det är där den oftast "hittar värde", så de spelen är riskabla.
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
