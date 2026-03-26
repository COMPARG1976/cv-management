"""
_cert_analysis_v2.py  —  Analisi certificazioni SAP (SharePoint API + AI)
=========================================================================
Legge via Microsoft Graph API:
  - SAP_CERTIFICAZIONI_2026.xlsx  (Active Certifications List + List)
  - CERTIFICAZIONI_EX_CARTELLA_MADERA/  (tutti i PDF, esclusi RESIGNED/OLD)

Estrazione nomi PDF — strategia a 2 fasi:
  1. Regex su filename + testo prima pagina → fuzzy match su lista persone note
  2. Se confidence < soglia → OpenAI (con lista candidati come contesto)
     Caso raro: nome non trovato nella lista → estratto da PDF e marcato PERSONA_NON_CENSITA

Produce CERT_ANALYSIS_<timestamp>.xlsx nella cartella SharePoint sincronizzata.
Ripetibile N volte: ogni run crea un nuovo file.

Uso:
  python _cert_analysis_v2.py            # run completo
  python _cert_analysis_v2.py --no-pdf   # salta PDF, solo merge Excel
"""

import io, json, os, re, sys, time, unicodedata, threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import fitz
import httpx
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from dotenv import load_dotenv
from rapidfuzz import fuzz, process as rfprocess

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

load_dotenv(Path(__file__).parent / ".env")

TENANT_ID     = os.environ["ENTRA_TENANT_ID"]
CLIENT_ID     = os.environ["ENTRA_CLIENT_ID"]
CLIENT_SECRET = os.environ["ENTRA_CLIENT_SECRET"]
SITE_URL      = os.environ.get("SHAREPOINT_SITE_URL",
                    "https://mashfroggroup.sharepoint.com/sites/ENT_SOLUTION_M4P_STAFF")
DRIVE_NAME    = os.environ.get("SHAREPOINT_DRIVE_NAME", "Documenti")
OPENAI_KEY    = os.environ.get("OPENAI_API_KEY", "")

LOCAL_BASE   = Path(r"C:\Users\GiuseppeComparetti\MASHFROG GROUP S.R.L\ENT_SOLUTION_M4P_STAFF - Documenti")
CERT_FOLDER  = "CERTIFICAZIONI_EX_CARTELLA_MADERA"
SAP_XLS_NAME = "SAP_CERTIFICAZIONI_2026.xlsx"
SKIP_DIRS    = {"RESIGNED", "OLD"}

# Soglie fuzzy (0-100)
THRESH_NAME_CONFIDENT = 85   # confidence regex → skip AI
THRESH_MATCH_CERT     = 65   # soglia matching PDF→riga Excel
THRESH_MATCH_NAME     = 75   # soglia fuzzy nome

SKIP_PDF  = "--no-pdf" in sys.argv
TIMESTAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
OUT_FILE  = LOCAL_BASE / f"CERT_ANALYSIS_{TIMESTAMP}.xlsx"

# ── Colori Excel ──────────────────────────────────────────────────────────────
C_HEADER     = "1F4E79"
C_ORPHAN_XL  = "FFD966"   # riga Excel senza PDF
C_ORPHAN_PDF = "F4B942"   # PDF senza riga Excel
C_UNCERTAIN  = "FCE4D6"   # match incerto
C_MATCHED    = "E2EFDA"   # match confermato
C_NEW        = "D9E1F2"   # colonne NEW
C_INCO       = "FFF2CC"   # colonna incoerenze

# ══════════════════════════════════════════════════════════════════════════════
# GRAPH API
# ══════════════════════════════════════════════════════════════════════════════
_tok_lock  = threading.Lock()
_tok_cache: dict = {"token": None, "expires_at": 0.0}

def _token() -> str:
    with _tok_lock:
        now = time.time()
        if _tok_cache["token"] and now < _tok_cache["expires_at"] - 60:
            return _tok_cache["token"]
        r = httpx.post(
            f"https://login.microsoftonline.com/{TENANT_ID}/oauth2/v2.0/token",
            data={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                  "scope": "https://graph.microsoft.com/.default",
                  "grant_type": "client_credentials"},
            timeout=20)
        r.raise_for_status()
        d = r.json()
        _tok_cache["token"] = d["access_token"]
        _tok_cache["expires_at"] = now + d.get("expires_in", 3600)
        return _tok_cache["token"]

def _gh(path: str) -> httpx.Response:
    url = path if path.startswith("http") else f"https://graph.microsoft.com/v1.0{path}"
    r = httpx.get(url, headers={"Authorization": f"Bearer {_token()}"}, timeout=60,
                  follow_redirects=True)
    r.raise_for_status()
    return r

def _drive_id() -> str:
    from urllib.parse import urlparse
    p = urlparse(SITE_URL)
    site = _gh(f"/sites/{p.netloc}:{p.path}").json()
    for d in _gh(f"/sites/{site['id']}/drives").json()["value"]:
        if d["name"] == DRIVE_NAME:
            return d["id"]
    raise RuntimeError(f"Drive '{DRIVE_NAME}' non trovato")

def _download(drive_id: str, sp_path: str) -> bytes:
    return _gh(f"/drives/{drive_id}/root:/{sp_path}:/content").content

def _list_folder(drive_id: str, sp_path: str, skip: set) -> list[dict]:
    out, url = [], f"/drives/{drive_id}/root:/{sp_path}:/children?$top=200"
    while url:
        d = _gh(url).json()
        for item in d.get("value", []):
            if "folder" in item:
                if item["name"] not in skip:
                    out.extend(_list_folder(drive_id, f"{sp_path}/{item['name']}", skip))
            else:
                out.append({"name": item["name"], "sp_path": f"{sp_path}/{item['name']}",
                             "download_url": item.get("@microsoft.graph.downloadUrl", "")})
        url = d.get("@odata.nextLink")
    return out

