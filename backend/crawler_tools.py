"""
Tools for the Crawler Agent.

Simplified flow (the JSON in data/amc_homepages.json now points DIRECTLY to
the AMC's "Annual Reports" page — no homepage navigation):

  1. list_pdfs_on_page(url)  — opens the page in headless Chromium, scrolls,
                                expands accordions/tabs via JS, returns every
                                PDF link found with its visible text.
  2. download_pdf(url)        — downloads a confirmed PDF to local disk.

The crawler agent inspects the returned list and chooses the best match for
"Consolidated Annual Report (latest FY)" itself; the tool does no filtering.
"""

from dotenv import load_dotenv
load_dotenv()

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urljoin

import httpx
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode


# ── Download dir (Windows-friendly: under the project root) ──────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DOWNLOAD_DIR = _PROJECT_ROOT / "uploads" / "crawled"
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
print(f"[crawler_tools] DOWNLOAD_DIR = {DOWNLOAD_DIR}")


# ── Browser config: real desktop fingerprint, headless ──────────────────────
def _make_browser_config() -> BrowserConfig:
    return BrowserConfig(
        headless=True,
        verbose=False,
        viewport_width=1440,
        viewport_height=900,
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
    )


# ── JS payload: expand all accordions and click "Annual Reports" tabs ───────
# AMC pages are SPAs with collapsed accordions, year dropdowns, and tabs.
# We click anything that looks like a togglable section, then wait for the
# resulting DOM updates so the lazy-rendered PDF anchors land in the page.
_EXPAND_JS = r"""
(async () => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));

  const accordionSels = [
    'button[aria-expanded="false"]',
    '[aria-expanded="false"]',
    'details:not([open]) > summary',
    '.accordion-button.collapsed',
    '.accordion-toggle',
    '[class*="accordion"][class*="collapsed"]',
    '[class*="Accordion"][class*="closed"]',
    '[class*="collapsible"]:not(.open)',
  ];

  const clickAll = (sels) => {
    for (const s of sels) {
      document.querySelectorAll(s).forEach(el => {
        try { el.click(); } catch(e) {}
      });
    }
  };

  // Pass 1 — open every accordion currently in the DOM
  clickAll(accordionSels);
  await sleep(900);

  // Pass 2 — click any tab/link literally labelled "Annual Report(s)"
  const tabHosts = ['button', 'a', '[role="tab"]', 'li', 'div', 'span'];
  tabHosts.forEach(s => {
    document.querySelectorAll(s).forEach(el => {
      const t = ((el.innerText || el.textContent) || '').trim().toLowerCase();
      if (t === 'annual reports' || t === 'annual report') {
        try { el.click(); } catch(e) {}
      }
    });
  });
  await sleep(900);

  // Pass 3 — accordions may have appeared after the tab switch
  clickAll(accordionSels);
  await sleep(1200);
})();
"""


def _make_run_config() -> CrawlerRunConfig:
    return CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        word_count_threshold=1,
        wait_until="networkidle",
        page_timeout=90000,
        delay_before_return_html=3.0,
        scan_full_page=True,
        scroll_delay=0.4,
        magic=True,
        simulate_user=True,
        remove_overlay_elements=True,
        js_code=[_EXPAND_JS],
    )


# ── Windows asyncio fix ──────────────────────────────────────────────────────
# Playwright spawns Chromium as a subprocess. SelectorEventLoop on Windows does
# NOT support subprocesses, and uvicorn/anyio installs SelectorEventLoop in the
# request coroutine. So we run every crawl in its own thread with a fresh
# ProactorEventLoop, isolated from whatever loop the caller is on.
def _run_async_in_fresh_loop(coro_factory, *args, **kwargs):
    if sys.platform == "win32":
        loop = asyncio.ProactorEventLoop()
    else:
        loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro_factory(*args, **kwargs))
    finally:
        try:
            loop.close()
        finally:
            asyncio.set_event_loop(None)


