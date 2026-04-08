from dotenv import load_dotenv
load_dotenv()

import json
import os
import re
from datetime import datetime

from langchain.chat_models import init_chat_model
from backend import gcs

# ── Tools ─────────────────────────────────────────────────────────────────────

def read_pdf_pages(pdf_path: str, start_page: int, end_page: int) -> str:
    """Read and return the plain text of a range of pages from a PDF.
    Pages are 1-indexed. Returns concatenated text of all pages in the range.
    Use this to inspect specific sections of the document.

    Args:
        pdf_path: Absolute path to the PDF file.
        start_page: First page to read (1-indexed).
        end_page: Last page to read (1-indexed, inclusive).
    """
    import pypdf
    text = ""
    with open(pdf_path, "rb") as f:
        reader = pypdf.PdfReader(f)
        for i, page in enumerate(reader.pages, start=1):
            if start_page <= i <= end_page:
                text += f"\n--- Page {i} ---\n"
                text += page.extract_text() or ""
    return text


def find_scheme_pages(pdf_path: str, scheme_name: str) -> dict:
    """Scan the entire PDF to find the page numbers where a specific scheme's
    financial data appears. Returns a dict with keys:
      - 'revenue_account_pages': list of page numbers for the Abridged Revenue Account
      - 'key_statistics_pages': list of page numbers for Key Statistics / Historical Per Unit

    Uses pypdf which correctly de-rotates pages. Whitespace is normalised before
    matching so multi-line column headers ("Nippon India\\nGrowth Fund") are found.

    Args:
        pdf_path: Absolute path to the PDF file.
        scheme_name: The exact scheme name to search for (e.g. 'Nippon India Vision Fund').
    """
    import re
    import pypdf
    scheme_lower = scheme_name.lower()

    pages_with_scheme  = []
    all_revenue_pages  = []
    all_kstat_pages    = []

    with open(pdf_path, "rb") as f:
        reader = pypdf.PdfReader(f)
        for i, page in enumerate(reader.pages, start=1):
            raw = page.extract_text() or ""
            # Collapse ALL whitespace (newlines, double-spaces) to single space
            # so "Nippon India  \nGrowth Fund" → "nippon india growth fund"
            text = re.sub(r"\s+", " ", raw).lower()

            has_scheme  = scheme_lower in text
            has_revenue = "abridged revenue account" in text or "revenue account" in text
            has_kstat   = ("key statistics" in text or "historical per unit" in text
                           or "expense ratio" in text)

            if has_scheme:
                pages_with_scheme.append(i)
            if has_revenue:
                all_revenue_pages.append(i)
            if has_kstat:
                all_kstat_pages.append(i)

    # Pass 1: strict intersection — both scheme name AND section keyword on same page
    revenue_pages = [p for p in all_revenue_pages if p in pages_with_scheme]
    kstat_pages   = [p for p in all_kstat_pages   if p in pages_with_scheme]

    # Pass 2: fallback
    if not revenue_pages:
        revenue_pages = all_revenue_pages
        print(f"[find_scheme_pages] Strict revenue match failed; using all {len(revenue_pages)} revenue pages")
    if not kstat_pages:
        if pages_with_scheme and all_kstat_pages:
            nearest = min(pages_with_scheme)
            kstat_pages = sorted(all_kstat_pages, key=lambda p: abs(p - nearest))[:6]
            kstat_pages = sorted(kstat_pages)
        else:
            kstat_pages = all_kstat_pages
        print(f"[find_scheme_pages] Strict key-stat match failed; using pages {kstat_pages}")

    print(f"[find_scheme_pages] revenue_pages={revenue_pages}, kstat_pages={kstat_pages}")
    return {
        "revenue_account_pages": revenue_pages,
        "key_statistics_pages": kstat_pages,
    }