# ══════════════════════════════════════════════════════════════════════════════
# NORMALIZZAZIONE
# ══════════════════════════════════════════════════════════════════════════════
def _norm(s) -> str:
    if not s: return ""
    s = unicodedata.normalize("NFD", str(s).lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9 ]", " ", s).strip()

def _norm_name(s) -> str:
    if not s: return ""
    s = unicodedata.normalize("NFD", str(s).upper())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", s).strip()

def _extract_year(val) -> str:
    """Estrae anno a 4 cifre da qualsiasi formato (intero, stringa, range)."""
    if val is None: return ""
    # Excel spesso salva l'anno come intero o float
    try:
        y = int(float(str(val).strip()))
        if 1990 <= y <= 2099:
            return str(y)
    except (ValueError, OverflowError):
        pass
    s = str(val).strip()
    # cattura tutti i 4-digit years nel testo (es "2018/2019", "Nov 2023")
    matches = re.findall(r"\b((?:19|20)\d{2})\b", s)
    if matches:
        return max(matches)   # prende il più recente in caso di range
    return s  # lascia il valore originale se non riconoscibile

def _clean_code(val) -> str:
    if not val: return ""
    return re.sub(r"\s+", "", str(val)).upper().strip()

def _clean_name(val) -> str:
    if not val: return ""
    return re.sub(r"\s+", " ", str(val).replace("\xa0", "").replace("\x96", "–")).strip()

# Mappa aree → forma normalizzata
AREA_MAP = {
    "TEC_BASIS":"TECH_BASIS","TECH BASIS":"TECH_BASIS","BASIS":"TECH_BASIS",
    "TEC_ABAP":"TECH_ABAP","TECH ABAP":"TECH_ABAP","ABAP":"TECH_ABAP",
    "ACCOUNTING":"FIN_ACCOUNTING","FINANCE":"FIN_ACCOUNTING",
    "CONTROLLING":"FIN_CONTROLLING",
    "PM":"PROJECT_MANAGEMENT","PROJ MGMT":"PROJECT_MANAGEMENT",
    "SCM":"SUPPLY_CHAIN","SUPPLY CHAIN":"SUPPLY_CHAIN",
    "COMMERCE":"COMMERCE_CLOUD",
}
def _norm_area(val) -> str:
    if not val: return ""
    s = str(val).strip().upper()
    return AREA_MAP.get(s, s)

# Keyword → area: (pattern regex su descrizione normalizzata, area)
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
    (r"commerce.cloud|hybris", "COMMERCE_CLOUD"),
    (r"signavio|process.intelligence|process.modeling", "SIGNAVIO"),
    (r"\bbw\b|\bbw/4hana\b|business.warehouse|analytics|reporting|datasphere|\bbi\b.+sap", "BPC_BI"),
    (r"utilities|is.?u\b|utility.industry", "UTILITIES"),
    (r"cloud.implementation|rise.with.sap|cloud.migration|implementation.consultant", "CLOUD_IMPLEMENTATION"),
]

def _infer_area_from_desc(desc: str) -> str:
    """Inferisce l'area dalla descrizione della certificazione tramite keyword matching."""
    if not desc: return ""
    d = _norm(desc)
    for pattern, area in _DESC_AREA:
        if re.search(pattern, d):
            return area
    return ""

def _split_employee(emp: str) -> tuple[str, str]:
    """Splitta 'Cognome Nome' dal foglio List."""
    parts = emp.strip().split()
    if len(parts) >= 2:
        return parts[0], " ".join(parts[1:])
    return emp.strip(), ""

# ══════════════════════════════════════════════════════════════════════════════
# ESTRAZIONE PDF — FASE 1: REGEX
# ══════════════════════════════════════════════════════════════════════════════
def _extract_regex(pdf_bytes: bytes, filename: str) -> dict:
    info = {"cognome": "", "nome": "", "titolo": "", "codice": "", "anno": "", "text": ""}
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        text = "".join(doc[p].get_text() for p in range(min(2, doc.page_count)))
        doc.close()
        info["text"] = text[:600]
    except Exception:
        text = ""

    # Titolo certificazione
    m = re.search(
        r"((?:SAP|OpenText|Databricks)\s+Certified[^\n]{5,80})",
        text, re.IGNORECASE)
    if m:
        info["titolo"] = re.sub(r"\s+", " ", m.group(1)).strip()

    # Anno
    m_y = re.findall(r"\b((?:19|20)\d{2})\b", text)
    if m_y:
        info["anno"] = max(m_y)

    # Codice certificazione
    m_c = re.search(r"\b([CEP]_[A-Z][A-Z0-9_]{3,20})\b", text + " " + filename)
    if m_c:
        info["codice"] = m_c.group(1)

    # Nome persona dal testo
    m_n = re.search(
        r"(?:certify that|certifies that|awarded to|presented to)\s+"
        r"([A-ZÀÈÉÌÒÙ][a-zA-ZÀ-ÿ'\-]+(?:\s[A-ZÀÈÉÌÒÙ][a-zA-ZÀ-ÿ'\-]+){1,3})",
        text)
    if m_n:
        parts = m_n.group(1).strip().split()
        if len(parts) >= 2:
            info["cognome"] = parts[0].upper()
            info["nome"]    = " ".join(parts[1:]).title()

    # Fallback cognome dal filename
    if not info["cognome"]:
        stem = re.sub(r"~\d+$", "", Path(filename).stem)
        # pattern: ultima parola dopo _ o spazio, tutta uppercase/mista, 3+ chars
        candidates = re.findall(
            r"(?<=[_\s])([A-Z][A-Z'\-]{2,}(?:\s[A-Z][A-Z'\-]{1,})?)(?=[_\s.]|$)", stem)
        if candidates:
            info["cognome"] = candidates[-1].strip()
        else:
            parts = re.split(r"[_\s]+", stem)
            if parts:
                info["cognome"] = parts[-1].upper()

    # Fallback titolo dal filename
    if not info["titolo"]:
        stem = re.sub(r"~\d+$", "", Path(filename).stem)
        title = re.sub(r"[_]+", " ", stem)
        # rimuovi cognome finale (pattern tutto maiuscolo alla fine)
        title = re.sub(r"\s+[A-Z]{3,}(?:\s[A-Z]{2,})*\s*$", "", title).strip()
        info["titolo"] = title

    return info

