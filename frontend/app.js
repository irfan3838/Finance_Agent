const API = "http://localhost:8000";

// ── Top-level tab switching ───────────────────────────────────────────────────
document.querySelectorAll(".top-tab-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".top-tab-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    document.querySelectorAll(".top-panel").forEach(p => { p.hidden = true; });
    document.getElementById(btn.dataset.panel).hidden = false;
  });
});

// ═══════════════════════════════════════════════════════════════════════════════
// AMC PANEL — existing logic (untouched)
// ═══════════════════════════════════════════════════════════════════════════════

const pdfInput          = document.getElementById("pdf-input");
const manualExtractBtn  = document.getElementById("manual-extract-btn");
const prevUploadsSelect = document.getElementById("prev-uploads-select");
const loadPrevBtn       = document.getElementById("load-prev-btn");
const amcStatusEl       = document.getElementById("amc-status");
const amcResultsEl      = document.getElementById("amc-results");
const downloadBtn       = document.getElementById("download-btn");
const metaPdfUrl        = document.getElementById("meta-pdf-url");

let currentRunId  = null;

// Load prior uploads on page load
refreshPrevUploads();

async function refreshPrevUploads() {
  try {
    const res  = await fetch(`${API}/uploads`);
    if (!res.ok) return;
    const data = await res.json();
    prevUploadsSelect.innerHTML = '<option value="">— Select a previous upload —</option>';
    [...data.uploads].reverse().forEach(u => {
      const opt = document.createElement("option");
      opt.value = u.run_id;
      const ts = u.extracted_at ? ` (${u.extracted_at.replace("T", " ").replace("Z", "")})` : "";
      opt.textContent = `${u.filename}${ts}`;
      prevUploadsSelect.appendChild(opt);
    });
  } catch (_) { /* non-fatal */ }
}

prevUploadsSelect.addEventListener("change", () => {
  loadPrevBtn.disabled = !prevUploadsSelect.value;
});

loadPrevBtn.addEventListener("click", async () => {
  const runId = prevUploadsSelect.value;
  if (!runId) return;

  setAmcLoading(true, "Loading previous result…");
  amcResultsEl.hidden = true;
  metaPdfUrl.textContent = "";

  try {
    const res = await fetch(`${API}/result/${runId}`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || res.statusText);
    }
    const data = await res.json();
    currentRunId = data.run_id;
    renderAmcResults(data.result);
    amcStatusEl.textContent = "Previous result loaded.";
    amcResultsEl.hidden = false;
  } catch (e) {
    amcStatusEl.textContent = "Error: " + e.message;
  } finally {
    setAmcLoading(false);
  }
});

pdfInput.addEventListener("change", () => {
  manualExtractBtn.disabled = !pdfInput.files.length;
});

manualExtractBtn.addEventListener("click", async () => {
  const file = pdfInput.files[0];
  if (!file) return;

  setAmcLoading(true, "Uploading and extracting — this may take a minute…");
  amcResultsEl.hidden = true;
  metaPdfUrl.textContent = "";

  const form = new FormData();
  form.append("file", file);

  try {
    const res = await fetch(`${API}/extract`, { method: "POST", body: form });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || res.statusText);
    }
    const data = await res.json();
    currentRunId = data.run_id;
    renderAmcResults(data.result);
    amcStatusEl.textContent = "Extraction complete.";
    amcResultsEl.hidden = false;
    refreshPrevUploads();
  } catch (e) {
    amcStatusEl.textContent = "Error: " + e.message;
  } finally {
    setAmcLoading(false);
  }
});

downloadBtn.addEventListener("click", () => {
  if (!currentRunId) return;
  window.location.href = `${API}/download/${currentRunId}`;
});

// Inner tab switching (AMC Financials vs Scheme Financials from AMC report)
document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("tab-amc").hidden    = btn.dataset.tab !== "amc";
    document.getElementById("tab-scheme").hidden = btn.dataset.tab !== "scheme";
  });
});

// AMC loading helper
function setAmcLoading(on, msg = "") {
  manualExtractBtn.disabled  = on || !pdfInput.files.length;
  prevUploadsSelect.disabled = on;
  loadPrevBtn.disabled       = on || !prevUploadsSelect.value;
  pdfInput.disabled          = on;
  if (on) amcStatusEl.textContent = msg;
}

