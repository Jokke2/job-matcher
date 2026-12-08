"""Mine soknader - stillinger Joakim har lagret eller sokt paa, og hvordan det gikk.

Ligger i en egen tabell i jobs.db. I motsetning til treff (som droppes og
bygges paa nytt hver kjoring) er dette brukerdata, saa tabellen roeres aldri
av oppdateringen.

Webappen bruker funksjonene her direkte. Fra kommandolinja, f.eks. naar en
agent har skrevet soknadsbrev og vil registrere stillingen:

    .venv/Scripts/python.exe -m jobsearch.mine legg-til <lenke> [--status soekt]
        [--tittel ...] [--firma ...] [--mappe soknader/firma-stilling] [--notat ...]
    .venv/Scripts/python.exe -m jobsearch.mine liste
"""
from __future__ import annotations

import html
import re
import sqlite3
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "jobs.db"

# Rekkefolgen er ogsaa rekkefolgen i appen.
STATUSER = {
    "lagret": "Skal søke",
    "soekt": "Søkt – venter på svar",
    "intervju": "Intervju",
    "fikk_ikke": "Fikk ikke",
    "fikk": "Fikk jobben",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS mine_soknader (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    lenke      TEXT,
    tittel     TEXT,
    firma      TEXT,
    status     TEXT NOT NULL DEFAULT 'lagret',
    sokt_dato  TEXT,
    frist      TEXT,
    notat      TEXT,
    mappe      TEXT,
    uuid       TEXT,
    opprettet  TEXT,
    endret     TEXT
);
CREATE INDEX IF NOT EXISTS idx_mine_uuid ON mine_soknader(uuid);
"""

FELT = ("lenke", "tittel", "firma", "status", "sokt_dato", "frist", "notat", "mappe", "uuid")


def _naa() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    c.executescript(SCHEMA)
    return c


def _rens(data: dict) -> dict:
    ut = {k: (str(v).strip() if v is not None else None) for k, v in data.items() if k in FELT}
    ut = {k: (v or None) for k, v in ut.items()}
    if "status" in ut and ut["status"] not in STATUSER:
        raise ValueError(f"ugyldig status: {ut['status']}")
    return ut


def alle() -> list[dict]:
    c = _conn()
    rader = c.execute("SELECT * FROM mine_soknader ORDER BY COALESCE(endret, opprettet) DESC").fetchall()
    c.close()
    return [dict(r) for r in rader]


def hent(id_: int) -> dict | None:
    c = _conn()
    r = c.execute("SELECT * FROM mine_soknader WHERE id=?", (id_,)).fetchone()
    c.close()
    return dict(r) if r else None


def legg_til(data: dict) -> dict:
    d = _rens(data)
    d.setdefault("status", "lagret")
    if d["status"] != "lagret" and not d.get("sokt_dato"):
        d["sokt_dato"] = time.strftime("%Y-%m-%d")
    # Appen slaar opp lenken allerede naar den limes inn, saa her trengs det
    # bare naar tittelen mangler (f.eks. fra kommandolinja).
    if d.get("lenke") and not d.get("tittel"):
        for k, v in slaa_opp(d["lenke"]).items():
            if not d.get(k):
                d[k] = v
    naa = _naa()
    d["opprettet"] = d["endret"] = naa
    c = _conn()
    kol = list(d)
    cur = c.execute(
        f"INSERT INTO mine_soknader({','.join(kol)}) VALUES({','.join('?' * len(kol))})",
        [d[k] for k in kol],
    )
    c.commit()
    ny = cur.lastrowid
    c.close()
    return hent(ny)


def oppdater(id_: int, data: dict) -> dict | None:
    d = _rens(data)
    if not d:
        return hent(id_)
    gammel = hent(id_)
    if gammel is None:
        return None
    # Forste gang den flyttes forbi «Skal soke» faar den dagens dato som soknadsdato.
    if d.get("status") not in (None, "lagret") and not gammel["sokt_dato"] and "sokt_dato" not in d:
        d["sokt_dato"] = time.strftime("%Y-%m-%d")
    d["endret"] = _naa()
    c = _conn()
    c.execute(
        f"UPDATE mine_soknader SET {','.join(k + '=?' for k in d)} WHERE id=?",
        [*d.values(), id_],
    )
    c.commit()
    c.close()
    return hent(id_)


def slett(id_: int) -> None:
    c = _conn()
    c.execute("DELETE FROM mine_soknader WHERE id=?", (id_,))
    c.commit()
    c.close()


def fra_treff(uuid: str, status: str = "soekt") -> dict | None:
    """Legger et treff fra hovedlista inn i Mine soknader, hvis det ikke er der fra for."""
    c = _conn()
    finnes = c.execute("SELECT id FROM mine_soknader WHERE uuid=?", (uuid,)).fetchone()
    t = c.execute("SELECT * FROM treff WHERE uuid=?", (uuid,)).fetchone()
    c.close()
    if finnes:
        return oppdater(finnes["id"], {"status": status}) if status != "lagret" else hent(finnes["id"])
    if t is None:
        return None
    return legg_til({
        "uuid": uuid, "lenke": t["lenke"] or t["sokelenke"], "tittel": t["tittel"],
        "firma": t["arbeidsgiver"], "frist": t["frist"], "status": status,
    })


def slaa_opp(lenke: str) -> dict:
    """Prover aa finne tittel og firma for en lenke.

    Forst i basen (alle stillinger appen har sett, paa NAV-lenke eller
    soknadslenke), deretter ved aa lese <title>/og:title fra selve siden.
    """
    lenke = lenke.strip()
    c = _conn()
    r = c.execute(
        "SELECT uuid, tittel, arbeidsgiver AS firma, frist FROM treff "
        "WHERE lenke=? OR sokelenke=? LIMIT 1", (lenke, lenke)).fetchone()
    if r is None:
        m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", lenke)
        r = c.execute(
            "SELECT uuid, title AS tittel, employer AS firma, application_due AS frist "
            "FROM ad_details WHERE link=? OR application_url=? OR uuid=? LIMIT 1",
            (lenke, lenke, m.group(0) if m else "")).fetchone()
    c.close()
    if r:
        return {k: r[k] for k in ("uuid", "tittel", "firma", "frist") if r[k]}
    return _fra_nettsiden(lenke)


def _fra_nettsiden(lenke: str) -> dict:
    if not lenke.startswith(("http://", "https://")):
        return {}
    try:
        req = urllib.request.Request(lenke, headers={"User-Agent": "Mozilla/5.0 jobbsok"})
        with urllib.request.urlopen(req, timeout=6) as svar:
            side = svar.read(400_000).decode(svar.headers.get_content_charset() or "utf-8", "replace")
    except Exception:
        return {}

    def meta(navn: str) -> str | None:
        m = re.search(
            rf'<meta[^>]+(?:property|name)=["\']{navn}["\'][^>]*content=["\']([^"\']+)', side, re.I
        ) or re.search(
            rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\']{navn}["\']', side, re.I)
        return html.unescape(m.group(1)).strip() if m else None

    tittel = meta("og:title")
    if not tittel:
        m = re.search(r"<title[^>]*>(.*?)</title>", side, re.I | re.S)
        tittel = html.unescape(m.group(1)).strip() if m else None
    ut = {}
    if tittel:
        ut["tittel"] = re.sub(r"\s+", " ", tittel)[:200]
    if firma := meta("og:site_name"):
        ut["firma"] = firma[:120]
    return ut


def main() -> None:
    import argparse
    import sys

    sys.stdout.reconfigure(encoding="utf-8")  # Windows-konsollen er ellers cp1252
    p = argparse.ArgumentParser(prog="jobsearch.mine")
    sub = p.add_subparsers(dest="kommando", required=True)
    lt = sub.add_parser("legg-til")
    lt.add_argument("lenke")
    lt.add_argument("--status", default="lagret", choices=list(STATUSER))
    for f in ("tittel", "firma", "frist", "notat", "mappe"):
        lt.add_argument(f"--{f}")
    sub.add_parser("liste")
    a = p.parse_args()

    if a.kommando == "legg-til":
        d = legg_til({k: v for k, v in vars(a).items() if k != "kommando"})
        print(f"Lagt til #{d['id']}: {d['tittel']} – {d['firma'] or '?'} ({STATUSER[d['status']]})")
    else:
        for d in alle():
            print(f"#{d['id']:<3} {STATUSER[d['status']]:<22} {d['tittel']} – {d['firma'] or '?'}  {d['lenke'] or ''}")


if __name__ == "__main__":
    main()
