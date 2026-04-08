from dotenv import load_dotenv
load_dotenv()

import asyncio
import os
import uuid
import json
import shutil
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from langchain_core.messages import HumanMessage

from backend.memory import seed_skill_into_store
from backend.agent import build_agent
from backend.crawler_agent import get_crawler_agent
from backend.agents.scheme_extractor import run_scheme_extraction, get_scheme_names_from_pdf
from backend.utils.scheme_xlsx_generator import generate_scheme_xlsx

print("[main] Module loaded — importing backend.memory, backend.agent, backend.crawler_agent done")

# ── AMC homepage config ───────────────────────────────────────────────────────
_AMC_CONFIG_PATH = Path(__file__).resolve().parent.parent / "data" / "amc_homepages.json"
with _AMC_CONFIG_PATH.open(encoding="utf-8") as _f:
    AMC_REPORT_URLS: dict[str, str] = json.load(_f)
print(f"[main] Loaded {len(AMC_REPORT_URLS)} AMC report URLs from {_AMC_CONFIG_PATH}")

# ── Nippon Scheme PDF config ───────────────────────────────────────────────────
_NIPPON_PDF_DIR = Path(__file__).resolve().parent.parent / "Scheme_reports"

SCHEME_PDF_MAP: dict[str, dict] = {
    "equity_fof": {
        "label": "Consolidated Equity & Fund of Funds",
        "filename": "Nippon-Conso-Equity-Fund_2024-25.pdf",
    },
    "debt": {
        "label": "Consolidated Debt Schemes",
        "filename": "Nippon-Conso-Debt-Fund_2024-25.pdf",
    },
    "etf": {
        "label": "Consolidated Exchange Traded Funds",
        "filename": "Nippon-Conso-ETF_2024-25.pdf",
    },
    "gold_bees": {
        "label": "Nippon India ETF Gold BeES",
        "filename": "Nippon-Conso-ETF-GOLD-BeES_2024-25.pdf",
    },
    "interval_fhf": {
        "label": "Consolidated Interval & Fixed Maturity Plans",
        "filename": "Nippon-Conso-FMP-Fund_2024-25.pdf",
    },
    "silver_etf": {
        "label": "Nippon India Silver ETF",
        "filename": "Nippon-Conso-Silver-ETF_2024-25.pdf",
    },
}

_SCHEME_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "scheme_results"
_SCHEME_DATA_DIR.mkdir(parents=True, exist_ok=True)

# In-memory cache for scheme name lists (populated on first call per category)
_scheme_name_cache: dict[str, list[str]] = {}

_AMC_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "amc_cache.json"


def _load_amc_cache() -> dict:
    if _AMC_CACHE_PATH.exists():
        try:
            return json.loads(_AMC_CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_amc_cache(cache: dict) -> None:
    _AMC_CACHE_PATH.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")

# ── Dirs ──────────────────────────────────────────────────────────────────────
UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

OUTPUT_JSON_DIR = Path("output_json")
OUTPUT_JSON_DIR.mkdir(exist_ok=True)

OUTPUT_XLSX_DIR = Path("output_xlsx")
OUTPUT_XLSX_DIR.mkdir(exist_ok=True)

REGISTRY_PATH = UPLOAD_DIR / "registry.json"


def _load_registry() -> list[dict]:
    if REGISTRY_PATH.exists():
        try:
            return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def _save_registry(entries: list[dict]) -> None:
    REGISTRY_PATH.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")

# ── App startup ───────────────────────────────────────────────────────────────
app = FastAPI(title="AMC Annual Report Extractor")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Seed the skill and build the agent once at startup
print("[main] Seeding skill into store…")
seed_skill_into_store()
print("[main] Skill seeded. Building agent…")
agent = build_agent()
print("[main] Agent built. FastAPI ready.")


# ── Verbose streaming helper (shared by /extract and /fetch-and-extract) ─────

def _preview(s, n=200):
    return str(s).replace("\n", " ")[:n]


def _describe_message(m, step, ns_label, node_name, log_prefix):
    """Print a one-line description of any message-like object. Best-effort."""
    try:
        mtype = type(m).__name__
        tcs = getattr(m, "tool_calls", None) or []
        if tcs:
            for tc in tcs:
                name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "?")
                args = tc.get("args") if isinstance(tc, dict) else getattr(tc, "args", {})
                print(f"{log_prefix} step={step} ns={ns_label} node={node_name} "
                      f"-> TOOL CALL {name}({_preview(args)})")
            return
        if mtype == "ToolMessage":
            name = getattr(m, "name", "?")
            print(f"{log_prefix} step={step} ns={ns_label} node={node_name} "
                  f"<- TOOL RESULT {name}: {_preview(getattr(m, 'content', ''))}…")
            return
        content = getattr(m, "content", None)
        if content is None:
            return
        if isinstance(content, list):
            content = " ".join(
                (c.get("text", "") if isinstance(c, dict) else str(c)) for c in content
            )
        text = str(content).strip()
        if text:
            print(f"{log_prefix} step={step} ns={ns_label} node={node_name} "
                  f">> {mtype}: {_preview(text)}…")
    except Exception as e:
        print(f"{log_prefix} step={step} (describe_message failed: {e})")