# ── Tool 1: list every PDF on a page ─────────────────────────────────────────
async def _list_pdfs_impl(report_url: str) -> str:
    browser_cfg = _make_browser_config()
    run_cfg = _make_run_config()

    try:
        async with AsyncWebCrawler(config=browser_cfg) as crawler:
            result = await crawler.arun(url=report_url, config=run_cfg)
    except Exception as e:
        print(f"[crawler_tools] list_pdfs crawl exception: {e!r}")
        return json.dumps({"success": False, "reason": f"Crawl exception: {e!r}"})

    if not result.success:
        return json.dumps(
            {"success": False, "reason": f"Crawl failed: {result.error_message}"}
        )

    all_links = []
    if result.links:
        all_links.extend(result.links.get("internal", []))
        all_links.extend(result.links.get("external", []))

    print(f"[crawler_tools] list_pdfs: {len(all_links)} total links extracted")

    pdfs: list[dict] = []
    for link in all_links:
        href = link.get("href", "") if isinstance(link, dict) else str(link)
        text = link.get("text", "") if isinstance(link, dict) else ""
        if not href:
            continue

        if href.startswith("/") or not href.startswith("http"):
            href = urljoin(report_url, href)

        href_bare = href.lower().split("?")[0].split("#")[0]
        if href_bare.endswith(".pdf") or ".pdf" in href_bare:
            pdfs.append({"url": href, "text": (text or "").strip()})

    # De-dup by URL, preserving order
    seen = set()
    deduped: list[dict] = []
    for p in pdfs:
        if p["url"] not in seen:
            seen.add(p["url"])
            deduped.append(p)

    print(f"[crawler_tools] list_pdfs: {len(deduped)} unique PDF links")

    if not deduped:
        excerpt = (result.markdown.raw_markdown or "")[:3000] if result.markdown else ""
        return json.dumps(
            {
                "success": False,
                "reason": "No PDF links found on page after JS render, scroll and accordion expansion.",
                "page_url": report_url,
                "markdown_excerpt": excerpt,
            }
        )

    return json.dumps(
        {
            "success": True,
            "page_url": report_url,
            "pdf_count": len(deduped),
            # Cap to keep token usage manageable; usually well under this.
            "pdfs": deduped[:50],
        }
    )


async def list_pdfs_on_page(report_url: str) -> str:
    """
    Open an AMC's Annual Reports page in headless Chromium, fully render JS,
    scroll the page, expand accordions and click any "Annual Reports" tab,
    then return every PDF link discovered along with its visible link text.

    report_url: the URL of the AMC's annual reports listing page (NOT the
                homepage). Example: 'https://www.axismf.com/about-us/disclosures/annual-reports'

    Returns a JSON string:
      {"success": true, "page_url": "...", "pdf_count": N, "pdfs": [{"url":..., "text":...}, ...]}
      {"success": false, "reason": "...", "page_url": "...", "markdown_excerpt": "..."}

    The caller must inspect the `pdfs` list and pick the right one based on
    link text — this tool does NOT filter or rank.
    """
    print(f"[crawler_tools] list_pdfs_on_page({report_url!r})")
    try:
        return await asyncio.to_thread(
            _run_async_in_fresh_loop, _list_pdfs_impl, report_url
        )
    except Exception as e:
        print(f"[crawler_tools] list_pdfs outer exception: {e!r}")
        return json.dumps({"success": False, "reason": f"Crawl exception: {e!r}"})


# ── Tool 2: download a PDF ──────────────────────────────────────────────────
async def download_pdf(pdf_url: str) -> str:
    """
    Download a PDF from a URL to local disk.

    pdf_url: the direct URL of the Annual Report PDF.

    Returns a JSON string:
      {"success": true, "local_path": "<absolute path>", "size_mb": <number>}
      {"success": false, "reason": "..."}
    """
    print(f"[crawler_tools] download_pdf({pdf_url!r})")

    file_id = str(uuid.uuid4())
    local_path = DOWNLOAD_DIR / f"{file_id}.pdf"

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=180) as client:
            async with client.stream("GET", pdf_url) as resp:
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "")
                bare = pdf_url.lower().split("?")[0].split("#")[0]
                if "pdf" not in content_type.lower() and not bare.endswith(".pdf"):
                    return json.dumps(
                        {
                            "success": False,
                            "reason": f"URL does not appear to be a PDF. Content-Type: {content_type}",
                        }
                    )
                with open(local_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        f.write(chunk)

        size_mb = round(os.path.getsize(local_path) / (1024 * 1024), 2)
        print(f"[crawler_tools] PDF downloaded -> {local_path} ({size_mb} MB)")
        return json.dumps(
            {
                "success": True,
                "local_path": str(local_path.resolve()),
                "size_mb": size_mb,
            }
        )

    except Exception as e:
        if local_path.exists():
            try:
                local_path.unlink()
            except OSError:
                pass
        print(f"[crawler_tools] download_pdf failed: {e}")
        return json.dumps({"success": False, "reason": str(e)})
