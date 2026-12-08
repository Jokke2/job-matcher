# Jobbsøk

Finner relevante stillinger automatisk, scorer dem mot CV-en din, trekker ut
nøkkelordene arbeidsgiveren bruker, og skriver en rapport du (eller en agent)
kan skrive søknader ut fra.

**Alt kjører lokalt og gratis.** Ingen betalte API-er, ingen abonnement, ingen
kvoter som kan gå tomme. Semantisk matching bruker en embedding-modell som
kjører på din egen maskin.

## Kom i gang

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
```

Første kjøring går gjennom hele NAVs stillingsfeed for å bygge opp basen. Det
tar rundt 20 minutter og skjer bare én gang:

```bash
.venv/Scripts/python.exe -m jobsearch.oppdater
```

Deretter tar en oppdatering rundt 12 sekunder.

## Daglig bruk

Dobbeltklikk **`Start jobbsøk.bat`**. Den henter nye stillinger, scorer dem, og
åpner appen i nettleseren. La vinduet stå åpent mens du bruker appen — lukker du
det, stopper serveren.

**`Bare oppdater.bat`** henter og scorer uten å åpne appen. Nyttig hvis appen
allerede kjører i et annet vindu; da oppdaterer du bare nettleseren etterpå.

Appen ligger på **http://localhost:8000**. Stillingene er delt i
sommerjobb/internship, deltid og heltid, med filtre på fagfelt og søknadsfrist,
fritekstsøk, og knapper for å markere noe som interessant, søkt eller forkastet.
Det du markerer som søkt eller forkastet forsvinner fra neste rapport.

Øverst velger du mellom to visninger:

- **Anbefalt** — det systemet mener passer godt. Dette er også det eneste som
  havner i markdownrapporten til Cowork.
- **Utforsk mer** — tar med treff med lavere sikkerhet, merket
  «lavere treffsikkerhet», så du kan bla selv. Mer å se på, mer støy.

Begge nivåene scores i samme kjøring, så du bytter uten å kjøre noe på nytt.
Tersklene for hvert nivå står under `visning` og `utforsk` i
[`preferanser.yaml`](profil/preferanser.yaml).

Vil du heller kjøre det for hånd:

```bash
.venv/Scripts/python.exe -m jobsearch.oppdater   # hent og scor
.venv/Scripts/python.exe -m jobsearch.web        # start appen
```

### Automatisk kjøring (valgfritt, senere)

```bash
powershell -ExecutionPolicy Bypass -File .\sett-opp-planlagt-kjoring.ps1
```

Setter opp kjøring kl. 06:00 og 10 minutter etter pålogging. Trengs ikke —
`Start jobbsøk.bat` oppdaterer uansett hver gang du åpner appen.

## Bedriftenes egne karrieresider

Mange selskaper — særlig internasjonale — lyser ikke ut på NAV. De bruker et
rekrutteringsverktøy med et åpent JSON-API, og [`profil/bedrifter.yaml`](profil/bedrifter.yaml)
styrer hvilke som følges. Systemene som støttes er Teamtailor, Ashby og
Greenhouse, som til sammen dekker en stor del av norske teknologiselskaper.

```bash
# Sjekk at en bedrift finnes før du legger den inn
.venv/Scripts/python.exe -m jobsearch.sources.ats --test teamtailor sixrobotics

# Hent fra alle bedriftene i lista (skjer også i den daglige kjøringen)
.venv/Scripts/python.exe -m jobsearch.sources.ats
```

## Sånn virker det

```
NAVs stillingsfeed  ──►  sync_feed.py  ─┐   aktive annonser i hele Norge
Karrieresider (ATS) ──►  sources/ats.py ┤
                                        ▼
                                   enrich.py    full annonsetekst for ditt område
                                        │
                                        ▼
                                  matching.py   scorer på fire akser, uten LLM
                                  embedding.py  semantisk likhet, lokal modell
                                        │
                                        ▼
                                  rapport.py ──┬─► rapporter/<dato>/  (for Cowork)
                                               └─► treff-tabellen     (for webappen)
                                                        │
                                                        ▼
                                                    web.py  localhost:8000
```

### Hvorfor NAV-feeden

Den er dokumentert, gratis og laget for å konsumeres — den leverer over 5 000
annonser i sekundet uten rate limiting, og dekker det store flertallet av
norske utlysninger, også de som ligger på LinkedIn og Finn.

Arbeidsplassen har også et søke-API som frontenden bruker, men det svarer
`429 Too Many Requests` etter rundt ti kall og har lang utestenging. Det er
derfor bevisst ikke i bruk her.

LinkedIn skrapes ikke. De har ikke noe åpent jobb-API, skraping bryter
brukervilkårene, og innlogget skraping kan få kontoen din begrenset.

### Scoringen

Fire akser, alle synlige i rapporten så du kan se hvorfor en stilling fikk
scoren sin:

| Akse | Vekt | Hva den måler |
|---|---|---|
| Fagfelt | 0,40 | Vektede treff på fagord fra `preferanser.yaml`. Titteltreff teller dobbelt |
| Stillingstype | 0,22 | Om det er sommerjobb, internship eller deltid — det du prioriterer |
| Semantisk | 0,38 | Cosinuslikhet mellom profilteksten din og annonsen, lokal modell (konfigurerbar) |
| Straff | – | Trekk for ord du ikke vil ha |

Nøkkelordene per annonse hentes ut med TF-IDF mot alle andre annonser i basen,
så du får ordene som faktisk skiller *denne* stillingen fra mengden — ikke bare
de vanligste ordene.

## Justere treffene

Alt du normalt vil endre ligger i [`profil/preferanser.yaml`](profil/preferanser.yaml):
hvilke kommuner som teller, hvilke fagord som veier tungt, hva som ekskluderes,
hvor høyt en heltidsstilling må score, og hvilken embedding-modell som brukes. Endre og kjør på nytt —
ingen kode å røre.

Vektene mellom aksene ligger øverst i `src/jobsearch/rapport.py`.

## Kommandoer

```bash
# Full oppdatering (det Task Scheduler kjører)
.venv/Scripts/python.exe -m jobsearch.oppdater

# Bare ny rapport av det som allerede er hentet
.venv/Scripts/python.exe -m jobsearch.oppdater --hopp-synk

# Uten semantisk matching - raskere, litt dårligere rangering
.venv/Scripts/python.exe -m jobsearch.oppdater --uten-embedding
```

## Personopplysninger

CV-ene, `profil/profil.json`, databasen og alt du skriver i `soknader/` er
utelatt fra git via `.gitignore`. Sjekk den før du eventuelt pusher noe.