def _walk_for_messages(obj, step, ns_label, node_name, sink, log_prefix):
    """Recursively pull anything that smells like a message from any object shape."""
    if obj is None:
        return
    if hasattr(obj, "content") or hasattr(obj, "tool_calls"):
        _describe_message(obj, step, ns_label, node_name, log_prefix)
        sink.append(obj)
        return
    if isinstance(obj, dict):
        if "messages" in obj:
            msgs = obj["messages"]
            if isinstance(msgs, (list, tuple)):
                for m in msgs:
                    _describe_message(m, step, ns_label, node_name, log_prefix)
                    sink.append(m)
            else:
                _describe_message(msgs, step, ns_label, node_name, log_prefix)
                sink.append(msgs)
        else:
            for v in obj.values():
                _walk_for_messages(v, step, ns_label, node_name, sink, log_prefix)
        return
    if isinstance(obj, (list, tuple)):
        for v in obj:
            _walk_for_messages(v, step, ns_label, node_name, sink, log_prefix)


async def _stream_agent_to_json(target_agent, user_message, run_id, log_prefix):
    """
    Run an agent with verbose streaming (async) and return its parsed JSON
    final message. Uses astream so async tools (e.g. crawl4ai) work correctly;
    sync tools also work — astream runs them in a thread.
    Raises HTTPException(500) on stream errors or non-JSON output.
    """
    print(f"{log_prefix} streaming agent (thread_id={run_id})…")
    step_count = 0
    last_messages: list = []

    try:
        async for chunk in target_agent.astream(
            {"messages": [HumanMessage(content=user_message)]},
            config={"configurable": {"thread_id": run_id}},
            stream_mode="updates",
            subgraphs=True,
        ):
            step_count += 1

            ns = ()
            updates = chunk
            if isinstance(chunk, tuple) and len(chunk) == 2 and isinstance(chunk[0], tuple):
                ns, updates = chunk
            ns_label = "/".join(ns) if ns else "main"

            if not isinstance(updates, dict):
                print(f"{log_prefix} step={step_count} ns={ns_label} (non-dict update: "
                      f"{type(updates).__name__})")
                continue

            for node_name, node_update in updates.items():
                if node_update is None:
                    print(f"{log_prefix} step={step_count} ns={ns_label} node={node_name} (None)")
                    continue
                _walk_for_messages(node_update, step_count, ns_label, node_name,
                                   last_messages, log_prefix)

    except Exception as e:
        print(f"{log_prefix} !!! Agent raised exception: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    try:
        state = target_agent.get_state(config={"configurable": {"thread_id": run_id}})
        result = state.values if state and hasattr(state, "values") else {}
    except Exception as e:
        print(f"{log_prefix} get_state failed ({e}); falling back to streamed messages")
        result = {"messages": last_messages}

    if not result.get("messages"):
        result = {"messages": last_messages}

    print(f"{log_prefix} agent finished after {step_count} stream steps. "
          f"Total messages collected: {len(result.get('messages', []))}")

    if not result.get("messages"):
        raise HTTPException(status_code=500, detail="Agent produced no messages")

    last_message = result["messages"][-1]
    content = last_message.content if hasattr(last_message, "content") else str(last_message)
    if isinstance(content, list):
        content = " ".join(
            (c.get("text", "") if isinstance(c, dict) else str(c)) for c in content
        )

    print(f"{log_prefix} last message preview: {str(content)[:200]}…")

    content = content.strip()
    if content.startswith("```"):
        print(f"{log_prefix} stripping markdown code fences from agent output")
        parts = content.split("```")
        inner = parts[1] if len(parts) > 1 else ""
        if inner.startswith("json"):
            inner = inner[4:]
        content = inner.strip()

    try:
        return json.loads(content)
    except json.JSONDecodeError:
        print(f"{log_prefix} !!! Failed to parse JSON. Content: {content[:500]}")
        raise HTTPException(
            status_code=500,
            detail=f"Agent returned non-JSON: {content[:300]}",
        )


# ── Routes ────────────────────────────────────────────────────────────────────

@app.post("/extract")
async def extract(file: UploadFile = File(...)):
    """
    Accept a PDF upload, run the agent, return structured JSON.
    Also persists an XLSX file that can be downloaded via /download/{run_id}.
    """
    run_id = str(uuid.uuid4())
    print(f"\n[extract] ===== New request, run_id={run_id} =====")
    print(f"[extract] Uploaded filename: {file.filename}")

    pdf_path = UPLOAD_DIR / f"{run_id}.pdf"
    xlsx_path = OUTPUT_XLSX_DIR / f"{run_id}.xlsx"

    # Save uploaded PDF
    print(f"[extract] Saving PDF to: {pdf_path.resolve()}")
    with pdf_path.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    print(f"[extract] PDF saved ({pdf_path.stat().st_size} bytes)")

    user_message = (
        f"Extract all financial data from the annual report at: {pdf_path.resolve()}\n"
        f"Save the XLSX output to: {xlsx_path.resolve()}\n"
        f"Return the final JSON result as your last message."
    )

    print("[extract] Streaming agent (this may take several minutes on first-time AMCs)…")
    step_count = 0
    last_messages = []  # accumulate messages we see, in order

    def _preview(s, n=200):
        return str(s).replace("\n", " ")[:n]

    def _describe_message(m, step, ns_label, node_name):
        """Print a one-line description of any message-like object. Best-effort."""
        try:
            mtype = type(m).__name__
            tcs = getattr(m, "tool_calls", None) or []
            if tcs:
                for tc in tcs:
                    name = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", "?")
                    args = tc.get("args") if isinstance(tc, dict) else getattr(tc, "args", {})
                    print(f"[stream] step={step} ns={ns_label} node={node_name} "
                          f"-> TOOL CALL {name}({_preview(args)})")
                return
            if mtype == "ToolMessage":
                name = getattr(m, "name", "?")
                print(f"[stream] step={step} ns={ns_label} node={node_name} "
                      f"<- TOOL RESULT {name}: {_preview(getattr(m, 'content', ''))}…")
                return
            content = getattr(m, "content", None)
            if content is None:
                return
            if isinstance(content, list):
                content = " ".join(
                    (c.get("text", "") if isinstance(c, dict) else str(c)) for c in content
                )
            text = str(content).strip()
            if text:
                print(f"[stream] step={step} ns={ns_label} node={node_name} "
                      f">> {mtype}: {_preview(text)}…")
        except Exception as e:
            print(f"[stream] step={step} (describe_message failed: {e})")

    def _walk_for_messages(obj, step, ns_label, node_name):
        """Recursively pull anything that smells like a message from any object shape."""
        if obj is None:
            return
        # A message-like object
        if hasattr(obj, "content") or hasattr(obj, "tool_calls"):
            _describe_message(obj, step, ns_label, node_name)
            last_messages.append(obj)
            return
        # Dict — look for "messages" key, otherwise recurse into values
        if isinstance(obj, dict):
            if "messages" in obj:
                msgs = obj["messages"]
                if isinstance(msgs, (list, tuple)):
                    for m in msgs:
                        _describe_message(m, step, ns_label, node_name)
                        last_messages.append(m)
                else:
                    _describe_message(msgs, step, ns_label, node_name)
                    last_messages.append(msgs)
            else:
                for v in obj.values():
                    _walk_for_messages(v, step, ns_label, node_name)
            return
        # List/tuple — recurse
        if isinstance(obj, (list, tuple)):
            for v in obj:
                _walk_for_messages(v, step, ns_label, node_name)
            return
        # Anything else (Overwrite channel writes, etc.) — ignore silently

    try:
        for chunk in agent.stream(
            {"messages": [HumanMessage(content=user_message)]},
            config={"configurable": {"thread_id": run_id}},
            stream_mode="updates",
            subgraphs=True,
        ):
            step_count += 1

            # subgraphs=True usually gives (namespace_tuple, updates_dict) but
            # not always — be defensive about EVERY shape.
            ns = ()
            updates = chunk
            if isinstance(chunk, tuple) and len(chunk) == 2 and isinstance(chunk[0], tuple):
                ns, updates = chunk
            ns_label = "/".join(ns) if ns else "main"

            if not isinstance(updates, dict):
                print(f"[stream] step={step_count} ns={ns_label} (non-dict update: "
                      f"{type(updates).__name__})")
                continue

            for node_name, node_update in updates.items():
                if node_update is None:
                    print(f"[stream] step={step_count} ns={ns_label} node={node_name} (None)")
                    continue
                _walk_for_messages(node_update, step_count, ns_label, node_name)

    except Exception as e:
        print(f"[extract] !!! Agent raised exception: {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {e}")

    # Pull final state from the agent's checkpointer (works because we passed
    # thread_id in config, and the graph is compiled with internal state).
    try:
        state = agent.get_state(config={"configurable": {"thread_id": run_id}})
        result = state.values if state and hasattr(state, "values") else {}
    except Exception as e:
        print(f"[extract] get_state failed ({e}); falling back to streamed messages")
        result = {"messages": last_messages}

    if not result.get("messages"):
        result = {"messages": last_messages}

    print(f"[extract] Agent finished after {step_count} stream steps. "
          f"Total messages collected: {len(result.get('messages', []))}")

    # Extract the last text message from the agent (the JSON result)
    last_message = result["messages"][-1]
    content = last_message.content if hasattr(last_message, "content") else str(last_message)

    # Normalise list-of-blocks content (Gemini / Anthropic multi-part responses)
    if isinstance(content, list):
        content = " ".join(
            (c.get("text", "") if isinstance(c, dict) else str(c)) for c in content
        )

    print(f"[extract] Last message preview: {str(content)[:200]}…")

    # Strip any accidental markdown fences
    content = content.strip()
    if content.startswith("```"):
        print("[extract] Stripping markdown code fences from agent output")
        content = content.split("```")[1]
        if content.startswith("json"):
            content = content[4:]
        content = content.strip()

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        print(f"[extract] !!! Failed to parse JSON. Content: {content[:500]}")
        raise HTTPException(status_code=500, detail=f"Agent returned non-JSON: {content[:300]}")
    print("[extract] JSON parsed successfully")

    # Persist the extracted JSON for offline inspection / debugging
    json_path = OUTPUT_JSON_DIR / f"{run_id}.json"
    with json_path.open("w", encoding="utf-8") as f:
        json.dump(parsed, f, indent=2, ensure_ascii=False)
    print(f"[extract] Wrote JSON to: {json_path.resolve()}")

    # Record in upload registry
    import datetime
    entries = _load_registry()
    entries.append({
        "run_id": run_id,
        "filename": file.filename,
        "extracted_at": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
    })
    _save_registry(entries)

    print(f"[extract] ===== Done run_id={run_id} =====\n")

    return {"run_id": run_id, "result": parsed}


@app.get("/amcs")
async def list_amcs():
    """Return the sorted list of supported AMC display names for the dropdown."""
    return {"amcs": sorted(AMC_REPORT_URLS.keys())}


@app.post("/fetch-and-extract")
async def fetch_and_extract(body: dict):
    """
    Given an AMC name:
      Phase 1: Crawler Agent finds & downloads the latest Annual Report PDF.
      Phase 2: Extraction Agent extracts financial data from that PDF.
    Returns the same shape as /extract, plus amc_name and pdf_url.
    """
    amc_name = (body.get("amc_name") or "").strip()
    if not amc_name:
        raise HTTPException(status_code=400, detail="amc_name is required.")
    if amc_name not in AMC_REPORT_URLS:
        raise HTTPException(
            status_code=404,
            detail=f"AMC '{amc_name}' not found. Call /amcs for the list.",
        )

    report_url = AMC_REPORT_URLS[amc_name]
    run_id = str(uuid.uuid4())
    xlsx_path = OUTPUT_XLSX_DIR / f"{run_id}.xlsx"

    print(f"\n[fetch] ===== New request, run_id={run_id} =====")
    print(f"[fetch] AMC: {amc_name}  Report path/URL: {report_url}")

    # ── PHASE 1: Local path or Crawler Agent ─────────────────────────────────
    is_local = not report_url.startswith("http")

    if is_local:
        # PDF is already on disk — skip crawler entirely
        pdf_path = Path(report_url)
        if not pdf_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Local PDF not found: {report_url}",
            )
        print(f"[fetch] Local PDF found, skipping crawler. PDF at: {pdf_path}")
    else:
        crawler_prompt = (
            "Download the latest Consolidated Annual Report PDF for this AMC.\n"
            f"AMC Name: {amc_name}\n"
            f"Annual Reports page URL: {report_url}\n\n"
            "Follow your step-by-step procedure. Return the result JSON."
        )
        crawler_agent = get_crawler_agent()
        crawler_data = await _stream_agent_to_json(
            crawler_agent,
            crawler_prompt,
            run_id=f"crawler-{run_id}",
            log_prefix="[crawl-stream]",
        )

        if not crawler_data.get("success"):
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "PDF not found",
                    "amc_name": amc_name,
                    "reason": crawler_data.get("reason", "Unknown crawler failure"),
                },
            )

        pdf_path = Path(crawler_data["local_path"])
        print(f"[fetch] Crawler succeeded. PDF at: {pdf_path}")

    # ── PHASE 2: Extraction Agent (verbose stream, same as /extract) ─────────
    normalized = amc_name.lower().replace(" ", "_")
    extraction_prompt = (
        "An Indian Mutual Fund Annual Report PDF has been downloaded for extraction.\n\n"
        f"PDF path: {pdf_path}\n"
        f"XLSX output path: {xlsx_path.resolve()}\n"
        f"AMC Name (for nav hints lookup): {amc_name}\n\n"
        "Follow the mf-annual-report-extractor skill step by step:\n\n"
        f"STEP 1 — Normalize the AMC name: '{normalized}'\n\n"
        "STEP 2 — Call load_nav_hints with the normalized name.\n\n"
        "STEP 3a — If NOT_FOUND (first-time AMC):\n"
        "  - Call read_pdf_text with no page_numbers to read the full document.\n"
        "  - Discover all section page ranges, record as _nav_hints.\n"
        "  - Extract all fields, compute all [DERIVED] fields.\n"
        "  - Call save_nav_hints_tool with the discovered nav hints.\n\n"
        "STEP 3b — If hints exist (returning AMC):\n"
        "  - Call read_pdf_text with only the relevant page_numbers from hints.\n"
        "  - Extract all fields, compute all [DERIVED] fields.\n"
        "  - Do NOT call save_nav_hints_tool.\n\n"
        f"STEP 4 — Call generate_xlsx with the complete result JSON and: {xlsx_path.resolve()}\n\n"
        "STEP 5 — Return the complete extraction result as a single valid JSON object only."
    )

    extraction_data = await _stream_agent_to_json(
        agent,
        extraction_prompt,
        run_id=run_id,
        log_prefix="[extract-stream]",
    )

    # Persist JSON for offline inspection
    json_path = OUTPUT_JSON_DIR / f"{run_id}.json"
    with json_path.open("w", encoding="utf-8") as f:
        json.dump(extraction_data, f, indent=2, ensure_ascii=False)
    print(f"[fetch] Wrote JSON to: {json_path.resolve()}")

    # Update AMC cache (keyed by amc_name + year so each FY is stored separately)
    import datetime
    year = None
    try:
        year = extraction_data.get("amc_financials", {}).get("year")
    except Exception:
        pass
    cache = _load_amc_cache()
    cache_key = f"{amc_name}|||{year}" if year else amc_name
    cache[cache_key] = {
        "run_id": run_id,
        "amc_name": amc_name,
        "year": year,
        "extracted_at": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "pdf_url": None if is_local else crawler_data.get("pdf_url"),
    }
    _save_amc_cache(cache)
    print(f"[fetch] AMC cache updated for key='{cache_key}'")

    print(f"[fetch] ===== Done run_id={run_id} =====\n")

    return JSONResponse(
        {
            "run_id": run_id,
            "amc_name": amc_name,
            "year": year,
            "pdf_url": None if is_local else crawler_data.get("pdf_url"),
            "result": extraction_data,
            "xlsx_ready": xlsx_path.exists(),
            "from_cache": False,
        }
    )


