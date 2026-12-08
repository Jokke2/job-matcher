"""Lokal webapp for aa bla i treffene.

    .venv/Scripts/python.exe -m jobsearch.web

Starter paa http://localhost:8000. Leser treff-tabellen som rapport.py skriver,
saa den viser alltid siste kjoring. All filtrering skjer i nettleseren - hele
datasettet er noen hundre stillinger, saa det er umiddelbart.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from fastapi import Body, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from . import mine

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "jobs.db"

app = FastAPI(title="Jobbsøk")

KATEGORI_NAVN = {
    "kjerne": "Robotikk",
    "ml": "AI/ML",
    "data": "Data",
    "software": "Software",
}
GRUPPE_NAVN = {
    "sommerjobb": "Sommerjobb & internship",
    "deltid": "Deltid & studentstilling",
    "heltid": "Heltid",
}


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    return c


@app.get("/api/treff")
def api_treff() -> JSONResponse:
    c = _conn()
    rader = c.execute(
        """SELECT t.*, COALESCE(s.status, 'ny') AS status
           FROM treff t LEFT JOIN soknad_status s ON s.uuid = t.uuid
           ORDER BY t.score DESC"""
    ).fetchall()
    c.close()
    ut = []
    for r in rader:
        d = dict(r)
        for felt in ("kategorier", "typeord", "buzzwords", "du_matcher",
                     "du_mangler", "merknader"):
            try:
                d[felt] = json.loads(d[felt] or "[]")
            except Exception:
                d[felt] = []
        ut.append(d)
    return JSONResponse(ut)


@app.post("/api/status/{uuid}/{status}")
def api_status(uuid: str, status: str) -> JSONResponse:
    if status not in ("ny", "interessant", "soekt", "forkastet"):
        return JSONResponse({"feil": "ugyldig status"}, status_code=400)
    c = _conn()
    c.execute(
        "INSERT INTO soknad_status(uuid,status,endret) VALUES(?,?,?) "
        "ON CONFLICT(uuid) DO UPDATE SET status=excluded.status, endret=excluded.endret",
        (uuid, status, time.strftime("%Y-%m-%dT%H:%M:%S")),
    )
    c.commit()
    c.close()
    # «Soekt» i hovedlista havner automatisk i Mine soknader, saa han kan
    # foelge opp svaret der.
    if status == "soekt":
        mine.fra_treff(uuid, "soekt")
    return JSONResponse({"uuid": uuid, "status": status})


SOKNADER = ROOT / "soknader"


def _med_brev(d: dict) -> dict:
    """Legger paa om mappa i soknader/ har et soknadsbrev appen kan vise."""
    d["har_brev"] = _brevsti(d) is not None
    return d


def _brevsti(d: dict) -> Path | None:
    if not d.get("mappe"):
        return None
    # Godtar baade «firma-stilling» og «soknader/firma-stilling».
    navn = d["mappe"].replace("\\", "/").strip("/").removeprefix("soknader/")
    mappe = (SOKNADER / navn).resolve()
    if SOKNADER.resolve() not in mappe.parents:
        return None
    brev = mappe / "soknadsbrev.md"
    return brev if brev.is_file() else None


@app.get("/api/mine")
def api_mine() -> JSONResponse:
    return JSONResponse({"statuser": mine.STATUSER,
                         "soknader": [_med_brev(d) for d in mine.alle()]})


@app.post("/api/mine")
def api_mine_ny(data: dict = Body(...)) -> JSONResponse:
    try:
        return JSONResponse(_med_brev(mine.legg_til(data)))
    except ValueError as e:
        return JSONResponse({"feil": str(e)}, status_code=400)


@app.post("/api/mine/fra-treff/{uuid}")
def api_mine_fra_treff(uuid: str) -> JSONResponse:
    d = mine.fra_treff(uuid, "lagret")
    if d is None:
        return JSONResponse({"feil": "fant ikke stillingen"}, status_code=404)
    return JSONResponse(_med_brev(d))


@app.get("/api/mine/slaa-opp")
def api_mine_slaa_opp(lenke: str) -> JSONResponse:
    return JSONResponse(mine.slaa_opp(lenke))


@app.patch("/api/mine/{id_}")
def api_mine_endre(id_: int, data: dict = Body(...)) -> JSONResponse:
    try:
        d = mine.oppdater(id_, data)
    except ValueError as e:
        return JSONResponse({"feil": str(e)}, status_code=400)
    if d is None:
        return JSONResponse({"feil": "finnes ikke"}, status_code=404)
    return JSONResponse(_med_brev(d))


@app.delete("/api/mine/{id_}")
def api_mine_slett(id_: int) -> JSONResponse:
    mine.slett(id_)
    return JSONResponse({"ok": True})


@app.get("/api/mine/{id_}/brev")
def api_mine_brev(id_: int) -> JSONResponse:
    d = mine.hent(id_)
    brev = _brevsti(d) if d else None
    if brev is None:
        return JSONResponse({"feil": "ingen soknadsbrev"}, status_code=404)
    return JSONResponse({"tekst": brev.read_text(encoding="utf-8")})


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return SIDE


SIDE = """<!doctype html>
<html lang="no"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Jobbsøk</title>
<style>
  :root {
    --bg:#f7f7f5; --kort:#fff; --tekst:#1a1a18; --svak:#6b6b66; --kant:#e3e3de;
    --aksent:#2f6f4e; --aksent-svak:#e8f2ec; --haster:#b4432c; --haster-svak:#fbeae6;
    --skygge:0 1px 2px rgba(0,0,0,.05), 0 4px 12px rgba(0,0,0,.04);
  }
  @media (prefers-color-scheme:dark){ :root{
    --bg:#161614; --kort:#201f1d; --tekst:#ecebe7; --svak:#9a9992; --kant:#332f2b;
    --aksent:#7fc0a0; --aksent-svak:#1e2f27; --haster:#e58f78; --haster-svak:#31201c;
    --skygge:0 1px 2px rgba(0,0,0,.3), 0 4px 12px rgba(0,0,0,.25);
  }}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--tekst);
    font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;}
  .wrap{max-width:1180px;margin:0 auto;padding:28px 22px 80px}
  h1{font-size:26px;margin:0 0 4px;letter-spacing:-.02em}
  .undertittel{color:var(--svak);margin:0 0 26px;font-size:14px}

  .filterrad{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:10px}
  .filterrad + .filterrad{margin-bottom:22px}
  .merkelapp{font-size:11px;text-transform:uppercase;letter-spacing:.07em;
    color:var(--svak);margin-right:2px;min-width:64px}
  .chip{border:1px solid var(--kant);background:var(--kort);color:var(--tekst);
    padding:5px 12px;border-radius:999px;cursor:pointer;font-size:13px;
    transition:all .12s;font-family:inherit}
  .chip:hover{border-color:var(--aksent)}
  .chip.på{background:var(--aksent);border-color:var(--aksent);color:#fff;font-weight:500}
  .chip.stor{padding:6px 16px;font-weight:500}
  .nivanote{color:var(--svak);font-size:12.5px;margin-left:4px}
  .lapp.utforsk{background:transparent;border:1px dashed var(--kant);
    color:var(--svak);font-style:italic}
  input[type=search]{flex:1;min-width:200px;padding:7px 13px;border-radius:999px;
    border:1px solid var(--kant);background:var(--kort);color:var(--tekst);
    font:inherit;font-size:13px}
  input[type=search]:focus{outline:2px solid var(--aksent);outline-offset:-1px}

  h2{font-size:15px;margin:32px 0 3px;letter-spacing:-.01em;
     display:flex;align-items:baseline;gap:9px}
  h2 .antall{font-size:12px;color:var(--svak);font-weight:400}
  .gruppenote{color:var(--svak);font-size:13px;margin:0 0 14px}

  .kort{background:var(--kort);border:1px solid var(--kant);border-radius:11px;
    padding:15px 17px;margin-bottom:9px;box-shadow:var(--skygge);
    display:grid;grid-template-columns:52px 1fr auto;gap:15px;align-items:start}
  .kort.behandlet{opacity:.45}
  .score{font-size:20px;font-weight:600;text-align:center;line-height:1.1;
    color:var(--aksent);padding-top:1px}
  .score small{display:block;font-size:9px;color:var(--svak);font-weight:400;
    text-transform:uppercase;letter-spacing:.06em;margin-top:1px}
  .tittel{font-weight:600;margin:0 0 3px;font-size:15px;letter-spacing:-.01em}
  .tittel a{color:inherit;text-decoration:none}
  .tittel a:hover{color:var(--aksent);text-decoration:underline}
  .meta{color:var(--svak);font-size:13px;margin-bottom:8px}
  .lapper{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
  .lapp{font-size:11px;padding:2.5px 9px;border-radius:999px;
    background:var(--aksent-svak);color:var(--aksent);font-weight:500}
  .lapp.type{background:transparent;border:1px solid var(--kant);color:var(--svak)}
  .lapp.mangler{background:transparent;border:1px dashed var(--kant);color:var(--svak)}
  .frist{white-space:nowrap;font-size:12.5px;color:var(--svak);text-align:right}
  .frist.haster{color:var(--haster);font-weight:600}
  .frist .dager{display:block;font-size:11px}
  .knapper{display:flex;gap:5px;margin-top:9px;justify-content:flex-end}
  .knapp{border:1px solid var(--kant);background:transparent;color:var(--svak);
    font-size:11.5px;padding:3.5px 10px;border-radius:6px;cursor:pointer;
    font-family:inherit;transition:all .12s}
  .knapp:hover{border-color:var(--aksent);color:var(--aksent)}
  .knapp.på{background:var(--aksent);border-color:var(--aksent);color:#fff}
  .detaljer{grid-column:1/-1;margin-top:11px;padding-top:12px;
    border-top:1px solid var(--kant);font-size:13.5px;display:none}
  .kort.åpen .detaljer{display:block}
  .detaljer h4{margin:11px 0 4px;font-size:11px;text-transform:uppercase;
    letter-spacing:.07em;color:var(--svak);font-weight:600}
  .detaljer h4:first-child{margin-top:0}
  .annonsetekst{white-space:pre-wrap;max-height:290px;overflow-y:auto;
    background:var(--bg);padding:11px 13px;border-radius:7px;font-size:13px;
    line-height:1.55}
  code{background:var(--bg);padding:1.5px 6px;border-radius:4px;font-size:12px}
  .toggle{background:none;border:none;color:var(--svak);cursor:pointer;
    font-size:12px;padding:0;margin-top:7px;font-family:inherit;text-align:left}
  .toggle:hover{color:var(--aksent)}
  .tomt{color:var(--svak);font-style:italic;padding:14px 0;font-size:13.5px}
  .faner{display:flex;gap:4px;margin:0 0 24px;border-bottom:1px solid var(--kant)}
  .fane{background:none;border:none;border-bottom:2px solid transparent;
    color:var(--svak);font:inherit;font-size:14px;font-weight:500;
    padding:8px 14px;margin-bottom:-1px;cursor:pointer}
  .fane:hover{color:var(--tekst)}
  .fane.på{color:var(--aksent);border-bottom-color:var(--aksent)}
  .fane .antall{font-size:11.5px;color:var(--svak);font-weight:400;margin-left:4px}
  .skjult{display:none !important}

  .nyform{background:var(--kort);border:1px solid var(--kant);border-radius:11px;
    padding:15px 17px;margin-bottom:22px;box-shadow:var(--skygge);
    display:grid;grid-template-columns:2fr 1.4fr 1fr;gap:9px}
  .nyform .hel{grid-column:1/-1}
  .nyform h3{margin:0;font-size:13px;grid-column:1/-1}
  .felt{width:100%;padding:7px 11px;border-radius:7px;border:1px solid var(--kant);
    background:var(--bg);color:var(--tekst);font:inherit;font-size:13px}
  .felt:focus{outline:2px solid var(--aksent);outline-offset:-1px}
  textarea.felt{resize:vertical;min-height:34px}
  .nyform .bunn{grid-column:1/-1;display:flex;gap:9px;align-items:center}
  .hovedknapp{background:var(--aksent);color:#fff;border:none;border-radius:7px;
    padding:7px 16px;font:inherit;font-size:13px;font-weight:500;cursor:pointer}
  .hovedknapp:disabled{opacity:.5;cursor:default}
  .hint{color:var(--svak);font-size:12px}

  .mkort{background:var(--kort);border:1px solid var(--kant);border-radius:11px;
    padding:14px 17px;margin-bottom:9px;box-shadow:var(--skygge);
    border-left:4px solid var(--st,var(--kant))}
  .mkort .topp{display:flex;justify-content:space-between;gap:12px;align-items:start}
  .mkort .datoer{color:var(--svak);font-size:12.5px;text-align:right;white-space:nowrap}
  .statusrad{display:flex;flex-wrap:wrap;gap:5px;margin:10px 0 0}
  .stknapp{border:1px solid var(--kant);background:transparent;color:var(--svak);
    font:inherit;font-size:12px;padding:4px 11px;border-radius:999px;cursor:pointer}
  .stknapp:hover{border-color:var(--st);color:var(--st)}
  .stknapp.på{background:var(--st);border-color:var(--st);color:#fff;font-weight:500}
  .mkort .ekstra{display:grid;grid-template-columns:1fr 220px;gap:8px;margin-top:10px}
  .mkort .handlinger{display:flex;gap:6px;margin-top:9px;align-items:center}
  .lenkeknapp{background:none;border:none;color:var(--svak);font:inherit;
    font-size:12px;padding:0;cursor:pointer}
  .lenkeknapp:hover{color:var(--aksent)}
  .lenkeknapp.fare:hover{color:var(--haster)}
  .brev{white-space:pre-wrap;background:var(--bg);padding:12px 14px;border-radius:7px;
    font-size:13px;margin-top:10px;max-height:420px;overflow-y:auto}
  [data-st=lagret]{--st:#6b6b66} [data-st=soekt]{--st:#2f6a9e}
  [data-st=intervju]{--st:#9a6a12} [data-st=fikk_ikke]{--st:#b4432c}
  [data-st=fikk]{--st:#2f8a4e}
  @media (prefers-color-scheme:dark){
    [data-st=lagret]{--st:#9a9992} [data-st=soekt]{--st:#6fa8dc}
    [data-st=intervju]{--st:#d9a645} [data-st=fikk_ikke]{--st:#e58f78}
    [data-st=fikk]{--st:#7fc0a0}
    .stknapp.på{color:#161614}
  }
  @media (max-width:640px){
    .nyform{grid-template-columns:1fr}
    .mkort .ekstra{grid-template-columns:1fr}
    .kort{grid-template-columns:44px 1fr}
    .frist{grid-column:2;text-align:left;margin-top:5px}
  }
</style></head><body>
<div class="wrap">
  <h1>Jobbsøk</h1>
  <p class="undertittel" id="undertittel">Laster…</p>

  <nav class="faner">
    <button class="fane på" data-fane="stillinger">Stillinger</button>
    <button class="fane" data-fane="mine">Mine søknader<span class="antall" id="mineantall"></span></button>
  </nav>

  <section id="mine" class="skjult">
    <form class="nyform" id="nyform" autocomplete="off">
      <h3>Legg til en stilling</h3>
      <input class="felt hel" name="lenke" placeholder="Lim inn lenke til stillingen — tittel og firma fylles inn hvis de finnes" type="url">
      <input class="felt" name="tittel" placeholder="Stillingstittel">
      <input class="felt" name="firma" placeholder="Firma">
      <select class="felt" name="status" id="nystatus"></select>
      <textarea class="felt hel" name="notat" rows="1" placeholder="Notat (valgfritt) — kontaktperson, hva du la vekt på, …"></textarea>
      <div class="bunn">
        <button class="hovedknapp" type="submit">Legg til</button>
        <span class="hint" id="nyhint"></span>
      </div>
    </form>
    <div class="filterrad" id="minefilter"></div>
    <div id="mineliste"></div>
  </section>

  <section id="stillinger">
  <div class="filterrad">
    <span class="merkelapp">Visning</span>
    <button class="chip stor på" data-niva="anbefalt">Anbefalt</button>
    <button class="chip stor" data-niva="alle">Utforsk mer</button>
    <span class="nivanote" id="nivanote"></span>
  </div>
  <div class="filterrad">
    <span class="merkelapp">Fagfelt</span>
    <span id="kategorifilter"></span>
  </div>
  <div class="filterrad">
    <span class="merkelapp">Frist</span>
    <button class="chip på" data-frist="alle">Alle</button>
    <button class="chip" data-frist="3">Innen 3 dager</button>
    <button class="chip" data-frist="7">Innen en uke</button>
    <button class="chip" data-frist="30">Innen en måned</button>
    <span style="width:14px"></span>
    <button class="chip på" data-status="åpne">Skjul behandlede</button>
    <input type="search" id="sok" placeholder="Søk i tittel, firma eller annonsetekst…">
  </div>

  <div id="innhold"></div>
  </section>
</div>

<script>
const GRUPPER = [["sommerjobb","Sommerjobb & internship","Det du primært er ute etter"],
                 ["deltid","Deltid & studentstilling","Ved siden av studiene"],
                 ["heltid","Heltid","Tatt med fordi de er faglig svært relevante"]];
const KATEGORI = {kjerne:"Robotikk", ml:"AI/ML", data:"Data", software:"Software"};
let MINE = [], STATUSER = {}, MINE_UUID = new Set(), mineFilter = "alle", fane = "stillinger";
let ALLE = [], valgtKat = new Set(), fristFilter = "alle", skjulBehandlet = true,
    sokeord = "", niva = "anbefalt";

function esc(s){ return (s??"").toString().replace(/[&<>"]/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }

function passerer(j){
  if (niva === "anbefalt" && j.niva !== "anbefalt") return false;
  if (skjulBehandlet && (j.status === "soekt" || j.status === "forkastet")) return false;
  if (valgtKat.size && !j.kategorier.some(k => valgtKat.has(k))) return false;
  if (fristFilter !== "alle"){
    if (j.dager_igjen === null || j.dager_igjen > +fristFilter) return false;
  }
  if (sokeord){
    const hay = (j.tittel+" "+j.arbeidsgiver+" "+j.tekst).toLowerCase();
    if (!hay.includes(sokeord)) return false;
  }
  return true;
}

function kortHtml(j){
  const haster = j.dager_igjen !== null && j.dager_igjen <= 7;
  const behandlet = j.status === "soekt" || j.status === "forkastet";
  const lapper = [
    ...j.kategorier.map(k => `<span class="lapp">${esc(KATEGORI[k]||k)}</span>`),
    ...j.typeord.slice(0,2).map(t => `<span class="lapp type">${esc(t)}</span>`),
    j.sprak === "en" ? '<span class="lapp type">engelsk</span>' : "",
    j.niva === "utforsk" ? '<span class="lapp utforsk">lavere treffsikkerhet</span>' : "",
    ...j.du_mangler.slice(0,3).map(m => `<span class="lapp mangler">mangler: ${esc(m)}</span>`),
  ].filter(Boolean).join("");

  const frist = j.dager_igjen === null
    ? `<div class="frist">${esc(j.frist)}</div>`
    : `<div class="frist ${haster?"haster":""}">${esc(j.frist)}
         <span class="dager">${j.dager_igjen} dager igjen</span></div>`;

  return `<div class="kort ${behandlet?"behandlet":""}" data-uuid="${esc(j.uuid)}">
    <div class="score">${j.score.toFixed(0)}<small>score</small></div>
    <div>
      <p class="tittel"><a href="${esc(j.sokelenke)}" target="_blank" rel="noopener">${esc(j.tittel)}</a></p>
      <div class="meta">${esc(j.arbeidsgiver)} · ${esc(j.kommune)} · ${esc(j.stillingsprosent)}${j.ansettelsesform?" · "+esc(j.ansettelsesform):""}</div>
      <div class="lapper">${lapper}</div>
      <button class="toggle">Vis annonsen ▾</button>
    </div>
    <div>
      ${frist}
      <div class="knapper">
        <button class="knapp ${MINE_UUID.has(j.uuid)?"på":""}" data-lagre="1"
          title="Legg i Mine søknader">${MINE_UUID.has(j.uuid)?"★ Lagret":"☆ Lagre"}</button>
        <button class="knapp ${j.status==="interessant"?"på":""}" data-sett="interessant">Interessant</button>
        <button class="knapp ${j.status==="soekt"?"på":""}" data-sett="soekt">Søkt</button>
        <button class="knapp ${j.status==="forkastet"?"på":""}" data-sett="forkastet">Nei</button>
      </div>
    </div>
    <div class="detaljer">
      <h4>Hvorfor denne scoren</h4>
      Fagfelt ${j.fag.toFixed(2)} · stillingstype ${j.type_score.toFixed(2)} · semantisk likhet ${j.semantisk.toFixed(3)}
      ${j.du_matcher.length ? `<h4>Du matcher</h4>${j.du_matcher.map(x=>`<code>${esc(x)}</code>`).join(" ")}` : ""}
      ${j.du_mangler.length ? `<h4>Nevnes, men står ikke i CV-en din</h4>${j.du_mangler.map(x=>`<code>${esc(x)}</code>`).join(" ")}` : ""}
      ${j.merknader.length ? `<h4>Merk</h4>${j.merknader.map(esc).join("<br>")}` : ""}
      <h4>Nøkkelord de bruker</h4>${j.buzzwords.map(x=>`<code>${esc(x)}</code>`).join(" ")}
      <h4>Annonsetekst</h4><div class="annonsetekst">${esc(j.tekst)}</div>
    </div>
  </div>`;
}

function tegn(){
  if (fane === "mine") return tegnMine();
  const synlig = ALLE.filter(passerer);
  const anb = ALLE.filter(j => j.niva === "anbefalt").length;
  const tot = niva === "anbefalt" ? anb : ALLE.length;
  document.getElementById("undertittel").textContent =
    `${synlig.length} av ${tot} stillinger · sist oppdatert ${ALLE[0]?.dato ?? "–"}`;
  document.getElementById("nivanote").textContent = niva === "anbefalt"
    ? `${ALLE.length - anb} flere bak «Utforsk mer»`
    : "Viser også treff med lavere sikkerhet — mer å bla i, mer støy";

  document.getElementById("innhold").innerHTML = GRUPPER.map(([id,navn,note])=>{
    const rader = synlig.filter(j => j.gruppe === id);
    return `<h2>${navn}<span class="antall">${rader.length}</span></h2>
      <p class="gruppenote">${note}</p>
      ${rader.length ? rader.map(kortHtml).join("")
                     : '<p class="tomt">Ingen treff med disse filtrene.</p>'}`;
  }).join("");
}

document.addEventListener("click", async e => {
  if (e.target.dataset.fane){ visFane(e.target.dataset.fane); return; }
  if (e.target.dataset.minefilter){ mineFilter = e.target.dataset.minefilter; tegnMine(); return; }
  const mk = e.target.closest(".mkort");
  if (mk){
    const id = +mk.dataset.id;
    if (e.target.dataset.nyst){ await endreMine(id, {status: e.target.dataset.nyst}); return; }
    if (e.target.dataset.slett){
      const m = MINE.find(m => m.id === id);
      if (confirm(`Fjerne «${m.tittel || m.lenke}» fra Mine søknader?`)){
        await fetch(`/api/mine/${id}`, {method:"DELETE"});
        await hentMine(); tegn();
      }
      return;
    }
    if (e.target.dataset.brev){
      const boks = mk.querySelector(".brev");
      if (!boks.classList.contains("skjult")) { boks.classList.add("skjult"); return; }
      const r = await fetch(`/api/mine/${id}/brev`).then(r => r.json());
      boks.textContent = r.tekst ?? "Fant ikke søknadsbrevet.";
      boks.classList.remove("skjult"); return;
    }
    return;
  }
  const kort = e.target.closest(".kort");
  if (e.target.classList.contains("toggle")){
    kort.classList.toggle("åpen");
    e.target.textContent = kort.classList.contains("åpen") ? "Skjul annonsen ▴" : "Vis annonsen ▾";
    return;
  }
  if (e.target.dataset.sett){
    const uuid = kort.dataset.uuid, jobb = ALLE.find(j => j.uuid === uuid);
    // Klikk paa samme knapp igjen nullstiller status.
    const ny = jobb.status === e.target.dataset.sett ? "ny" : e.target.dataset.sett;
    await fetch(`/api/status/${uuid}/${ny}`, {method:"POST"});
    jobb.status = ny;
    if (ny === "soekt") await hentMine();
    tegn();
    return;
  }
  if (e.target.dataset.lagre){
    const uuid = kort.dataset.uuid;
    if (MINE_UUID.has(uuid)) { visFane("mine"); return; }
    await fetch(`/api/mine/fra-treff/${uuid}`, {method:"POST"});
    await hentMine(); tegn(); return;
  }
  if (e.target.dataset.niva){
    niva = e.target.dataset.niva;
    document.querySelectorAll("[data-niva]").forEach(b =>
      b.classList.toggle("på", b === e.target));
    tegn(); return;
  }
  if (e.target.dataset.frist){
    fristFilter = e.target.dataset.frist;
    document.querySelectorAll("[data-frist]").forEach(b =>
      b.classList.toggle("på", b === e.target));
    tegn(); return;
  }
  if (e.target.dataset.status){
    skjulBehandlet = !skjulBehandlet;
    e.target.classList.toggle("på", skjulBehandlet);
    e.target.textContent = skjulBehandlet ? "Skjul behandlede" : "Viser alle";
    tegn(); return;
  }
  if (e.target.dataset.kat){
    const k = e.target.dataset.kat;
    valgtKat.has(k) ? valgtKat.delete(k) : valgtKat.add(k);
    e.target.classList.toggle("på", valgtKat.has(k));
    tegn(); return;
  }
});

let sokeTimer;
document.getElementById("sok").addEventListener("input", e => {
  clearTimeout(sokeTimer);
  sokeTimer = setTimeout(() => { sokeord = e.target.value.toLowerCase().trim(); tegn(); }, 150);
});

// ---------- Mine soknader ----------
const STATUS_REKKE = ["lagret","soekt","intervju","fikk_ikke","fikk"];

async function hentMine(){
  const r = await fetch("/api/mine").then(r => r.json());
  STATUSER = r.statuser; MINE = r.soknader;
  MINE_UUID = new Set(MINE.filter(m => m.uuid).map(m => m.uuid));
  document.getElementById("mineantall").textContent = MINE.length || "";
  const sel = document.getElementById("nystatus");
  if (!sel.options.length) sel.innerHTML = STATUS_REKKE.map(k =>
    `<option value="${k}" ${k==="soekt"?"selected":""}>${esc(STATUSER[k])}</option>`).join("");
}

async function endreMine(id, data){
  const r = await fetch(`/api/mine/${id}`, {method:"PATCH",
    headers:{"Content-Type":"application/json"}, body: JSON.stringify(data)});
  if (r.ok){ const ny = await r.json(); MINE = MINE.map(m => m.id === id ? ny : m); }
  if ("status" in data) tegnMine();
}

function dato(s){ if (!s) return ""; const [y,m,d] = s.slice(0,10).split("-"); return `${+d}.${+m}.${y}`; }

function mkortHtml(m){
  const lenke = m.lenke ? `<a href="${esc(m.lenke)}" target="_blank" rel="noopener">${esc(m.tittel || m.lenke)}</a>`
                        : esc(m.tittel || "(uten tittel)");
  const datoer = [m.sokt_dato ? `søkt ${dato(m.sokt_dato)}` : `lagret ${dato(m.opprettet)}`,
                  m.frist ? `frist ${esc(m.frist)}` : ""].filter(Boolean).join("<br>");
  return `<div class="mkort" data-id="${m.id}" data-st="${m.status}">
    <div class="topp">
      <div>
        <p class="tittel">${lenke}</p>
        <div class="meta" style="margin:0">${esc(m.firma || "")}</div>
      </div>
      <div class="datoer">${datoer}</div>
    </div>
    <div class="statusrad">${STATUS_REKKE.map(k =>
      `<button class="stknapp ${m.status===k?"på":""}" data-st="${k}" data-nyst="${k}">${esc(STATUSER[k])}</button>`).join("")}</div>
    <div class="ekstra">
      <textarea class="felt" rows="1" data-felt="notat" placeholder="Notat — svar, kontaktperson, intervjudato …">${esc(m.notat || "")}</textarea>
      <input class="felt" data-felt="mappe" value="${esc(m.mappe || "")}" placeholder="Mappe i soknader/ (valgfritt)">
    </div>
    <div class="handlinger">
      ${m.har_brev ? '<button class="lenkeknapp" data-brev="1">Vis søknadsbrev</button> ·' : ""}
      <button class="lenkeknapp fare" data-slett="1">Fjern</button>
    </div>
    <div class="brev skjult"></div>
  </div>`;
}

function tegnMine(){
  const tell = Object.fromEntries(STATUS_REKKE.map(k => [k, MINE.filter(m => m.status === k).length]));
  const svart = tell.fikk + tell.fikk_ikke;
  document.getElementById("undertittel").textContent = MINE.length
    ? `${MINE.length} stillinger · ${tell.soekt} venter på svar · ${svart} har svart`
    : "Ingen stillinger lagret ennå";
  document.getElementById("minefilter").innerHTML =
    `<span class="merkelapp">Vis</span><button class="chip ${mineFilter==="alle"?"på":""}" data-minefilter="alle">Alle ${MINE.length}</button>` +
    STATUS_REKKE.filter(k => tell[k]).map(k =>
      `<button class="chip ${mineFilter===k?"på":""}" data-minefilter="${k}">${esc(STATUSER[k])} ${tell[k]}</button>`).join("");
  const rader = MINE.filter(m => mineFilter === "alle" || m.status === mineFilter)
    .sort((a,b) => STATUS_REKKE.indexOf(a.status) - STATUS_REKKE.indexOf(b.status)
                   || (b.endret||"").localeCompare(a.endret||""));
  document.getElementById("mineliste").innerHTML = rader.length ? rader.map(mkortHtml).join("")
    : '<p class="tomt">Ingenting her ennå. Lim inn en lenke over, eller trykk «☆ Lagre» / «Søkt» på en stilling under Stillinger.</p>';
}

function visFane(f){
  fane = f;
  document.querySelectorAll("[data-fane]").forEach(b => b.classList.toggle("på", b.dataset.fane === f));
  document.getElementById("mine").classList.toggle("skjult", f !== "mine");
  document.getElementById("stillinger").classList.toggle("skjult", f !== "stillinger");
  history.replaceState(null, "", f === "mine" ? "#mine" : location.pathname);
  tegn();
}

// Notat og mappe lagres naar feltet forlates.
document.getElementById("mineliste").addEventListener("change", e => {
  const mk = e.target.closest(".mkort");
  if (mk && e.target.dataset.felt)
    endreMine(+mk.dataset.id, {[e.target.dataset.felt]: e.target.value}).then(() => {
      if (e.target.dataset.felt === "mappe") tegnMine();
    });
});

const nyform = document.getElementById("nyform");
const nyhint = document.getElementById("nyhint");
nyform.lenke.addEventListener("change", async () => {
  const lenke = nyform.lenke.value.trim();
  if (!lenke || (nyform.tittel.value && nyform.firma.value)) return;
  nyhint.textContent = "Henter tittel …";
  const r = await fetch(`/api/mine/slaa-opp?lenke=${encodeURIComponent(lenke)}`).then(r => r.json()).catch(() => ({}));
  if (r.tittel && !nyform.tittel.value) nyform.tittel.value = r.tittel;
  if (r.firma && !nyform.firma.value) nyform.firma.value = r.firma;
  nyhint.textContent = r.tittel ? "" : "Fant ikke tittel automatisk — skriv den inn selv.";
});
nyform.addEventListener("submit", async e => {
  e.preventDefault();
  const data = Object.fromEntries(new FormData(nyform));
  if (!data.lenke && !data.tittel){ nyhint.textContent = "Legg inn en lenke eller en tittel."; return; }
  const knapp = nyform.querySelector("button"); knapp.disabled = true;
  const r = await fetch("/api/mine", {method:"POST", headers:{"Content-Type":"application/json"},
    body: JSON.stringify(data)});
  knapp.disabled = false;
  if (!r.ok){ nyhint.textContent = "Noe gikk galt — prøv igjen."; return; }
  const status = nyform.status.value; nyform.reset(); nyform.status.value = status;
  nyhint.textContent = "Lagt til.";
  await hentMine(); tegnMine();
});

const mineKlar = hentMine();

fetch("/api/treff").then(r => r.json()).then(async data => {
  await mineKlar;
  ALLE = data;
  const finnes = new Set(data.flatMap(j => j.kategorier));
  document.getElementById("kategorifilter").innerHTML =
    Object.entries(KATEGORI).filter(([k]) => finnes.has(k))
      .map(([k,n]) => `<button class="chip" data-kat="${k}">${n}</button>`).join(" ");
  if (location.hash === "#mine") visFane("mine"); else tegn();
});
</script></body></html>"""


def main() -> None:
    import uvicorn

    print("Jobbsøk kjører på http://localhost:8000  (Ctrl+C for å stoppe)")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()
