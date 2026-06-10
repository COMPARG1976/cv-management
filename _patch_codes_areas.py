"""
_patch_codes_areas.py
=====================
Applica codici certificazione, area e cluster alle righe identificate.
Regole:
  - Confidenza ALTA  → codice senza ?
  - Confidenza PROBABILE/INCERTA → codice con ? in coda
  - Non sovrascrive valori già presenti (a meno di flag --force-code)
"""
from __future__ import annotations
import argparse
import openpyxl
from openpyxl.styles import PatternFill

FILL_PATCHED = PatternFill("solid", fgColor="FFF9C4")   # giallo tenue

# ---------------------------------------------------------------------------
# Mappa: row → (new_code, new_area, new_cluster)
# None = non toccare quel campo
# ---------------------------------------------------------------------------
PATCHES: dict[int, tuple[str | None, str | None, str | None]] = {

    # ── SOLO_LIST (Sourcing & Procurement) ─────────────────────────────────
    364: ("C_TS452_2021?", "SUPPLY_CHAIN", "SAP_LOG"),
    365: ("C_TS452_2021?", "SUPPLY_CHAIN", "SAP_LOG"),
    366: ("C_TS452_2021?", "SUPPLY_CHAIN", "SAP_LOG"),
    367: ("C_TS452_2021?", "SUPPLY_CHAIN", "SAP_LOG"),
    368: ("C_TS452_2021?", "SUPPLY_CHAIN", "SAP_LOG"),
    369: ("C_TS452_2021?", "SUPPLY_CHAIN", "SAP_LOG"),
    370: ("C_TS452_2021?", "SUPPLY_CHAIN", "SAP_LOG"),

    # ── SOLO_PDF rows ───────────────────────────────────────────────────────
    # r392 GAROFALO – C_EPMBPC_11 già presente, manca area
    392: (None,              "BPC_BI",             "SAP_ANALYTICS"),
    # r394 D'ALESIO – codice malformato "SAP C_TS410" → pulito
    394: ("C_TS410_2020",    "CLOUD_IMPLEMENTATION","SAP_TECH"),
    # r395 D'ALESIO – Project Systems ERP 6.0 EHP7
    395: ("C_TPLM22_67",     "PROJECT_MANAGEMENT", "SAP_PM"),
    # r396 SCOTTO – Commerce Cloud 1905 Developer
    396: ("P_C4HCD_1905",    "SALES",              "SAP_SD"),
    # r397 D'ALESIO – HCM ERP 6.0 EHP5
    397: ("C_THR12_65",      "HCM",                "SAP_HCM"),
    # r398 ZILIANI – SAP Activate Project Manager
    398: ("C_ACTIVATE13",    "PROJECT_MANAGEMENT", "SAP_PM"),
    # r399 FARAONI – Process Data Analyst Signavio
    399: ("C_SIGDA_2403",    "SIGNAVIO",           "SAP_MISC"),
    # r400 FARAONI – Business Transformation Consultant
    400: ("C_SIGBT_2409",    "SIGNAVIO",           "SAP_MISC"),
    # r401 FARAONI – Process Management Consultant Signavio
    401: ("C_SIGPM_2403",    "SIGNAVIO",           "SAP_MISC"),
    # r402 MADERA – S/4HANA Cloud private Application Specialist (desc troncata)
    402: ("C_S4CS_2308?",    "CLOUD_IMPLEMENTATION","SAP_TECH"),
    # r403 FARAONI – Validating Business Transformation
    403: ("C_SIGVT_2506",    "SIGNAVIO",           "SAP_MISC"),
    # r404 POPLAVSKYY – Process Data Analyst Signavio
    404: ("C_SIGDA_2403",    "SIGNAVIO",           "SAP_MISC"),
    # r405 CAPUANI – SAP Signavio (generico/vecchio)
    405: ("C_SIGDA_2403",    "SIGNAVIO",           "SAP_MISC"),
    # r406 PETITTI – CRM Service EHP1 7.0
    406: ("P_CRMSRV_71",     "SALES",              "SAP_SD"),
    # r407 PETITTI – HANA 2.0 SPS03 Application Associate
    407: ("C_HANAIMP_15?",   "TECH_BASIS",         "SAP_TECH"),
    # r409 PETITTI – HANA 2.0 SPS03 Development Associate
    409: ("C_HANADEV_15?",   "TECH_ABAP",          "SAP_TECH"),
    # r410 PETITTI – HANA 2.0 SPS03 Technology Associate
    410: ("C_HANATEC_15",    "TECH_BASIS",         "SAP_TECH"),
    # r412 PETITTI – System Administration (SAP NetWeaver)
    412: ("C_TADM55_75?",    "TECH_BASIS",         "SAP_TECH"),
    # r413 PETITTI – Technology Professional SAP System Security
    413: ("P_SECAUTH_21",    "TECH_BASIS",         "SAP_TECH"),
    # r414 PETITTI – S/4HANA Conversion and SAP System Upgrade
    414: ("E_S4HCON2022",    "TECH_BASIS",         "SAP_TECH"),
    # r415 PETITTI – SAP Process Orchestration 7.50
    415: ("C_PO_7513",       "TECH_BASIS",         "SAP_TECH"),
    # r416 GAZZIERO – Solution Manager Mandatory
    416: ("C_SM100_7210",    "TECH_BASIS",         "SAP_TECH"),
    # r417 GAZZIERO – System Admin SAP HANA database NW 7.4
    417: ("C_HANATEC_10?",   "TECH_BASIS",         "SAP_TECH"),
    # r418 GAZZIERO – HANA 2.0 SPS05
    418: ("C_HANATEC_17",    "TECH_BASIS",         "SAP_TECH"),
    # r419 TIBURTINI – Solution Manager Mandatory
    419: ("C_SM100_7210",    "TECH_BASIS",         "SAP_TECH"),

    # ── OLD_COMPARETTI rows ────────────────────────────────────────────────
    # r420 ARONI – Application Professional Supplier Relationship Management
    420: ("P_SRM_72?",       "SUPPLY_CHAIN",       "SAP_LOG"),
    # r421 FICAIA – Application Associate Edition 2014 SAP HANA
    421: ("C_HANAIMP_10?",   "TECH_BASIS",         "SAP_TECH"),
    # r422 FICAIA – Development Specialist ABAP for SAP HANA Edition 2016
    422: ("E_HANAAW_17?",    "TECH_ABAP",          "SAP_TECH"),
    # r423 FICAIA – Technology Associate Edition 2014 SAP HANA
    423: ("C_HANATEC_10?",   "TECH_BASIS",         "SAP_TECH"),
    # r424 COMPARETTI – CONCUR (SAP Travel & Expense)
    424: ("C_THR95_2311?",   "HCM",                "SAP_HCM"),
    # r425 COMPARETTI – Professional Scrum Master I (Scrum.org, non SAP)
    425: ("PSM-I",           "PROJECT_MANAGEMENT", "SAP_PM"),
    # r426 ROMEO – C_EPMBPC_75 già presente, manca area
    426: (None,              "BPC_BI",             "SAP_ANALYTICS"),
    # r427 ROMEO – C_EPMBPC_10 già presente, manca area
    427: (None,              "BPC_BI",             "SAP_ANALYTICS"),
    # r428 SALONIA – "Certificazione 21 02 2014 ROMA salonia" (SAP HANA probabile)
    428: ("C_HANATEC_10?",   "TECH_BASIS",         "SAP_TECH"),
    # r430 GAROFALO – BOPC10 (BPC training → cert BPC)
    430: ("C_EPMBPC_73?",    "BPC_BI",             "SAP_ANALYTICS"),
    # r431 FINDENTI – Management Accounting CO
    431: ("C_TFIN22_67?",    "FIN_CONTROLLING",    "SAP_FIN"),
    # r432 FINDENTI – C_TS410_2020 già presente, manca area
    432: (None,              "CLOUD_IMPLEMENTATION","SAP_TECH"),
    # r433 GAITAN – BOPC10 (BPC training)
    433: ("C_EPMBPC_73?",    "BPC_BI",             "SAP_ANALYTICS"),
    # r434 COMPARETTI – "Professional" (troppo vago, nessun codice)
    434: (None,              "PROJECT_MANAGEMENT", "SAP_PM"),
    # r435 INGENITO – Attestati 2017 (contenuto non identificabile)
    435: (None,              "TECH_BASIS",         "SAP_TECH"),
    # r436 LONGO – C_TBI30_73 già presente, manca area (BusinessObjects Web Intelligence)
    436: (None,              "BPC_BI",             "SAP_ANALYTICS"),
    # r437 LONGO – P_BIE_73 già presente, manca area (BI Expert BW)
    437: (None,              "BPC_BI",             "SAP_ANALYTICS"),
    # r438 FIDENTI – Application Associate 2014 SAP HANA
    438: ("C_HANAIMP_10?",   "TECH_BASIS",         "SAP_TECH"),
    # r439 FIDENTI – Application Associate 2014 SAP HANA (1)
    439: ("C_HANAIMP_10?",   "TECH_BASIS",         "SAP_TECH"),
    # r440 FIDENTI – Application Professional SRM
    440: ("P_SRM_72?",       "SUPPLY_CHAIN",       "SAP_LOG"),
    # r441 COMPARETTI – PMP (PMI, non SAP)
    441: ("PMP",             "PROJECT_MANAGEMENT", "SAP_PM"),
    # r442 ROMEO – C_EPMBPC_11 già presente, manca area
    442: (None,              "BPC_BI",             "SAP_ANALYTICS"),
    # r443 ROMEO – Business Intelligence with SAP BW
    443: ("C_TBW45H_75?",    "BPC_BI",             "SAP_ANALYTICS"),
    # r445 INGENITO – SAP Analytics Cloud
    445: ("C_SAC_2402?",     "BPC_BI",             "SAP_ANALYTICS"),
    # r446 VOLPE – BOPC110 (BPC cert)
    446: ("C_EPMBPC_73?",    "BPC_BI",             "SAP_ANALYTICS"),
}


