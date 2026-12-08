"""Henter full annonsetekst for aktive stillinger i omraadene du bryr deg om.

Feed-synken gir bare tittel/arbeidsgiver/kommune. Detaljene - annonsetekst,
soknadsfrist, soknadslenke, stillingsprosent - ligger bak /api/v1/feedentry.
Vi henter derfor detaljer kun for aktive annonser i aktuelle kommuner, slik at
vi ikke lager unodig trafikk mot NAV.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

import yaml

BASE = "https://pam-stilling-feed.nav.no"
ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "jobs.db"
USER_AGENT = "JobSearch/0.1 (personlig jobbsokverktoy)"

DETAILS_SCHEMA = """
CREATE TABLE IF NOT EXISTS ad_details (
    uuid             TEXT PRIMARY KEY,
    title            TEXT,
    employer         TEXT,
    description      TEXT,
    description_html TEXT,
    published        TEXT,
    expires          TEXT,
    application_due  TEXT,
    application_url  TEXT,
    link             TEXT,
    municipal        TEXT,
    county           TEXT,
    engagementtype   TEXT,
    extent           TEXT,
    sector           TEXT,
    occupation_l1    TEXT,
    occupation_l2    TEXT,
    esco             TEXT,
    fetched_at       TEXT,
    kilde            TEXT DEFAULT 'nav'
);
CREATE INDEX IF NOT EXISTS idx_det_municipal ON ad_details(municipal);
CREATE INDEX IF NOT EXISTS idx_det_due ON ad_details(application_due);
"""


class _Stripper(HTMLParser):
    """Gjor annonse-HTML om til lesbar ren tekst."""

    BREAK_TAGS = {"p", "br", "li", "div", "tr", "h1", "h2", "h3", "h4", "ul", "ol"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, d):
        self.parts.append(d)

    def handle_starttag(self, tag, attrs):
        if tag in self.BREAK_TAGS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in self.BREAK_TAGS:
            self.parts.append("\n")


def strip_html(html: str) -> str:
    if not html:
        return ""
    p = _Stripper()
    try:
        p.feed(html)
    except Exception:
        return re.sub(r"<[^>]+>", " ", html)
    text = "".join(p.parts)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def load_prefs() -> dict:
    with open(ROOT / "profil" / "preferanser.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def fetch_token() -> str:
    req = urllib.request.Request(
        BASE + "/api/publicToken", headers={"User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode().strip().split("\n")[-1].strip()


def fetch_entry(uuid: str, token: str) -> dict | None:
    req = urllib.request.Request(
        f"{BASE}/api/v1/feedentry/{uuid}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=45) as r:
        return json.load(r)


def _first(locations: list, key: str) -> str | None:
    for loc in locations or []:
        if loc.get(key):
            return loc[key]
    return None


def enrich(limit: int | None = None, refetch: bool = False) -> None:
    prefs = load_prefs()
    kommuner = {k.upper() for k in prefs["sted"]["kommuner"]}

    conn = sqlite3.connect(DB_PATH, timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    conn.executescript(DETAILS_SCHEMA)
    conn.commit()

    viktige = prefs.get("viktige_arbeidsgivere") or []
    placeholders = ",".join("?" * len(kommuner))
    # Samme unntak som i rapport.hent_kandidater: viktige arbeidsgivere hentes
    # uansett hvor i landet stillingen er.
    unntak = " OR ".join(["UPPER(COALESCE(a.employer,'')) LIKE ?"] * len(viktige))
    sted = f"(UPPER(COALESCE(a.municipal,'')) IN ({placeholders})"
    if unntak:
        sted += f" OR {unntak}"
    sted += ")"

    sql = f"""
        SELECT a.uuid FROM ads a
        WHERE a.status = 'ACTIVE' AND {sted}
    """
    if not refetch:
        sql += " AND a.uuid NOT IN (SELECT uuid FROM ad_details)"
    if limit:
        sql += f" LIMIT {int(limit)}"

    param = tuple(kommuner) + tuple(f"%{v.upper()}%" for v in viktige)
    todo = [r[0] for r in conn.execute(sql, param)]
    print(f"{len(todo)} annonser aa hente detaljer for.", flush=True)
    if not todo:
        conn.close()
        return

    token = fetch_token()
    t0 = time.time()
    ok = gone = 0

    for i, uuid in enumerate(todo, 1):
        try:
            d = fetch_entry(uuid, token)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                token = fetch_token()
                continue
            if e.code in (429, 502, 503, 504):
                time.sleep(20)
                continue
            gone += 1
            continue
        except Exception:
            gone += 1
            continue

        ac = (d or {}).get("ad_content")
        if not ac:
            # Annonsen er trukket eller utlopt - innholdet er fjernet.
            conn.execute("UPDATE ads SET status='INACTIVE' WHERE uuid=?", (uuid,))
            gone += 1
            continue

        locs = ac.get("workLocations") or []
        occ = (ac.get("occupationCategories") or [{}])[0]
        esco = [
            c.get("name")
            for c in (ac.get("categoryList") or [])
            if c.get("categoryType") == "ESCO" and c.get("name")
        ]
        emp = ac.get("employer") or {}
        html = ac.get("description") or ""

        # Kolonnene navngis eksplisitt. Posisjonell INSERT knakk da kilde-
        # kolonnen kom til, og ville knekke igjen ved neste skjemaendring.
        conn.execute(
            """INSERT INTO ad_details
               (uuid,title,employer,description,description_html,published,expires,
                application_due,application_url,link,municipal,county,engagementtype,
                extent,sector,occupation_l1,occupation_l2,esco,fetched_at,kilde)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'nav')
               ON CONFLICT(uuid) DO UPDATE SET
                 description=excluded.description, expires=excluded.expires,
                 application_due=excluded.application_due, fetched_at=excluded.fetched_at""",
            (
                uuid,
                ac.get("title"),
                emp.get("name") or None,
                strip_html(html),
                html,
                ac.get("published"),
                ac.get("expires"),
                ac.get("applicationDue"),
                ac.get("applicationUrl") or ac.get("link"),
                ac.get("link"),
                _first(locs, "municipal"),
                _first(locs, "county"),
                ac.get("engagementtype"),
                ac.get("extent"),
                ac.get("sector"),
                occ.get("level1"),
                occ.get("level2"),
                json.dumps(esco, ensure_ascii=False),
                time.strftime("%Y-%m-%dT%H:%M:%S"),
            ),
        )
        ok += 1

        if i % 100 == 0:
            conn.commit()
            el = time.time() - t0
            print(
                f"  {i}/{len(todo)} | {ok} hentet | {gone} borte | "
                f"{i/el:.1f}/s | {el:.0f}s",
                flush=True,
            )

    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM ad_details").fetchone()[0]
    print(f"\nFerdig: {ok} hentet, {gone} utgaatt. Totalt {total} med detaljer.")
    conn.close()


if __name__ == "__main__":
    import sys

    lim = int(sys.argv[1]) if len(sys.argv) > 1 else None
    enrich(limit=lim)
