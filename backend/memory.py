from dotenv import load_dotenv
load_dotenv()

import os
import datetime
from langgraph.store.memory import InMemoryStore
from deepagents.backends.utils import create_file_data

# ── Process-level singleton ───────────────────────────────────────────────────
_store = InMemoryStore()

# ── Skill seeding ─────────────────────────────────────────────────────────────
_SKILL_PATH = os.path.join(
    os.path.dirname(__file__), "..",
    ".gemini", "skills", "SKILL.md"
)


def seed_skill_into_store() -> None:
    """
    Read SKILL.md from disk and put it into the store's virtual filesystem
    so deepagents' StoreBackend (namespace=("filesystem",)) can serve it
    when the agent reads /skills/mf-annual-report-extractor/SKILL.md.

    Must be called ONCE at app startup before building the agent.
    """
    print(f"[memory] Reading SKILL.md from: {os.path.abspath(_SKILL_PATH)}")
    with open(_SKILL_PATH, "r", encoding="utf-8") as f:
        content = f.read()
    print(f"[memory] SKILL.md loaded ({len(content)} chars). Putting into store…")
    _store.put(
        namespace=("filesystem",),
        key="/skills/mf-annual-report-extractor/SKILL.md",
        value=create_file_data(content),
    )
    print("[memory] Skill seeded at /skills/mf-annual-report-extractor/SKILL.md")


# ── Nav hints helpers ─────────────────────────────────────────────────────────
_NAV_NS = ("nav_hints",)


def get_nav_hints(amc_name_normalized: str) -> dict | None:
    """Return stored nav hints for an AMC, or None if not found."""
    print(f"[memory] get_nav_hints(amc={amc_name_normalized!r})")
    try:
        result = _store.get(_NAV_NS, f"nav_hints:{amc_name_normalized}")
        if result:
            print(f"[memory]   -> HIT (keys: {list(result.value.keys()) if result.value else 'empty'})")
            return result.value
        print("[memory]   -> MISS")
        return None
    except Exception as e:
        print(f"[memory]   -> EXCEPTION: {e}")
        return None


def save_nav_hints(
    amc_name_normalized: str,
    hints: dict,
    financial_year: str,
    pdf_description: str,
) -> None:
    """Persist nav hints for an AMC."""
    print(f"[memory] save_nav_hints(amc={amc_name_normalized!r}, year={financial_year!r})")
    print(f"[memory]   hint keys: {list(hints.keys())}")
    _store.put(
        _NAV_NS,
        f"nav_hints:{amc_name_normalized}",
        {
            "hints": hints,
            "metadata": {
                "last_updated": datetime.datetime.utcnow().isoformat(),
                "source_year": financial_year,
                "pdf_description": pdf_description,
            },
        },
    )
    print("[memory]   -> SAVED")


def get_store() -> InMemoryStore:
    return _store
