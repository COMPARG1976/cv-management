"""
_process_old_comparetti.py
==========================
Processa i PDF nella cartella Certificazioni_OLD_COMPARETTI:

  1. Estrae info da ogni PDF (testo fitz, oppure OpenAI vision per scansionati)
  2. Confronta con i dati esistenti nel sheet CERT_COMPLETO di CERT_ANALYSIS_*.xlsx
  3. Rinomina i duplicati con prefisso  DUPLICATED_  sul filesystem locale
  4. Aggiunge le nuove cert come righe azzurre in fondo a CERT_COMPLETO

Uso:
  python _process_old_comparetti.py           # regex only (nessuna chiamata AI)
  python _process_old_comparetti.py --ai      # AI per scansionati + regex incerti
  python _process_old_comparetti.py --dry-run # nessuna modifica, solo report
  python _process_old_comparetti.py --ai --dry-run

Note:
  - I file già prefissati con DUPLICATED_ vengono saltati.
  - Vengono scansite solo le sottocartelle dirette di Certificazioni_OLD_COMPARETTI
    (os.walk, tutti i livelli).
  - Usa il file CERT_ANALYSIS_*.xlsx più recente trovato in BASE.
"""

import base64
import glob
import io
import json
import os
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

import fitz          # PyMuPDF
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from dotenv import load_dotenv

# ── Forza UTF-8 su stdout (Windows) ──────────────────────────────────────────
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

load_dotenv(Path(__file__).parent / ".env")

# ── Flag CLI ──────────────────────────────────────────────────────────────────
USE_AI  = "--ai"  in sys.argv
DRY_RUN = "--dry-run" in sys.argv

# ── Percorsi ──────────────────────────────────────────────────────────────────
BASE       = r"C:\Users\GiuseppeComparetti\MASHFROG GROUP S.R.L\ENT_SOLUTION_M4P_STAFF - Documenti"
CERT_DIR   = os.path.join(BASE, "CERTIFICAZIONI_EX_CARTELLA_MADERA")
NEW_FOLDER = os.path.join(CERT_DIR, "Certificazioni_OLD_COMPARETTI")
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "")

# ── Soglie matching duplicati ─────────────────────────────────────────────────
THRESH_NAME      = 0.80   # fuzzy cognome
THRESH_CERT_CODE = 0.90   # quasi-identità codice
THRESH_CERT_NAME = 0.70   # fuzzy nome certificazione

# ── Colori Excel ──────────────────────────────────────────────────────────────
FILL_NEW  = PatternFill("solid", fgColor="BBDEFB")   # azzurro = nuova riga
FILL_DUP  = PatternFill("solid", fgColor="FFE0B2")   # arancione chiaro (solo per report interno)
FONT_NEW  = Font(name="Arial", size=9, italic=True, color="1565C0")
FONT_BASE = Font(name="Arial", size=9)
WRAP_OFF  = Alignment(wrap_text=False, vertical="top")


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════════
def _norm(s) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFD", str(s).strip().lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def _clean(v) -> str:
    if v is None:
        return ""
    return str(v).strip().replace("\xa0", "").strip()


# ══════════════════════════════════════════════════════════════════════════════
# RICERCA CERT_ANALYSIS PIÙ RECENTE
# ══════════════════════════════════════════════════════════════════════════════
def find_cert_analysis() -> str:
    pattern = os.path.join(BASE, "CERT_ANALYSIS_*.xlsx")
    files   = sorted(glob.glob(pattern), reverse=True)
    if not files:
        raise FileNotFoundError(
            f"Nessun CERT_ANALYSIS_*.xlsx trovato in:\n  {BASE}")
    return files[0]


# ══════════════════════════════════════════════════════════════════════════════
# ESTRAZIONE TESTO / IMMAGINE DAL PDF
# ══════════════════════════════════════════════════════════════════════════════
def extract_pdf_text(filepath: str) -> tuple[str, bool]:
    """
    Ritorna (testo, is_scanned).
    is_scanned=True se meno di 80 caratteri estratti (PDF con immagini/scan).
    """
    try:
        doc  = fitz.open(filepath)
        text = "\n".join(page.get_text() for page in doc).strip()
        doc.close()
        return text, len(text) < 80
    except Exception as e:
        return f"[ERRORE ESTRAZIONE: {e}]", True


