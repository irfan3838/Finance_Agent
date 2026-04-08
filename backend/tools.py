import json
import os
import time
import tempfile
from pathlib import Path
import fitz  # PyMuPDF — fast native text extraction
import openpyxl
from openpyxl.styles import Font, PatternFill
from langchain_core.tools import tool
from backend.memory import get_nav_hints, save_nav_hints
from backend import gcs


@tool
def read_pdf_text(pdf_path: str, page_numbers: list[int] | None = None) -> str:
    """
    Extract text from a Mutual Fund Annual Report PDF.

    pdf_path: absolute path to the PDF on disk.
    page_numbers: optional list of 0-indexed page numbers to read.
                  Omit (pass null) to read ALL pages — use for first-time discovery.
                  Pass a specific list for targeted fast extraction once
                  nav hints are known.

    Returns text with '--- PAGE {n} ---' separators so you can identify page numbers.
    IMPORTANT: Do NOT hallucinate data. Only return values explicitly found in the text.
    """
    t0 = time.time()
    print(f"[tool:read_pdf_text] pdf_path={pdf_path}")
    print(f"[tool:read_pdf_text] page_numbers={page_numbers if page_numbers is not None else 'ALL'}")
    parts = []
    doc = fitz.open(pdf_path)
    try:
        total_pages = doc.page_count
        print(f"[tool:read_pdf_text] PDF has {total_pages} pages")
        indices = list(page_numbers) if page_numbers is not None else list(range(total_pages))
        for n, i in enumerate(indices, start=1):
            if 0 <= i < total_pages:
                page_t0 = time.time()
                page = doc.load_page(i)
                # "text" with sort=True preserves natural reading order and
                # keeps multi-column / table layouts aligned well enough for
                # an LLM to parse rows. Much faster than pdfplumber and
                # cleaner than the default unsorted stream.
                text = page.get_text("text", sort=True) or ""

                # Detect tables on this page and append them as structured
                # markdown so the LLM sees clean rows even if the flat text
                # mangled columns. Uses PyMuPDF's native table finder.
                try:
                    tables = page.find_tables()
                    if tables and tables.tables:
                        table_dumps = []
                        for t_idx, tbl in enumerate(tables.tables):
                            rows = tbl.extract()
                            if rows:
                                table_dumps.append(
                                    f"[TABLE {t_idx}]\n" +
                                    "\n".join(" | ".join((c or "").strip() for c in row) for row in rows)
                                )
                        if table_dumps:
                            text = text + "\n\n" + "\n\n".join(table_dumps)
                except Exception as e:
                    print(f"[tool:read_pdf_text]   page {i} table-detect warn: {e}")

                parts.append(f"--- PAGE {i} ---\n{text}")
                print(f"[tool:read_pdf_text]   page {i} ({n}/{len(indices)}): "
                      f"{len(text)} chars in {time.time() - page_t0:.2f}s")
    finally:
        doc.close()
    joined = "\n\n".join(parts)
    print(f"[tool:read_pdf_text] returning {len(joined)} chars from {len(parts)} pages "
          f"in {time.time() - t0:.2f}s")
    return joined


@tool
def load_nav_hints(amc_name_normalized: str) -> str:
    """
    Check if navigation hints (page locations of financial sections) are stored
    for a given AMC from a previous extraction run.

    amc_name_normalized: AMC name lowercased with spaces as underscores,
                         e.g. 'axis_mutual_fund', 'hdfc_mutual_fund'.

    Returns a JSON string of the stored hints if found,
    or the literal string 'NOT_FOUND' if this AMC is new (Discovery Mode).
    """
    print(f"[tool:load_nav_hints] amc={amc_name_normalized!r}")
    result = get_nav_hints(amc_name_normalized)
    if result is None:
        print("[tool:load_nav_hints] -> NOT_FOUND (Discovery Mode)")
        return "NOT_FOUND"
    print("[tool:load_nav_hints] -> found hints (Fast Mode)")
    return json.dumps(result, indent=2)


