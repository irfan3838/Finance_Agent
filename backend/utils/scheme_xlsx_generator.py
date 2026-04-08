import os
import tempfile
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from backend import gcs

FIELD_ORDER = [
    "fund_house", "scheme_name", "year", "category", "short_category",
    "mgmt_fees", "gst", "rnt", "custodial", "trustee_fee", "brokerage",
    "marketing_exp", "audit_fees_scheme", "iap", "transaction_cost",
    "other_exp", "less_recovered_from_amc", "total_exp_scheme",
    "cl_aum", "aaum_scheme", "ter_regular", "ter_direct",
    "man_fee_pct_regular", "man_fee_pct_direct", "reg_return", "dir_return",
]

FIELD_LABELS = {
    "fund_house":              "Fund House",
    "scheme_name":             "Scheme Name",
    "year":                    "Year",
    "category":                "Category",
    "short_category":          "Short Category",
    "mgmt_fees":               "Management Fees (₹ Lakhs)",
    "gst":                     "GST (₹ Lakhs)",
    "rnt":                     "R&T Fees (₹ Lakhs)",
    "custodial":               "Custodial Fees (₹ Lakhs)",
    "trustee_fee":             "Trustee Fee (₹ Lakhs)",
    "brokerage":               "Brokerage (₹ Lakhs)",
    "marketing_exp":           "Marketing Expenses (₹ Lakhs)",
    "audit_fees_scheme":       "Audit Fees (₹ Lakhs)",
    "iap":                     "IAP (₹ Lakhs)",
    "transaction_cost":        "Transaction Cost (₹ Lakhs)",
    "other_exp":               "Other Expenses (₹ Lakhs)",
    "less_recovered_from_amc": "Less: Recovered from AMC (₹ Lakhs)",
    "total_exp_scheme":        "Total Expenses (₹ Lakhs)",
    "cl_aum":                  "Closing AUM (₹ Crores)",
    "aaum_scheme":             "AAUM (₹ Crores)",
    "ter_regular":             "TER% - Regular",
    "ter_direct":              "TER% - Direct",
    "man_fee_pct_regular":     "Man Fee% - Regular",
    "man_fee_pct_direct":      "Man Fee% - Direct",
    "reg_return":              "Regular Return (%)",
    "dir_return":              "Direct Return (%)",
}

HEADER_FILL = PatternFill(start_color="1A73E8", end_color="1A73E8", fill_type="solid")
HEADER_FONT = Font(bold=True, color="FFFFFF", size=11)
LABEL_FONT  = Font(bold=True, size=10)
DATA_FONT   = Font(size=10)


def generate_scheme_xlsx(run_id: str, result: dict) -> str:
    """Generate a fresh XLSX from scheme result JSON. Returns path to the file."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Scheme Financials"

    # Header row
    ws.cell(row=1, column=1, value="Field").font = HEADER_FONT
    ws.cell(row=1, column=1).fill = HEADER_FILL
    ws.cell(row=1, column=1).alignment = Alignment(horizontal="center")
    ws.cell(row=1, column=2, value="Value").font = HEADER_FONT
    ws.cell(row=1, column=2).fill = HEADER_FILL
    ws.cell(row=1, column=2).alignment = Alignment(horizontal="center")

    # Set column widths
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 32

    # Data rows
    for row_idx, key in enumerate(FIELD_ORDER, start=2):
        label = FIELD_LABELS.get(key, key)
        value = result.get(key, "-")

        label_cell = ws.cell(row=row_idx, column=1, value=label)
        label_cell.font = LABEL_FONT
        label_cell.alignment = Alignment(wrap_text=True, vertical="center")

        val_cell = ws.cell(row=row_idx, column=2, value=value)
        val_cell.font = DATA_FONT
        val_cell.alignment = Alignment(vertical="center")

        # Alternate row shading
        if row_idx % 2 == 0:
            fill = PatternFill(start_color="F0F4FF", end_color="F0F4FF", fill_type="solid")
            label_cell.fill = fill
            val_cell.fill = fill

    # Meta sheet
    meta = result.get("_meta", {})
    if meta:
        ws_meta = wb.create_sheet("Extraction Meta")
        ws_meta.column_dimensions["A"].width = 28
        ws_meta.column_dimensions["B"].width = 50
        ws_meta.cell(row=1, column=1, value="Key").font = HEADER_FONT
        ws_meta.cell(row=1, column=1).fill = HEADER_FILL
        ws_meta.cell(row=1, column=2, value="Value").font = HEADER_FONT
        ws_meta.cell(row=1, column=2).fill = HEADER_FILL
        for r, (k, v) in enumerate(meta.items(), start=2):
            ws_meta.cell(row=r, column=1, value=str(k)).font = LABEL_FONT
            ws_meta.cell(row=r, column=2, value=str(v) if not isinstance(v, str) else v).font = DATA_FONT

    blob_path = f"scheme_xlsx/{run_id}.xlsx"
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
    print(f"[scheme_xlsx] Uploaded: {gcs_uri}")
    return gcs_uri
