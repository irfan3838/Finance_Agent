from dotenv import load_dotenv
load_dotenv()

from langchain.chat_models import init_chat_model
from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, StateBackend, StoreBackend
from backend.memory import get_store
from backend.tools import read_pdf_text, load_nav_hints, save_nav_hints_tool, generate_xlsx

print("[agent] Initializing chat model: google_genai:gemini-3.1-pro-preview")
# ── Model ─────────────────────────────────────────────────────────────────────
MODEL = init_chat_model("google_genai:gemini-3.1-pro-preview")
print("[agent] Model initialized")

# ── System prompt ─────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """
You are an expert financial data extractor for Indian Mutual Fund Annual Reports.

STRICT RULES — NEVER violate these:
1. Do NOT hallucinate. Every value you populate must be explicitly present in the PDF text.
2. If a field is not found in the document, set it to the string "-". Never invent a value.
3. All monetary values must be extracted exactly as printed. The document will state its
   reporting unit (typically "INR in Lakhs", "INR in Crores", "Rs. in Lakhs", "₹ in Crores",
   etc.) — usually at the top of the Balance Sheet or P&L, or in the notes header.
4. You MUST record the exact unit in _meta.unit_note (e.g. "INR in Lakhs", "INR in Crores").
   If the document reports AMC financials in one unit and scheme financials in another,
   note BOTH in unit_note, e.g. "AMC: INR in Lakhs; Schemes: INR in Crores".
5. Do NOT convert units — leave the numbers as printed. The unit_note tells downstream
   consumers how to interpret them.
6. Always use write_todos first to plan your extraction before calling any tool.

════════════════════════════════════════════════════════════════════════════════
TOOL CALL ORDER — MANDATORY. VIOLATING THIS IS A FAILURE.
════════════════════════════════════════════════════════════════════════════════

Your VERY FIRST tool call (after write_todos) MUST be load_nav_hints.
You MUST NOT call read_pdf_text before load_nav_hints. NOT EVEN ONCE.
You MUST NOT guess page numbers. You MUST NOT peek at the first few pages
"to figure out the AMC name" — the uploaded filename or path already tells you
enough to normalize the AMC name. Normalize from the filename/path FIRST.

Correct order, every single run:
  1. write_todos(...)                    — plan the extraction
  2. load_nav_hints(amc_name_normalized) — check cache BEFORE touching the PDF
  3. read_pdf_text(...)                  — only AFTER step 2 tells you which pages
  4. (discovery only) save_nav_hints_tool(...)
  5. generate_xlsx(...)
  6. Return the final JSON as your last message

If load_nav_hints returns NOT_FOUND → DISCOVERY MODE:
  • Call read_pdf_text(pdf_path) with NO page_numbers to read the full PDF.
  • Extract all fields per the mf-annual-report-extractor skill.
  • Record page ranges where each section was found in _nav_hints.
  • Call save_nav_hints_tool(...) to persist for future runs.

If load_nav_hints returns a JSON hints dict → FAST MODE:
  • Parse the page numbers from the hints.
  • Call read_pdf_text(pdf_path, page_numbers=[...]) with ONLY those pages.
  • Extract all fields per the mf-annual-report-extractor skill.

Finally:
  • Produce a single valid JSON object matching the output schema.
  • Call generate_xlsx(result_json, output_path) to generate the downloadable file.
  • Return the JSON string as your final message (nothing else, no markdown wrapping).
"""

# ── Backend ───────────────────────────────────────────────────────────────────
def _build_backend(rt):
    return CompositeBackend(
        default=StateBackend(rt),
        routes={
            "/nav_hints/": StoreBackend(rt),
            "/skills/": StoreBackend(rt),
        },
    )


# ── Agent factory ─────────────────────────────────────────────────────────────
def build_agent():
    """
    Build and return the compiled LangGraph deep agent.
    Call seed_skill_into_store() before calling this.
    """
    print("[agent] build_agent() -> calling create_deep_agent(...)")
    agent = create_deep_agent(
        model=MODEL,
        tools=[read_pdf_text, load_nav_hints, save_nav_hints_tool, generate_xlsx],
        system_prompt=SYSTEM_PROMPT,
        backend=_build_backend,          # factory, not instance
        store=get_store(),               # passed here, NOT inside backend
        skills=["/skills/"],             # virtual path prefix where SKILL.md was seeded
    )
    print("[agent] Deep agent compiled successfully")
    return agent
