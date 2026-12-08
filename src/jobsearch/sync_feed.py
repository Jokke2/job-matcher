"""Synkroniserer stillingsannonser fra NAVs feed til lokal SQLite.

Feeden er en lenket liste framover fra en historisk dump (juni 2023). Første
kjoring gaar gjennom hele feeden; deretter lagres posisjonen slik at senere
kjoringer bare henter det nye. Skriptet kan avbrytes naar som helst og
fortsetter der det slapp.

Kun stdlib - ingen avhengigheter.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "https://pam-stilling-feed.nav.no"
DB_PATH = Path(__file__).resolve().parents[2] / "data" / "jobs.db"
USER_AGENT = "JobSearch/0.1 (personlig jobbsokverktoy)"

SCHEMA = """
CREATE TABLE IF NOT EXISTS ads (
    uuid        TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    title       TEXT,
    employer    TEXT,
    municipal   TEXT,
    sist_endret TEXT
);
CREATE INDEX IF NOT EXISTS idx_ads_status ON ads(status);
CREATE INDEX IF NOT EXISTS idx_ads_municipal ON ads(municipal);

CREATE TABLE IF NOT EXISTS sync_state (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    # WAL lar rapportgenerering lese mens synk skriver.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=60000")
    return conn


def get_state(conn: sqlite3.Connection, key: str, default: str | None = None):
    row = conn.execute("SELECT value FROM sync_state WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO sync_state(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def fetch_token() -> str:
    """Den offentlige tokenen roterer omtrent manedlig, saa vi henter den ved oppstart."""
    req = urllib.request.Request(
        BASE + "/api/publicToken", headers={"User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode().strip().split("\n")[-1].strip()


def get_page(path: str, token: str) -> dict:
    req = urllib.request.Request(
        BASE + path,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def sync(max_seconds: float | None = None) -> None:
    conn = connect()
    token = fetch_token()
    path = get_state(conn, "next_path", "/api/v1/feed")

    t0 = time.time()
    pages = seen = 0
    last_date = ""

    print(f"Starter fra: {path}", flush=True)

    try:
        while True:
            if max_seconds and time.time() - t0 > max_seconds:
                print("Tidsgrense naadd - stopper pent.", flush=True)
                break

            try:
                page = get_page(path, token)
            except urllib.error.HTTPError as e:
                if e.code == 401:  # token rotert midt i kjoringen
                    print("Token utloept, henter ny...", flush=True)
                    token = fetch_token()
                    continue
                if e.code in (429, 502, 503, 504):
                    print(f"HTTP {e.code} - venter 30s", flush=True)
                    time.sleep(30)
                    continue
                raise

            aktive, dode = [], []
            for item in page.get("items", []):
                fe = item.get("_feed_entry") or {}
                uuid = fe.get("uuid")
                if not uuid:
                    continue
                if fe.get("status") == "ACTIVE":
                    aktive.append(
                        (
                            uuid,
                            "ACTIVE",
                            fe.get("title"),
                            fe.get("businessName"),
                            fe.get("municipal"),
                            fe.get("sistEndret"),
                        )
                    )
                else:
                    dode.append((uuid,))
                last_date = fe.get("sistEndret") or last_date

            # Vi bryr oss bare om annonser som er aktive naa. Feeden er
            # kronologisk, saa en senere INACTIVE-hendelse skal fjerne raden -
            # da holder tabellen seg liten og skrivingen rask gjennom hele
            # den historiske delen av feeden.
            conn.executemany(
                "INSERT INTO ads(uuid,status,title,employer,municipal,sist_endret) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(uuid) DO UPDATE SET "
                "status=excluded.status, title=excluded.title, "
                "employer=excluded.employer, municipal=excluded.municipal, "
                "sist_endret=excluded.sist_endret",
                aktive,
            )
            conn.executemany("DELETE FROM ads WHERE uuid=?", dode)
            seen += len(aktive) + len(dode)
            pages += 1

            nxt = page.get("next_url")
            if not nxt:
                set_state(conn, "next_path", path)  # bli staaende paa siste side
                set_state(conn, "caught_up_at", time.strftime("%Y-%m-%dT%H:%M:%S"))
                conn.commit()
                print("*** FEEDEN ER AJOUR ***", flush=True)
                break

            path = nxt
            if pages % 10 == 0:
                set_state(conn, "next_path", path)
                conn.commit()
                el = time.time() - t0
                active = conn.execute(
                    "SELECT COUNT(*) FROM ads WHERE status='ACTIVE'"
                ).fetchone()[0]
                print(
                    f"  {pages:6d} sider | {seen:9d} hendelser | "
                    f"{active:7d} aktive | {last_date[:19]} | {el:.0f}s",
                    flush=True,
                )
    except KeyboardInterrupt:
        print("\nAvbrutt - lagrer posisjon.", flush=True)
    finally:
        set_state(conn, "next_path", path)
        conn.commit()
        total, active = conn.execute(
            "SELECT COUNT(*), SUM(status='ACTIVE') FROM ads"
        ).fetchone()
        print(
            f"\nFerdig: {pages} sider denne kjoringen. "
            f"Database: {total} annonser, {active} aktive.",
            flush=True,
        )
        conn.close()


if __name__ == "__main__":
    limit = float(sys.argv[1]) if len(sys.argv) > 1 else None
    sync(max_seconds=limit)