@app.get("/cached/{amc_name:path}")
async def get_cached(amc_name: str):
    """
    Return all cached extraction results for an AMC (one per financial year).
    First checks amc_cache.json index; if not found, scans output_json/ files
    directly looking for a matching amc_name_normalized field.
    Returns 404 if no data exists for this AMC anywhere.
    """
    import datetime

    def _norm(name: str) -> str:
        return name.lower().replace(" ", "_").replace("-", "_").strip("_")

    query_norm = _norm(amc_name)

    cache = _load_amc_cache()
    entries = [v for v in cache.values() if v.get("amc_name") == amc_name]

    # Cache miss — scan output_json/ files directly for a matching AMC name
    if not entries:
        for json_file in sorted(OUTPUT_JSON_DIR.glob("*.json"),
                                key=lambda p: p.stat().st_mtime):
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                meta = data.get("_meta") or data.get("meta") or {}
                json_norm = _norm(meta.get("amc_name_normalized", ""))
                if json_norm and json_norm == query_norm:
                    run_id = json_file.stem
                    year = (data.get("amc_financials") or {}).get("year")
                    entry = {
                        "run_id": run_id,
                        "amc_name": amc_name,
                        "year": year,
                        "extracted_at": datetime.datetime.utcfromtimestamp(
                            json_file.stat().st_mtime
                        ).isoformat(timespec="seconds") + "Z",
                        "pdf_url": None,
                    }
                    entries.append(entry)
                    # Backfill cache index so future lookups are instant
                    cache_key = f"{amc_name}|||{year}" if year else f"{amc_name}|||{run_id}"
                    if cache_key not in cache:
                        cache[cache_key] = entry
            except Exception:
                continue
        if entries:
            _save_amc_cache(cache)

    if not entries:
        raise HTTPException(status_code=404, detail="No cached result for this AMC")

    # Sort by year descending so latest FY is first
    entries.sort(key=lambda e: str(e.get("year") or ""), reverse=True)

    # Attach full result JSON to each entry
    results = []
    for entry in entries:
        json_path = OUTPUT_JSON_DIR / f"{entry['run_id']}.json"
        if not json_path.exists():
            continue
        data = json.loads(json_path.read_text(encoding="utf-8"))
        results.append({
            **entry,
            "result": data,
            "xlsx_ready": (OUTPUT_XLSX_DIR / f"{entry['run_id']}.xlsx").exists(),
        })

    if not results:
        raise HTTPException(status_code=404, detail="Cache index exists but JSON files are missing")

    return {"amc_name": amc_name, "cached": results}