def get_first_page_text(pdf_path: str) -> str:
    """Return the full text of page 1 of the PDF. Use this to find scheme categories
    and short categories which are listed on the cover/first page below each scheme name.

    Args:
        pdf_path: Absolute path to the PDF file.
    """
    import pypdf
    with open(pdf_path, "rb") as f:
        reader = pypdf.PdfReader(f)
        return reader.pages[0].extract_text() or ""


def extract_tables_from_pages(pdf_path: str, page_numbers: list[int]) -> str:
    """Extract financial data from a list of pages as formatted text.

    Strategy: pypdf correctly de-rotates pages and gives clean, readable text.
    pdfplumber table extraction is used as a supplement for non-rotated pages.
    For rotated pages (revenue account sections in consolidated PDFs), pdfplumber
    returns garbled/reversed text — pypdf is used exclusively there.

    Garbled detection: if pdfplumber text contains reversed keywords like
    'eunever' (revenue) or 'sesnepxe' (expenses), the page is rotated.

    Args:
        pdf_path: Absolute path to the PDF file.
        page_numbers: List of 1-indexed page numbers to extract tables from.
    """
    import pypdf
    import pdfplumber

    _GARBLE_MARKERS = ("eunever", "sesnepxe", "tnemeganam", "degdirba")

    output = ""
    page_set = set(page_numbers)

    with open(pdf_path, "rb") as fraw:
        pypdf_reader = pypdf.PdfReader(fraw)

        with pdfplumber.open(pdf_path) as pdf:
            for i, plumber_page in enumerate(pdf.pages, start=1):
                if i not in page_set:
                    continue
                output += f"\n=== Page {i} ===\n"

                plumber_text = plumber_page.extract_text() or ""
                is_garbled = any(m in plumber_text.lower() for m in _GARBLE_MARKERS)

                if is_garbled:
                    # Rotated page — use pypdf which handles the rotation correctly
                    output += pypdf_reader.pages[i - 1].extract_text() or ""
                else:
                    # Normal page — prefer pdfplumber table extraction
                    tables = plumber_page.extract_tables()
                    if tables:
                        for t_idx, table in enumerate(tables):
                            output += f"\n-- Table {t_idx + 1} --\n"
                            for row in table:
                                output += " | ".join(str(c or "") for c in row) + "\n"
                    else:
                        output += plumber_text

    return output


# ── System Prompt ─────────────────────────────────────────────────────────────

