"""
Crawler Agent — given an AMC name and the URL of that AMC's "Annual Reports"
listing page, find and download THE Consolidated Annual Report PDF for the
LATEST financial year.

The crawler is independent from the Extraction Agent in backend/agent.py:
  • Default StateBackend (no StoreBackend, no skills)
  • Own MemorySaver checkpointer
  • Singleton, lazy init
"""

from dotenv import load_dotenv
load_dotenv()

from langchain.chat_models import init_chat_model
from deepagents import create_deep_agent
from langgraph.checkpoint.memory import MemorySaver

from backend.crawler_tools import list_pdfs_on_page, download_pdf


CRAWLER_SYSTEM_PROMPT = """
You are a specialized web crawler for Indian Mutual Fund Annual Reports.

INPUT: an AMC display name and a single URL. The URL points either directly to
a PDF, or to the AMC's Annual Reports listing page.

GOAL: download THE Consolidated Annual Report PDF of the MUTUAL FUND for the
LATEST financial year, and return its local path.

You have exactly two tools:
  • list_pdfs_on_page(report_url) — opens the page in headless Chromium with
    JS render, full-page scroll, and accordion/tab expansion. Returns every
    PDF link it finds, with link text. Does NOT filter — that's your job.
  • download_pdf(pdf_url) — downloads a confirmed PDF to local disk and
    returns the local path.

PROCEDURE — follow exactly:

STEP 1. If the input URL itself ends in '.pdf' (ignore query strings):
   → call download_pdf(url) directly. Skip to STEP 4.

STEP 2. Otherwise call list_pdfs_on_page(url).
   - If success=false → report failure with the reason. Stop.
   - If success=true → you receive a `pdfs` list of {url, text} entries.

STEP 3. Pick THE BEST single entry from the list. Selection rules — apply in
order, top to bottom:
   (a) STRONGLY PREFER text matching "Consolidated Annual Report" of the
       MUTUAL FUND itself (e.g. "Axis Mutual Fund Annual Report FY 2024-25",
       "HDFC Mutual Fund Consolidated Annual Report 2024-25").
   (b) Next preference: any text containing both "annual" and "report" that
       refers to the mutual fund as a whole.
   (c) Among ties, pick the LATEST financial year (FY 2024-25 > FY 2023-24,
       2024 > 2023, etc).
   (d) REJECT entries whose text or URL contains any of:
         "trustee", "trust company"
         "asset management company ltd", "amc ltd", "amc limited"
         "abridged"
         "half year", "half-year", "halfyear"
         "scheme financial", "scheme financials"
         "auditor", "notes to accounts"
         "factsheet", "fact sheet"
         "sid", "scheme information document"
         "sai", "statement of additional"
         "kim", "key information memorandum"
         "portfolio", "portfolio disclosure"
         "quarterly", "monthly"
         "voting", "esg", "csr", "stewardship"

   If NO entry survives the rules, return success=false with the full
   `pdfs` list under "candidates" so the user can refine the URL. DO NOT
   guess.

STEP 4. Call download_pdf(chosen_pdf_url).
   - If success=true → use the returned local_path in your final answer.
   - If success=false → report failure with the reason.

OUTPUT FORMAT — return a single JSON object as your final message. No
markdown, no commentary:

  On success:
  {
    "success": true,
    "amc_name": "<AMC display name>",
    "pdf_url": "<the chosen PDF URL>",
    "local_path": "<absolute path to downloaded PDF>",
    "size_mb": <number>
  }

  On failure:
  {
    "success": false,
    "amc_name": "<AMC display name>",
    "reason": "<why>",
    "candidates": [ ... ]   // include this if you got a pdfs list but rejected them all
  }

RULES:
- Never fabricate URLs. Only use URLs returned by list_pdfs_on_page or the
  exact input URL.
- Never download more than one PDF. Pick exactly one and download it.
- The PDF must be the consolidated MUTUAL FUND annual report — not the
  trustee company's annual report, not the AMC company's annual report,
  not an abridged version, not a half-yearly report.
"""


print("[crawler_agent] Initializing chat model: google_genai:gemini-3.1-pro-preview")
_crawler_model = init_chat_model(
    model="google_genai:gemini-3.1-pro-preview",
    max_retries=10,
    timeout=180,
)
print("[crawler_agent] Crawler chat model initialized")

_crawler_checkpointer = MemorySaver()
_crawler_agent = None


def get_crawler_agent():
    """Lazy singleton accessor for the compiled crawler agent."""
    global _crawler_agent
    if _crawler_agent is None:
        print("[crawler_agent] get_crawler_agent() -> create_deep_agent(...)")
        _crawler_agent = create_deep_agent(
            model=_crawler_model,
            tools=[list_pdfs_on_page, download_pdf],
            system_prompt=CRAWLER_SYSTEM_PROMPT,
            # Default StateBackend; no skills, no store.
            checkpointer=_crawler_checkpointer,
        )
        print("[crawler_agent] Crawler agent compiled successfully")
    return _crawler_agent