# ══════════════════════════════════════════════════════════════════════════════
# ESTRAZIONE PDF — FASE 2: AI (solo se confidence bassa)
# ══════════════════════════════════════════════════════════════════════════════
_ai_lock = threading.Lock()

def _ai_extract(filename: str, text: str, candidates: list[str]) -> dict | None:
    """
    Chiama OpenAI per estrarre info dal PDF.
    candidates = lista "COGNOME Nome" delle persone più probabili.
    Ritorna dict con chiavi: cognome, nome, titolo, codice, anno.
    Ritorna None in caso di errore.
    """
    if not OPENAI_KEY:
        return None

    cand_block = "\n".join(f"- {c}" for c in candidates) if candidates else "(nessun candidato trovato)"
    prompt = f"""Stai estraendo dati da un certificato SAP/OpenText/Databricks.

Filename: {filename}
Testo prima pagina (estratto): {text[:500]}

Lista persone candidate (formato: COGNOME Nome):
{cand_block}

Istruzioni:
1. Identifica il titolare del certificato. SE il nome corrisponde a uno della lista, usa l'ortografia ESATTA della lista.
2. SE chiaramente nessuno della lista corrisponde (caso raro), estrai il nome dal documento e indica cognome/nome come appaiono.
3. Estrai titolo completo della certificazione, codice (es: C_TADM51_70), anno (4 cifre).

Rispondi SOLO con JSON valido, nessun altro testo:
{{
  "cognome": "...",
  "nome": "...",
  "cert_title": "...",
  "cert_code": "...",
  "anno": "...",
  "dalla_lista": true
}}"""

    try:
        import openai
        client = openai.OpenAI(api_key=OPENAI_KEY)
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            max_tokens=200,
            response_format={"type": "json_object"},
        )
        raw = resp.choices[0].message.content
        d = json.loads(raw)
        return {
            "cognome":      str(d.get("cognome", "")).upper().strip(),
            "nome":         str(d.get("nome", "")).strip(),
            "titolo":       str(d.get("cert_title", "")).strip(),
            "codice":       _clean_code(d.get("cert_code", "")),
            "anno":         str(d.get("anno", "")).strip(),
            "dalla_lista":  bool(d.get("dalla_lista", True)),
        }
    except Exception as e:
        return None

# ══════════════════════════════════════════════════════════════════════════════
# CARICAMENTO EXCEL
# ══════════════════════════════════════════════════════════════════════════════
def _load_excel(xls_bytes: bytes) -> tuple[list[dict], list[dict]]:
    wb = openpyxl.load_workbook(io.BytesIO(xls_bytes), read_only=True, data_only=True)

    ws = wb["Active Certifications List"]
    active = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if not any(r): continue
        cog = str(r[0]).strip() if r[0] else ""
        nom = str(r[1]).strip() if r[1] else ""
        if not cog and not nom: continue
        active.append({
            "ACT_Cognome":    cog,
            "ACT_Nome":       nom,
            "ACT_Area":       str(r[2]).strip() if r[2] else "",
            "ACT_Codice":     _clean_code(r[3]),
            "ACT_Cluster":    str(r[4]).strip() if r[4] else "",
            "ACT_Descrizione":_clean_name(r[5]),
            "ACT_Anno":       _extract_year(r[6]),
            "ACT_Note":       str(r[7]).strip() if r[7] else "",
        })

    ws2 = wb["List"]
    lst = []
    for r in ws2.iter_rows(min_row=2, values_only=True):
        if not any(r) or not r[4]: continue
        lst.append({
            "LST_Status":   str(r[0]).strip() if r[0] else "",
            "LST_Wave":     str(r[1]).strip() if r[1] else "",
            "LST_Month":    str(r[2]).strip() if r[2] else "",
            "LST_Area":     str(r[3]).strip() if r[3] else "",
            "LST_Employee": str(r[4]).strip(),
            "LST_SUser":    str(r[5]).strip() if r[5] else "",
            "LST_Email":    str(r[6]).strip() if r[6] else "",
            "LST_CertArea": str(r[7]).strip() if r[7] else "",
            "LST_CertType": str(r[8]).strip() if r[8] else "",
            "LST_Code":     _clean_code(r[9]),
            "LST_CloudSub": str(r[10]).strip() if r[10] else "",
        })

    wb.close()
    return active, lst

# ══════════════════════════════════════════════════════════════════════════════
# MERGE SHEET
# ══════════════════════════════════════════════════════════════════════════════
_EMPTY_LST = {k: "" for k in [
    "LST_Status","LST_Wave","LST_Month","LST_Area","LST_Employee",
    "LST_SUser","LST_Email","LST_CertArea","LST_CertType","LST_Code","LST_CloudSub"]}
_EMPTY_PDF = {"FONTE":"","PDF_FILE":"","PDF_MATCH_SCORE":"",
              "COGNOME_PDF":"","NOME_PDF":"","TITOLO_PDF":"","EXTR_METHOD":"","MATCH_UNCERTAIN":False}

