"""Rangerer stillinger mot profilen din - helt uten LLM.

Scoren bygges av fire deler som alle er sporbare i rapporten:

  fag       vektede treff paa fagord fra preferanser.yaml (tittel teller dobbelt)
  type      om stillingen er sommerjobb/internship/deltid, som du prioriterer
  semantisk cosinuslikhet mellom profilteksten din og annonseteksten
  straff    trekk for ord du ikke vil ha

I tillegg trekkes det ut "buzzwords" per annonse med TF-IDF mot alle andre
annonser i basen, og en enkel gap-analyse viser hva du matcher og hva du mangler.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "data" / "jobs.db"

# Norske og engelske fyllord som aldri er interessante som buzzword.
STOPP = set("""
og i jeg det at en et den til er som paa de med han av ikke der saa var meg seg
men ett har om vi min mitt ha hun naa over da ved fra du ut sin dem oss opp man
kan hans hvor eller hva skal selv her alle vil bli ble noen eller etter mot
under andre for hos ogsaa mer helt siden hver denne disse vaare vaart deres
dette slik samt blant fram fram gjennom innen mellom uten
the and for with you are our that this will have from your not but they can all
has more who what when where how why job work role team about into out per via
en de la el los las un una y o
stilling stillingen soker soke søker søke soknad søknad arbeid arbeidsoppgaver
vi du oss dere ønsker oensker gjerne blant annet også ogsaa samt være vaere
god gode godt stor stort ny nye erfaring erfaringer kompetanse ansvar
mulighet muligheter trenger jobber jobbe bygger bygge elsker tilbyr får faar
ser kommer gjør gjoere bruker bruke setter gir tar må maa bør boer kan vil
din ditt dine vår vaar vårt vaart våre vaare deg dere hos som ved
""".split())

TEKNOLOGI_ORD = set("""
python java kotlin javascript typescript rust go golang scala ruby php swift
c c++ c# vhdl verilog matlab r julia sql nosql bash powershell
ros ros2 gazebo moveit slam opencv pointcloud lidar radar imu kalman
tensorflow pytorch keras scikit-learn sklearn numpy pandas jax huggingface
transformers llm rag langchain mlops mlflow kubeflow onnx cuda
fastapi flask django spring express node react vue angular svelte
docker kubernetes terraform ansible jenkins github gitlab ci cd
aws azure gcp lambda s3 redshift snowflake bigquery databricks
kafka airflow dbt spark hadoop elasticsearch postgres postgresql mysql
mongodb redis sqlite grafana prometheus datadog
linux ubuntu debian git jira confluence figma solidworks autocad catia
plc scada modbus canbus mqtt zigbee lora embedded rtos freertos
simulink labview altium kicad fpga fpgas vivado questa
""".split())


@dataclass
class Treff:
    uuid: str
    tittel: str
    arbeidsgiver: str
    kommune: str
    frist: str | None
    lenke: str
    sokelenke: str
    stillingsprosent: str
    ansettelsesform: str
    yrke: str
    score: float
    fag: float
    type_score: float
    semantisk: float
    straff: float
    trefford: dict = field(default_factory=dict)
    buzzwords: list = field(default_factory=list)
    du_matcher: list = field(default_factory=list)
    du_mangler: list = field(default_factory=list)
    merknader: list = field(default_factory=list)
    tekst: str = ""
    sprak: str = "no"
    prioritert: bool = False
    typeord: list = field(default_factory=list)
    niva: str = "anbefalt"   # anbefalt | utforsk


def load_prefs() -> dict:
    with open(ROOT / "profil" / "preferanser.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_profil() -> dict:
    with open(ROOT / "profil" / "profil.json", encoding="utf-8") as f:
        return json.load(f)


_ORD = re.compile(r"[\wæøå+#.-]{2,}", re.UNICODE)


def tokens(text: str) -> list[str]:
    """Ord uten hengende skilletegn, men med c++, c# og bindestrek-ord intakt."""
    ut = []
    for t in _ORD.findall(text.lower()):
        t = t.strip(".,;:!?()[]{}\"'-_/")
        if len(t) >= 2 and not t.isdigit():
            ut.append(t)
    return ut