@tool
def save_nav_hints_tool(
    amc_name_normalized: str,
    hints_json: str,
    financial_year: str,
    pdf_description: str,
) -> str:
    """
    Persist the nav hints discovered during a first-time extraction.
    Call this ONLY when load_nav_hints returned NOT_FOUND.

    amc_name_normalized: AMC name lowercased, spaces as underscores.
    hints_json: JSON string of the _nav_hints object (page ranges discovered).
    financial_year: e.g. 'FY 2024-25'.
    pdf_description: filename or short description of the source PDF.

    Returns 'SAVED' on success or 'ERROR: <message>' on failure.
    """
    print(f"[tool:save_nav_hints_tool] amc={amc_name_normalized!r}, year={financial_year!r}")
    try:
        hints = json.loads(hints_json)
        save_nav_hints(amc_name_normalized, hints, financial_year, pdf_description)
        print("[tool:save_nav_hints_tool] -> SAVED")
        return "SAVED"
    except Exception as e:
        print(f"[tool:save_nav_hints_tool] -> ERROR: {e}")
        return f"ERROR: {e}"


@tool
def generate_xlsx(result_json: str, output_path: str) -> str:
    """
    Generate an XLSX file from the complete extraction result JSON.

    result_json: the full extraction result as a JSON string
                 (with _meta, _nav_hints, amc_financials, scheme_financials).
    output_path: absolute path where the .xlsx should be saved.

    Creates two sheets:
      - 'AMC Financials'  : field/value pairs (one row per field)
      - 'Scheme Financials': one row per scheme, all columns as headers

    Returns 'OK:<output_path>' on success or 'ERROR: <message>' on failure.
    """
    print(f"[tool:generate_xlsx] output_path={output_path}")
    try:
        data = json.loads(result_json)
        print(f"[tool:generate_xlsx] parsed result_json ({len(result_json)} chars)")

        meta = data.get("_meta") or data.get("meta") or {}
        unit_note = meta.get("unit_note") or "unit not specified"
        amc_name = (meta.get("amc_name_normalized") or "").replace("_", " ").title()
        print(f"[tool:generate_xlsx] unit_note={unit_note!r}, amc={amc_name!r}")

        wb = openpyxl.Workbook()

        bold = Font(bold=True)
        header_fill = PatternFill("solid", fgColor="DDEEFF")
        unit_fill = PatternFill("solid", fgColor="FFF4C2")

        # ── Sheet 1: AMC Financials ───────────────────────────────────────────
        ws1 = wb.active
        ws1.title = "AMC Financials"

        # Banner rows describing the source AMC and the reporting unit
        ws1.append([f"AMC: {amc_name}" if amc_name else "AMC Financials", ""])
        ws1["A1"].font = bold
        ws1.append([f"Reporting Unit: {unit_note}", ""])
        ws1["A2"].font = bold
        ws1["A2"].fill = unit_fill
        ws1["B2"].fill = unit_fill
        ws1.append(["Field", f"Value ({unit_note})"])
        ws1["A3"].font = bold
        ws1["A3"].fill = header_fill
        ws1["B3"].font = bold
        ws1["B3"].fill = header_fill
        ws1.freeze_panes = "A4"
        ws1.auto_filter.ref = "A3:B3"

        AMC_LABELS = [
            ("mutual_fund_name", "Mutual Fund Name"),
            ("year", "Year"),
            ("standalone_consolidated", "Standalone / Consolidated"),
            ("aaum_crores", "AAUM (INR Crores)"),
            ("share_capital", "Share Capital"),
            ("reserve_surplus", "Reserve & Surplus"),
            ("net_worth", "Net Worth [DERIVED]"),
            ("avg_investment", "Avg. Investment"),
            ("management_fees_mf", "Management Fees – MF"),
            ("fees_aif_venture", "Fees from AIF & Venture Fund"),
            ("fees_pms", "Fees from PMS"),
            ("advisory_fees", "Advisory Fees"),
            ("income_other_services", "Income from Other Services"),
            ("other_income", "Other Income"),
            ("exceptional_income", "Exceptional Income"),
            ("total_income", "Total Income [DERIVED]"),
            ("operating_income", "Operating Income [DERIVED]"),
            ("income_other_than_mf", "Income Other Than MF [DERIVED]"),
            ("employee_cost", "Employee Cost [DERIVED]"),
            ("finance_cost", "Finance Cost"),
            ("fees_and_commission", "Fees & Commission"),
            ("depreciation_amortization", "Depreciation & Amortization"),
            ("other_expenses_total", "Other Expenses Total [DERIVED]"),
            ("total_exp", "Total Expenses [DERIVED]"),
            ("pbt", "PBT [DERIVED]"),
            ("tax", "Tax"),
            ("pat", "PAT [DERIVED]"),
            ("operating_profit", "Operating Profit [DERIVED]"),
            ("auditor", "Auditor"),
            ("foreign_earnings", "Foreign Earnings"),
            ("foreign_expenses", "Foreign Expenses"),
            ("salaries_wages", "Salaries & Wages"),
            ("pf_gratuity", "PF / Gratuity"),
            ("share_based_payment", "Share Based Payment"),
            ("staff_welfare", "Staff Welfare"),
            ("no_of_employees", "No. of Employees"),
            ("marketing", "Marketing"),
            ("outsource", "Outsource"),
            ("legal_prof", "Legal & Professional"),
            ("it", "IT"),
            ("csr", "CSR"),
            ("admin", "Admin"),
            ("rent", "Rent"),
            ("training", "Training"),
            ("insurance", "Insurance"),
            ("audit_fees", "Audit Fees"),
            ("membership_subscription", "Membership / Subscription"),
            ("others", "Others"),
            ("no_of_branches", "No. of Branches"),
        ]
        amc = data.get("amc_financials", {})
        for key, label in AMC_LABELS:
            ws1.append([label, amc.get(key, "-")])
        ws1.column_dimensions["A"].width = 44
        ws1.column_dimensions["B"].width = 24

        # ── Sheet 2: Scheme Financials ────────────────────────────────────────
        ws2 = wb.create_sheet("Scheme Financials")
        scheme_keys = [
            "fund_house", "scheme_name", "year", "category", "short_category",
            "mgmt_fees", "gst", "rnt", "custodial", "trustee_fee", "brokerage",
            "marketing_exp", "audit_fees_scheme", "iap", "transaction_cost",
            "other_exp", "less_recovered_from_amc", "total_exp_scheme",
            "cl_aum", "aaum_scheme", "ter_regular", "ter_direct",
            "man_fee_pct_regular", "man_fee_pct_direct", "reg_return", "dir_return",
        ]
        # Monetary columns — mark these with the reporting unit in the header
        monetary_cols = {
            "mgmt_fees", "gst", "rnt", "custodial", "trustee_fee", "brokerage",
            "marketing_exp", "audit_fees_scheme", "iap", "transaction_cost",
            "other_exp", "less_recovered_from_amc", "total_exp_scheme",
            "cl_aum", "aaum_scheme",
        }
        # Percentage columns — mark with (%)
        pct_cols = {"ter_regular", "ter_direct", "man_fee_pct_regular",
                    "man_fee_pct_direct", "reg_return", "dir_return"}

        # Banner row with the unit (merge is applied at the end, after all
        # data + column widths, to avoid an openpyxl quirk where MergedCell
        # placeholders interact badly with later column-dimension writes
        # and raise: 'MergedCell' object has no attribute 'column_letter')
        ws2.append([f"Reporting Unit: {unit_note}"])
        ws2["A1"].font = bold
        ws2["A1"].fill = unit_fill

        # Header row — append unit / % suffix to money and pct columns
        header_labels = []
        for k in scheme_keys:
            base = k.replace("_", " ").title()
            if k in monetary_cols:
                header_labels.append(f"{base} ({unit_note})")
            elif k in pct_cols:
                header_labels.append(f"{base} (%)")
            else:
                header_labels.append(base)
        ws2.append(header_labels)
        for col_idx in range(1, len(header_labels) + 1):
            cell = ws2.cell(row=2, column=col_idx)
            cell.font = bold
            cell.fill = header_fill
        ws2.freeze_panes = "A3"

        for scheme in data.get("scheme_financials", []):
            ws2.append([scheme.get(k, "-") for k in scheme_keys])

        from openpyxl.utils import get_column_letter
        for col_idx in range(1, len(scheme_keys) + 1):
            ws2.column_dimensions[get_column_letter(col_idx)].width = 22

        # Apply the banner merge LAST — see comment above.
        ws2.merge_cells(
            start_row=1, start_column=1,
            end_row=1, end_column=len(scheme_keys),
        )

        # Extract run_id from the output_path stem (e.g. /tmp/output_xlsx/{run_id}.xlsx)
        run_id = Path(output_path).stem
        blob_path = f"output_xlsx/{run_id}.xlsx"

        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            wb.save(tmp_path)
            gcs.upload_file(
                tmp_path,
                blob_path,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        finally:
            os.remove(tmp_path)

        gcs_uri = f"gs://{gcs.BUCKET_NAME}/{blob_path}"
        print(f"[tool:generate_xlsx] -> uploaded to {gcs_uri}")
        return gcs_uri
    except Exception as e:
        print(f"[tool:generate_xlsx] -> ERROR: {e}")
        return f"ERROR: {e}"