@app.get("/uploads")
async def list_uploads():
    """Return previously uploaded PDFs from the registry."""
    return {"uploads": _load_registry()}


@app.get("/result/{run_id}")
async def get_result(run_id: str):
    """Return the saved extraction result JSON for a prior run."""
    json_path = OUTPUT_JSON_DIR / f"{run_id}.json"
    if not json_path.exists():
        raise HTTPException(status_code=404, detail="Result not found for this run_id")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    xlsx_ready = (OUTPUT_XLSX_DIR / f"{run_id}.xlsx").exists()
    return {"run_id": run_id, "result": data, "xlsx_ready": xlsx_ready}


@app.get("/download/{run_id}")
async def download(run_id: str):
    """Download the XLSX file generated for a given run."""
    print(f"[download] Request for run_id={run_id}")
    xlsx_path = OUTPUT_XLSX_DIR / f"{run_id}.xlsx"
    if not xlsx_path.exists():
        print(f"[download] !!! XLSX missing: {xlsx_path.resolve()}")
        raise HTTPException(status_code=404, detail="XLSX not found for this run_id")
    print(f"[download] Serving: {xlsx_path.resolve()}")
    return FileResponse(
        path=str(xlsx_path),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename="amc_financials.xlsx",
    )


# ── Scheme Financials Routes ──────────────────────────────────────────────────

