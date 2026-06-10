"""
_update_analisi_columns.py
==========================
Aggiorna CERT_ANALYSIS_*.xlsx (sheet ANALISI):
  1. Completa tutte le colonne ★ NEW (Cognome, Nome, Email, Codice, Descrizione, Anno, Area, Cluster)
     copiando i valori dalle colonne di origine dove le ★ NEW sono vuote.
  2. Inferisce Area/Cluster dai valori ★ NEW Descrizione mancanti (keyword matching).
  3. Aggiunge colonna "Disponibilità" (AVAILABLE / RESIGNED) basata sulla lista fornita.
  4. Imposta ★ NEW Email per le persone in lista.

Uso:
    python _update_analisi_columns.py [--file CERT_ANALYSIS_xxx.xlsx] [--dry-run]
"""
from __future__ import annotations
import argparse
import glob
import os
import re
import sys
import unicodedata
from difflib import SequenceMatcher

import openpyxl
from openpyxl.styles import PatternFill, Font

# ---------------------------------------------------------------------------
# LISTA PERSONE DISPONIBILI (AVAILABLE)
# Chiave: "cognome" (normalizzato) → (nome normalizzato, email)
# ---------------------------------------------------------------------------
_RAW_AVAILABLE = """
riccardo.capuani	riccardo.capuani@mashfrog.com
valerio.agostini	valerio.agostini@mashfrog.com
fabio.angileri	fabio.angileri@mashfrog.com
piervincenzo.astolfi	piervincenzo.astolfi@mashfrog.com
cristiano.baioni	cristiano.baioni@mashfrog.com
aldo.baldi	aldo.baldi@mashfrog.com
gianfranco.bartoli	gianfranco.bartoli@mashfrog.com
beniamino.belibov	beniamino.belibov@mashfrog.com
riccardo.bello	riccardo.bello@mashfrog.com
guido.bellucci	guido.bellucci@mashfrog.com
andreaguido.benetti	andreaguido.benetti@mashfrog.com
lisa.benvenuti	lisa.benvenuti@mashfrog.com
camilla.beretta	camilla.beretta@mashfrog.com
nicoletta.biassoni	nicoletta.biassoni@mashfrog.com
giuseppe.brigandi	giuseppe.brigandi@mashfrog.com
alessandro.calabro	alessandro.calabro@mashfrog.com
giuseppe.calzetta	giuseppe.calzetta@mashfrog.com
alberto.caon	alberto.caon@mashfrog.com
filippo.capecci	filippo.capecci@mashfrog.com
cindy.cardona	cindy.cardona@mashfrog.com
filippo.cascavilla	filippo.cascavilla@mashfrog.com
cristina.cata	cristina.cata@mashfrog.com
paolo.cavalieri	paolo.cavalieri@mashfrog.com
andreas.cazacu	andreas.cazacu@mashfrog.com
maurizio.cenghialta	maurizio.cenghialta@mashfrog.com
fabio.cereda	fabio.cereda@mashfrog.com
flavia.cianchi	flavia.cianchi@mashfrog.com
mara.ciarniello	mara.ciarniello@mashfrog.com
annarita.cocchiaro	annarita.cocchiaro@mashfrog.com
francesco.coccia	francesco.coccia@mashfrog.com
andrea.colosimo	andrea.colosimo@mashfrog.com
teresa.danna	teresa.danna@mashfrog.com
andrea.delia	andrea.delia@mashfrog.com
davide.deramo	davide.deramo@mashfrog.com
elisa.demattia	elisa.demattia@mashfrog.com
tiziana.deflaviis	tiziana.deflaviis@mashfrog.com
andrea.dellifiori	andrea.dellifiori@mashfrog.com
annalisa.didonna	annalisa.didonna@mashfrog.com
ciro.dimeglio	ciro.dimeglio@mashfrog.com
angelo.dinitto	angelo.dinitto@mashfrog.com
veronica.dossi	veronica.dossi@mashfrog.com
giuseppe.fama	giuseppe.fama@mashfrog.com
christian.faraoni	christian.faraoni@mashfrog.com
francesco.favola	francesco.favola@mashfrog.com
valerio.filosini	valerio.filosini@mashfrog.com
luigi.galileo	luigi.galileo@mashfrog.com
stefano.gattamorta	stefano.gattamorta@mashfrog.com
francesco.giordano	francesco.giordano@mashfrog.com
vittorio.grimaldi	vittorio.grimaldi@mashfrog.com
nizar.guerine	nizar.guerine@mashfrog.com
omar.haroun	omar.haroun@mashfrog.com
enza.ielapi	enza.ielapi@mashfrog.com
angela.ilyukhina	angela.ilyukhina@mashfrog.com
iana.khvorostianaia	iana.khvorostianaia@mashfrog.com
gaetano.lavattiata	gaetano.lavattiata@mashfrog.com
mohamad.lalah	mohamad.lalah@mashfrog.com
carlo.lanciano	carlo.lanciano@mashfrog.com
luca.leone	luca.leone@mashfrog.com
andrea.leoni	andrea.leoni@mashfrog.com
luca.macis	luca.macis@mashfrog.com
alessandra.manci	alessandra.manci@mashfrog.com
andrea.mancini	andrea.mancini@mashfrog.com
fedora.mandracchia	fedora.mandracchia@mashfrog.com
marco.marangelli	marco.marangelli@mashfrog.com
laura.mascitti	laura.mascitti@mashfrog.com
teena.mathew	teena.mathew@mashfrog.com
alessandro.mazzucchelli	alessandro.mazzucchelli@mashfrog.com
rachele.menegoli	rachele.menegoli@mashfrog.com
simone.mereu	simone.mereu@mashfrog.com
francesco.mezzatesta	francesco.mezzatesta@mashfrog.com
arturo.morisco	arturo.morisco@mashfrog.com
giovanni.nuara	giovanni.nuara@mashfrog.com
davide.palluzzi	davide.palluzzi@mashfrog.com
federica.palomba	federica.palomba@mashfrog.com
lorenzo.pannucci	lorenzo.pannucci@mashfrog.com
alessandro.pappalardo	alessandro.pappalardo@mashfrog.com
fabio.pasquarella	fabio.pasquarella@mashfrog.com
lorenzo.pedone	lorenzo.pedone@mashfrog.com
daniele.pedrini	daniele.pedrini@mashfrog.com
alessandro.petitti	alessandro.petitti@mashfrog.com
carla.piu	carla.piu@mashfrog.com
maksym.poplavskyy	maksym.poplavskyy@mashfrog.com
ana.quispe	ana.quispe@mashfrog.com
ivan.rota	ivan.rota@mashfrog.com
riccardo.rotondo	riccardo.rotondo@mashfrog.com
raffaella.sacchetto	raffaella.sacchetto@mashfrog.com
samuele.salines	samuele.salines@mashfrog.com
marta.salvadori	marta.salvadori@mashfrog.com
raffaella.sartori	raffaella.sartori@mashfrog.com
ilaria.segatori	ilaria.segatori@mashfrog.com
lorenzo.stival	lorenzo.stival@mashfrog.com
matteo.tempesta	matteo.tempesta@mashfrog.com
ilaria.tentorio	ilaria.tentorio@mashfrog.com
giusy.toto	giusy.toto@mashfrog.com
adriano.vacca	adriano.vacca@mashfrog.com
emiliano.vacca	emiliano.vacca@mashfrog.com
elisavincenza.venturino	elisavincenza.venturino@mashfrog.com
giuseppe.vitolazzi	giuseppe.vitolazzi@mashfrog.com
luca.vivarelli	luca.vivarelli@mashfrog.com
alaaeldine.yassine	alaaeldine.yassine@mashfrog.com
zienabou.sanda	zienabou.sanda@mashfrog.com
giulia.ziliani	giulia.ziliani@mashfrog.com
giuseppe.comparetti	giuseppe.comparetti@mashfrog.com
stefano.salonia	stefano.salonia@mashfrog.com
paolo.volpe	paolo.volpe@mashfrog.com
giovanni.romeo	giovanni.romeo@mashfrog.com
vincenzo.ziccardi	vincenzo.ziccardi@mashfrog.com
luigi.simeone	luigi.simeone@mashfrog.com
chiara.varriale	chiara.varriale@mashfrog.com
antonio.nardiello	antonio.nardiello@mashfrog.com
emanuele.carbone	emanuele.carbone@mashfrog.com
michelangelo.maglio	michelangelo.maglio@mashfrog.com
mariapaola.castoro	mariapaola.castoro@mashfrog.com
francesco.longo	francesco.longo@mashfrog.com
pietro.ingenito	pietro.ingenito@mashfrog.com
cristina.gaitan	cristina.gaitan@mashfrog.com
daniela.garofalo	daniela.garofalo@mashfrog.com
nicola.carcangiu	nicola.carcangiu@mashfrog.com
alberto.circo	alberto.circo@mashfrog.com
luca.fidenti	luca.fidenti@mashfrog.com
mauro.aroni	mauro.aroni@mashfrog.com
alessio.ficaia	alessio.ficaia@mashfrog.com
marco.martini	marco.martini@mashfrog.com
cosimo.calabrese	cosimo.calabrese@mashfrog.com
christian.mecca	christian.mecca@mashfrog.com
lorenzo.trozzo	lorenzo.trozzo@mashfrog.com
andrea.dicristina	andrea.dicristina@mashfrog.com
maria.santangelo	maria.santangelo@mashfrog.com
sebastiano.romano	sebastiano.romano@mashfrog.com
giovanni.cascio	giovanni.cascio@mashfrog.com
andrea.montemaggio	andrea.montemaggio@mashfrog.com
gabriele.telli	gabriele.telli@mashfrog.com
renato.martone	renato.martone@mashfrog.com
giuseppe.tomasello	giuseppe.tomasello@mashfrog.com
massimo.caramanna	massimo.caramanna@mashfrog.com
simona.fermo	simona.fermo@mashfrog.com
federica.semplici	federica.semplici@mashfrog.com
fabio.piras	fabio.piras@mashfrog.com
danilo.parisi	danilo.parisi@mashfrog.com
alessandro.pepe	alessandro.pepe@mashfrog.com
veronica.esposito	veronica.esposito@mashfrog.com
adriano.delgaudio
antonio.minervini
emanuele.demasi
emauele.demasi
fabio.marcotulli
giulia.arienti
luca.falzarano
marika.patriarca
matteo.plataroti
pamela.beccarini
roberto.russo
vera.cappelluccio
veronica.rao
leonardo.dionisi
simona.anselmio
thomas.dionisi
massimo.gazziero	massimo.gazziero@mashfrog.com
andrea.tiburtini	andrea.tiburtini@mashfrog.com
""".strip()