def _count_terms(haystack: str, terms: list[str]) -> list[str]:
    """Finner hvilke av termene som faktisk staar i teksten (helord)."""
    found = []
    for t in terms:
        t_low = t.lower().strip()
        if not t_low:
            continue
        # Flerordsuttrykk: enkelt delstrengsok. Enkeltord: helordsgrense.
        if " " in t_low or "-" in t_low:
            if t_low in haystack:
                found.append(t)
        elif re.search(rf"(?<![a-z0-9æøå]){re.escape(t_low)}(?![a-z0-9æøå])", haystack):
            found.append(t)
    return found


def detect_sprak(tekst: str) -> str:
    """Grov, men treffsikker nok: teller norske funksjonsord mot engelske."""
    t = tekst.lower()
    no = sum(t.count(f" {w} ") for w in ("og", "til", "med", "som", "for", "vi", "du", "ikke", "eller"))
    en = sum(t.count(f" {w} ") for w in ("and", "the", "with", "you", "for", "we", "our", "not", "or"))
    return "en" if en > no * 1.3 else "no"


class Matcher:
    def __init__(self, prefs: dict, profil: dict):
        self.prefs = prefs
        self.profil = profil

        # Alle ferdighetene dine, flatet ut, til gap-analysen.
        self.mine_ferdigheter = set()
        for gruppe in profil["ferdigheter"].values():
            self.mine_ferdigheter |= {s.lower() for s in gruppe}
        for u in profil["utdanning"]:
            self.mine_ferdigheter |= {s.lower() for s in u.get("stikkord", [])}
        for e in profil["erfaring"]:
            self.mine_ferdigheter |= {s.lower() for s in e.get("stikkord", [])}
            self.mine_ferdigheter |= {s.lower() for s in e.get("teknologi", [])}
        for p in profil["prosjekter"]:
            self.mine_ferdigheter |= {s.lower() for s in p.get("teknologi", [])}

    # ---------- harde filtre ----------
    def avvis(self, ad: dict) -> str | None:
        # Arbeidsgivernavnet er med fordi bransjen ofte avsloerer seg der selv
        # naar tittelen er noytral - "Kvalitetsambassadoer" hos et renholdsbyraa.
        tittel = (ad["title"] or "").lower()
        felt = f"{tittel} {(ad.get('employer') or '').lower()}"
        for ord_ in self.prefs["negativt"]["ekskluder"]:
            if ord_.lower() in felt:
                return f"ekskludert yrke/bransje: {ord_}"
        frist = ad.get("application_due")
        if frist:
            d = _parse_frist(frist)
            if d and d < date.today():
                return f"soknadsfristen gikk ut {d.isoformat()}"
        return None

    # ---------- fagscore ----------
    def fagscore(self, ad: dict) -> tuple[float, dict]:
        tittel = (ad["title"] or "").lower()
        tekst = (ad["description"] or "").lower()
        yrke = f"{ad.get('occupation_l1') or ''} {ad.get('occupation_l2') or ''}".lower()
        try:
            esco = " ".join(json.loads(ad.get("esco") or "[]")).lower()
        except Exception:
            esco = ""
        hay = f"{tekst} {yrke} {esco}"

        raa = 0.0
        trefford: dict[str, list[str]] = {}
        for navn, gruppe in self.prefs["fagfelt"].items():
            vekt = float(gruppe["vekt"])
            i_tekst = _count_terms(hay, gruppe["ord"])
            i_tittel = _count_terms(tittel, gruppe["ord"])
            if i_tekst or i_tittel:
                trefford[navn] = sorted(set(i_tekst) | set(i_tittel))
            # Titteltreff veier dobbelt - staar det i tittelen, handler jobben om det.
            raa += vekt * (len(set(i_tekst)) + 2 * len(set(i_tittel)))

        # Metning: 24 vektede poeng er full uttelling. Lavere tak gjorde at
        # for mange annonser klumpet seg paa 1.0 og mistet innbyrdes rangering.
        return min(1.0, raa / 24.0), trefford

    # ---------- stillingstype ----------
    def typescore(self, ad: dict) -> tuple[float, list[str]]:
        felt = " ".join(
            str(ad.get(k) or "")
            for k in ("title", "description", "extent", "engagementtype")
        ).lower()
        prioritert = self.prefs["stillingstype"]["prioritert"]
        traff = _count_terms(felt, prioritert)
        if traff:
            return 1.0, traff
        if (ad.get("extent") or "").lower().startswith("deltid"):
            return 0.85, ["deltid"]
        return (0.35, []) if self.prefs["stillingstype"]["godta_heltid"] else (0.0, [])

    # ---------- straff ----------
    def straffscore(self, ad: dict) -> tuple[float, list[str]]:
        felt = f"{ad['title']} {ad['description']}".lower()
        neg = self.prefs["negativt"]["straff"]
        traff = _count_terms(felt, neg["ord"])
        sum_ = float(neg["vekt"]) * len(traff)

        # Senioritet vurderes kun paa tittelen. En "Senior Engineer"-stilling er
        # ikke feil felt, bare feil erfaringsnivaa - derfor et fast trekk og
        # ikke ett per treffende ord.
        tittel = (ad["title"] or "").lower()
        sen = self.prefs["negativt"].get("senioritet")
        if sen:
            sen_traff = _count_terms(tittel, sen["ord"])
            if sen_traff:
                sum_ += float(sen["vekt"])
                traff = traff + [f"senioritet: {sen_traff[0]}"]

        # Juniorbonus: gis naar stillingen eksplisitt inviterer studenter eller
        # nyutdannede, enten i tittelen eller i annonseteksten.
        jun = self.prefs.get("juniorbonus")
        if jun:
            jun_traff = _count_terms(tittel, jun["ord"]) or _count_terms(
                (ad["description"] or "").lower(), jun["ord"]
            )
            if jun_traff:
                sum_ += float(jun["vekt"])
                traff = traff + [f"junior: {jun_traff[0]}"]
        return sum_, traff

    # ---------- gap ----------
    def gap(self, ad: dict) -> tuple[list[str], list[str]]:
        tekst = f"{ad['title']} {ad['description']}".lower()
        i_annonsen = {t for t in tokens(tekst) if t in TEKNOLOGI_ORD}
        matcher = sorted(t for t in i_annonsen if t in self.mine_ferdigheter)
        mangler = sorted(t for t in i_annonsen if t not in self.mine_ferdigheter)
        return matcher, mangler

    def merknader(self, ad: dict) -> list[str]:
        tekst = f"{ad['title']} {ad['description']}".lower()
        return _count_terms(tekst, self.prefs["krav"]["merk_som_mangel"])


def _parse_frist(s: str) -> date | None:
    s = (s or "").strip()
    if not s or s.lower() in ("snarest", "asap", "loepende", "fortlopende"):
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[: len(fmt) + 2].strip(), fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except Exception:
        return None


# ---------- TF-IDF buzzwords ----------
def bygg_idf(dokumenter: list[str]) -> dict[str, float]:
    n = len(dokumenter)
    df: Counter = Counter()
    for d in dokumenter:
        df.update(set(tokens(d)) - STOPP)
    return {t: math.log(n / (1 + c)) for t, c in df.items()}


def buzzwords(tekst: str, idf: dict[str, float], topp: int = 12) -> list[str]:
    tf = Counter(t for t in tokens(tekst) if t not in STOPP and len(t) > 2)
    if not tf:
        return []
    maks = max(tf.values())
    poeng = {
        t: (0.5 + 0.5 * c / maks) * idf.get(t, 0.0)
        for t, c in tf.items()
        if not t.isdigit()
    }
    return [t for t, _ in sorted(poeng.items(), key=lambda x: -x[1])[:topp]]