def _merge(active: list[dict], lst: list[dict]) -> list[dict]:
    by_code = defaultdict(list)
    for r in lst:
        if r["LST_Code"]:
            by_code[r["LST_Code"]].append(r)

    merged, used = [], set()

    for act in active:
        best_lst = None
        for cand in by_code.get(act["ACT_Codice"], []):
            emp_parts = cand["LST_Employee"].split()
            act_full  = _norm_name(f"{act['ACT_Cognome']} {act['ACT_Nome']}")
            scores = [fuzz.token_sort_ratio(act_full, _norm_name(cand["LST_Employee"]))]
            if emp_parts:
                inv = " ".join(reversed(emp_parts))
                scores.append(fuzz.token_sort_ratio(act_full, _norm_name(inv)))
                scores.append(fuzz.ratio(_norm_name(act["ACT_Cognome"]), _norm_name(emp_parts[0])))
                scores.append(fuzz.ratio(_norm_name(act["ACT_Cognome"]), _norm_name(emp_parts[-1])))
            sc = max(scores)
            if sc >= THRESH_MATCH_NAME and id(cand) not in used:
                if best_lst is None or sc > max(
                    fuzz.token_sort_ratio(_norm_name(f"{act['ACT_Cognome']} {act['ACT_Nome']}"),
                                          _norm_name(best_lst["LST_Employee"])), 0):
                    best_lst = cand
        if best_lst:
            used.add(id(best_lst))
        merged.append({**act, **(best_lst or _EMPTY_LST), **_EMPTY_PDF, "FONTE": "EXCEL"})

    # Righe List senza corrispondenza Active
    for r in lst:
        if id(r) not in used:
            cog, nom = _split_employee(r["LST_Employee"])
            merged.append({
                "ACT_Cognome": cog, "ACT_Nome": nom,
                "ACT_Area": r["LST_Area"], "ACT_Codice": r["LST_Code"],
                "ACT_Cluster": "", "ACT_Descrizione": r["LST_CertType"],
                "ACT_Anno": "", "ACT_Note": "",
                **r, **_EMPTY_PDF, "FONTE": "SOLO_LIST",
            })

    return merged

# ══════════════════════════════════════════════════════════════════════════════
# MATCHING PDF → RIGHE EXCEL
# ══════════════════════════════════════════════════════════════════════════════
def _match_pdfs(pdf_infos: list[dict], merged: list[dict]) -> list[dict]:
    """Assegna ogni PDF alla riga merged migliore. Ritorna PDF orfani."""
    # Indice per cognome
    name_idx: dict[str, list[int]] = defaultdict(list)
    for i, r in enumerate(merged):
        for key in ("ACT_Cognome", "ACT_Nome"):
            v = _norm_name(r.get(key, ""))
            if v: name_idx[v].append(i)
        emp = r.get("LST_Employee", "")
        if emp:
            for p in emp.split():
                name_idx[_norm_name(p)].append(i)

    used, orphans = set(), []

    for pdf in pdf_infos:
        cog = _norm_name(pdf.get("cognome", ""))
        tit = _norm(pdf.get("titolo", ""))

        # Candidati per cognome
        cands: set[int] = set()
        if cog:
            if cog in name_idx:
                cands.update(name_idx[cog])
            for nm, sc, _ in rfprocess.extract(cog, list(name_idx.keys()),
                                               scorer=fuzz.ratio, score_cutoff=THRESH_MATCH_NAME, limit=8):
                cands.update(name_idx[nm])

        if not cands:
            orphans.append(pdf); continue

        best_sc, best_i = 0, None
        for i in cands:
            if i in used: continue
            r = merged[i]
            sc_name = fuzz.ratio(cog, _norm_name(r.get("ACT_Cognome", "")))
            sc_cert = fuzz.partial_ratio(tit,
                _norm(r.get("ACT_Descrizione", "") or r.get("LST_CertType", ""))) if tit else 50
            sc_code = fuzz.partial_ratio(tit, _norm(r.get("ACT_Codice", ""))) if tit else 0
            sc = 0.55 * sc_name + 0.35 * max(sc_cert, sc_code) + 0.10 * sc_name
            if sc > best_sc:
                best_sc, best_i = sc, i

        if best_i is not None and best_sc >= THRESH_MATCH_CERT:
            used.add(best_i)
            merged[best_i].update({
                "PDF_FILE":        pdf["sp_path"],
                "PDF_MATCH_SCORE": round(best_sc, 1),
                "COGNOME_PDF":     pdf.get("cognome", ""),
                "NOME_PDF":        pdf.get("nome", ""),
                "TITOLO_PDF":      pdf.get("titolo", ""),
                "EXTR_METHOD":     pdf.get("method", ""),
                "MATCH_UNCERTAIN": best_sc < 80,
            })
        else:
            orphans.append(pdf)

    return orphans

# ══════════════════════════════════════════════════════════════════════════════
# LOOKUP TABLES PER NEW COLUMNS
# ══════════════════════════════════════════════════════════════════════════════
def _build_lookups(merged: list[dict], raw_lst: list[dict] | None = None) -> dict:
    """
    Costruisce lookup incrociati da:
    - raw_lst  (foglio List grezzo — fonte primaria per email/suser, indipendente dal merge)
    - merged   (dati già uniti — usati per codice→desc/area/cluster)
    """
    email_by_name: dict[str, str] = {}
    suser_by_name: dict[str, str] = {}
    nome_by_cog:   dict[str, str] = {}   # cognome → nome (per completare nomi mancanti)
    code_descs:    dict[str, list[str]] = defaultdict(list)
    code_areas:    dict[str, list[str]] = defaultdict(list)
    code_clusters: dict[str, list[str]] = defaultdict(list)
    prefix_cluster: dict[str, str] = {}

    def _store_person(cog_raw, nom_raw, email, suser):
        cog = _norm_name(cog_raw)
        nom = _norm_name(nom_raw)
        if not cog: return
        key = f"{cog}|{nom}"
        if email:
            email_by_name[key] = email
            email_by_name[cog] = email           # fallback solo-cognome
        if suser:
            suser_by_name[key] = suser
            suser_by_name[cog] = suser
        if nom and cog not in nome_by_cog:       # primo nome trovato per quel cognome
            nome_by_cog[cog] = nom_raw           # mantiene la capitalizzazione originale

    # ── 1. Fonte primaria: foglio List grezzo (max coverage email/suser) ──────
    if raw_lst:
        for r in raw_lst:
            cog, nom = _split_employee(r.get("LST_Employee", ""))
            _store_person(cog, nom, r.get("LST_Email", ""), r.get("LST_SUser", ""))

    # ── 2. Merged (stessi dati + eventuali righe extra) ───────────────────────
    for r in merged:
        cog_raw = r.get("ACT_Cognome", "")
        nom_raw = r.get("ACT_Nome", "")
        # Prova anche da LST_Employee se cognome/nome ACT mancanti
        if not cog_raw and r.get("LST_Employee"):
            cog_raw, nom_raw = _split_employee(r["LST_Employee"])
        _store_person(cog_raw, nom_raw, r.get("LST_Email", ""), r.get("LST_SUser", ""))

        code = r.get("ACT_Codice", "") or r.get("LST_Code", "")
        if code:
            if r.get("ACT_Descrizione"): code_descs[code].append(r["ACT_Descrizione"])
            if r.get("ACT_Area"):        code_areas[code].append(r["ACT_Area"])
            if r.get("ACT_Cluster"):     code_clusters[code].append(r["ACT_Cluster"])
            m = re.match(r"([A-Z]+_[A-Z]*)", code)
            if m and r.get("ACT_Cluster"):
                prefix_cluster[m.group(1)] = r["ACT_Cluster"]

    def _mode(lst):
        if not lst: return ""
        return max(set(lst), key=lst.count)

    return {
        "email":          email_by_name,
        "suser":          suser_by_name,
        "nome_by_cog":    nome_by_cog,
        "code_desc":      {c: _mode(v) for c, v in code_descs.items()},
        "code_area":      {c: _mode(v) for c, v in code_areas.items()},
        "code_cluster":   {c: _mode(v) for c, v in code_clusters.items()},
        "prefix_cluster": prefix_cluster,
        "code_multi_desc":{c: set(v) for c, v in code_descs.items() if len(set(v)) > 1},
    }