# ---------------------------------------------------------------------------
# Area/Cluster inference
# ---------------------------------------------------------------------------
_DESC_AREA = [
    (r"financial.accounting|fico|general.ledger|accounts.payable|accounts.receivable|asset.accounting|s.?4hana.+financ|financ.+s.?4hana", "FIN_ACCOUNTING"),
    (r"\bcontrolling\b|cost.center|profit.center|co\b.+sap", "FIN_CONTROLLING"),
    (r"\babap\b|programming.+sap|sap.+programming|workbench|object.oriented.abap", "TECH_ABAP"),
    (r"technology.associate|technology.specialist|basis|netweaver|os.?db.migration|system.admin|hana.admin|database.admin|sap.administration", "TECH_BASIS"),
    (r"\bbtp\b|business.technology.platform|cloud.platform|integration.suite|hana.cloud", "BTP"),
    (r"supply.chain|procurement|materials.management|\bscm\b|\bewm\b|\bwm\b|\bmm\b.+sap", "SUPPLY_CHAIN"),
    (r"project.management|ppm\b|\bps\b.+sap|project.system", "PROJECT_MANAGEMENT"),
    (r"\bhcm\b|human.capital|payroll|time.management|talent|successfactors|workforce", "HCM"),
    (r"\bsales\b|\bcrm\b|\bsd\b.+sap|customer.relationship|commerce.cloud|hybris", "SALES"),
    (r"signavio|process.intelligence|process.modeling", "SIGNAVIO"),
    (r"\bbw\b|\bbw/4hana\b|business.warehouse|analytics|reporting|datasphere|\bbi\b.+sap", "BPC_BI"),
    (r"utilities|is.?u\b|utility.industry", "UTILITIES"),
    (r"cloud.implementation|rise.with.sap|cloud.migration|implementation.consultant", "CLOUD_IMPLEMENTATION"),
    (r"opentext|extended.ecm|content.management|document.management|archiving", "OPENTEXT"),
    (r"ta-cert|tacert|opentext.certified", "OPENTEXT"),
]