def main(filepath: str | None = None, dry_run: bool = False, force_code: bool = False) -> None:
    import glob, os
    if filepath is None:
        SP = (r"C:\Users\GiuseppeComparetti\MASHFROG GROUP S.R.L"
              r"\ENT_SOLUTION_M4P_STAFF - Documenti")
        files = sorted(glob.glob(os.path.join(SP, "CERT_ANALYSIS_*.xlsx")), reverse=True)
        if not files:
            raise FileNotFoundError("No CERT_ANALYSIS_*.xlsx found")
        filepath = files[0]
    print(f"File: {filepath}")

    wb = openpyxl.load_workbook(filepath)
    ws = wb["ANALISI"]
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]

    def C(name: str) -> int | None:
        for i, h in enumerate(headers):
            if h == name:
                return i + 1
        return None

    col_ncode = C("★ NEW Codice")
    col_narea = C("★ NEW Area")
    col_nclus = C("★ NEW Cluster")

    updated = 0
    skipped = 0

    for row, (new_code, new_area, new_clust) in PATCHES.items():
        if row > ws.max_row:
            print(f"  WARN: row {row} beyond max_row={ws.max_row}, skipped")
            continue

        # Code
        if new_code and col_ncode:
            cell = ws.cell(row, col_ncode)
            existing = str(cell.value).strip() if cell.value else ""
            if not existing or force_code or existing.startswith("SAP "):
                cell.value = new_code
                cell.fill = FILL_PATCHED
                updated += 1
                print(f"  r{row} CODE: {repr(existing)} -> {repr(new_code)}")
            else:
                skipped += 1

        # Area
        if new_area and col_narea:
            cell = ws.cell(row, col_narea)
            existing = str(cell.value).strip() if cell.value else ""
            if not existing or force_code:
                cell.value = new_area
                cell.fill = FILL_PATCHED
                updated += 1
            # also fix wrong SUPPLY_CHAIN → SAP_LOG in cluster
        elif not new_area and col_narea:
            pass  # keep existing

        # Cluster
        if new_clust and col_nclus:
            cell = ws.cell(row, col_nclus)
            existing = str(cell.value).strip() if cell.value else ""
            if not existing or existing == new_area or force_code:
                # fix cases where cluster was mistakenly set to area value
                cell.value = new_clust
                cell.fill = FILL_PATCHED
                updated += 1

    print(f"\nCells updated: {updated}  |  Codes skipped (already set): {skipped}")

    if dry_run:
        print("[DRY RUN] Not saved.")
        return

    wb.save(filepath)
    print(f"Saved: {filepath}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--file", default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force-code", action="store_true",
                   help="Overwrite existing codes too (use with care)")
    args = p.parse_args()
    main(filepath=args.file, dry_run=args.dry_run, force_code=args.force_code)