@app.get("/scheme-categories")
def get_scheme_categories():
    """Return the list of available Nippon India scheme PDF categories."""
    return {
        "categories": [
            {"label": v["label"], "value": k}
            for k, v in SCHEME_PDF_MAP.items()
        ]
    }


@app.get("/scheme-names/{category_key}")
async def get_scheme_names(category_key: str):
    """
    Read the first page of the category PDF and return all scheme names listed there.
    Results are cached in memory for the lifetime of the server process.
    """
    if category_key not in SCHEME_PDF_MAP:
        raise HTTPException(status_code=404, detail=f"Unknown category key: {category_key}")

    if category_key in _scheme_name_cache:
        return {"category": category_key, "schemes": _scheme_name_cache[category_key]}

    pdf_path = _NIPPON_PDF_DIR / SCHEME_PDF_MAP[category_key]["filename"]
    if not pdf_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"PDF file not found: {pdf_path}. Ensure Nippon MF PDFs are present in Annual_report/NIPPON_MF/",
        )

    print(f"[scheme-names] Extracting scheme list from: {pdf_path}")
    try:
        names = await asyncio.to_thread(get_scheme_names_from_pdf, str(pdf_path))
    except Exception as e:
        print(f"[scheme-names] !!! Error: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to extract scheme names: {e}")

    _scheme_name_cache[category_key] = names
    print(f"[scheme-names] Found {len(names)} schemes for category '{category_key}'")
    return {"category": category_key, "schemes": names}