_AREA_CLUSTER: dict[str, str] = {
    "FIN_ACCOUNTING": "SAP_FIN",
    "FIN_CONTROLLING": "SAP_FIN",
    "TECH_ABAP": "SAP_TECH",
    "TECH_BASIS": "SAP_TECH",
    "BTP": "SAP_TECH",
    "SUPPLY_CHAIN": "SAP_LOG",
    "PROJECT_MANAGEMENT": "SAP_PM",
    "HCM": "SAP_HCM",
    "SALES": "SAP_SD",
    "COMMERCE_CLOUD": "SAP_SD",
    "SIGNAVIO": "SAP_MISC",
    "BPC_BI": "SAP_ANALYTICS",
    "UTILITIES": "SAP_IS",
    "CLOUD_IMPLEMENTATION": "SAP_TECH",
    "OPENTEXT": "OPENTEXT",
}


def _norm(s: str) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFD", str(s).lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9 ]", " ", s).strip()


def _norm_name(s: str) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFD", str(s).upper())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", s)).strip()


def _sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


def _infer_area_from_desc(desc: str) -> str:
    if not desc:
        return ""
    d = _norm(desc)
    for pattern, area in _DESC_AREA:
        if re.search(pattern, d):
            return area
    return ""


def _infer_cluster(area: str) -> str:
    return _AREA_CLUSTER.get(area, "")


