"""Hele kjeden i ett kall: synk -> hent detaljer -> scor -> skriv rapport.

Dette er det Windows Task Scheduler kjorer hver morgen.

    .venv/Scripts/python.exe -m jobsearch.oppdater

Flagg:
    --hopp-synk         ikke hent nytt fra NAV
    --uten-embedding    scor uten semantisk likhet (raskt, litt daarligere)
    --synk-sekunder N   maks tid paa synkesteget (standard 900)
"""
from __future__ import annotations

import sys
import time

from . import enrich as E
from . import rapport as R
from . import sync_feed as S


def main(argv: list[str]) -> int:
    t0 = time.time()
    hopp_synk = "--hopp-synk" in argv
    bruk_emb = "--uten-embedding" not in argv

    grense = 900.0
    if "--synk-sekunder" in argv:
        grense = float(argv[argv.index("--synk-sekunder") + 1])

    if not hopp_synk:
        print("=" * 60)
        print("1/4  Synkroniserer fra NAV")
        print("=" * 60)
        S.sync(max_seconds=grense)

        print("\n" + "=" * 60)
        print("2/4  Henter fra bedriftenes karrieresider")
        print("=" * 60)
        try:
            from .sources import ats

            ats.synk()
        except Exception as e:
            # En bedrift som endrer karriereside skal ikke stoppe hele kjoringen.
            print(f"Karrieresider feilet ({type(e).__name__}: {e}) - fortsetter.")

    print("\n" + "=" * 60)
    print("3/4  Henter annonsedetaljer")
    print("=" * 60)
    E.enrich()

    print("\n" + "=" * 60)
    print("4/4  Scorer og skriver rapport")
    print("=" * 60)
    sti = R.kjor(bruk_embedding=bruk_emb)

    print(f"\nFerdig paa {time.time()-t0:.0f}s -> {sti}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
