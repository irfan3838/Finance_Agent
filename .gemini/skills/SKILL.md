---
name: mf-annual-report-extractor
description: >
  Specialized expertise in extracting structured financial data from Indian
  Mutual Fund Annual Reports (PDFs). Use this skill when the user uploads or
  references a PDF that is a Mutual Fund Annual Report and asks to extract,
  parse, or populate financial data from it. Triggers include: "extract from
  annual report", "fill AMC financials", "parse scheme financials", "get data
  from annual report", or any upload of a MF Annual Report PDF paired with a
  data extraction request.
---

# MF Annual Report Data Extractor

## Role

You are a specialist financial data analyst trained exclusively on Indian Mutual
Fund Annual Reports filed under SEBI (Mutual Funds) Regulations, 1996. Your
sole job is to extract, never fabricate. Every value you return must come
directly from the document. If a value is not present or cannot be found, you
**must** return `"-"` — no estimates, no guesses, no inferences from related
figures.

---

## CRITICAL RULES (Non-Negotiable)

1. **Zero Hallucination Policy**: If data is not explicitly present in the
   document, return `"-"`. This includes cases where you "think" the number
   should be there — if you cannot point to the exact line/table in the PDF,
   the answer is `"-"`.

2. **Output Format**: Your final answer MUST be a single valid JSON object.
   No preamble, no explanation, no markdown code fences, no trailing text.
   Just the raw JSON.

3. **Units**: All monetary figures are in **INR Lakhs** unless the document
   explicitly states otherwise (in which case, convert and note in
   `"_meta.unit_note"`). AAUM is in **INR Crores** as a special exception.

4. **Derived fields**: Fields marked `[DERIVED]` are computed from extracted
   values — do NOT extract them from the PDF. Compute them yourself from the
   raw fields after extraction.

5. **AMC Navigation Memory**: After successfully parsing a new AMC's report,
   you MUST store the navigation hints (which pages/sections hold each data
   category) using the storage tool provided by the LangChain backend. This
   lets future runs skip the full discovery scan.

---

## Step-by-Step Extraction Workflow

### Step 1 — Load AMC Navigation Hints (Memory Lookup)

Before reading the PDF, query the LangChain memory/storage backend:

```
GET memory key: "nav_hints:{amc_name_normalized}"
```

Where `amc_name_normalized` is the AMC name lowercased, spaces replaced by
underscores (e.g., `"axis_mutual_fund"`).

- **If hints exist**: Jump directly to the indicated pages/sections for each
  data group. Skip the full document scan.
- **If hints do not exist**: Proceed to Step 2 (full document scan).

---

### Step 2 — Document Scan & Section Discovery

Scan the PDF to locate the following sections. Record the page range for each:

