---
name: nippon-scheme-financials-extractor
description: >
  Extracts scheme-level financial data from Nippon India Mutual Fund consolidated
  annual report PDFs (FY 2024-25). Data points include management fees, GST, R&T,
  custodial, trustee fee, brokerage, marketing, audit, IAP, transaction costs,
  other expenses, total expenses, AUM, TER%, and management fee percentages.
  Strictly no hallucination — return "-" for any missing field.
---

# Nippon India Scheme Financial Extractor — Skill

## Purpose
Extract structured financial data for a single named scheme from one of the
Nippon India consolidated annual report PDFs. All data is for FY 2024-25.

## Source PDFs and Their Contents

| PDF File                                                                        | Contents                                               |
|---------------------------------------------------------------------------------|--------------------------------------------------------|
| Annual-Report-of-Equity-Fund-of-Fund-and-Exchange-Traded-Schemes-...pdf        | All equity schemes, fund of fund schemes, and ETFs     |
| Annual-Report-of-Debt-Index-and-Interval-Schemes-...pdf                        | All debt, index, and interval schemes                  |
| Annual-Report-of-Fixed-Horizon-Schemes-...pdf                                  | Fixed horizon / maturity funds                         |

## Document Structure (applies to all PDFs)

### Page 1 — Scheme Index / Cover
- Lists all schemes covered in this PDF with their full names (bold) and
  category descriptions (plain text below each name, often in parentheses).
- Example entry:
    **Nippon India Vision Fund**
    (Number of Segregated Portfolio-0)(An open ended equity scheme following
    a value investment strategy. Relatively High interest rate risk and
    Moderately High Risk)

### Abridged Revenue Account Section
- Located in the main body of the PDF, after scheme-level Balance Sheets.
- Header: "Abridged Revenue Account" with "(Rs. in lakhs)" unit note.
- Structure: Multi-scheme table with schemes as columns (3–6 per page) and
  line items as rows.
- Two sub-columns per scheme: "Year ended 31 March 2025" | "Year ended 31 March 2024"
- ALWAYS use the "Year ended 31 March 2025" column ONLY.
- Section 1 (INCOME): rows 1.1–1.7, then "Total (A)"
- Section 2 (EXPENSES): rows 2.1–2.11+, then "Total (B)"
- Key expense rows:
  - 2.1: Management fees → mgmt_fees
  - 2.2: Goods and service tax on management fees (GST) → gst
  - 2.3: Registrar and transfer agent's fees → rnt
  - 2.4: Custodian fees → custodial
  - 2.5: Trusteeship fees → trustee_fee
  - 2.6: Commission to agents → brokerage
  - 2.7: Marketing and distribution expenses → marketing_exp
  - 2.8: Audit fees → audit_fees_scheme
  - 2.9: Investor education and awareness expenses → iap
  - 2.10: Other operating expenses → other_exp
  - 2.11: Brokerage & transaction costs → transaction_cost
  - Total (B): → total_exp_scheme

### Key Statistics / Historical Per Unit Section
- Located after the Revenue Account, scheme by scheme (one scheme per section).
- Contains: Closing AUM, Average AUM, Expense Ratio (TER%), Management Fee%.
- Look for these subsections:
  - "Closing AUM (Rs. in Crores)" or "Net Asset Value" block → cl_aum
  - "Average AUM for the year (Rs. in Crores)" → aaum_scheme
  - "Expense Ratio" subsection:
    - Regular Plan: → ter_regular
    - Direct Plan: → ter_direct
  - "Management Fee as % of daily net assets":
    - Regular Plan: → man_fee_pct_regular
    - Direct Plan: → man_fee_pct_direct
  - "Returns" table (1-year or since inception):
    - Regular Plan 1-year return: → reg_return
    - Direct Plan 1-year return: → dir_return

## Known Edge Cases

### ETF Schemes
- No Regular/Direct plan split — a single TER applies.
- Set `ter_direct` and `man_fee_pct_direct` to "-".
- `ter_regular` = the single TER disclosed.

### Schemes with Segregated Portfolios
- If a scheme has "(Number of Segregated Portfolio-N)" notation,
  only extract data for the main scheme (Portfolio-0 or the main account).

### Schemes Absent from Revenue Account
- Some newer or smaller schemes may not have a full Revenue Account in the PDF.
- In that case, set all expense fields to "-" and note in `_meta.missing_fields`.

### Column Alignment
- Revenue Account tables in PDF can have misaligned columns when extracted as text.
- If text extraction produces garbled columns, use extract_tables_from_pages()
  which uses pdfplumber's table extractor and preserves cell boundaries better.

## Validation Rules
- total_exp_scheme should roughly equal the sum of all expense lines above it.
  If the difference is >5%, flag in _meta with "total_exp_mismatch": true.
- ter_regular should always be > ter_direct (direct plans have lower TER).
  If ter_regular < ter_direct, flag in _meta with "ter_order_check_failed": true.
- mgmt_fees should be the largest single expense line in most schemes.
  If not, note in _meta with "mgmt_fees_not_largest": true.