// AMC rendering
const AMC_LABELS = [
  ["mutual_fund_name",        "Mutual Fund Name"],
  ["year",                    "Year"],
  ["standalone_consolidated", "Standalone / Consolidated"],
  ["aaum_crores",             "AAUM (INR Crores)"],
  ["share_capital",           "Share Capital"],
  ["reserve_surplus",         "Reserve & Surplus"],
  ["net_worth",               "Net Worth [DERIVED]"],
  ["avg_investment",          "Avg. Investment"],
  ["management_fees_mf",      "Management Fees – MF"],
  ["fees_aif_venture",        "Fees from AIF & Venture Fund"],
  ["fees_pms",                "Fees from PMS"],
  ["advisory_fees",           "Advisory Fees"],
  ["income_other_services",   "Income from Other Services"],
  ["other_income",            "Other Income"],
  ["exceptional_income",      "Exceptional Income"],
  ["total_income",            "Total Income [DERIVED]"],
  ["operating_income",        "Operating Income [DERIVED]"],
  ["income_other_than_mf",    "Income Other Than MF [DERIVED]"],
  ["employee_cost",           "Employee Cost [DERIVED]"],
  ["finance_cost",            "Finance Cost"],
  ["fees_and_commission",     "Fees & Commission"],
  ["depreciation_amortization","Depreciation & Amortization"],
  ["other_expenses_total",    "Other Expenses Total [DERIVED]"],
  ["total_exp",               "Total Expenses [DERIVED]"],
  ["pbt",                     "PBT [DERIVED]"],
  ["tax",                     "Tax"],
  ["pat",                     "PAT [DERIVED]"],
  ["operating_profit",        "Operating Profit [DERIVED]"],
  ["auditor",                 "Auditor"],
  ["foreign_earnings",        "Foreign Earnings"],
  ["foreign_expenses",        "Foreign Expenses"],
  ["salaries_wages",          "Salaries & Wages"],
  ["pf_gratuity",             "PF / Gratuity"],
  ["share_based_payment",     "Share Based Payment"],
  ["staff_welfare",           "Staff Welfare"],
  ["no_of_employees",         "No. of Employees"],
  ["marketing",               "Marketing"],
  ["outsource",               "Outsource"],
  ["legal_prof",              "Legal & Professional"],
  ["it",                      "IT"],
  ["csr",                     "CSR"],
  ["admin",                   "Admin"],
  ["rent",                    "Rent"],
  ["training",                "Training"],
  ["insurance",               "Insurance"],
  ["audit_fees",              "Audit Fees"],
  ["membership_subscription", "Membership / Subscription"],
  ["others",                  "Others"],
  ["no_of_branches",          "No. of Branches"],
];

const SCHEME_KEYS = [
  "fund_house","scheme_name","year","category","short_category",
  "mgmt_fees","gst","rnt","custodial","trustee_fee","brokerage",
  "marketing_exp","audit_fees_scheme","iap","transaction_cost",
  "other_exp","less_recovered_from_amc","total_exp_scheme",
  "cl_aum","aaum_scheme","ter_regular","ter_direct",
  "man_fee_pct_regular","man_fee_pct_direct","reg_return","dir_return",
];