class ExtractSchemeRequest(BaseModel):
    category: str
    scheme_name: str


@app.post("/extract-scheme")
async def extract_scheme(req: ExtractSchemeRequest):
    """
    Run the deep agent to extract scheme-level financials from the Nippon India PDF.
    Returns run_id and the extracted JSON result.
    """
    if req.category not in SCHEME_PDF_MAP:
        raise HTTPException(status_code=400, detail=f"Unknown category: {req.category}")

    pdf_path = _NIPPON_PDF_DIR / SCHEME_PDF_MAP[req.category]["filename"]
    if not pdf_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"PDF not found: {pdf_path}",
        )

    print(f"\n[extract-scheme] ===== New request =====")
    print(f"[extract-scheme] category={req.category}, scheme={req.scheme_name}")

    try:
        result = await asyncio.to_thread(
            run_scheme_extraction, req.category, req.scheme_name, str(pdf_path)
        )
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=500, detail=f"Agent returned non-JSON output: {e}")
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))

    print(f"[extract-scheme] ===== Done run_id={result['run_id']} =====\n")
    return result


@app.get("/download-scheme/{run_id}")
async def download_scheme(run_id: str):
    """Generate and download the XLSX file for a scheme extraction run."""
    result_path = _SCHEME_DATA_DIR / f"{run_id}.json"
    if not result_path.exists():
        raise HTTPException(status_code=404, detail=f"Run ID not found: {run_id}")

    stored = json.loads(result_path.read_text(encoding="utf-8"))
    scheme_result = stored.get("result", {})
    scheme_name = stored.get("scheme_name", run_id)

    try:
        xlsx_path = await asyncio.to_thread(generate_scheme_xlsx, run_id, scheme_result)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"XLSX generation failed: {e}")

    safe_name = scheme_name.replace(" ", "_")[:40]
    return FileResponse(
        path=xlsx_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"{safe_name}_FY2024-25.xlsx",
    )


# ── Static frontend ───────────────────────────────────────────────────────────
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")

# ── Dev entrypoint ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8000, reload=True)
