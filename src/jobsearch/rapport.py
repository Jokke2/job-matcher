"""Scorer aktive stillinger og skriver dagens rapport.

Rapporten er kontrakten mot Cowork: en OPPSUMMERING.md med oversikt, og en fil
per treff med YAML-frontmatter som bade du og en agent kan lese. Statusfeltet
lagres i basen, slik at stillinger du har handtert ikke dukker opp igjen.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

from . import matching as M
from .embedding import Embedder, cosinus

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "jobs.db"

STATUS_SCHEMA = """
CREATE TABLE IF NOT EXISTS soknad_status (
    uuid    TEXT PRIMARY KEY,
    status  TEXT NOT NULL DEFAULT 'ny',
    notat   TEXT,
    endret  TEXT
);

-- Scoringsresultatet lagres slik at webappen kan lese det uten aa regne paa nytt.
CREATE TABLE IF NOT EXISTS treff (
    uuid             TEXT PRIMARY KEY,
    dato             TEXT,
    tittel           TEXT,
    arbeidsgiver     TEXT,
    kommune          TEXT,
    frist            TEXT,
    dager_igjen      INTEGER,
    lenke            TEXT,
    sokelenke        TEXT,
    stillingsprosent TEXT,
    ansettelsesform  TEXT,
    yrke             TEXT,
    score            REAL,
    fag              REAL,
    type_score       REAL,
    semantisk        REAL,
    gruppe           TEXT,
    kategorier       TEXT,
    typeord          TEXT,
    buzzwords        TEXT,
    du_matcher       TEXT,
    du_mangler       TEXT,
    merknader        TEXT,
    sprak            TEXT,
    tekst            TEXT,
    niva             TEXT DEFAULT 'anbefalt'
);
CREATE INDEX IF NOT EXISTS idx_treff_gruppe ON treff(gruppe);
CREATE INDEX IF NOT EXISTS idx_treff_score ON treff(score);
CREATE INDEX IF NOT EXISTS idx_treff_niva ON treff(niva);
"""

# Hvilken av de tre gruppene et stikkord plasserer stillingen i. Rekkefolgen
# betyr noe: "sommerstudent" skal bli sommerjobb, ikke deltid.
GRUPPE_ORD = {
    "sommerjobb": ["sommerjobb", "sommerstudent", "internship", "praktikant",
                   "trainee", "graduate"],
    "deltid": ["deltid", "deltidsstilling", "studentstilling", "studentassistent",
               "gruppelærer", "læringsassistent", "forskningsassistent",
               "vitenskapelig assistent"],
}


def _gruppe(typeord: list[str]) -> str:
    lav = [t.lower() for t in typeord]
    for gruppe, ord_ in GRUPPE_ORD.items():
        if any(o in lav for o in ord_):
            return gruppe
    return "heltid"

# Vekting av de tre positive aksene. Summen skal vaere 1.0.
VEKT_FAG, VEKT_TYPE, VEKT_SEM = 0.40, 0.22, 0.38

# Den semantiske aksen kalibreres mot den faktiske cosinusfordelingen i dagens
# utvalg, ikke mot faste tall. Ulike modeller har helt ulike skalaer - e5-large
# ligger rundt 0.7-0.9, MiniLM rundt 0.02-0.57 - saa hardkodede grenser gjorde
# aksen stum ved modellbytte. Med persentiler maaler den i stedet hvor mye
# likere profilen din annonsen er enn en typisk annonse, uansett modell.
SEM_PERSENTIL_LAV, SEM_PERSENTIL_HOY = 0.50, 0.99


def _kalibrer(verdier: list[float]) -> tuple[float, float]:
    if not verdier:
        return 0.0, 1.0
    v = sorted(verdier)
    n = len(v)
    lav = v[min(n - 1, int(n * SEM_PERSENTIL_LAV))]
    hoy = v[min(n - 1, int(n * SEM_PERSENTIL_HOY))]
    return (lav, hoy) if hoy - lav > 1e-6 else (lav, lav + 1e-6)


def _sikkert_filnavn(s: str, maks: int = 40) -> str:
    ren = "".join(c if c.isalnum() or c in " -_" else "" for c in (s or ""))
    ren = "-".join(ren.split()).lower()
    for a, b in (("æ", "ae"), ("ø", "oe"), ("å", "aa")):
        ren = ren.replace(a, b)
    return ren[:maks].strip("-") or "ukjent"


def hent_kandidater(conn: sqlite3.Connection, prefs: dict) -> list[dict]:
    # Karrieresidene skriver sted fritt ("NORWAY (OSLO)", "FORNEBU"), ikke som
    # NAV-kommuner. Derfor delstrengsok, og ekstra_steder for steder som ikke
    # inneholder kommunenavnet.
    steder = [k.upper() for k in prefs["sted"]["kommuner"]]
    steder += [s.upper() for s in prefs["sted"].get("ekstra_steder") or []]
    viktige = prefs.get("viktige_arbeidsgivere") or []

    # Viktige arbeidsgivere slipper gjennom stedsfilteret. Kongsbergs
    # robotikkstillinger ligger i Horten og Kongsberg, utenfor kommunelista.
    unntak = " OR ".join(["UPPER(COALESCE(d.employer,'')) LIKE ?"] * len(viktige))
    sted_ledd = "(" + " OR ".join(["UPPER(COALESCE(d.municipal,'')) LIKE ?"] * len(steder))
    if unntak:
        sted_ledd += f" OR {unntak}"
    sted_ledd += ")"

    sql = f"""
        SELECT d.uuid, d.title, d.employer, d.description, d.published, d.expires,
               d.application_due, d.application_url, d.link, d.municipal, d.county,
               d.engagementtype, d.extent, d.sector, d.occupation_l1, d.occupation_l2,
               d.esco, COALESCE(s.status,'ny') AS soknad_status
        FROM ad_details d
        JOIN ads a ON a.uuid = d.uuid AND a.status = 'ACTIVE'
        LEFT JOIN soknad_status s ON s.uuid = d.uuid
        WHERE {sted_ledd}
          AND COALESCE(s.status,'ny') NOT IN ('soekt','forkastet')
          AND LENGTH(COALESCE(d.description,'')) > 200
    """
    param = [f"%{s}%" for s in steder] + [f"%{v.upper()}%" for v in viktige]
    cur = conn.execute(sql, param)
    kols = [c[0] for c in cur.description]
    return [dict(zip(kols, r)) for r in cur.fetchall()]


def score_alle(kandidater: list[dict], prefs: dict, profil: dict,
               bruk_embedding: bool = True) -> list[M.Treff]:
    matcher = M.Matcher(prefs, profil)
    idf = M.bygg_idf([k["description"] or "" for k in kandidater])
    viktige = prefs.get("viktige_arbeidsgivere") or []

    # Semantisk likhet mot profilteksten din. Hovedprofilen handler mest om
    # robotikk, saa en ren dataanalytiker-annonse ligner lite paa den selv om
    # du er godt kvalifisert. Ekstra fokusprofiler fra preferanser.yaml
    # sammenlignes ogsaa, og annonsen faar likheten til den profilen den
    # ligner mest paa.
    sem: dict[str, float] = {}
    if bruk_embedding and kandidater:
        emb_pref = prefs.get("embedding") or {}
        emb = Embedder(emb_pref.get("modell"))
        conn = sqlite3.connect(DB_PATH, timeout=60)
        conn.execute("PRAGMA busy_timeout=60000")
        profiltekster = [profil["profiltekst"]] + list(emb_pref.get("fokusprofiler") or [])
        profil_vecs = emb.embed(profiltekster, som="query")
        rader = [
            (k["uuid"], f"{k['title']}. {k['description'] or ''}") for k in kandidater
        ]
        vektorer = emb.embed_annonser(conn, rader)
        conn.close()
        for k in kandidater:
            v = vektorer.get(k["uuid"])
            sem[k["uuid"]] = max(cosinus(p, v) for p in profil_vecs) if v else 0.0

    sem_lav, sem_hoy = _kalibrer(list(sem.values()))
    if sem:
        print(f"Semantisk kalibrering: {sem_lav:.3f} (median) - {sem_hoy:.3f} (p99)")

    treff: list[M.Treff] = []
    for k in kandidater:
        if matcher.avvis(k):
            continue

        fag, trefford = matcher.fagscore(k)
        typ, typeord = matcher.typescore(k)
        straff, straffeord = matcher.straffscore(k)

        raa_sem = sem.get(k["uuid"], 0.0)
        sem_norm = max(0.0, min(1.0, (raa_sem - sem_lav) / (sem_hoy - sem_lav)))

        if bruk_embedding:
            total = 100 * (VEKT_FAG * fag + VEKT_TYPE * typ + VEKT_SEM * sem_norm)
        else:
            # Uten den semantiske aksen maa de to andre renormaliseres, ellers
            # blir maks oppnaaelige score 62 og ingenting naar terskelen.
            total = 100 * (VEKT_FAG * fag + VEKT_TYPE * typ) / (VEKT_FAG + VEKT_TYPE)
        total = max(0.0, min(100.0, total + straff))

        # Egne terskler per gruppe. Se kommentaren i preferanser.yaml.
        er_prioritert = bool(typeord)
        arb = (k.get("employer") or "").upper()
        er_viktig = any(v.upper() in arb for v in viktige)
        boks = "prioritert" if er_prioritert else ("viktig" if er_viktig else "heltid")

        def passerer(sett: dict) -> bool:
            g = sett.get(boks) or sett.get("heltid")
            return fag >= g["minimum_fagscore"] and total >= g["minimum_score"]

        # Alt scores en gang. Det som naar de strenge tersklene er "anbefalt";
        # det som bare naar de losere blir liggende som "utforsk" og skjules
        # bak knappen i appen. Resten forkastes.
        if passerer(prefs["visning"]):
            niva = "anbefalt"
        elif passerer(prefs.get("utforsk") or {}):
            niva = "utforsk"
        else:
            continue

        du_matcher, du_mangler = matcher.gap(k)
        tekst = k["description"] or ""

        treff.append(
            M.Treff(
                uuid=k["uuid"],
                tittel=k["title"] or "(uten tittel)",
                arbeidsgiver=k["employer"] or "(ukjent arbeidsgiver)",
                kommune=k["municipal"] or "",
                frist=k["application_due"],
                lenke=k["link"] or "",
                sokelenke=k["application_url"] or k["link"] or "",
                stillingsprosent=k["extent"] or "",
                ansettelsesform=k["engagementtype"] or "",
                yrke=" / ".join(x for x in (k["occupation_l1"], k["occupation_l2"]) if x),
                score=round(total, 1),
                fag=round(fag, 3),
                type_score=round(typ, 3),
                semantisk=round(raa_sem, 4),
                straff=straff,
                trefford=trefford,
                buzzwords=M.buzzwords(tekst, idf),
                du_matcher=du_matcher,
                du_mangler=du_mangler,
                merknader=matcher.merknader(k) + ([f"straffeord: {', '.join(straffeord)}"] if straffeord else []),
                tekst=tekst,
                sprak=M.detect_sprak(tekst),
                prioritert=er_prioritert,
                typeord=typeord,
                niva=niva,
            )
        )

    treff.sort(key=lambda t: -t.score)
    return treff


def _frist_str(frist: str | None) -> str:
    """Normaliserer 2026-09-13T00:00:00Z og 13.09.2026 til 2026-09-13."""
    d = M._parse_frist(frist) if frist else None
    return d.isoformat() if d else (frist or "ikke oppgitt")


def _dager_igjen(frist: str | None) -> int | None:
    d = M._parse_frist(frist) if frist else None
    return (d - date.today()).days if d else None


def skriv_rapport(treff: list[M.Treff], prefs: dict, profil: dict) -> Path:
    dag = date.today().isoformat()
    ut = ROOT / "rapporter" / dag
    (ut / "treff").mkdir(parents=True, exist_ok=True)

    maks = prefs["visning"]["maks_treff_i_rapport"]
    haste = prefs["visning"]["hastefrist_dager"]
    # Rapporten til Cowork skal bare inneholde de anbefalte. Utforsk-treffene
    # er til aa bla i selv, ikke til aa skrive soknader paa i blinde.
    valgt = [t for t in treff if t.niva == "anbefalt"][:maks]

    for i, t in enumerate(valgt, 1):
        dager = _dager_igjen(t.frist)
        cv = profil["cv_filer"][t.sprak]
        navn = f"{i:02d}-{_sikkert_filnavn(t.arbeidsgiver, 24)}-{_sikkert_filnavn(t.tittel, 30)}.md"

        fm = {
            "uuid": t.uuid,
            "firma": t.arbeidsgiver,
            "tittel": t.tittel,
            "score": t.score,
            "kommune": t.kommune,
            "frist": _frist_str(t.frist),
            "dager_igjen": dager if dager is not None else "ukjent",
            "stillingsprosent": t.stillingsprosent,
            "ansettelsesform": t.ansettelsesform,
            "yrkeskategori": t.yrke,
            "annonse": t.lenke,
            "soknadslenke": t.sokelenke,
            "sprak": t.sprak,
            "bruk_cv": cv,
            "status": "ny",
        }

        # Alle strenger siteres. YAML 1.1 tolker ellers bl.a. "no" som boolsk
        # usann, som ville odelagt sprakvalget, og datoer som date-objekter.
        linjer = ["---"]
        for k, v in fm.items():
            linjer.append(
                f"{k}: {json.dumps(v, ensure_ascii=False)}"
                if isinstance(v, str)
                else f"{k}: {v}"
            )
        linjer.append(f"buzzwords: {json.dumps(t.buzzwords, ensure_ascii=False)}")
        linjer.append(f"du_matcher: {json.dumps(t.du_matcher, ensure_ascii=False)}")
        linjer.append(f"du_mangler: {json.dumps(t.du_mangler, ensure_ascii=False)}")
        linjer.append("---\n")

        linjer.append(f"# {t.tittel}")
        linjer.append(f"\n**{t.arbeidsgiver}** · {t.kommune} · {t.stillingsprosent} · {t.ansettelsesform}")
        if dager is not None:
            hast = " ⚠️ **HASTER**" if dager <= haste else ""
            linjer.append(f"\n**Frist:** {_frist_str(t.frist)} ({dager} dager igjen){hast}")
        else:
            linjer.append(f"\n**Frist:** {_frist_str(t.frist)}")
        linjer.append(f"\n**Søk her:** {t.sokelenke}")

        linjer.append(f"\n## Score: {t.score}/100")
        linjer.append("")
        linjer.append("| Akse | Verdi | Vekt |")
        linjer.append("|---|---|---|")
        linjer.append(f"| Fagfelt | {t.fag:.2f} | {VEKT_FAG} |")
        linjer.append(f"| Stillingstype | {t.type_score:.2f} | {VEKT_TYPE} |")
        linjer.append(f"| Semantisk likhet | {t.semantisk:.3f} | {VEKT_SEM} |")
        if t.straff:
            linjer.append(f"| Straff | {t.straff:+.1f} | – |")

        if t.trefford:
            linjer.append("\n## Fagtreff i annonsen")
            for gruppe, ord_ in t.trefford.items():
                linjer.append(f"- **{gruppe}:** {', '.join(ord_)}")

        linjer.append("\n## Nøkkelord de bruker")
        linjer.append("Ord som skiller denne annonsen fra andre — bruk deres formuleringer i søknaden:")
        linjer.append("")
        linjer.append(", ".join(f"`{b}`" for b in t.buzzwords))

        if t.du_matcher:
            linjer.append(f"\n## Du matcher\n{', '.join(f'`{x}`' for x in t.du_matcher)}")
        if t.du_mangler:
            linjer.append(f"\n## Nevnes, men står ikke i CV-en din\n{', '.join(f'`{x}`' for x in t.du_mangler)}")
            linjer.append("\n> Sjekk om noe av dette faktisk er dekket av erfaringen din under et annet navn. Ikke legg til noe du ikke har.")
        if t.merknader:
            linjer.append(f"\n## Merk\n" + "\n".join(f"- {m}" for m in t.merknader))

        linjer.append(f"\n## Annonsetekst\n\n{t.tekst}")
        (ut / "treff" / navn).write_text("\n".join(linjer), encoding="utf-8")

    # ---- OPPSUMMERING ----
    haster = [t for t in valgt if (d := _dager_igjen(t.frist)) is not None and d <= haste]
    o = [
        f"# Jobbrapport {dag}",
        "",
        f"**{len(treff)}** stillinger over terskelen. "
        f"Viser de {len(valgt)} beste. Én fil per treff i `treff/`.",
        "",
    ]
    if haster:
        o.append(f"## ⚠️ Haster — frist innen {haste} dager\n")
        for t in haster:
            o.append(f"- **{t.tittel}** hos {t.arbeidsgiver} — frist {_frist_str(t.frist)} "
                     f"({_dager_igjen(t.frist)} dager), score {t.score}")
        o.append("")

    # Nummeret maa folge filnavnet i treff/, saa rekkefolgen laases forst.
    nummer = {t.uuid: i for i, t in enumerate(valgt, 1)}

    def tabell(rader: list[M.Treff]) -> list[str]:
        ut = ["| # | Score | Stilling | Firma | Type | Frist | Språk |",
              "|---|---|---|---|---|---|---|"]
        for t in rader:
            d = _dager_igjen(t.frist)
            frist = f"{_frist_str(t.frist)} ({d}d)" if d is not None else _frist_str(t.frist)
            # For prioriterte treff sier stikkordet ("sommerjobb") mer enn
            # stillingsprosenten - en sommerjobb er tross alt heltid om sommeren.
            type_kol = ", ".join(t.typeord[:2]) if t.typeord else t.stillingsprosent
            ut.append(f"| {nummer[t.uuid]} | **{t.score}** | {t.tittel[:52]} | "
                      f"{t.arbeidsgiver[:28]} | {type_kol} | {frist} | {t.sprak} |")
        return ut

    pri = [t for t in valgt if t.prioritert]
    hel = [t for t in valgt if not t.prioritert]

    o.append("## Sommerjobb, internship og deltid\n")
    if pri:
        o.append(f"Det du primært er ute etter — {len(pri)} treff.\n")
        o += tabell(pri)
    else:
        o.append("_Ingen treff i denne gruppen i dag._\n")

    o.append("\n## Heltid\n")
    if hel:
        o.append(f"Tatt med fordi de er faglig svært relevante — {len(hel)} treff.\n")
        o += tabell(hel)
    else:
        o.append("_Ingen treff i denne gruppen i dag._\n")

    o.append("\n## Nøkkelord på tvers av treffene\n")
    alle = [b for t in valgt for b in t.buzzwords]
    from collections import Counter
    for ord_, n in Counter(alle).most_common(25):
        o.append(f"- `{ord_}` ({n})")

    o.append("\n---\n")
    o.append("*Generert av jobbsok. Se `CLAUDE.md` i prosjektroten for hvordan "
             "søknader skal skrives ut fra denne rapporten.*")

    sti = ut / "OPPSUMMERING.md"
    sti.write_text("\n".join(o), encoding="utf-8")
    return sti


def lagre_treff(conn: sqlite3.Connection, treff: list[M.Treff]) -> None:
    """Skriver scoringsresultatet til basen slik at webappen kan lese det."""
    # treff er avledede data som bygges helt paa nytt hver kjoring. Aa droppe
    # den framfor aa tomme den gjor at skjemaendringer ikke krever migrering -
    # soknad_status, som er den eneste tabellen med data vi ikke kan regne oss
    # fram til igjen, roeres ikke.
    conn.execute("DROP TABLE IF EXISTS treff")
    conn.executescript(STATUS_SCHEMA)
    dag = date.today().isoformat()
    conn.executemany(
        """INSERT INTO treff
           (uuid,dato,tittel,arbeidsgiver,kommune,frist,dager_igjen,lenke,sokelenke,
            stillingsprosent,ansettelsesform,yrke,score,fag,type_score,semantisk,
            gruppe,kategorier,typeord,buzzwords,du_matcher,du_mangler,merknader,
            sprak,tekst,niva)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [
            (
                t.uuid, dag, t.tittel, t.arbeidsgiver, t.kommune,
                _frist_str(t.frist), _dager_igjen(t.frist),
                t.lenke, t.sokelenke, t.stillingsprosent, t.ansettelsesform, t.yrke,
                t.score, t.fag, t.type_score, t.semantisk,
                _gruppe(t.typeord),
                json.dumps(sorted(t.trefford.keys()), ensure_ascii=False),
                json.dumps(t.typeord, ensure_ascii=False),
                json.dumps(t.buzzwords, ensure_ascii=False),
                json.dumps(t.du_matcher, ensure_ascii=False),
                json.dumps(t.du_mangler, ensure_ascii=False),
                json.dumps(t.merknader, ensure_ascii=False),
                t.sprak, t.tekst, t.niva,
            )
            for t in treff
        ],
    )
    conn.commit()


def kjor(bruk_embedding: bool = True) -> Path:
    prefs = M.load_prefs()
    profil = M.load_profil()
    conn = sqlite3.connect(DB_PATH, timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    conn.executescript(STATUS_SCHEMA)
    kand = hent_kandidater(conn, prefs)
    print(f"{len(kand)} aktive annonser med detaljer i omraadet.")
    conn.close()

    treff = score_alle(kand, prefs, profil, bruk_embedding=bruk_embedding)
    print(f"{len(treff)} over terskelen.")

    # Webappen leser hele lista fra basen; markdownrapporten kuttes ved
    # maks_treff_i_rapport fordi den er ment for lesing.
    conn = sqlite3.connect(DB_PATH, timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    lagre_treff(conn, treff)
    conn.close()

    sti = skriv_rapport(treff, prefs, profil)
    print(f"Rapport skrevet: {sti}")
    return sti


if __name__ == "__main__":
    import sys
    kjor(bruk_embedding="--uten-embedding" not in sys.argv)