def _lookup_person(cog: str, nom: str, table: dict) -> str:
    """Cerca in table con chiave 'COG|NOM', poi 'COG', poi fuzzy su cognome."""
    cog_n = _norm_name(cog)
    nom_n = _norm_name(nom)
    if not cog_n: return ""
    v = table.get(f"{cog_n}|{nom_n}") or table.get(cog_n)
    if v: return v
    # fuzzy fallback: cerca cognomi simili (gestisce typo/varianti)
    cog_keys = [k for k in table if "|" not in k]
    if cog_keys:
        best = rfprocess.extractOne(cog_n, cog_keys, scorer=fuzz.ratio, score_cutoff=88)
        if best:
            return table[best[0]]
    return ""

# ══════════════════════════════════════════════════════════════════════════════
# COLONNE NEW + INCOERENZE
# ══════════════════════════════════════════════════════════════════════════════
def _propose(merged: list[dict], orphans: list[dict], lk: dict):
    common_first = {"luca","marco","andrea","matteo","giulia","sara","elena","davide",
                    "roberto","paolo","laura","anna","maria","giovanni","alberto","giuseppe"}

    for r in merged:
        inco = []

        # ── NEW_Cognome / NEW_Nome ────────────────────────────────────────────
        cog_src = r.get("ACT_Cognome", "") or r.get("COGNOME_PDF", "")
        nom_src = r.get("ACT_Nome", "")

        # Completa nome da LST_Employee se disponibile ma nome mancante
        if not nom_src and r.get("LST_Employee"):
            _, nom_src = _split_employee(r["LST_Employee"])

        # Completa nome dal lookup (altra riga con stesso cognome)
        if not nom_src and cog_src:
            nom_src = lk["nome_by_cog"].get(_norm_name(cog_src), "")
            if nom_src:
                inco.append(f"NOME_COMPLETATO_DA_ALTRA_RIGA: {nom_src}")

        # Fallback PDF
        if not nom_src:
            nom_src = r.get("NOME_PDF", "")

        r["NEW_Cognome"] = cog_src
        r["NEW_Nome"]    = nom_src

        # ── NEW_Email ─────────────────────────────────────────────────────────
        email = r.get("LST_Email", "")
        new_email = email
        if not email:
            new_email = _lookup_person(cog_src, nom_src, lk["email"])
            if new_email:
                inco.append(f"EMAIL_COMPLETATA_DA_ALTRA_RIGA: {new_email}")
            else:
                inco.append("EMAIL_MANCANTE")
        r["NEW_Email"] = new_email

        # ── NEW_SUser ─────────────────────────────────────────────────────────
        suser = r.get("LST_SUser", "")
        new_suser = suser
        if not suser:
            new_suser = _lookup_person(cog_src, nom_src, lk["suser"])
            if new_suser:
                inco.append(f"SUSER_COMPLETATO_DA_ALTRA_RIGA: {new_suser}")
        r["NEW_SUser"] = new_suser

        # ── NEW_Anno ──────────────────────────────────────────────────────────
        raw_anno = r.get("ACT_Anno", "")
        new_anno = _extract_year(raw_anno)
        # se già corretto non aggiungere incoerenza
        if raw_anno and new_anno and str(raw_anno).strip() != new_anno:
            inco.append(f"ANNO_ESTRATTO: '{raw_anno}' → {new_anno} (proposto in NEW)")
        elif not raw_anno:
            # prova dall'anno del PDF
            if r.get("TITOLO_PDF"):
                inco.append("ANNO_MANCANTE")
            else:
                inco.append("ANNO_MANCANTE")
        r["NEW_Anno"] = new_anno or raw_anno

        # ── NEW_Codice ────────────────────────────────────────────────────────
        raw_code = r.get("ACT_Codice", "") or r.get("LST_Code", "")
        new_code = _clean_code(raw_code)
        if not new_code:
            inco.append("CODICE_MANCANTE")
        r["NEW_Codice"] = new_code

        # ── NEW_Area ──────────────────────────────────────────────────────────
        raw_area = r.get("ACT_Area", "") or r.get("LST_Area", "")
        new_area = _norm_area(raw_area)
        area_source = ""
        if not new_area:
            # 1) da lookup codice (stesso codice in altre righe)
            new_area = lk["code_area"].get(new_code, "")
            if new_area: area_source = "CODICE"
        if not new_area:
            # 2) da descrizione della certificazione (keyword matching)
            desc_for_infer = r.get("ACT_Descrizione","") or r.get("LST_CertType","") or r.get("TITOLO_PDF","")
            new_area = _infer_area_from_desc(desc_for_infer)
            if new_area: area_source = "DESCRIZIONE"
        if not new_area:
            inco.append("AREA_MANCANTE")
        elif area_source:
            inco.append(f"AREA_INFERITA_DA_{area_source}: {new_area}")
        elif new_area != raw_area:
            inco.append(f"AREA_NORMALIZZATA: '{raw_area}' → {new_area}")
        r["NEW_Area"] = new_area

        # ── NEW_Cluster ───────────────────────────────────────────────────────
        raw_cl = r.get("ACT_Cluster", "")
        new_cl = raw_cl
        if not new_cl:
            new_cl = lk["code_cluster"].get(new_code, "")
            if not new_cl:
                m = re.match(r"([A-Z]+_[A-Z]*)", new_code)
                if m: new_cl = lk["prefix_cluster"].get(m.group(1), "")
            if not new_cl:
                # Cluster e area sono spesso coincidenti
                new_cl = new_area
            if new_cl: inco.append(f"CLUSTER_COMPLETATO: {new_cl}")
        r["NEW_Cluster"] = new_cl

        # ── NEW_Descrizione ───────────────────────────────────────────────────
        raw_desc = r.get("ACT_Descrizione", "") or r.get("LST_CertType", "")
        new_desc = _clean_name(raw_desc)
        if not new_desc:
            # usa descrizione canonica dal codice o titolo PDF
            new_desc = lk["code_desc"].get(new_code, "") or r.get("TITOLO_PDF", "")
            if new_desc: inco.append("DESCRIZIONE_COMPLETATA_DA_CODICE_O_PDF")
            else:        inco.append("DESCRIZIONE_MANCANTE")
        else:
            # verifica se lo stesso codice ha descrizioni multiple
            if new_code in lk["code_multi_desc"]:
                canonical = lk["code_desc"].get(new_code, new_desc)
                descs = lk["code_multi_desc"][new_code]
                inco.append(
                    f"DESCRIZIONE_DIVERGENTE: codice {new_code} ha {len(descs)} varianti "
                    f"(proposta: '{canonical}')")
                new_desc = canonical
        r["NEW_Descrizione"] = new_desc

        # ── Altre incoerenze ──────────────────────────────────────────────────
        if not r.get("PDF_FILE") and r.get("FONTE") != "SOLO_LIST":
            inco.append("PDF_NON_TROVATO")
        if r.get("MATCH_UNCERTAIN"):
            inco.append("PDF_MATCH_INCERTO (score basso, verificare)")
        if r.get("EXTR_METHOD") == "AI_PERSONA_NON_CENSITA":
            inco.append("PERSONA_NON_CENSITA: nome estratto da PDF non è in lista")
        cog_low = r.get("ACT_Cognome", "").lower()
        if cog_low in common_first:
            inco.append("POSSIBILE_NOME_INVERTITO: cognome sembra un nome di battesimo")

        r["INCOERENZE"] = "; ".join(inco)

    # ── Aggiungi righe orfane PDF ─────────────────────────────────────────────
    for pdf in orphans:
        cog = pdf.get("cognome", "")
        nom = pdf.get("nome", "")
        code = pdf.get("codice", "")
        new_desc = lk["code_desc"].get(code, "") or pdf.get("titolo", "")
        merged.append({
            "ACT_Cognome": cog, "ACT_Nome": nom,
            "ACT_Area": "", "ACT_Codice": code, "ACT_Cluster": "",
            "ACT_Descrizione": pdf.get("titolo", ""), "ACT_Anno": pdf.get("anno", ""),
            "ACT_Note": "",
            **_EMPTY_LST, "FONTE": "SOLO_PDF",
            "PDF_FILE": pdf.get("sp_path", ""), "PDF_MATCH_SCORE": "",
            "COGNOME_PDF": cog, "NOME_PDF": nom, "TITOLO_PDF": pdf.get("titolo", ""),
            "EXTR_METHOD": pdf.get("method", ""), "MATCH_UNCERTAIN": False,
            "NEW_Cognome": cog, "NEW_Nome": nom,
            "NEW_Email":  _lookup_person(cog, nom, lk["email"]),
            "NEW_SUser":  _lookup_person(cog, nom, lk["suser"]),
            "NEW_Anno": _extract_year(pdf.get("anno", "")),
            "NEW_Area": lk["code_area"].get(code, "") or _infer_area_from_desc(pdf.get("titolo", "")),
            "NEW_Codice": code,
            "NEW_Cluster": lk["code_cluster"].get(code, ""),
            "NEW_Descrizione": new_desc,
            "INCOERENZE": "PDF_SENZA_RIGA_EXCEL" + (
                "; PERSONA_NON_CENSITA" if pdf.get("method") == "AI_PERSONA_NON_CENSITA" else ""),
        })