# ---------------------------------------------------------------------------
# Build available-person lookup
# ---------------------------------------------------------------------------
def _build_available_lookup() -> dict[str, dict]:
    """
    Returns dict keyed by normalised COGNOME.
    Value: {"nome_norm": str, "email": str, "cognome_norm": str}
    Multiple entries per cognome → list.
    """
    lookup: dict[str, list[dict]] = {}
    for line in _RAW_AVAILABLE.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split()
        key_raw = parts[0].lower()  # nome.cognome
        email = parts[1] if len(parts) > 1 else f"{key_raw}@mashfrog.com"

        # split nome.cognome
        dot_parts = key_raw.split(".")
        if len(dot_parts) < 2:
            continue
        nome_raw = dot_parts[0]
        cognome_raw = ".".join(dot_parts[1:])  # handle multi-part cognome

        cognome_norm = _norm_name(cognome_raw)
        nome_norm = _norm_name(nome_raw)

        entry = {"cognome_norm": cognome_norm, "nome_norm": nome_norm, "email": email}
        lookup.setdefault(cognome_norm, []).append(entry)
    return lookup


def _find_person(cognome: str, nome: str, lookup: dict[str, list[dict]]) -> dict | None:
    """
    Returns best matching entry from lookup, or None if no good match.
    Strategy:
      1. Exact cognome match → pick best nome match
      2. Fuzzy cognome (>= 0.82) → pick best overall
    """
    THRESH_COG = 0.82
    THRESH_NOME = 0.70

    cn = _norm_name(cognome)
    nn = _norm_name(nome) if nome else ""

    # Exact cognome
    candidates = lookup.get(cn, [])
    if not candidates:
        # fuzzy fallback
        best_score = 0.0
        best_entry = None
        for cog_key, entries in lookup.items():
            s = _sim(cn, cog_key)
            if s >= THRESH_COG and s > best_score:
                best_score = s
                # take best nome match within this cognome group
                if nn:
                    best_entry = max(entries, key=lambda e: _sim(nn, e["nome_norm"]))
                else:
                    best_entry = entries[0]
        return best_entry

    if not nn or len(candidates) == 1:
        return candidates[0]

    # Multiple with same cognome → pick best nome
    scored = [(c, _sim(nn, c["nome_norm"])) for c in candidates]
    scored.sort(key=lambda x: -x[1])
    best_entry, best_score = scored[0]
    return best_entry if best_score >= THRESH_NOME else candidates[0]