function renderAmcResults(data) {
  const meta       = data._meta || data.meta || {};
  const amcName    = meta.amc_name_normalized
    ? meta.amc_name_normalized.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase())
    : "";
  const unitNote   = meta.unit_note || "";
  const confidence = meta.extraction_confidence || "";
  const amcYear    = (data.amc_financials && data.amc_financials.year) || "";

  document.getElementById("meta-amc").textContent        = amcName ? `AMC: ${amcName}` : "";
  document.getElementById("meta-year").textContent       = amcYear ? `Year: ${amcYear}` : "";
  document.getElementById("meta-unit").textContent       = unitNote ? `Units: ${unitNote}` : "";
  document.getElementById("meta-confidence").textContent = confidence ? `Confidence: ${confidence}` : "";

  const amcTbody = document.querySelector("#amc-table tbody");
  amcTbody.innerHTML = "";
  const amc = data.amc_financials || {};
  AMC_LABELS.forEach(([key, label]) => {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${label}</td><td>${amc[key] ?? "-"}</td>`;
    amcTbody.appendChild(tr);
  });

  const schemes = data.scheme_financials || [];
  const thead   = document.querySelector("#scheme-table thead tr");
  const stbody  = document.querySelector("#scheme-table tbody");
  thead.innerHTML = "";
  stbody.innerHTML = "";

  SCHEME_KEYS.forEach(k => {
    const th = document.createElement("th");
    th.textContent = k.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());
    thead.appendChild(th);
  });

  schemes.forEach(scheme => {
    const tr = document.createElement("tr");
    SCHEME_KEYS.forEach(k => {
      const td = document.createElement("td");
      td.textContent = scheme[k] ?? "-";
      tr.appendChild(td);
    });
    stbody.appendChild(tr);
  });
}

// ═══════════════════════════════════════════════════════════════════════════════
// SCHEME PANEL — upload-based flow (no pre-loaded category PDFs)
// ═══════════════════════════════════════════════════════════════════════════════

const schemePdfInput      = document.getElementById("scheme-pdf-input");
const schemeUploadBtn     = document.getElementById("scheme-upload-btn");
const schemeNameWrapper   = document.getElementById("scheme-name-wrapper");
const schemeSearchInput   = document.getElementById("scheme-search-input");
const schemeNameSelect    = document.getElementById("scheme-name-select");
const schemeExtractBtn    = document.getElementById("scheme-extract-btn");
const schemeStatusEl      = document.getElementById("scheme-status");
const schemeResultsEl     = document.getElementById("scheme-results");
const schemeDownloadBtn   = document.getElementById("scheme-download-btn");
const schemeLowConfBanner = document.getElementById("scheme-low-confidence-banner");

let allSchemes         = [];
let currentUploadId    = null;
let currentSchemeRunId = null;

// Enable upload button when a file is selected
schemePdfInput.addEventListener("change", () => {
  schemeUploadBtn.disabled = !schemePdfInput.files.length;
});

// Step 1: Upload PDF and load scheme list
schemeUploadBtn.addEventListener("click", async () => {
  const file = schemePdfInput.files[0];
  if (!file) return;

  schemeNameWrapper.hidden = true;
  schemeResultsEl.hidden   = true;
  schemeLowConfBanner.hidden = true;
  currentUploadId    = null;
  currentSchemeRunId = null;
  allSchemes         = [];

  setSchemeLoading(true, "Uploading PDF and extracting scheme list — please wait…");

  const form = new FormData();
  form.append("file", file);

  try {
    const res = await fetch(`${API}/upload-scheme-pdf`, { method: "POST", body: form });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || res.statusText);
    }
    const { upload_id, schemes } = await res.json();
    currentUploadId = upload_id;
    allSchemes = schemes;

    renderSchemeOptions(schemes);
    schemeNameWrapper.hidden  = false;
    schemeExtractBtn.disabled = true;
    setSchemeLoading(false, `${schemes.length} schemes found. Select one to extract.`);
  } catch (e) {
    setSchemeLoading(false, "Upload failed: " + e.message);
  }
});

// Live search filter
schemeSearchInput.addEventListener("input", () => {
  const q = schemeSearchInput.value.toLowerCase();
  renderSchemeOptions(allSchemes.filter(s => s.toLowerCase().includes(q)));
});

function renderSchemeOptions(list) {
  schemeNameSelect.innerHTML = "";
  if (list.length === 0) {
    const opt = document.createElement("option");
    opt.textContent = "— No matches —";
    schemeNameSelect.appendChild(opt);
    schemeExtractBtn.disabled = true;
    return;
  }
  list.forEach(name => {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    schemeNameSelect.appendChild(opt);
  });
}

schemeNameSelect.addEventListener("change", () => {
  schemeExtractBtn.disabled = !schemeNameSelect.value;
});

// Step 2: Extract scheme financials
schemeExtractBtn.addEventListener("click", async () => {
  const schemeName = schemeNameSelect.value;
  if (!currentUploadId || !schemeName) return;

  setSchemeLoading(true, "Extracting data — this may take 30–90 seconds…");
  schemeResultsEl.hidden     = true;
  schemeLowConfBanner.hidden = true;
  currentSchemeRunId         = null;

  try {
    const res = await fetch(`${API}/extract-scheme`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ upload_id: currentUploadId, scheme_name: schemeName }),
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || res.statusText);
    }

    const data = await res.json();
    currentSchemeRunId = data.run_id;
    renderSchemeResults(data.result);
    setSchemeLoading(false, "Extraction complete.");
    schemeResultsEl.hidden = false;

    if ((data.result?._meta?.extraction_confidence || "").toLowerCase() === "low") {
      schemeLowConfBanner.hidden = false;
    }
  } catch (e) {
    setSchemeLoading(false, "Extraction failed: " + e.message);
  }
});

schemeDownloadBtn.addEventListener("click", () => {
  if (!currentSchemeRunId) return;
  window.location.href = `${API}/download-scheme/${currentSchemeRunId}`;
});

function setSchemeLoading(on, msg = "") {
  schemePdfInput.disabled   = on;
  schemeUploadBtn.disabled  = on || !schemePdfInput.files.length;
  schemeExtractBtn.disabled = on || !schemeNameSelect.value;
  if (msg) schemeStatusEl.textContent = msg;
}

const SCHEME_FIELD_LABELS = [
  ["fund_house",            "Fund House"],
  ["scheme_name",           "Scheme Name"],
  ["year",                  "Year"],
  ["category",              "Category"],
  ["short_category",        "Short Category"],
  ["mgmt_fees",             "Management Fees (₹ Lakhs)"],
  ["gst",                   "GST (₹ Lakhs)"],
  ["rnt",                   "R&T Fees (₹ Lakhs)"],
  ["custodial",             "Custodial Fees (₹ Lakhs)"],
  ["trustee_fee",           "Trustee Fee (₹ Lakhs)"],
  ["brokerage",             "Brokerage (₹ Lakhs)"],
  ["marketing_exp",         "Marketing Expenses (₹ Lakhs)"],
  ["audit_fees_scheme",     "Audit Fees (₹ Lakhs)"],
  ["iap",                   "IAP (₹ Lakhs)"],
  ["transaction_cost",      "Transaction Cost (₹ Lakhs)"],
  ["other_exp",             "Other Expenses (₹ Lakhs)"],
  ["less_recovered_from_amc","Less: Recovered from AMC (₹ Lakhs)"],
  ["total_exp_scheme",      "Total Expenses (₹ Lakhs)"],
  ["cl_aum",                "Closing AUM (₹ Crores)"],
  ["aaum_scheme",           "AAUM (₹ Crores)"],
  ["ter_regular",           "TER% - Regular"],
  ["ter_direct",            "TER% - Direct"],
  ["man_fee_pct_regular",   "Man Fee% - Regular"],
  ["man_fee_pct_direct",    "Man Fee% - Direct"],
  ["reg_return",            "Regular Return (%)"],
  ["dir_return",            "Direct Return (%)"],
];

function renderSchemeResults(result) {
  const meta = result._meta || {};

  document.getElementById("scheme-meta-name").textContent =
    result.scheme_name ? `Scheme: ${result.scheme_name}` : "";
  document.getElementById("scheme-meta-year").textContent =
    result.year ? `Year: ${result.year}` : "";
  document.getElementById("scheme-meta-category").textContent =
    result.short_category ? `Category: ${result.short_category}` : "";
  document.getElementById("scheme-meta-confidence").textContent =
    meta.extraction_confidence ? `Confidence: ${meta.extraction_confidence}` : "";

  const tbody = document.querySelector("#scheme-detail-table tbody");
  tbody.innerHTML = "";

  SCHEME_FIELD_LABELS.forEach(([key, label]) => {
    const tr = document.createElement("tr");
    const val = result[key] ?? "-";
    tr.innerHTML = `<td>${label}</td><td>${val}</td>`;
    tbody.appendChild(tr);
  });
}