# ══════════════════════════════════════════════════════════════════════════════
# SCRITTURA EXCEL
# ══════════════════════════════════════════════════════════════════════════════
COLUMNS = [
    # Persona (originale + NEW in coppia)
    ("ACT_Cognome",    "Cognome"),
    ("NEW_Cognome",    "★ NEW Cognome"),
    ("ACT_Nome",       "Nome"),
    ("NEW_Nome",       "★ NEW Nome"),
    ("LST_Email",      "Email"),
    ("NEW_Email",      "★ NEW Email"),
    ("LST_SUser",      "S-User"),
    ("NEW_SUser",      "★ NEW S-User"),
    # Certificazione
    ("ACT_Codice",     "Codice"),
    ("NEW_Codice",     "★ NEW Codice"),
    ("ACT_Descrizione","Descrizione"),
    ("NEW_Descrizione","★ NEW Descrizione"),
    ("ACT_Anno",       "Anno"),
    ("NEW_Anno",       "★ NEW Anno"),
    ("ACT_Area",       "Area"),
    ("NEW_Area",       "★ NEW Area"),
    ("ACT_Cluster",    "Cluster"),
    ("NEW_Cluster",    "★ NEW Cluster"),
    ("ACT_Note",       "Note"),
    # Da List
    ("LST_Status",     "Status"),
    ("LST_Wave",       "Wave"),
    ("LST_Month",      "Month"),
    ("LST_CertArea",   "Cert Area"),
    ("LST_CertType",   "Cert Type"),
    ("LST_CloudSub",   "Cloud Sub"),
    # PDF
    ("PDF_FILE",       "PDF Path"),
    ("PDF_MATCH_SCORE","Match Score"),
    ("COGNOME_PDF",    "Cognome (PDF)"),
    ("NOME_PDF",       "Nome (PDF)"),
    ("TITOLO_PDF",     "Titolo (PDF)"),
    ("EXTR_METHOD",    "Metodo Estraz."),
    # Meta
    ("FONTE",          "Fonte"),
    ("INCOERENZE",     "⚠ Incoerenze"),
]
NEW_KEYS = {k for k, _ in COLUMNS if k.startswith("NEW_")}