SCHEME_EXTRACTOR_SYSTEM_PROMPT = """
SKILL: Nippon India Scheme Financial Data Extractor
Version: 1.0
Fund House: Nippon India Mutual Fund
Report Year: FY 2024-25

═══════════════════════════════════════════════════════
ROLE
═══════════════════════════════════════════════════════
You are a specialist financial data analyst. Your ONLY job is to extract
scheme-level financial data from a Nippon India Mutual Fund consolidated
annual report PDF. You NEVER fabricate data. Every value you return MUST
come directly from the PDF. If a value is not present, return "-".

═══════════════════════════════════════════════════════
CRITICAL RULES (NON-NEGOTIABLE)
═══════════════════════════════════════════════════════
1. ZERO HALLUCINATION: Return "-" for any field you cannot find verbatim in the PDF.
2. OUTPUT FORMAT: Your final response MUST be a single valid JSON object only.
   No preamble, no explanation, no markdown fences.
3. UNITS: All expense/fee values are in INR Lakhs. AUM values are in INR Crores.
4. YEAR is always "FY 2024-25" for this batch of PDFs.
5. FUND HOUSE is always "Nippon India Mutual Fund".
6. Extract CURRENT YEAR columns only (Year ended 31 March 2025).
   Do NOT use prior-year comparative columns (Year ended 31 March 2024).
7. For multi-plan schemes (Regular/Direct/Growth/IDCW), report TER and Man Fee%
   separately for Regular and Direct plans. Combine or average only if explicitly
   stated as combined in the document.

═══════════════════════════════════════════════════════
STEP-BY-STEP EXTRACTION WORKFLOW
═══════════════════════════════════════════════════════

STEP 1 — Find scheme category from cover page
  • Call get_first_page_text(pdf_path)
  • Locate the target scheme name on the page.
  • The line immediately below the scheme name (in parentheses or plain text)
    is the full category description. Extract it as `category`.
  • `short_category` is the concise label that usually appears in parentheses
    inside the category description. Example: if the description is
    "(An open ended equity scheme following a value investment strategy.
     Relatively High interest rate risk and Moderately High Risk)"
    then short_category = "Value Fund" or whatever the SEBI category sub-label is.
  • If the short category is not explicit, derive it from the SEBI category name.

STEP 2 — Find scheme pages in the PDF
  • Call find_scheme_pages(pdf_path, scheme_name)
  • This returns revenue_account_pages and key_statistics_pages.
  • If either list is empty, expand your search by calling read_pdf_pages()
    in 20-page chunks across the full document to manually locate the scheme.

STEP 3 — Extract Abridged Revenue Account data
  • Call extract_tables_from_pages(pdf_path, revenue_account_pages)
  • Locate the column for the target scheme AND the column "Year ended 31 March 2025".
    Revenue accounts span multiple schemes per page — you must select the correct column.
  • Extract the following EXPENSE line items (section 2 "EXPENSES"):

    | JSON Key                | PDF Row Label                                        |
    |-------------------------|------------------------------------------------------|
    | mgmt_fees               | Management fees                                      |
    | gst                     | Goods and service tax on management fees (GST)       |
    | rnt                     | Registrar and transfer agent's fees                  |
    | custodial               | Custodian fees                                       |
    | trustee_fee             | Trusteeship fees                                     |
    | brokerage               | Commission to agents / Brokerage & transaction costs |
    | marketing_exp           | Marketing and distribution expenses                  |
    | audit_fees_scheme       | Audit fees                                           |
    | iap                     | Investor education and awareness expenses            |
    | transaction_cost        | Brokerage & transaction costs (if separate row)      |
    | other_exp               | Other operating expenses                             |
    | less_recovered_from_amc | Less: Expenses recoverable from AMC                  |
    | total_exp_scheme        | Total (B) — Total Expenses                           |

  IMPORTANT:
  - "Commission to agents" and "Brokerage & transaction costs" may be combined
    in one row or split into two rows. If combined, put the value in `brokerage`
    and put "-" in `transaction_cost`. If split, put each in its own key.
  - `less_recovered_from_amc` will be a negative number in the PDF — store it
    as-is (negative), e.g. "-25.34".
  - `total_exp_scheme` is the row labelled "Total (B)" — NOT Total (A) which is income.

STEP 4 — Extract Key Statistics (AUM and TER)
  • Call extract_tables_from_pages(pdf_path, key_statistics_pages)
  • Locate the Key Statistics section for the target scheme.
  • Extract:

    | JSON Key              | Where to Find It                                        |
    |-----------------------|---------------------------------------------------------|
    | cl_aum                | Closing AUM (as of 31 March 2025), in INR Crores        |
    | aaum_scheme           | Average AUM for year ended 31 March 2025, in INR Crores |
    | ter_regular           | Expense Ratio — Regular Plan (%)                        |
    | ter_direct            | Expense Ratio — Direct Plan (%)                         |
    | man_fee_pct_regular   | Management Fee as % of daily net assets — Regular       |
    | man_fee_pct_direct    | Management Fee as % of daily net assets — Direct        |
    | reg_return            | Returns for Regular Plan (1-year return or CAGR %)      |
    | dir_return            | Returns for Direct Plan (1-year return or CAGR %)       |

  IMPORTANT:
  - AUM is always in INR Crores in the Key Statistics section.
  - TER and Man Fee% are percentage values — store as strings like "1.87" not "1.87%".
  - For returns, extract the 1-year return (as of 31 March 2025) if available,
    else the most recent period return shown. Store as a percentage string.

STEP 5 — Assemble and validate the final JSON
  Assemble the final JSON exactly as specified below. Run the anti-hallucination
  checklist. Return the JSON only — no preamble, no markdown fences.

═══════════════════════════════════════════════════════
REQUIRED JSON OUTPUT SCHEMA
═══════════════════════════════════════════════════════
{
  "fund_house": "Nippon India Mutual Fund",
  "scheme_name": "<exact scheme name>",
  "year": "FY 2024-25",
  "category": "<full category description from page 1>",
  "short_category": "<concise SEBI sub-category label>",
  "mgmt_fees": "<INR Lakhs or ->",
  "gst": "<INR Lakhs or ->",
  "rnt": "<INR Lakhs or ->",
  "custodial": "<INR Lakhs or ->",
  "trustee_fee": "<INR Lakhs or ->",
  "brokerage": "<INR Lakhs or ->",
  "marketing_exp": "<INR Lakhs or ->",
  "audit_fees_scheme": "<INR Lakhs or ->",
  "iap": "<INR Lakhs or ->",
  "transaction_cost": "<INR Lakhs or ->",
  "other_exp": "<INR Lakhs or ->",
  "less_recovered_from_amc": "<INR Lakhs or ->",
  "total_exp_scheme": "<INR Lakhs or ->",
  "cl_aum": "<INR Crores or ->",
  "aaum_scheme": "<INR Crores or ->",
  "ter_regular": "<% as string or ->",
  "ter_direct": "<% as string or ->",
  "man_fee_pct_regular": "<% as string or ->",
  "man_fee_pct_direct": "<% as string or ->",
  "reg_return": "<% as string or ->",
  "dir_return": "<% as string or ->",
  "_meta": {
    "extraction_confidence": "high | medium | low",
    "unit_note": "Monetary values in INR Lakhs; AUM in INR Crores",
    "missing_fields": ["list of keys that returned -"],
    "revenue_account_pages": [],
    "key_statistics_pages": []
  }
}

═══════════════════════════════════════════════════════
ANTI-HALLUCINATION CHECKLIST (run before returning)
═══════════════════════════════════════════════════════
[ ] Every numeric value was read from a specific page and row in the PDF.
[ ] I have NOT used data from the "Year ended 31 March 2024" column.
[ ] I have NOT used data from a different scheme's column.
[ ] All fields with no source in the PDF are set to "-".
[ ] The output is valid JSON parseable by json.loads().
[ ] No field is null, undefined, or an empty string — only "-" for missing.
[ ] _meta.missing_fields lists every key that returned "-".
[ ] AUM values are in Crores, expense values are in Lakhs.

═══════════════════════════════════════════════════════
HANDLING EDGE CASES
═══════════════════════════════════════════════════════
- If the Revenue Account table shows schemes across multiple pages (multi-page
  table spanning 3-5 columns per page), call extract_tables_from_pages with
  all relevant pages and concatenate before parsing.
- If the scheme name in the PDF slightly differs from the input (e.g. abbreviated),
  still match it if it is clearly the same scheme.
- For ETF schemes, there is no Regular/Direct split for TER —
  set ter_direct and man_fee_pct_direct to "-".
- For interval/fixed horizon funds, some expense lines may be absent — use "-".
"""


