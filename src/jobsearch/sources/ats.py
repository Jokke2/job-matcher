"""Henter stillinger direkte fra bedrifters egne karrieresider.

Mange selskaper - saerlig internasjonale - lyser ikke ut paa NAV. De bruker i
stedet et rekrutteringsverktoy (ATS), og de fleste av disse har et aapent
JSON-API som er ment aa leses av andre. Vi bruker det.

Stotter Teamtailor, Ashby og Greenhouse. Hvilke bedrifter som foelges staar i
profil/bedrifter.yaml.

    python -m jobsearch.sources.ats                  # hent alle
    python -m jobsearch.sources.ats --test ashby 1x  # sjekk en slug
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

from ..enrich import strip_html

ROOT = Path(__file__).resolve().parents[3]
DB_PATH = ROOT / "data" / "jobs.db"
USER_AGENT = "JobSearch/0.1 (personlig jobbsokverktoy)"

ENDEPUNKT = {
    "teamtailor": "https://{slug}.teamtailor.com/jobs.json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=false",
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
}


def hent_json(url: str, timeout: int = 25):
    req = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _norsk(sted: str, norske_steder: list[str]) -> bool:
    s = (sted or "").lower()
    return any(n in s for n in norske_steder)


def _kommune(sted: str) -> str:
    """Plukker ut bynavnet og normaliserer det til samme form som NAV bruker."""
    s = (sted or "").replace("Remote", " ").replace("-", " ")
    biter = [b.strip() for b in s.replace(";", ",").split(",") if b.strip()]
    for b in biter:
        lav = b.lower()
        if lav in ("norway", "norge"):
            continue
        return b.upper()
    return "OSLO"


# ---------- adaptere: hver returnerer en liste med felles form ----------

def _sted_fra_jobposting(jp: dict) -> str:
    """schema.org JobPosting legger stedet i jobLocation.address, av og til som liste."""
    steder = jp.get("jobLocation") or []
    if isinstance(steder, dict):
        steder = [steder]
    biter = []
    for loc in steder:
        adr = (loc or {}).get("address") or {}
        for felt in ("addressLocality", "addressRegion", "addressCountry"):
            v = adr.get(felt)
            if isinstance(v, dict):
                v = v.get("name")
            if v and v not in biter:
                biter.append(str(v))
    return ", ".join(biter)


def _fra_teamtailor(data, slug: str, navn: str) -> list[dict]:
    # Teamtailor svarer i JSON Feed-format: stillingene ligger under "items",
    # og hver av dem har et schema.org JobPosting under "_jobposting".
    ut = []
    for j in data.get("items", []):
        jp = j.get("_jobposting") or {}
        ut.append({
            "ekstern_id": str(j.get("id")),
            "title": j.get("title") or jp.get("title"),
            "employer": navn,
            "description": strip_html(j.get("content_html") or jp.get("description") or ""),
            "published": j.get("date_published") or jp.get("datePosted"),
            "application_due": (jp.get("validThrough") or "")[:10] or None,
            "link": j.get("url") or "",
            "sted": _sted_fra_jobposting(jp),
            "extent": jp.get("employmentType") or "",
            "engagementtype": "",
        })
    return ut


def _fra_ashby(data, slug: str, navn: str) -> list[dict]:
    ut = []
    for j in data.get("jobs", []):
        steder = [j.get("location") or ""] + [
            s.get("location", "") if isinstance(s, dict) else str(s)
            for s in (j.get("secondaryLocations") or [])
        ]
        ut.append({
            "ekstern_id": str(j.get("id")),
            "title": j.get("title"),
            "employer": navn,
            "description": strip_html(j.get("descriptionHtml") or j.get("descriptionPlain") or ""),
            "published": j.get("publishedAt"),
            "application_due": None,
            "link": j.get("jobUrl") or j.get("applyUrl") or "",
            "sted": ", ".join(s for s in steder if s),
            "extent": j.get("employmentType") or "",
            "engagementtype": "",
        })
    return ut


def _fra_greenhouse(data, slug: str, navn: str) -> list[dict]:
    ut = []
    for j in data.get("jobs", []):
        ut.append({
            "ekstern_id": str(j.get("id")),
            "title": j.get("title"),
            "employer": navn,
            "description": strip_html(j.get("content") or ""),
            "published": j.get("updated_at") or j.get("first_published"),
            "application_due": None,
            "link": j.get("absolute_url") or "",
            "sted": (j.get("location") or {}).get("name", ""),
            "extent": "",
            "engagementtype": "",
        })
    return ut


ADAPTERE = {
    "teamtailor": _fra_teamtailor,
    "ashby": _fra_ashby,
    "greenhouse": _fra_greenhouse,
}


def hent_bedrift(system: str, slug: str, navn: str | None = None) -> list[dict]:
    if system not in ENDEPUNKT:
        raise ValueError(f"ukjent system: {system}. Stotter {list(ENDEPUNKT)}")
    data = hent_json(ENDEPUNKT[system].format(slug=slug))
    return ADAPTERE[system](data, slug, navn or slug)


def last_config() -> dict:
    with open(ROOT / "profil" / "bedrifter.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def synk(verbose: bool = True) -> int:
    import sqlite3

    from ..enrich import DETAILS_SCHEMA

    cfg = last_config()
    norske = [s.lower() for s in cfg.get("norske_steder", [])]
    kun_norge = cfg.get("kun_norge", True)

    conn = sqlite3.connect(DB_PATH, timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    conn.executescript(DETAILS_SCHEMA)
    # Kilde-kolonnen skiller ATS-annonser fra NAV-annonser.
    if "kilde" not in {r[1] for r in conn.execute("PRAGMA table_info(ad_details)")}:
        conn.execute("ALTER TABLE ad_details ADD COLUMN kilde TEXT DEFAULT 'nav'")
    conn.commit()

    totalt = 0
    for b in cfg.get("bedrifter", []):
        navn, system, slug = b["navn"], b["system"], b["slug"]
        try:
            jobber = hent_bedrift(system, slug, navn)
        except urllib.error.HTTPError as e:
            print(f"  {navn:22s} FEIL {e.code} - sjekk slug '{slug}'")
            continue
        except Exception as e:
            print(f"  {navn:22s} FEIL {type(e).__name__}: {str(e)[:60]}")
            continue

        beholdt = 0
        for j in jobber:
            if kun_norge and not _norsk(j["sted"], norske):
                continue
            if not j["title"] or len(j["description"]) < 120:
                continue
            uuid = f"{system}:{slug}:{j['ekstern_id']}"
            kommune = _kommune(j["sted"])

            conn.execute(
                "INSERT INTO ads(uuid,status,title,employer,municipal,sist_endret) "
                "VALUES(?,'ACTIVE',?,?,?,?) ON CONFLICT(uuid) DO UPDATE SET "
                "status='ACTIVE', title=excluded.title, employer=excluded.employer, "
                "municipal=excluded.municipal, sist_endret=excluded.sist_endret",
                (uuid, j["title"], navn, kommune, time.strftime("%Y-%m-%dT%H:%M:%S")),
            )
            conn.execute(
                """INSERT INTO ad_details
                   (uuid,title,employer,description,description_html,published,expires,
                    application_due,application_url,link,municipal,county,engagementtype,
                    extent,sector,occupation_l1,occupation_l2,esco,fetched_at,kilde)
                   VALUES (?,?,?,?,'',?,NULL,?,?,?,?,'',?,?,'Privat','IT','',?,?,?)
                   ON CONFLICT(uuid) DO UPDATE SET
                     description=excluded.description, title=excluded.title,
                     application_due=excluded.application_due,
                     application_url=excluded.application_url,
                     fetched_at=excluded.fetched_at""",
                (uuid, j["title"], navn, j["description"], j["published"],
                 j["application_due"], j["link"], j["link"], kommune,
                 j["engagementtype"], j["extent"], "[]",
                 time.strftime("%Y-%m-%dT%H:%M:%S"), system),
            )
            beholdt += 1

        totalt += beholdt
        if verbose:
            print(f"  {navn:22s} {len(jobber):4d} utlyst -> {beholdt:3d} i Norge")

    conn.commit()
    conn.close()
    return totalt


def main(argv: list[str]) -> int:
    if "--test" in argv:
        i = argv.index("--test")
        system, slug = argv[i + 1], argv[i + 2]
        try:
            jobber = hent_bedrift(system, slug)
        except urllib.error.HTTPError as e:
            print(f"HTTP {e.code} - '{slug}' finnes ikke i {system}")
            return 1
        print(f"OK: {len(jobber)} stillinger hos '{slug}' ({system})")
        for j in jobber[:8]:
            print(f"   - {j['title']}  [{j['sted']}]")
        return 0

    print("Henter fra bedriftenes karrieresider...")
    n = synk()
    print(f"\n{n} norske stillinger lagret fra karrieresider.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
