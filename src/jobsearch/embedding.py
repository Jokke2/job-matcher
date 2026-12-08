"""Lokale embeddings for semantisk matching. Gratis, kjorer paa din egen maskin.

Bruker multilingual-e5-large gjennom fastembed (ONNX, ingen torch). Modellen
er trent for gjenfinning og forventer prefiksene "query:" og "passage:", som
vi setter automatisk. Vektorer caches i databasen slik at hver annonse bare
embeddes en gang.
"""
from __future__ import annotations

import sqlite3
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "jobs.db"

# MiniLM er standard: den gir omtrent 3x hastigheten til e5-large paa CPU, og
# forskjellen i rangeringskvalitet er liten naar fagord-aksen uansett veier
# tyngst. Vil du ha maksimal kvalitet og taaler ventetiden, sett
# embedding.modell til intfloat/multilingual-e5-large i preferanser.yaml.
MODELL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

# Begge modellene har 512 tokens kontekst. Aa sende mer enn dette kaster bare
# bort tid - signalet om hva stillingen er ligger i toppen av annonsen.
MAKS_TEGN = 1200

VEKTOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS vektorer (
    uuid   TEXT PRIMARY KEY,
    modell TEXT NOT NULL,
    vektor BLOB NOT NULL
);
"""


def pakk(v) -> bytes:
    return struct.pack(f"{len(v)}f", *v)


def pakk_ut(b: bytes) -> list[float]:
    return list(struct.unpack(f"{len(b)//4}f", b))


def cosinus(a: list[float], b: list[float]) -> float:
    # e5-vektorer er tilnaermet normaliserte, men vi normaliserer for sikkerhets skyld.
    prikk = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return prikk / (na * nb) if na and nb else 0.0


class Embedder:
    def __init__(self, modell: str | None = None, parallel: int | None = 0):
        import warnings

        import fastembed
        from fastembed import TextEmbedding

        self.modell = modell or MODELL
        # Cachenokkelen inneholder biblioteksversjonen. fastembed har endret
        # pooling mellom versjoner, og uten versjonen i nokkelen ville gamle og
        # nye vektorer blitt blandet og sammenlignet som om de var like - en
        # feil som ikke gir noen feilmelding, bare stille gal rangering.
        self.navn = f"{self.modell}@fastembed{fastembed.__version__}"

        # Vi vet om pooling-endringen og haandterer den via nokkelen over,
        # saa advarselen er bare stoy i terminalen.
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=".*mean pooling.*")
            self.model = TextEmbedding(self.modell)
        # parallel=0 lar fastembed bruke alle kjerner via multiprosessering.
        # Det krever at kallet skjer fra en modulfil, ikke fra stdin.
        self.parallel = parallel
        # Bare e5-modellene bruker query:/passage:-prefiksene.
        self.bruk_prefiks = "e5" in self.modell.lower()

    def embed(self, tekster: list[str], som: str = "passage") -> list[list[float]]:
        if self.bruk_prefiks:
            tekster = [f"{som}: {t}" for t in tekster]
        return [list(v) for v in self.model.embed(tekster)]

    def embed_annonser(self, conn: sqlite3.Connection, rader: list[tuple[str, str]],
                       batch: int = 64) -> dict[str, list[float]]:
        """rader = [(uuid, tekst)]. Returnerer vektor per uuid, med cache i basen."""
        conn.executescript(VEKTOR_SCHEMA)

        # Engangsmigrering: vektorer lagret for versjonen kom inn i nokkelen ble
        # faktisk regnet ut med den versjonen som er installert naa, saa de kan
        # trygt merkes om i stedet for aa regnes paa nytt. Framtidige
        # oppgraderinger gir en ny nokkel og dermed ny utregning, som er riktig.
        conn.execute(
            "UPDATE OR IGNORE vektorer SET modell=? WHERE modell=?",
            (self.navn, self.modell),
        )
        conn.commit()  # maa committes her; nedenfor commites bare nye vektorer

        cache: dict[str, list[float]] = {}
        for uuid, blob in conn.execute(
            "SELECT uuid, vektor FROM vektorer WHERE modell=?", (self.navn,)
        ):
            cache[uuid] = pakk_ut(blob)

        mangler = [(u, t) for u, t in rader if u not in cache]
        if mangler:
            print(f"Embedder {len(mangler)} nye annonser ({len(cache)} fra cache)...",
                  flush=True)
            for i in range(0, len(mangler), batch):
                del_ = mangler[i : i + batch]
                vekt = self.embed([t[:MAKS_TEGN] for _, t in del_], som="passage")
                conn.executemany(
                    "INSERT OR REPLACE INTO vektorer(uuid,modell,vektor) VALUES(?,?,?)",
                    [(u, self.navn, pakk(v)) for (u, _), v in zip(del_, vekt)],
                )
                for (u, _), v in zip(del_, vekt):
                    cache[u] = v
                if (i // batch) % 10 == 0:
                    conn.commit()
                    print(f"  {min(i+batch, len(mangler))}/{len(mangler)}", flush=True)
            conn.commit()
        return cache