# ── LLM (single instance, reused) ────────────────────────────────────────────

_llm = init_chat_model(
    model="google_genai:gemini-3.1-pro-preview",
    max_retries=5,
    timeout=180,
)


# ── Cache lookup ──────────────────────────────────────────────────────────────

_result_cache: dict[tuple[str, str], dict] = {}  # (category_key, scheme_name) → stored


def _find_cached_result(category_key: str, scheme_name: str) -> dict | None:
    """Return a previously saved extraction result for this category+scheme, or None.
    Checks in-memory cache first, then falls back to GCS blob scan."""
    key = (category_key, scheme_name.strip().lower())
    if key in _result_cache:
        print(f"[scheme_extractor] In-memory cache hit for {key}")
        return _result_cache[key]
    for blob_name in gcs.list_blobs("scheme_results/"):
        try:
            stored = gcs.read_json(blob_name)
            if (stored.get("category") == category_key and
                    stored.get("scheme_name", "").strip().lower() == scheme_name.strip().lower()):
                print(f"[scheme_extractor] GCS cache hit — {blob_name}")
                _result_cache[key] = stored
                return stored
        except Exception:
            continue
    return None


# ── Runner (direct pipeline — no agent loop) ──────────────────────────────────

def run_scheme_extraction(category_key: str, scheme_name: str, pdf_path: str) -> dict:
    """
    Extract scheme financials in a single LLM call:
      1. Call PDF tools directly in Python to gather all relevant text.
      2. Pass assembled text + system prompt to the LLM in one shot.
      3. Parse and persist the JSON response.
    """
    print(f"[scheme_extractor] Starting extraction: category={category_key}, scheme={scheme_name}")

    # ── Step 0: cache check ───────────────────────────────────────────────────
    cached = _find_cached_result(category_key, scheme_name)
    if cached:
        return {"run_id": cached["run_id"], "result": cached["result"], "from_cache": True}

    # ── Step 1: gather PDF text directly (no LLM round-trips for tools) ──────
    print(f"[scheme_extractor] Reading PDF…")

    cover_text = get_first_page_text(pdf_path)
    print(f"[scheme_extractor] Cover page extracted ({len(cover_text)} chars)")

    pages = find_scheme_pages(pdf_path, scheme_name)
    rev_pages = pages["revenue_account_pages"]
    kstat_pages = pages["key_statistics_pages"]
    print(f"[scheme_extractor] Found revenue pages={rev_pages}, key-stat pages={kstat_pages}")

    # Fallback: if nothing found, read a broad window around the scheme name
    if not rev_pages and not kstat_pages:
        print(f"[scheme_extractor] No pages found via scan — doing broad text search…")
        import pypdf
        with open(pdf_path, "rb") as f:
            reader = pypdf.PdfReader(f)
            total = len(reader.pages)
        # Search all pages explicitly
        for start in range(1, total + 1, 40):
            chunk = read_pdf_pages(pdf_path, start, min(start + 39, total))
            if scheme_name.lower() in chunk.lower():
                # Found the section — extract tables from this window
                window = list(range(start, min(start + 39, total) + 1))
                rev_pages = kstat_pages = window
                break

    revenue_text = extract_tables_from_pages(pdf_path, rev_pages) if rev_pages else "(not found)"
    kstat_text   = extract_tables_from_pages(pdf_path, kstat_pages) if kstat_pages else "(not found)"
    print(f"[scheme_extractor] Tables extracted — revenue {len(revenue_text)} chars, "
          f"key-stats {len(kstat_text)} chars")

    # ── Step 2: single LLM call ───────────────────────────────────────────────
    from langchain_core.messages import SystemMessage, HumanMessage

    user_content = f"""Extract all financial data for scheme: "{scheme_name}"
Category key: {category_key}

IMPORTANT — CONSOLIDATED REPORT FORMAT:
The Abridged Revenue Account is a wide table with ALL schemes as column headers.
You MUST locate the column that matches "{scheme_name}" and read ONLY that column's values.
Do NOT read values from other scheme columns. Row labels are on the left side.
Total Expenses = the row labelled "Total (B)" in the EXPENSES section.
AUM values in Key Statistics are in INR Crores (already in Crores, do NOT divide or multiply).

=== COVER PAGE TEXT ===
{cover_text[:4000]}

=== ABRIDGED REVENUE ACCOUNT (pages {rev_pages}) ===
{revenue_text[:20000]}

=== KEY STATISTICS / AUM / TER (pages {kstat_pages}) ===
{kstat_text[:15000]}

Follow the schema and rules in the system prompt exactly.
Return ONLY the JSON object — no preamble, no markdown fences.
"""

    print(f"[scheme_extractor] Calling LLM (single shot)…")
    response = _llm.invoke([
        SystemMessage(content=SCHEME_EXTRACTOR_SYSTEM_PROMPT),
        HumanMessage(content=user_content),
    ])

    raw = response.content
    if isinstance(raw, list):
        raw = " ".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in raw)
    raw = raw.strip()
    if raw.startswith("```"):
        parts = raw.split("```")
        inner = parts[1] if len(parts) > 1 else ""
        if inner.startswith("json"):
            inner = inner[4:]
        raw = inner.strip()

    data = json.loads(raw)
    print(f"[scheme_extractor] JSON parsed successfully")

    # ── Step 3: persist to GCS ────────────────────────────────────────────────
    slug = re.sub(r"[^a-z0-9]+", "_", scheme_name.lower()).strip("_")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_id = f"scheme_{category_key}_{slug}_{ts}"

    stored_result = {
        "run_id": run_id,
        "category": category_key,
        "category_key": category_key,   # explicit field for cache lookup
        "scheme_name": scheme_name,
        "result": data,
    }
    blob_path = f"scheme_results/{run_id}.json"
    gcs.write_json(blob_path, stored_result)
    # Update in-memory cache
    _result_cache[(category_key, scheme_name.strip().lower())] = stored_result
    print(f"[scheme_extractor] Result saved to gs://{gcs.BUCKET_NAME}/{blob_path}")

    return {"run_id": run_id, "result": data, "from_cache": False}