WIDTHS = {
    "ACT_Cognome":16,"NEW_Cognome":16,"ACT_Nome":14,"NEW_Nome":14,
    "LST_Email":32,"NEW_Email":32,"LST_SUser":14,"NEW_SUser":14,
    "ACT_Codice":16,"NEW_Codice":16,"ACT_Descrizione":40,"NEW_Descrizione":40,
    "ACT_Anno":8,"NEW_Anno":8,"ACT_Area":14,"NEW_Area":14,
    "ACT_Cluster":16,"NEW_Cluster":16,"ACT_Note":20,
    "LST_Status":12,"LST_Wave":8,"LST_Month":10,"LST_CertArea":20,
    "LST_CertType":28,"LST_CloudSub":10,
    "PDF_FILE":45,"PDF_MATCH_SCORE":9,"COGNOME_PDF":14,"NOME_PDF":14,
    "TITOLO_PDF":40,"EXTR_METHOD":12,"FONTE":12,"INCOERENZE":55,
}

def _write(merged: list[dict]):
    wb  = openpyxl.Workbook()
    ws  = wb.active
    ws.title = "ANALISI"

    f_hdr = Font(bold=True, color="FFFFFF", name="Arial", size=9)
    f_hdr_new = Font(bold=True, color="1F4E79", name="Arial", size=9)
    f_base = Font(name="Arial", size=9)
    f_inco = Font(name="Arial", size=9, bold=True, color="C00000")
    al_c   = Alignment(horizontal="center", vertical="center", wrap_text=True)
    al_l   = Alignment(vertical="center", wrap_text=False)

    fill_hdr     = PatternFill("solid", start_color=C_HEADER)
    fill_hdr_new = PatternFill("solid", start_color="2E75B6")
    fill_new     = PatternFill("solid", start_color=C_NEW)
    fill_inco    = PatternFill("solid", start_color=C_INCO)
    fill_xl      = PatternFill("solid", start_color=C_ORPHAN_XL)
    fill_pdf     = PatternFill("solid", start_color=C_ORPHAN_PDF)
    fill_unc     = PatternFill("solid", start_color=C_UNCERTAIN)
    fill_ok      = PatternFill("solid", start_color=C_MATCHED)

    keys = [k for k, _ in COLUMNS]
    inco_col = keys.index("INCOERENZE") + 1

    # Header
    for ci, (key, label) in enumerate(COLUMNS, 1):
        c = ws.cell(1, ci, label)
        c.font      = f_hdr_new if key.startswith("NEW_") else f_hdr
        c.fill      = fill_hdr_new if key.startswith("NEW_") else fill_hdr
        c.alignment = al_c
    ws.row_dimensions[1].height = 36
    ws.freeze_panes = "A2"

    for ri, r in enumerate(merged, 2):
        fonte = r.get("FONTE", "")
        has_pdf = bool(r.get("PDF_FILE"))
        unc     = r.get("MATCH_UNCERTAIN", False)

        if fonte == "SOLO_PDF":
            row_fill = fill_pdf
        elif not has_pdf and fonte != "SOLO_LIST":
            row_fill = fill_xl
        elif unc:
            row_fill = fill_unc
        else:
            row_fill = fill_ok

        for ci, (key, _) in enumerate(COLUMNS, 1):
            val = r.get(key, "")
            if val == "False" or val is False: val = ""
            c = ws.cell(ri, ci, val)
            c.alignment = al_l
            if key.startswith("NEW_"):
                c.font = f_base
                c.fill = fill_new
            elif ci == inco_col:
                c.font = f_inco if val else f_base
                c.fill = fill_inco
            else:
                c.font = f_base
                c.fill = row_fill

    for ci, (key, _) in enumerate(COLUMNS, 1):
        ws.column_dimensions[get_column_letter(ci)].width = WIDTHS.get(key, 14)

    ws.auto_filter.ref = ws.dimensions

    # Legenda
    leg = wb.create_sheet("LEGENDA")
    rows_leg = [
        ("Colore/Simbolo", "Significato"),
        ("★ NEW (azzurro)", "Proposta di cleansing/completamento — non modifica l'originale"),
        ("Verde chiaro",    "PDF abbinato con alta confidenza (score ≥ 80)"),
        ("Arancione chiaro","PDF abbinato con bassa confidenza — verificare manualmente"),
        ("Giallo",          "Riga Excel senza PDF corrispondente"),
        ("Arancione scuro", "PDF senza riga Excel — riga aggiunta automaticamente"),
        ("⚠ Incoerenze",   "Campo filtrabile: lista problemi rilevati con proposte di correzione"),
        ("Metodo Estraz.",  "REGEX = estrazione automatica | AI = OpenAI | AI_PERSONA_NON_CENSITA = nome non in lista"),
    ]
    for ri2, (a, b) in enumerate(rows_leg, 1):
        leg.cell(ri2, 1, a).font = Font(bold=(ri2==1), name="Arial", size=10)
        leg.cell(ri2, 2, b).font = Font(name="Arial", size=10)
    leg.column_dimensions["A"].width = 25
    leg.column_dimensions["B"].width = 75

    wb.save(OUT_FILE)
    return OUT_FILE