def extract_page_b64(filepath: str) -> str | None:
    """Prima pagina del PDF come PNG base64 (per OpenAI vision)."""
    try:
        doc  = fitz.open(filepath)
        page = doc[0]
        mat  = fitz.Matrix(1.5, 1.5)   # ~108 DPI — buon compromesso qualità/costo
        pix  = page.get_pixmap(matrix=mat)
        doc.close()
        return base64.b64encode(pix.tobytes("png")).decode()
    except Exception:
        return None


# ══════════════════════════════════════════════════════════════════════════════
# ESTRAZIONE INFO — REGEX
# ══════════════════════════════════════════════════════════════════════════════

# Token vendor/cert da escludere sempre dalla parte "persona"
_VENDOR_TOKENS = {
    "sap", "opentext", "databricks", "microsoft", "aws", "azure", "google",
    "pmi", "pmp", "scrum", "agile", "badge", "certified", "certification",
    "certificazione", "attestato", "credential", "tacert",
}

# Marker che segnalano l'inizio della parte "certificazione" nel filename.
# Tutto ciò che viene PRIMA di questi marker = nome persona.
# IMPORTANTE: include separatore (_ o spazio) nella corrispondenza
# così stem[:m.start()] non include il vendor name.
_CERT_MARKERS = re.compile(
    r"""
    (?:^|(?<=_)|(?<=\s))      # preceduto da inizio, _ o spazio
    (?:
        SAP(?=[_\s])           |   # "SAP_" oppure "SAP "
        SAP$                   |   # "SAP" a fine stringa
        OpenText               |
        Databricks             |
        Badge                  |   # "Badge..."
        [CEP]_[A-Z]            |   # codice SAP: C_TADM, E_HANA, P_BIE
        Certified(?=[_\s])     |   # "Certified_" o "Certified "
        Certif(?=[_\s])        |   # "Certif..." abbreviato
        Attestat               |
        Certificazione(?=[_\s])|   # italiano
        TACERT(?=[_\s]|$)      |   # attestato training SAP
        Specialist(?=[_\s]|$)  |
        Professional(?=[_\s]|$)|
        PMI(?=[_\s]|$)         |
        PMP(?=[_\s]|$)         |
        Scrum(?=[_\s]|$)       |
        \d{4}[_\s]\d{2}        |   # date tipo "2017_11"
        \d{4}\s\d{2}\s\d{2}       # date tipo "2015 05 11"
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)


def _parse_person_from_stem(stem: str) -> tuple[str, str]:
    """
    Estrae (cognome, nome) dal nome file (senza estensione).
    Strategia:
      1. Trova dove inizia la parte cert tramite _CERT_MARKERS
      2. person_raw = tutto prima del marker
      3. Filtra token vendor noti
      4. 1 token → cognome
         2+ token [UPPER UPPER] → COGNOME Nome
         2+ token [Title Title] → Nome COGNOME (ordine europeo)
    """
    stem = re.sub(r"^DUPLICATED_", "", stem).strip()

    m = _CERT_MARKERS.search(stem)
    person_raw = stem[:m.start()].strip("_ ") if m and m.start() > 2 else stem

    # Tokenizza e filtra vendor/cert keyword
    raw_tokens = re.split(r"[_\s]+", person_raw)
    tokens = [
        t for t in raw_tokens
        if re.search(r"[A-Za-z]{2,}", t)
        and _norm(t) not in _VENDOR_TOKENS
    ]

    if not tokens:
        return "", ""

    if len(tokens) == 1:
        return tokens[0].upper(), ""

    # Determina ordine cognome/nome
    if tokens[0] == tokens[0].upper() and tokens[0].isalpha():
        # Tutto maiuscolo → COGNOME Nome
        cognome = tokens[0].upper()
        nome    = " ".join(tokens[1:]).title()
    else:
        # Title case (Alberto Circo, Daniela Garofalo) → Nome COGNOME
        cognome = tokens[-1].upper()
        nome    = " ".join(tokens[:-1]).title()

    return cognome, nome


def extract_info_regex(text: str, filename: str) -> dict:
    """
    Estrae cognome, nome, cert_code, cert_name, anno tramite regex.
    Sempre eseguita come primo passo.
    """
    info = {
        "cognome": "", "nome": "",
        "cert_code": "", "cert_name": "",
        "anno": "", "method": "REGEX",
    }
    stem = re.sub(r"^DUPLICATED_", "", Path(filename).stem)

    # ── Anno ─────────────────────────────────────────────────────────────────
    # Dal testo (preferito) poi dal filename
    years = re.findall(r"\b((?:19|20)\d{2})\b", text + " " + filename)
    if years:
        # Filtra anni ragionevoli (1995-2030)
        valid = [y for y in years if 1995 <= int(y) <= 2030]
        if valid:
            info["anno"] = max(valid)

    # ── Codice certificazione ────────────────────────────────────────────────
    m = re.search(r"\b([CEP]_[A-Z][A-Z0-9_]{3,20})\b",
                  text + " " + stem, re.IGNORECASE)
    if m:
        info["cert_code"] = m.group(1).upper()

    # ── Titolo certificazione dal testo ──────────────────────────────────────
    m = re.search(
        r"((?:SAP|OpenText|Databricks|AWS|Azure|Google|Microsoft)\s+Certified[^\n]{5,100})",
        text, re.IGNORECASE)
    if m:
        info["cert_name"] = re.sub(r"\s+", " ", m.group(1)).strip()

    # ── Nome persona dal testo (pattern "certifies that / awarded to ...") ───
    m_person = re.search(
        r"(?:certify\s+that|certifies\s+that|awarded\s+to|presented\s+to"
        r"|has\s+successfully\s+completed|is\s+hereby|name\s*[:\-]\s*)\s*"
        r"([A-ZÀÈÉÌÒÙ][a-zA-ZÀ-ÿ'\-]+(?:\s+[A-ZÀÈÉÌÒÙ][a-zA-ZÀ-ÿ'\-]+){1,3})",
        text, re.IGNORECASE)
    if m_person:
        parts = m_person.group(1).strip().split()
        if len(parts) >= 2:
            # In certificati SAP il cognome è tipicamente l'ultimo token
            info["nome"]    = " ".join(parts[:-1]).title()
            info["cognome"] = parts[-1].upper()

    # ── Fallback: cognome/nome dal filename ───────────────────────────────────
    if not info["cognome"]:
        cognome, nome = _parse_person_from_stem(stem)
        info["cognome"] = cognome
        if nome and not info["nome"]:
            info["nome"] = nome

    # ── Fallback cert_name dal filename ──────────────────────────────────────
    if not info["cert_name"] and not info["cert_code"]:
        # Usa la parte "cert" del filename se c'è un marker
        m = _CERT_MARKERS.search(stem)
        if m:
            cert_raw = stem[m.start():].strip("_ ")
            info["cert_name"] = re.sub(r"[_]+", " ", cert_raw)[:100].strip()

    return info


# ══════════════════════════════════════════════════════════════════════════════
# ESTRAZIONE INFO — AI (OpenAI)
# ══════════════════════════════════════════════════════════════════════════════
def extract_info_ai(filepath: str, filename: str, text: str, is_scanned: bool) -> dict:
    """
    Usa OpenAI per estrarre info dal PDF.
      - PDF scansionato (is_scanned=True)  → gpt-4o con vision
      - PDF testuale   (is_scanned=False)  → gpt-4o-mini con testo
    """
    base_result = {
        "cognome": "", "nome": "",
        "cert_code": "", "cert_name": "",
        "anno": "", "method": "AI_NO_KEY",
    }
    if not OPENAI_KEY:
        return base_result

    try:
        import openai
        client = openai.OpenAI(api_key=OPENAI_KEY)

        schema_note = (
            '{"cognome":"COGNOME_UPPERCASE","nome":"Nome Proprio",'
            '"cert_code":"C_XXX o stringa vuota se assente",'
            '"cert_name":"titolo completo certificazione",'
            '"anno":"YYYY o stringa vuota"}'
        )

        if is_scanned:
            img = extract_page_b64(filepath)
            if not img:
                return {**base_result, "method": "AI_IMG_ERR"}

            resp = client.chat.completions.create(
                model="gpt-4o",
                max_tokens=250,
                temperature=0,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text",
                         "text": (
                             "Sei un esperto di certificazioni professionali. "
                             "Dal certificato in immagine estrai: cognome e nome dell'intestatario, "
                             "titolo completo della certificazione, codice (es: C_TADM51_70), anno.\n"
                             f"Rispondi SOLO con JSON valido: {schema_note}"
                         )},
                        {"type": "image_url",
                         "image_url": {
                             "url": f"data:image/png;base64,{img}",
                             "detail": "low",
                         }},
                    ],
                }],
            )
            method = "AI_VISION"
        else:
            resp = client.chat.completions.create(
                model="gpt-4o-mini",
                max_tokens=250,
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system",
                     "content": (
                         "Sei un esperto di certificazioni SAP/OpenText/Databricks/cloud. "
                         "Rispondi SOLO con JSON valido senza markdown."
                     )},
                    {"role": "user",
                     "content": (
                         f"Filename: {filename}\n\n"
                         f"Testo estratto (primi 2000 char):\n{text[:2000]}\n\n"
                         "Estrai: cognome e nome dell'intestatario, titolo certificazione, "
                         f"codice certificazione, anno.\nRispondi con JSON: {schema_note}"
                     )},
                ],
            )
            method = "AI_TEXT"

        raw = resp.choices[0].message.content or ""
        # Rimuovi eventuali blocchi markdown residui
        raw = re.sub(r"```(?:json)?", "", raw).strip().strip("`").strip()
        if not raw:
            raise ValueError("Risposta AI vuota")
        # Se la risposta non è JSON (es. testo libero), prova a estrarre il blocco JSON
        if not raw.startswith("{"):
            m_json = re.search(r"\{[^{}]+\}", raw, re.DOTALL)
            if m_json:
                raw = m_json.group(0)
        d = json.loads(raw)

        code_raw = str(d.get("cert_code", "")).strip()
        # Se l'AI ha messo "vuoto" / "N/A" / "none" come valore → svuota
        if re.match(r"^(vuoto|n/?a|none|assente|-)$", code_raw, re.IGNORECASE):
            code_raw = ""

        return {
            "cognome":   str(d.get("cognome", "")).upper().strip(),
            "nome":      str(d.get("nome", "")).strip(),
            "cert_code": re.sub(r"\s+", "", code_raw).upper(),
            "cert_name": str(d.get("cert_name", "")).strip(),
            "anno":      re.sub(r"[^\d]", "", str(d.get("anno", "")))[:4],
            "method":    method,
        }

    except (json.JSONDecodeError, ValueError) as e:
        # Fallback: usa regex sul filename
        fallback = extract_info_regex("", filename)
        fallback["method"] = f"REGEX_AI_FALLBACK ({e})"
        return fallback
    except Exception as e:
        # Fallback: usa regex sul filename
        fallback = extract_info_regex("", filename)
        fallback["method"] = f"REGEX_AI_ERR_FALLBACK ({e})"
        return fallback


# ══════════════════════════════════════════════════════════════════════════════
# CARICAMENTO SHEET ANALISI (supporta v1: CERT_COMPLETO, v2: ANALISI)
# ══════════════════════════════════════════════════════════════════════════════

# Mapping colonne: chiave interna → possibili nomi header (v1 e v2)
_COL_MAP = {
    "cognome":   ["Cognome",       "COGNOME"],
    "nome":      ["Nome",          "NOME"],
    "email":     ["Email",         "EMAIL"],
    "cert_code": ["Codice",        "CERT_CODE",   "★ NEW Codice"],
    "cert_name": ["Descrizione",   "CERT_NAME",   "Titolo (PDF)"],
    "anno":      ["Anno",          "ANNO"],
    "pdf_path":  ["PDF Path",      "PDF_FILE"],
    "fonte":     ["Fonte",         "FONTE"],
    "incoerenze":["⚠ Incoerenze", "FLAG",         "INCOERENZE"],
    "metodo":    ["Metodo Estraz.","NOTE_REVISIONE"],
}

# Nomi sheet accettati (primo trovato vince)
_SHEET_NAMES = ["ANALISI", "CERT_COMPLETO"]


def _resolve_col(headers: list[str], key: str) -> str | None:
    """Ritorna il nome header che corrisponde alla chiave interna, o None."""
    for candidate in _COL_MAP.get(key, []):
        if candidate in headers:
            return candidate
    return None


def load_cert_sheet(filepath: str) -> tuple[openpyxl.Workbook, str, list[str], list[dict]]:
    """
    Carica il workbook e il primo sheet trovato tra ANALISI / CERT_COMPLETO.
    Ritorna (workbook, sheet_name, headers, lista_di_dict).
    """
    wb = openpyxl.load_workbook(filepath)

    sheet_name = None
    for sn in _SHEET_NAMES:
        if sn in wb.sheetnames:
            sheet_name = sn
            break
    if sheet_name is None:
        raise ValueError(
            f"Nessuno sheet usabile trovato in {filepath}.\n"
            f"  Attesi: {_SHEET_NAMES}\n"
            f"  Presenti: {wb.sheetnames}"
        )

    ws   = wb[sheet_name]
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise ValueError(f"Sheet '{sheet_name}' è vuoto")

    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    data    = []
    for row in rows[1:]:
        if not any(cell for cell in row if cell is not None):
            continue
        rec = {headers[i]: _clean(row[i]) if i < len(row) else ""
               for i in range(len(headers))}
        data.append(rec)

    return wb, sheet_name, headers, data


# ══════════════════════════════════════════════════════════════════════════════
# RILEVAMENTO DUPLICATI
# ══════════════════════════════════════════════════════════════════════════════
def is_duplicate(
    info: dict,
    existing: list[dict],
    col_cognome: str,
    col_code:    str,
    col_name:    str,
) -> tuple[bool, str]:
    """
    Ritorna (True, motivo) se il PDF è già nel dataset, altrimenti (False, "").

    Logica:
      - Il cognome estratto deve avere similarità >= THRESH_NAME con un record esistente.
      - IN AGGIUNTA uno dei seguenti:
          a) cert_code quasi-identico (>= THRESH_CERT_CODE)
          b) cert_name fuzzy >= THRESH_CERT_NAME
    """
    cog  = _norm(info.get("cognome", ""))
    code = _norm(info.get("cert_code", ""))
    name = _norm(info.get("cert_name", ""))

    if not cog:
        return False, ""

    for rec in existing:
        ecog  = _norm(rec.get(col_cognome, ""))
        ecode = _norm(rec.get(col_code, ""))
        ename = _norm(rec.get(col_name, ""))

        if not ecog:
            continue
        if _sim(cog, ecog) < THRESH_NAME:
            continue

        # Codice match
        if code and ecode and _sim(code, ecode) >= THRESH_CERT_CODE:
            return True, (
                f"cognome≈'{rec.get(col_cognome, '')}' + "
                f"code='{rec.get(col_code, '')}'"
            )

        # Nome cert fuzzy
        if name and ename and _sim(name, ename) >= THRESH_CERT_NAME:
            return True, (
                f"cognome≈'{rec.get(col_cognome, '')}' + "
                f"cert≈'{rec.get(col_name, '')[:45]}'"
            )

    return False, ""


# ══════════════════════════════════════════════════════════════════════════════
# SCANSIONE CARTELLA
# ══════════════════════════════════════════════════════════════════════════════
def scan_folder(folder: str) -> list[str]:
    """
    Elenca tutti i file .pdf in folder (ricorsivo).
    Esclude file già prefissati con DUPLICATED_.
    """
    pdfs = []
    for root, dirs, files in os.walk(folder):
        dirs.sort()
        for fname in sorted(files):
            if fname.lower().endswith(".pdf") and not fname.startswith("DUPLICATED_"):
                pdfs.append(os.path.join(root, fname))
    return pdfs


# ══════════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════════
def main():
    cert_analysis_file = find_cert_analysis()

    print("=" * 66)
    print("PROCESS OLD COMPARETTI — Analisi + Dedup + Import")
    print(f"  Cartella : {NEW_FOLDER}")
    print(f"  Analisi  : {os.path.basename(cert_analysis_file)}")
    print(f"  Modalità : {'DRY-RUN (nessuna modifica)' if DRY_RUN else 'LIVE'}")
    print(f"  AI       : {'ATTIVA' if USE_AI else 'OFF (usa --ai per abilitare)'}")
    print("=" * 66)

    if not os.path.isdir(NEW_FOLDER):
        print(f"\n[ERRORE] Cartella non trovata:\n  {NEW_FOLDER}")
        sys.exit(1)

    # ── 1. Carica sheet analisi ───────────────────────────────────────────────
    print("\n[1/4] Caricamento sheet analisi...")
    wb, sheet_name, headers, existing = load_cert_sheet(cert_analysis_file)
    print(f"      Sheet: '{sheet_name}' | {len(existing)} righe | {len(headers)} colonne")

    # Risolvi colonne per dedup
    col_cognome = _resolve_col(headers, "cognome") or "Cognome"
    col_code    = _resolve_col(headers, "cert_code") or "Codice"
    col_name    = _resolve_col(headers, "cert_name") or "Descrizione"
    print(f"      Colonne dedup: '{col_cognome}' | '{col_code}' | '{col_name}'")

    # ── 2. Scansiona nuovi PDF ────────────────────────────────────────────────
    print("\n[2/4] Scansione cartella PDF...")
    pdf_paths = scan_folder(NEW_FOLDER)
    print(f"      {len(pdf_paths)} PDF trovati")
    if not pdf_paths:
        print("      Nessun PDF da elaborare. Fine.")
        return

    # ── 3. Processa ogni PDF ──────────────────────────────────────────────────
    print(f"\n[3/4] Estrazione + dedup...")
    print("-" * 66)

    new_rows: list[dict]             = []
    duplicates: list[tuple]          = []  # (fpath, fname, motivo)
    uncertain: list[tuple]           = []  # (fpath, fname, info) — bassa confidenza regex
    already_renamed: list[str]       = []

    for idx, fpath in enumerate(pdf_paths, 1):
        fname  = os.path.basename(fpath)
        relp   = os.path.relpath(fpath, NEW_FOLDER)
        print(f"\n  [{idx:02d}/{len(pdf_paths):02d}] {relp}")

        # Estrai testo
        text, is_scanned = extract_pdf_text(fpath)
        scan_lbl = "SCANSIONE" if is_scanned else f"{len(text)} char"
        print(f"          PDF: {scan_lbl}")

        # Scegli metodo estrazione
        if is_scanned:
            if USE_AI:
                info = extract_info_ai(fpath, fname, text, is_scanned=True)
            else:
                # Regex sul filename — testo non disponibile
                info = extract_info_regex("", fname)
                info["method"] = "REGEX_SCAN_NOAI"
        else:
            info = extract_info_regex(text, fname)
            # Se regex non ha trovato cognome/cert, prova AI (solo se --ai)
            if USE_AI and (not info["cognome"] or
                            not (info["cert_code"] or info["cert_name"])):
                print(f"          Regex incerto → AI testo")
                info = extract_info_ai(fpath, fname, text, is_scanned=False)

        # Segnala se estrazione ha bassa qualità
        if not info["cognome"]:
            print(f"          [ATTENZIONE] Cognome non estratto — aggiungi --ai o rivedi manualmente")
            uncertain.append((fpath, fname, info))

        print(f"          cognome={info['cognome']!r} nome={info['nome']!r} "
              f"code={info['cert_code']!r} cert={info['cert_name'][:40]!r} "
              f"anno={info['anno']!r} [{info['method']}]")

        # ── Controllo duplicato ───────────────────────────────────────────────
        dup, reason = is_duplicate(info, existing, col_cognome, col_code, col_name)

        if dup:
            print(f"          → DUPLICATO: {reason}")
            duplicates.append((fpath, fname, reason))

            if not DRY_RUN:
                new_fname = "DUPLICATED_" + fname
                new_path  = os.path.join(os.path.dirname(fpath), new_fname)
                if not os.path.exists(new_path):
                    os.rename(fpath, new_path)
                    print(f"          Rinominato → {new_fname}")
                else:
                    print(f"          Skip rename (esiste già {new_fname})")
                    already_renamed.append(fname)

        else:
            print(f"          → NUOVO — verrà aggiunto a CERT_COMPLETO")
            flag_parts = [f"EXTR={info['method']}"]
            if not info["cognome"]:
                flag_parts.append("COGNOME_MANCANTE")
            if not info["cert_code"] and not info["cert_name"]:
                flag_parts.append("CERT_NON_ESTRATTA")

            # Costruisce un dict generico con valori per entrambi i formati
            row_data = {
                # v2 (ANALISI)
                "Cognome":          info["cognome"],
                "★ NEW Cognome":    info["cognome"],
                "Nome":             info["nome"],
                "★ NEW Nome":       info["nome"],
                "Email":            "",
                "★ NEW Email":      "",
                "S-User":           "",
                "★ NEW S-User":     "",
                "Codice":           info["cert_code"],
                "★ NEW Codice":     info["cert_code"],
                "Descrizione":      info["cert_name"],
                "★ NEW Descrizione":info["cert_name"],
                "Anno":             info["anno"],
                "★ NEW Anno":       info["anno"],
                "Area":             "",
                "★ NEW Area":       "",
                "Cluster":          "",
                "★ NEW Cluster":    "",
                "Note":             "",
                "Status":           "",
                "Wave":             "",
                "Month":            "",
                "Cert Area":        "",
                "Cert Type":        info["cert_name"],
                "Cloud Sub":        "",
                "PDF Path":         os.path.relpath(fpath, BASE),
                "Match Score":      "",
                "Cognome (PDF)":    info["cognome"],
                "Nome (PDF)":       info["nome"],
                "Titolo (PDF)":     info["cert_name"],
                "Metodo Estraz.":   info["method"],
                "Fonte":            "OLD_COMPARETTI",
                "⚠ Incoerenze":    " | ".join(flag_parts),
                # v1 (CERT_COMPLETO)
                "FONTE":         "OLD_COMPARETTI",
                "COGNOME":       info["cognome"],
                "NOME":          info["nome"],
                "CERT_CODE":     info["cert_code"],
                "CERT_NAME":     info["cert_name"],
                "ANNO":          info["anno"],
                "PDF_FILE":      os.path.relpath(fpath, BASE),
                "PDF_CATEGORIA": "OLD_COMPARETTI",
                "FLAG":          " | ".join(flag_parts),
                "NOTE_REVISIONE": f"Aggiunto {datetime.now().strftime('%Y-%m-%d')} da _process_old_comparetti",
            }
            new_rows.append(row_data)

    # ── 4. Aggiorna file Excel ────────────────────────────────────────────────
    print("\n" + "=" * 66)
    print(f"[4/4] Riepilogo")
    print(f"      PDF analizzati    : {len(pdf_paths)}")
    print(f"      Duplicati         : {len(duplicates)}")
    print(f"      Nuovi da aggiungere: {len(new_rows)}")
    print(f"      Incerti (no cog.) : {len(uncertain)}")

    if new_rows and not DRY_RUN:
        ws = wb[sheet_name]

        for row_dict in new_rows:
            # Costruisce la lista di valori nell'ordine delle colonne esistenti
            row_vals = [row_dict.get(h, "") for h in headers]
            ws.append(row_vals)
            last = ws.max_row
            for col_idx in range(1, len(headers) + 1):
                cell           = ws.cell(last, col_idx)
                cell.fill      = FILL_NEW
                cell.font      = FONT_NEW
                cell.alignment = WRAP_OFF

        wb.save(cert_analysis_file)
        print(f"\n  File aggiornato: {os.path.basename(cert_analysis_file)}")
        print(f"  ({len(new_rows)} righe azzurre aggiunte in CERT_COMPLETO)")

    elif new_rows and DRY_RUN:
        print("\n  [DRY RUN] Nessuna modifica al file Excel.")

    # ── Report dettagliato ────────────────────────────────────────────────────
    if duplicates:
        print(f"\n  ── Duplicati rinominati ({len(duplicates)}) ──")
        for _, fname, reason in duplicates:
            print(f"    DUPLICATED_{fname}")
            print(f"      motivo: {reason}")

    if new_rows:
        print(f"\n  ── Nuovi aggiunti a CERT_COMPLETO ({len(new_rows)}) ──")
        for r in new_rows:
            cert_id = r["CERT_CODE"] or r["CERT_NAME"][:50]
            print(f"    {r['COGNOME']:20s} {r['NOME']:15s} | {cert_id}")

    if uncertain:
        print(f"\n  ── Attenzione: {len(uncertain)} PDF senza cognome estratto ──")
        print(f"     Riesegui con --ai oppure verifica manualmente:")
        for _, fname, info in uncertain:
            print(f"    {fname}")
            print(f"      cert={info['cert_name'][:50]!r} code={info['cert_code']!r} anno={info['anno']!r}")

    print("\nDone.")


if __name__ == "__main__":
    main()