# ---------------------------------------------------------------------------
# Column index helpers
# ---------------------------------------------------------------------------
def _col_index(headers: list, name: str) -> int | None:
    """1-based column index or None."""
    for i, h in enumerate(headers):
        if h == name:
            return i + 1
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def _find_latest_cert_analysis(directory: str) -> str:
    pattern = os.path.join(directory, "CERT_ANALYSIS_*.xlsx")
    files = sorted(glob.glob(pattern), reverse=True)
    if not files:
        raise FileNotFoundError(f"No CERT_ANALYSIS_*.xlsx found in {directory}")
    return files[0]


_SP_ROOT = (
    r"C:\Users\GiuseppeComparetti\MASHFROG GROUP S.R.L"
    r"\ENT_SOLUTION_M4P_STAFF - Documenti"
)

FILL_AVAILABLE = PatternFill("solid", fgColor="C8E6C9")   # light green
FILL_RESIGNED  = PatternFill("solid", fgColor="FFCDD2")   # light red
FILL_UPDATED   = PatternFill("solid", fgColor="FFF9C4")   # light yellow


def main(filepath: str | None = None, dry_run: bool = False) -> None:
    if filepath is None:
        filepath = _find_latest_cert_analysis(_SP_ROOT)
    print(f"File: {filepath}")

    wb = openpyxl.load_workbook(filepath)
    for sheet_name in ["ANALISI", "CERT_COMPLETO"]:
        if sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            break
    else:
        raise ValueError(f"Sheet ANALISI/CERT_COMPLETO not found in {filepath}")
    print(f"Sheet: {ws.title}, rows={ws.max_row}, cols={ws.max_column}")

    # Read headers
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]

    # Resolve column indices
    def C(name: str) -> int | None:
        return _col_index(headers, name)

    col_cog       = C("Cognome")
    col_new_cog   = C("★ NEW Cognome")
    col_nome      = C("Nome")
    col_new_nome  = C("★ NEW Nome")
    col_email     = C("Email")
    col_new_email = C("★ NEW Email")
    col_suser     = C("S-User")
    col_new_suser = C("★ NEW S-User")
    col_code      = C("Codice")
    col_new_code  = C("★ NEW Codice")
    col_desc      = C("Descrizione")
    col_new_desc  = C("★ NEW Descrizione")
    col_anno      = C("Anno")
    col_new_anno  = C("★ NEW Anno")
    col_area      = C("Area")
    col_new_area  = C("★ NEW Area")
    col_cluster   = C("Cluster")
    col_new_clust = C("★ NEW Cluster")
    col_fonte     = C("Fonte")
    col_titolo    = C("Titolo (PDF)")
    col_incoer    = C("⚠ Incoerenze")

    # Add "Disponibilità" column if not present
    col_disp = C("Disponibilità")
    if col_disp is None:
        col_disp = ws.max_column + 1
        ws.cell(1, col_disp).value = "Disponibilità"
        headers.append("Disponibilità")
        print(f"Added 'Disponibilità' at column {col_disp}")

    # Build lookup
    lookup = _build_available_lookup()
    print(f"Available persons in lookup: {sum(len(v) for v in lookup.values())}")

    stats = {"available": 0, "resigned": 0, "email_filled": 0, "new_updated": 0, "area_inferred": 0}

    def _v(row: int, col: int | None) -> str:
        if col is None:
            return ""
        v = ws.cell(row, col).value
        return str(v).strip() if v is not None else ""

    def _set(row: int, col: int | None, value, highlight: bool = False) -> None:
        if col is None or not value:
            return
        cell = ws.cell(row, col)
        if cell.value != value:
            cell.value = value
            if highlight:
                cell.fill = FILL_UPDATED
            stats["new_updated"] += 1

    for row in range(2, ws.max_row + 1):
        # --- Effective cognome/nome: prefer ★ NEW, fallback to original ---
        cognome = _v(row, col_new_cog) or _v(row, col_cog)
        nome    = _v(row, col_new_nome) or _v(row, col_nome)

        if not cognome:
            continue

        # 1. Fill ★ NEW Cognome / Nome from original if empty
        if col_new_cog and not _v(row, col_new_cog) and _v(row, col_cog):
            _set(row, col_new_cog, _v(row, col_cog), highlight=True)
        if col_new_nome and not _v(row, col_new_nome) and _v(row, col_nome):
            _set(row, col_new_nome, _v(row, col_nome), highlight=True)

        # 2. Fill ★ NEW Codice / Descrizione / Anno from original if empty
        if not _v(row, col_new_code) and _v(row, col_code):
            _set(row, col_new_code, _v(row, col_code), highlight=True)
        if not _v(row, col_new_desc) and _v(row, col_desc):
            _set(row, col_new_desc, _v(row, col_desc), highlight=True)
        # Also try Titolo (PDF) as fallback for ★ NEW Descrizione
        if not _v(row, col_new_desc) and col_titolo and _v(row, col_titolo):
            _set(row, col_new_desc, _v(row, col_titolo), highlight=True)
        if not _v(row, col_new_anno) and _v(row, col_anno):
            _set(row, col_new_anno, _v(row, col_anno), highlight=True)

        # 3. Infer ★ NEW Area from ★ NEW Descrizione (or Titolo PDF)
        new_area = _v(row, col_new_area)
        if not new_area:
            desc_for_infer = _v(row, col_new_desc) or _v(row, col_titolo)
            if desc_for_infer:
                inferred = _infer_area_from_desc(desc_for_infer)
                if inferred:
                    _set(row, col_new_area, inferred, highlight=True)
                    new_area = inferred
                    stats["area_inferred"] += 1

        # 4. Infer ★ NEW Cluster from Area
        new_clust = _v(row, col_new_clust)
        if not new_clust:
            area_for_clust = new_area or _v(row, col_area)
            if area_for_clust:
                inferred_clust = _infer_cluster(area_for_clust)
                if inferred_clust:
                    _set(row, col_new_clust, inferred_clust, highlight=True)

        # 5. S-User: copy from original if empty
        if col_new_suser and not _v(row, col_new_suser) and _v(row, col_suser):
            _set(row, col_new_suser, _v(row, col_suser), highlight=True)

        # 6. Match against AVAILABLE list
        person = _find_person(cognome, nome, lookup)
        disp_cell = ws.cell(row, col_disp)

        if person is not None:
            disp_cell.value = "AVAILABLE"
            disp_cell.fill = FILL_AVAILABLE
            stats["available"] += 1

            # Set email if not already set
            if col_new_email and not _v(row, col_new_email) and person["email"]:
                ws.cell(row, col_new_email).value = person["email"]
                ws.cell(row, col_new_email).fill = FILL_UPDATED
                stats["email_filled"] += 1
        else:
            disp_cell.value = "RESIGNED"
            disp_cell.fill = FILL_RESIGNED
            stats["resigned"] += 1

    print(f"\nStats:")
    print(f"  AVAILABLE:    {stats['available']}")
    print(f"  RESIGNED:     {stats['resigned']}")
    print(f"  Email filled: {stats['email_filled']}")
    print(f"  Cells updated:{stats['new_updated']}")
    print(f"  Area inferred:{stats['area_inferred']}")

    if dry_run:
        print("\n[DRY RUN] File NOT saved.")
        return

    wb.save(filepath)
    print(f"\nSaved: {filepath}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default=None, help="Path to CERT_ANALYSIS xlsx")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    main(filepath=args.file, dry_run=args.dry_run)