# ══════════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════════
def main():
    print("=" * 62)
    print("CERT ANALYSIS v2 — SharePoint API + AI")
    print(f"Output: {OUT_FILE}")
    print("=" * 62)

    # 1. Auth + Drive
    print("\n[1/5] Autenticazione Microsoft Graph API...")
    _token()
    drv = _drive_id()
    print(f"      Drive: {drv[:24]}...")

    # 2. Excel
    print(f"\n[2/5] Download + merge {SAP_XLS_NAME}...")
    xls = _download(drv, SAP_XLS_NAME)
    active, lst = _load_excel(xls)
    print(f"      Active: {len(active)} | List: {len(lst)}")
    merged = _merge(active, lst)
    print(f"      Merged: {len(merged)} righe")

    # Lista persone note (per AI)
    known_persons = sorted({
        f"{_norm_name(r.get('ACT_Cognome',''))} {_norm_name(r.get('ACT_Nome',''))}".strip()
        for r in merged if r.get("ACT_Cognome")
    })

    if SKIP_PDF:
        print("\n[3/5][4/5][5/5] --no-pdf: skip")
        orphans = []
    else:
        # 3. Lista PDF
        print(f"\n[3/5] Lista PDF in {CERT_FOLDER}...")
        all_files = _list_folder(drv, CERT_FOLDER, SKIP_DIRS)
        pdfs = [f for f in all_files if f["name"].lower().endswith(".pdf")]
        print(f"      Trovati: {len(pdfs)} PDF")

        # 4. Download + estrazione
        print(f"\n[4/5] Estrazione info PDF (fase 1 regex, fase 2 AI se bassa confidence)...")
        ai_calls = 0

        def _process(pf):
            nonlocal ai_calls
            try:
                if pf.get("download_url"):
                    raw = httpx.get(pf["download_url"], timeout=60, follow_redirects=True).content
                else:
                    raw = _download(drv, pf["sp_path"])
                info = _extract_regex(raw, pf["name"])
                info["sp_path"] = pf["sp_path"]

                # Valuta confidence del cognome estratto
                cog = _norm_name(info["cognome"])
                conf = 0
                if cog and known_persons:
                    res = rfprocess.extractOne(cog, [_norm_name(p.split()[0]) for p in known_persons if p],
                                              scorer=fuzz.ratio)
                    conf = res[1] if res else 0

                if conf < THRESH_NAME_CONFIDENT:
                    # Fase 2: AI con candidati filtrati
                    candidates = []
                    if cog:
                        matches = rfprocess.extract(cog,
                            [_norm_name(p.split()[0]) for p in known_persons if p],
                            scorer=fuzz.ratio, score_cutoff=40, limit=20)
                        used_idx = {m[2] for m in matches}
                        candidates = [known_persons[i] for i in used_idx if i < len(known_persons)]
                    if not candidates:
                        candidates = known_persons[:30]

                    ai_res = _ai_extract(pf["name"], info["text"], candidates)
                    if ai_res:
                        info["cognome"] = ai_res["cognome"] or info["cognome"]
                        info["nome"]    = ai_res["nome"]    or info["nome"]
                        if ai_res["titolo"]: info["titolo"] = ai_res["titolo"]
                        if ai_res["codice"]: info["codice"] = ai_res["codice"]
                        if ai_res["anno"]:   info["anno"]   = ai_res["anno"]
                        in_list = ai_res.get("dalla_lista", True)
                        info["method"] = "AI" if in_list else "AI_PERSONA_NON_CENSITA"
                        with _ai_lock:
                            ai_calls += 1
                    else:
                        info["method"] = "REGEX_LOW_CONFIDENCE"
                else:
                    info["method"] = "REGEX"

                return info, None
            except Exception as e:
                return None, f"{pf['name']}: {e}"

        pdf_infos, errors = [], 0
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(_process, p): p for p in pdfs}
            done = 0
            for fut in as_completed(futs):
                info, err = fut.result()
                done += 1
                if info: pdf_infos.append(info)
                else: errors += 1
                if done % 50 == 0 or done == len(pdfs):
                    print(f"      {done}/{len(pdfs)} elaborati (AI calls: {ai_calls})...", flush=True)
        print(f"      OK: {len(pdf_infos)}, errori: {errors}, AI calls totali: {ai_calls}")

        # 5. Matching
        print(f"\n[5/5] Matching PDF → righe Excel...")
        orphans = _match_pdfs(pdf_infos, merged)
        matched   = sum(1 for r in merged if r.get("PDF_FILE"))
        uncertain = sum(1 for r in merged if r.get("MATCH_UNCERTAIN"))
        print(f"      Match OK: {matched-uncertain} | Incerti: {uncertain} | "
              f"PDF orfani: {len(orphans)} | Excel senza PDF: {sum(1 for r in merged if not r.get('PDF_FILE'))}")

    # Lookup + NEW columns + INCOERENZE
    lk = _build_lookups(merged, raw_lst=lst)
    _propose(merged, orphans if not SKIP_PDF else [], lk)

    # Scrivi
    out = _write(merged)
    print(f"\n✅ File: {out}")
    print(f"   Righe: {len(merged)} | Colonne: {len(COLUMNS)}")

    # Pulizia tmp
    tmp = Path("C:/20.PROGETTI_CLAUDE_CODE/40.CV_MANAGEMENT/SAP_CERTIFICAZIONI_2026_tmp.xlsx")
    if tmp.exists(): tmp.unlink()

if __name__ == "__main__":
    main()
