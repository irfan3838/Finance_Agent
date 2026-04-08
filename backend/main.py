from dotenv import load_dotenv
load_dotenv()

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from langchain_core.messages import HumanMessage

from backend.memory import seed_skill_into_store
from backend.agent import build_agent
from backend.agents.scheme_extractor import run_scheme_extraction, get_scheme_names_from_pdf
from backend.utils.scheme_xlsx_generator import generate_scheme_xlsx
from backend import gcs

print("[main] Module loaded — importing backend.memory, backend.agent done")

# Process-level cache: upload_id → local /tmp path (avoids re-downloading per request)
_uploaded_scheme_pdf_cache: dict[str, str] = {}


# ── Agent (built in lifespan) ─────────────────────────────────────────────────
agent = None


# ── App lifespan ──────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    global agent

    os.makedirs("/tmp/uploads", exist_ok=True)

    # Seed skill and build agent
    print("[main] Seeding skill into store…")
    seed_skill_into_store()
    print("[main] Skill seeded. Building agent…")
    agent = build_agent()
    print("[main] Agent built. FastAPI ready.")

    yield


# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="AMC Annual Report Extractor", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Verbose streaming helper ──────────────────────────────────────────────────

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
    final message. Uses astream so async tools work correctly;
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
    PDF and XLSX are stored in GCS; download via /download/{run_id}.
    """
    run_id = str(uuid.uuid4())
    print(f"\n[extract] ===== New request, run_id={run_id} =====")
    print(f"[extract] Uploaded filename: {file.filename}")

    pdf_bytes = await file.read()

    # 1. Store uploaded PDF in GCS
    gcs.upload_bytes(f"uploads/{run_id}.pdf", pdf_bytes, content_type="application/pdf")
    print(f"[extract] PDF uploaded to GCS ({len(pdf_bytes)} bytes)")

    # 2. Write PDF to /tmp so read_pdf_text tool can access it locally
    tmp_pdf = f"/tmp/uploads/{run_id}.pdf"
    with open(tmp_pdf, "wb") as f:
        f.write(pdf_bytes)

    # 3. Update registry in GCS
    import datetime
    registry = gcs.read_json_or_default("uploads/registry.json", default=[])
    registry.append({
        "run_id": run_id,
        "filename": file.filename,
        "extracted_at": datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
    })
    gcs.write_json("uploads/registry.json", registry)

    # 4. Run extraction agent — xlsx_path is a /tmp placeholder so generate_xlsx
    #    can derive run_id from its stem; actual XLSX is uploaded to GCS by the tool.
    xlsx_placeholder = f"/tmp/output_xlsx/{run_id}.xlsx"
    user_message = (
        f"Extract all financial data from the annual report at: {tmp_pdf}\n"
        f"Save the XLSX output to: {xlsx_placeholder}\n"
        f"Return the final JSON result as your last message."
    )

    print("[extract] Streaming agent (this may take several minutes on first-time AMCs)…")
    parsed = await _stream_agent_to_json(agent, user_message, run_id, "[extract-stream]")

    # 5. Save extraction JSON to GCS
    gcs.write_json(f"output_json/{run_id}.json", parsed)
    print(f"[extract] JSON uploaded to GCS: output_json/{run_id}.json")

    # 6. Clean up local temp PDF
    try:
        os.remove(tmp_pdf)
    except OSError:
        pass

    print(f"[extract] ===== Done run_id={run_id} =====\n")
    return {"run_id": run_id, "result": parsed}


@app.get("/uploads")
async def list_uploads():
    """Return previously uploaded PDFs from the registry."""
    return {"uploads": gcs.read_json_or_default("uploads/registry.json", default=[])}


@app.get("/result/{run_id}")
async def get_result(run_id: str):
    """Return the saved extraction result JSON for a prior run."""
    blob_name = f"output_json/{run_id}.json"
    if not gcs.blob_exists(blob_name):
        raise HTTPException(status_code=404, detail="Result not found for this run_id")
    data = gcs.read_json(blob_name)
    xlsx_ready = gcs.blob_exists(f"output_xlsx/{run_id}.xlsx")
    return {"run_id": run_id, "result": data, "xlsx_ready": xlsx_ready}


@app.get("/download/{run_id}")
async def download(run_id: str):
    """Download the XLSX file generated for a given run via signed GCS URL."""
    print(f"[download] Request for run_id={run_id}")
    blob_name = f"output_xlsx/{run_id}.xlsx"
    if not gcs.blob_exists(blob_name):
        print(f"[download] !!! XLSX missing in GCS: {blob_name}")
        raise HTTPException(status_code=404, detail="XLSX not found for this run_id")
    url = gcs.signed_download_url(blob_name, expiration_minutes=15)
    print(f"[download] Redirecting to signed URL for {blob_name}")
    return RedirectResponse(url=url)


# ── Scheme Financials Routes ──────────────────────────────────────────────────

@app.post("/upload-scheme-pdf")
async def upload_scheme_pdf(file: UploadFile = File(...)):
    """
    Upload a Nippon India consolidated scheme PDF.
    Stores it in GCS, extracts scheme names from the first pages, and returns
    {upload_id, schemes} so the frontend can populate the scheme selector.
    """
    upload_id = str(uuid.uuid4())
    print(f"\n[upload-scheme-pdf] upload_id={upload_id}, filename={file.filename}")

    pdf_bytes = await file.read()

    # Store in GCS
    gcs.upload_bytes(f"uploads/scheme_pdfs/{upload_id}.pdf", pdf_bytes, "application/pdf")

    # Write to /tmp for scheme name extraction
    tmp_path = f"/tmp/scheme_pdfs/{upload_id}.pdf"
    os.makedirs("/tmp/scheme_pdfs", exist_ok=True)
    with open(tmp_path, "wb") as fh:
        fh.write(pdf_bytes)

    # Cache local path so /extract-scheme can reuse it within the same instance
    _uploaded_scheme_pdf_cache[upload_id] = tmp_path

    try:
        schemes = await asyncio.to_thread(get_scheme_names_from_pdf, tmp_path)
    except Exception as e:
        print(f"[upload-scheme-pdf] !!! Error extracting scheme names: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to extract scheme names: {e}")

    print(f"[upload-scheme-pdf] Found {len(schemes)} schemes for upload_id={upload_id}")
    return {"upload_id": upload_id, "schemes": schemes}


class ExtractSchemeRequest(BaseModel):
    upload_id: str
    scheme_name: str


@app.post("/extract-scheme")
async def extract_scheme(req: ExtractSchemeRequest):
    """
    Extract scheme-level financials from a previously uploaded scheme PDF.
    upload_id must come from a prior POST /upload-scheme-pdf call.
    Returns run_id and the extracted JSON result.
    """
    # Resolve local path: in-memory cache first, then download from GCS
    if req.upload_id in _uploaded_scheme_pdf_cache:
        pdf_path = _uploaded_scheme_pdf_cache[req.upload_id]
    else:
        blob_name = f"uploads/scheme_pdfs/{req.upload_id}.pdf"
        if not gcs.blob_exists(blob_name):
            raise HTTPException(status_code=404, detail=f"upload_id not found: {req.upload_id}")
        pdf_path = f"/tmp/scheme_pdfs/{req.upload_id}.pdf"
        gcs.download_to_file(blob_name, pdf_path)
        _uploaded_scheme_pdf_cache[req.upload_id] = pdf_path

    print(f"\n[extract-scheme] ===== New request =====")
    print(f"[extract-scheme] upload_id={req.upload_id}, scheme={req.scheme_name}")

    try:
        result = await asyncio.to_thread(
            run_scheme_extraction, req.upload_id, req.scheme_name, pdf_path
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
    """Generate and download the XLSX file for a scheme extraction run via signed GCS URL."""
    blob_name = f"scheme_results/{run_id}.json"
    if not gcs.blob_exists(blob_name):
        raise HTTPException(status_code=404, detail=f"Run ID not found: {run_id}")

    stored = gcs.read_json(blob_name)
    scheme_result = stored.get("result", {})
    scheme_name = stored.get("scheme_name", run_id)

    try:
        await asyncio.to_thread(generate_scheme_xlsx, run_id, scheme_result)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"XLSX generation failed: {e}")

    url = gcs.signed_download_url(f"scheme_xlsx/{run_id}.xlsx", expiration_minutes=15)
    return RedirectResponse(url=url)


# ── Static frontend ───────────────────────────────────────────────────────────
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")

# ── Dev entrypoint ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="0.0.0.0", port=8000, reload=True)