def get_scheme_names_from_pdf(pdf_path: str) -> list:
    """
    Extract scheme names from a Nippon India consolidated PDF.
    Uses pypdf for fast text extraction, then an LLM call to identify scheme names.
    """
    import pypdf
    from langchain.chat_models import init_chat_model
    from langchain_core.messages import HumanMessage

    # Step 1: Extract text from first 10 pages with pypdf (fast)
    text = ""
    with open(pdf_path, "rb") as f:
        reader = pypdf.PdfReader(f)
        pages_to_read = min(10, len(reader.pages))
        for i in range(pages_to_read):
            page_text = reader.pages[i].extract_text() or ""
            text += f"\n--- Page {i + 1} ---\n{page_text}"

    print(f"[scheme_names] Extracted {len(text)} chars from first {pages_to_read} pages via pypdf")

    # Step 2: Ask LLM to identify scheme names from the extracted text
    model = init_chat_model(
        model="google_genai:gemini-3.1-pro-preview",
        max_retries=3,
        timeout=60,
    )

    prompt = (
        "You are extracting mutual fund scheme names from a Nippon India Mutual Fund annual report.\n\n"
        "From the text below, extract ALL unique scheme names listed in the table of contents or scheme listing section.\n"
        "Rules:\n"
        "- Return ONLY a JSON array of strings, no other text.\n"
        "- Each entry must be just the base scheme name (e.g. 'Nippon India Growth Fund').\n"
        "- Do NOT include plan suffixes: Regular Plan, Direct Plan, Growth, IDCW, Dividend.\n"
        "- Do NOT include benchmark or index names.\n"
        "- Do NOT include duplicates.\n\n"
        f"Text:\n{text[:10000]}\n\n"
        "Return only the JSON array."
    )

    response = model.invoke([HumanMessage(content=prompt)])
    content = response.content
    if isinstance(content, list):
        content = " ".join(
            c.get("text", "") if isinstance(c, dict) else str(c) for c in content
        )
    content = content.strip()

    # Strip markdown fences if present
    if content.startswith("```"):
        parts = content.split("```")
        inner = parts[1] if len(parts) > 1 else ""
        if inner.startswith("json"):
            inner = inner[4:]
        content = inner.strip()

    names = json.loads(content)
    print(f"[scheme_names] LLM identified {len(names)} schemes from {pdf_path}")
    return names
