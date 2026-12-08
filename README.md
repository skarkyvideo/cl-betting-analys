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
   - Träningsdata från 2011/12 (≈81 000 ligamatcher, 1 900 CL- och 1 400 EL/ECL-matcher).
     Inställningarna väljs nu på 11 säsonger i stället för 2, vilket ger stabilare
     parametrar. Testresultatet blev ungefär detsamma (0,897).
   - xG från Understat testades men sajten blockerar automatisk hämtning, så det används inte.
   - Mot marknaden (`src/value_backtest.py`, ~5 000 ligamatcher med odds): modellen är
     fortfarande något sämre än Pinnacle, och modellens värdespel gav förlust.
   - Modellen värderar lag som dominerar svagare ligor (Porto, Sporting, Brugge, PSV)
     högre än marknaden gör. Det är där den oftast "hittar värde", så de spelen är riskabla.
3. **Värdefilter**: ett spel föreslås när ATG betalar minst 2 % mer än Pinnacles rättvisa odds (`src/predict.py`). Modellens % visas bredvid. *Klart*
   - Turneringar: Champions League, Europa League, Conference League.
   - Spelformer: 1X2, över/under mål, båda lagen gör mål (bara CL, kostar 1 kredit per match).
   - Stark signal: minst 5 % och modellen håller med. Svag: minst 2 %.
   - Insats: kvarts-Kelly, halverad vid svag signal, max 3 % av spelkassan.
   - Varje förslag loggas med första oddset och slutoddset före avspark, och rättas mot resultatet.
   - Slack-notis vid ny stark signal (hemlighet `SLACK_WEBHOOK_URL`).
   - Odds hämtas bara för turneringar med matcher inom 30 h (listan med matcher är gratis).
4. **Webbsida**: `site/index.html` byggs om vid varje datakörning och publiceras på https://skarkyvideo.github.io/cl-betting-analys/ (GitHub Pages). *Klart*

## Kör
```
python src/build_db.py      # CL-resultat -> data/cl.sqlite
python src/fetch_leagues.py # ligaresultat + odds (football-data.co.uk)
```
Datan uppdateras även automatiskt varje dag av GitHub Actions (`.github/workflows/update-data.yml`).

Resultat räknas efter 90 minuter (det som gäller för 1X2-spel), även när matchen gick till förlängning.

Spela ansvarsfullt. Modellen ger sannolikheter, inga garantier.