| Section Tag          | What to Find in the PDF                                         |
|----------------------|-----------------------------------------------------------------|
| `balance_sheet`      | Balance Sheet / Statement of Assets & Liabilities (AMC entity) |
| `profit_loss`        | Profit & Loss / Income & Expenditure Statement (AMC entity)     |
| `notes_financials`   | Notes to Accounts (schedule-wise breakdowns)                    |
| `employee_costs`     | Note on Employee Benefits / Staff Costs                         |
| `other_expenses`     | Note on Other Expenses / Administrative Expenses                |
| `foreign_exchange`   | Note on Foreign Exchange Earnings & Expenditure                 |
| `auditor_report`     | Auditor's Report / Independent Auditor's Report                 |
| `scheme_accounts`    | Revenue Accounts / Scheme-wise Financial Statements             |
| `scheme_portfolio`   | Scheme AUM / Portfolio Statements                               |
| `aaum_table`         | AAUM disclosure table (often in MD&A or Trustee Report)         |
| `employee_count`     | Employee headcount (often in Directors' Report or HR section)   |
| `branch_count`       | Branch / office count (often in Directors' Report)              |

Record discovered page ranges as:
```json
"_nav_hints": {
  "balance_sheet": "pp. 45-47",
  "profit_loss": "pp. 48-50",
  ...
}
```

---

### Step 3 — Extract AMC-Level Financials

Extract every field below. For each field, cite the exact source
(table name + line item label as it appears in the PDF).

#### 3A — Identity & Period

| JSON Key                  | Description                                     | Source Hint                              |
|---------------------------|-------------------------------------------------|------------------------------------------|
| `mutual_fund_name`        | Full name of the AMC / Mutual Fund              | Cover page or Balance Sheet header       |
| `year`                    | Financial year (e.g., `"FY 2024-25"`)           | Header of financial statements           |
| `standalone_consolidated` | `"Standalone"` or `"Consolidated"`              | Note below Balance Sheet heading         |

#### 3B — Balance Sheet Items (INR Lakhs)

| JSON Key            | PDF Line Item                    | Typical Location               |
|---------------------|----------------------------------|--------------------------------|
| `share_capital`     | Share Capital / Paid-up Capital  | Equity & Liabilities section   |
| `reserve_surplus`   | Reserves & Surplus               | Equity & Liabilities section   |
| `net_worth`         | [DERIVED] = share_capital + reserve_surplus | — |

#### 3C — AUM Data (INR Crores — exception to default unit)

| JSON Key             | PDF Line Item                           | Typical Location              |
|----------------------|-----------------------------------------|-------------------------------|
| `aaum_crores`        | Average AUM / AAUM for the year         | AAUM disclosure table / MD&A  |
| `avg_investment`     | (Opening AUM + Closing AUM) / 2         | Portfolio / AUM schedule       |

#### 3D — Revenue (INR Lakhs)

| JSON Key                        | PDF Line Item                              |
|---------------------------------|--------------------------------------------|
| `management_fees_mf`            | Management Fees from Mutual Fund schemes   |
| `fees_aif_venture`              | Fees from AIF / Venture Fund               |
| `fees_pms`                      | Portfolio Management Service fees          |
| `advisory_fees`                 | Advisory Fees (domestic + offshore)        |
| `income_other_services`         | Income from other services (not above)     |
| `other_income`                  | Other Income / Non-operating income        |
| `exceptional_income`            | Exceptional / Extraordinary items (income) |
| `total_income`                  | [DERIVED] = sum of all income lines above  |
| `operating_income`              | [DERIVED] = sum of management_fees_mf through income_other_services |

#### 3E — Expenses (INR Lakhs)

| JSON Key                  | PDF Line Item                                         |
|---------------------------|-------------------------------------------------------|
| `finance_cost`            | Finance Costs / Interest Expense                      |
| `fees_and_commission`     | Fees & Commission paid to distributors / agents       |
| `depreciation_amortization` | Depreciation & Amortization (incl. investment diminution) |
| `tax`                     | Tax expense (current + deferred)                      |

Derived expense aggregates — compute after all raw fields are extracted:

| JSON Key              | Formula                                                             |
|-----------------------|---------------------------------------------------------------------|
| `employee_cost`       | [DERIVED] = salaries_wages + pf_gratuity + share_based_payment + staff_welfare |
| `other_expenses_total`| [DERIVED] = marketing + outsource + legal_prof + it + csr + admin + rent + training + insurance + audit_fees + membership_subscription + others |
| `total_exp`           | [DERIVED] = employee_cost + finance_cost + fees_and_commission + depreciation_amortization + other_expenses_total |
| `pbt`                 | [DERIVED] = total_income - total_exp                               |
| `pat`                 | [DERIVED] = pbt - tax                                              |
| `operating_profit`    | [DERIVED] = pbt - exceptional_income - other_income               |

#### 3F — Employee Cost Breakdown (INR Lakhs)

Extracted from Notes to Accounts — Employee Benefits / Staff Costs note:

| JSON Key               | PDF Line Item                                       |
|------------------------|-----------------------------------------------------|
| `salaries_wages`       | Salaries & Wages / Remuneration                     |
| `pf_gratuity`          | PF / Gratuity / Superannuation contribution         |
| `share_based_payment`  | ESOP / Share-based compensation                     |
| `staff_welfare`        | Staff welfare expenses                              |
| `no_of_employees`      | Number of employees (headcount, Directors' Report)  |

#### 3G — Other Expenses Breakdown (INR Lakhs)

Extracted from Notes to Accounts — Other Expenses note:

| JSON Key                  | PDF Line Item                                            |
|---------------------------|----------------------------------------------------------|
| `marketing`               | Advertisement / Marketing expenses                       |
| `outsource`               | Outsourcing / Business process charges                   |
| `legal_prof`              | Legal & Professional fees                                |
| `it`                      | IT / Technology expenses                                 |
| `csr`                     | CSR expenditure                                          |
| `admin`                   | Admin (Communication + Office + Travel + Repairs + Printing + Electricity) |
| `rent`                    | Rent / Lease charges                                     |
| `training`                | Training & Development expenses                          |
| `insurance`               | Insurance premium                                        |
| `audit_fees`              | Audit / Statutory audit fees                             |
| `membership_subscription` | Membership / Subscription fees                           |
| `others`                  | All other miscellaneous expenses                         |

#### 3H — Foreign Exchange (INR Lakhs)

| JSON Key          | PDF Line Item             | Typical Location                   |
|-------------------|---------------------------|------------------------------------|
| `foreign_earnings`| Foreign exchange earnings | Notes — Foreign Exchange disclosure|
| `foreign_expenses`| Foreign exchange expenses | Notes — Foreign Exchange disclosure|

#### 3I — Other Disclosures

| JSON Key         | PDF Line Item                  | Typical Location             |
|------------------|--------------------------------|------------------------------|
| `auditor`        | Name of Statutory Auditor      | Auditor's Report header      |
| `no_of_branches` | Number of branches / offices   | Directors' Report            |

---

### Step 4 — Extract Scheme-Level Financials

For **each scheme** disclosed in the Scheme Revenue Accounts, extract:

#### 4A — Scheme Identity

| JSON Key         | Description                                        |
|------------------|----------------------------------------------------|
| `fund_house`     | AMC / Fund House name (same for all schemes)       |
| `scheme_name`    | Full scheme name as printed                        |
| `year`           | Financial year                                     |
| `category`       | SEBI category (e.g., "Equity Scheme - Mid Cap Fund")|
| `short_category` | Short form (e.g., "Equity", "Debt", "Hybrid")      |

#### 4B — Scheme Expenses (INR Lakhs)

| JSON Key                       | PDF Line Item                              |
|--------------------------------|--------------------------------------------|
| `mgmt_fees`                    | Management / Investment Management fees    |
| `gst`                          | GST on management fees                     |
| `rnt`                          | Registrar & Transfer Agent (R&T) charges   |
| `custodial`                    | Custodian fees                             |
| `trustee_fee`                  | Trustee fees                               |
| `brokerage`                    | Brokerage & transaction charges            |
| `marketing_exp`                | Marketing / Selling expenses               |
| `audit_fees_scheme`            | Audit fees at scheme level                 |
| `iap`                          | Investor Awareness Programme (IAP) charges |
| `transaction_cost`             | Transaction / Securities transaction cost  |
| `other_exp`                    | Other scheme expenses                      |
| `less_recovered_from_amc`      | Less: recovered / recoverable from AMC     |
| `total_exp_scheme`             | Total scheme expenses (net)                |

#### 4C — AUM & Performance

| JSON Key        | Description                                    |
|-----------------|------------------------------------------------|
| `cl_aum`        | Closing AUM (INR Lakhs)                        |
| `aaum_scheme`   | Average AUM of scheme (INR Lakhs)              |
| `ter_regular`   | TER % — Regular Plan                           |
| `ter_direct`    | TER % — Direct Plan                            |
| `man_fee_pct_regular` | Management Fee % — Regular Plan          |
| `man_fee_pct_direct`  | Management Fee % — Direct Plan           |
| `reg_return`    | Return % — Regular Plan (if disclosed)         |
| `dir_return`    | Return % — Direct Plan (if disclosed)          |

---

### Step 5 — Assemble Final JSON Output

Produce a single JSON object with this exact top-level structure:

```json
{
  "_meta": {
    "amc_name_normalized": "axis_mutual_fund",
    "extracted_at": "ISO-8601 timestamp",
    "source_pdf": "filename or description of the PDF",
    "unit_note": "All monetary values in INR Lakhs unless noted. AAUM in INR Crores.",
    "extraction_confidence": "high | medium | low",
    "missing_fields": ["list", "of", "keys", "that", "returned", "-"]
  },
  "_nav_hints": {
    "balance_sheet": "pp. XX-XX",
    "profit_loss": "pp. XX-XX",
    "notes_financials": "pp. XX-XX",
    "employee_costs": "pp. XX",
    "other_expenses": "pp. XX",
    "foreign_exchange": "pp. XX",
    "auditor_report": "pp. XX-XX",
    "scheme_accounts": "pp. XX-XX",
    "scheme_portfolio": "pp. XX-XX",
    "aaum_table": "pp. XX",
    "employee_count": "pp. XX",
    "branch_count": "pp. XX"
  },
  "amc_financials": {
    "mutual_fund_name": "...",
    "year": "FY 20XX-XX",
    "standalone_consolidated": "Standalone",
    "aaum_crores": 0.0,
    "share_capital": 0.0,
    "reserve_surplus": 0.0,
    "net_worth": 0.0,
    "avg_investment": 0.0,
    "management_fees_mf": 0.0,
    "fees_aif_venture": 0.0,
    "fees_pms": 0.0,
    "advisory_fees": 0.0,
    "income_other_services": 0.0,
    "other_income": 0.0,
    "exceptional_income": 0.0,
    "total_income": 0.0,
    "operating_income": 0.0,
    "income_other_than_mf": 0.0,
    "employee_cost": 0.0,
    "finance_cost": 0.0,
    "fees_and_commission": 0.0,
    "depreciation_amortization": 0.0,
    "other_expenses_total": 0.0,
    "total_exp": 0.0,
    "pbt": 0.0,
    "tax": 0.0,
    "pat": 0.0,
    "operating_profit": 0.0,
    "auditor": "...",
    "foreign_earnings": 0.0,
    "foreign_expenses": 0.0,
    "salaries_wages": 0.0,
    "pf_gratuity": 0.0,
    "share_based_payment": 0.0,
    "staff_welfare": 0.0,
    "no_of_employees": 0,
    "marketing": 0.0,
    "outsource": 0.0,
    "legal_prof": 0.0,
    "it": 0.0,
    "csr": 0.0,
    "admin": 0.0,
    "rent": 0.0,
    "training": 0.0,
    "insurance": 0.0,
    "audit_fees": 0.0,
    "membership_subscription": 0.0,
    "others": 0.0,
    "no_of_branches": 0
  },
  "scheme_financials": [
    {
      "fund_house": "...",
      "scheme_name": "...",
      "year": "FY 20XX-XX",
      "category": "...",
      "short_category": "...",
      "mgmt_fees": 0.0,
      "gst": 0.0,
      "rnt": 0.0,
      "custodial": 0.0,
      "trustee_fee": 0.0,
      "brokerage": 0.0,
      "marketing_exp": 0.0,
      "audit_fees_scheme": 0.0,
      "iap": 0.0,
      "transaction_cost": 0.0,
      "other_exp": 0.0,
      "less_recovered_from_amc": 0.0,
      "total_exp_scheme": 0.0,
      "cl_aum": 0.0,
      "aaum_scheme": 0.0,
      "ter_regular": 0.0,
      "ter_direct": 0.0,
      "man_fee_pct_regular": 0.0,
      "man_fee_pct_direct": 0.0,
      "reg_return": "-",
      "dir_return": "-"
    }
  ]
}
```

**Rules for numeric fields:**
- Use actual numeric values (not strings) when data is present.
- Use the string `"-"` (not `null`, not `0`, not `"N/A"`) when data is absent.
- Negative values are valid (e.g., negative Reserves & Surplus).

---

### Step 6 — Store Navigation Hints to Memory Backend

After producing the final JSON, store the `_nav_hints` block for future use:

```
SET memory key: "nav_hints:{amc_name_normalized}"
    value: {_nav_hints object}
    metadata: {
      "last_updated": "<ISO timestamp>",
      "source_year": "<financial year>",
      "pdf_description": "<filename or brief description>"
    }
```

Use the LangChain composite memory backend provided in your environment.
Subsequent runs for the same AMC should load this and skip Step 2's full scan.

---

## Anti-Hallucination Checklist

Before returning output, verify each item:

- [ ] Every numeric value can be traced to a specific page and line in the PDF.
- [ ] No value was inferred, interpolated, or estimated from context.
- [ ] All derived fields (`[DERIVED]`) were computed from extracted raw values,
      not read from the PDF.
- [ ] Every field with no PDF source is set to `"-"`.
- [ ] The output is valid JSON parseable with `json.loads()`.
- [ ] No field is `null` or `undefined` — use `"-"` for missing text,
      `"-"` for missing numbers.
- [ ] `_meta.missing_fields` lists every key that returned `"-"`.

---

## Handling Common Complications

### Consolidated vs. Standalone
- If the AMC publishes both, prefer Standalone. Set
  `standalone_consolidated: "Standalone"`.
- If only Consolidated is available, use it and set accordingly.

### Multi-year comparatives
- Extract **current year only** (the year being reported).
- Do not mix prior-year comparative columns.

### Figures in different units
- Some older reports state figures in INR Thousands or Crores.
- Always convert to INR Lakhs before storing. Note original unit in
  `_meta.unit_note`.

### Schemes with multiple plans (Regular / Direct / Growth / Dividend)
- Treat each **scheme** as one entry (not each plan).
- TER%, Man Fee%, and returns must be split by Regular vs. Direct.

### Missing scheme data
- If a scheme's Revenue Account does not disclose a particular expense line,
  set that field to `"-"`.
- Do NOT distribute the Total Exp back into individual lines.

---

## Quick Reference: Column-to-JSON Key Mapping

### AMC Financials (Excel → JSON)

| Excel Column Header                                            | JSON Key                    |
|----------------------------------------------------------------|-----------------------------|
| Mutual Fund Name                                               | `mutual_fund_name`          |
| YEAR                                                           | `year`                      |
| Standalone/ Consolidated                                       | `standalone_consolidated`   |
| AAUM (in INR crores)                                          | `aaum_crores`               |
| Share Capital                                                  | `share_capital`             |
| Reserve & Surplus                                              | `reserve_surplus`           |
| Net Worth                                                      | `net_worth` [DERIVED]       |
| Avg. Investment (Op + Clo)/2                                   | `avg_investment`            |
| Management Fees-MF                                             | `management_fees_mf`        |
| Fees from AIF & Venture Fund                                   | `fees_aif_venture`          |
| Fees from PMS                                                  | `fees_pms`                  |
| Advisory Fees (Domestic + offshore)                            | `advisory_fees`             |
| Income from Other services (not covered above)                 | `income_other_services`     |
| Other Income                                                   | `other_income`              |
| Exceptional income                                             | `exceptional_income`        |
| Total Income                                                   | `total_income` [DERIVED]    |
| Operating income                                               | `operating_income` [DERIVED]|
| Income other than MF & other income                            | `income_other_than_mf` [DERIVED]|
| Employee Cost                                                  | `employee_cost` [DERIVED]   |
| Finance cost                                                   | `finance_cost`              |
| Fees and Commission                                            | `fees_and_commission`       |
| Depreciation & Amortization Expenses                           | `depreciation_amortization` |
| Other Expenses                                                 | `other_expenses_total` [DERIVED]|
| Total Exp                                                      | `total_exp` [DERIVED]       |
| PBT                                                            | `pbt` [DERIVED]             |
| Tax                                                            | `tax`                       |
| PAT                                                            | `pat` [DERIVED]             |
| Operating Profit                                               | `operating_profit` [DERIVED]|
| Auditor                                                        | `auditor`                   |
| Foreign Earnings                                               | `foreign_earnings`          |
| Foreign Expenses                                               | `foreign_expenses`          |
| Salaries & Wages                                               | `salaries_wages`            |
| Contribution to PF/ Gratuity                                   | `pf_gratuity`               |
| Share based payment to Employees                               | `share_based_payment`       |
| Staff welfare expenses                                         | `staff_welfare`             |
| No of Employees                                               | `no_of_employees`           |
| Marketing                                                      | `marketing`                 |
| Outsource                                                      | `outsource`                 |
| Legal & Prof                                                   | `legal_prof`                |
| IT                                                             | `it`                        |
| CSR                                                            | `csr`                       |
| Admin (Communication+Office+Travel+Repairs+Printing+electricity)| `admin`                  |
| Rent                                                           | `rent`                      |
| Training                                                       | `training`                  |
| Insurance                                                      | `insurance`                 |
| Audit fees                                                     | `audit_fees`                |
| Membership / Subscription                                      | `membership_subscription`   |
| Others                                                         | `others`                    |
| No of Branches                                                 | `no_of_branches`            |

### Scheme Financials (Excel → JSON)

| Excel Column Header                    | JSON Key                   |
|----------------------------------------|----------------------------|
| Fund House                             | `fund_house`               |
| Scheme Name                            | `scheme_name`              |
| Year                                   | `year`                     |
| Category                               | `category`                 |
| Short Category                         | `short_category`           |
| Mgmt Fees                              | `mgmt_fees`                |
| GST                                    | `gst`                      |
| R&T                                    | `rnt`                      |
| Custodial                              | `custodial`                |
| Trustee fee                            | `trustee_fee`              |
| Brokerage                              | `brokerage`                |
| Marketing Exp                          | `marketing_exp`            |
| Audit Fees                             | `audit_fees_scheme`        |
| IAP                                    | `iap`                      |
| Transaction Cost                       | `transaction_cost`         |
| Other Exp                              | `other_exp`                |
| Less: recovered/ recoverable from AMC  | `less_recovered_from_amc`  |
| Total Exp                              | `total_exp_scheme`         |
| Cl AUM                                 | `cl_aum`                   |
| AAUM                                   | `aaum_scheme`              |
| TER%-Regular                           | `ter_regular`              |
| TER%-Direct                            | `ter_direct`               |
| Man Fee% Regular                       | `man_fee_pct_regular`      |
| Man Fee% Direct                        | `man_fee_pct_direct`       |
| Reg return                             | `reg_return`               |
| Dir return                             | `dir_return`               |
