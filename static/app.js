/* InvoiceIQ front end - vanilla JS, no build step. */
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt$ = n => n == null || isNaN(n) ? "-" : (n < 0 ? "-$" : "$") + Math.abs(Number(n)).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const pct = (n, d = 1) => n == null ? "-" : (n > 0 ? "+" : "") + Number(n).toFixed(d) + "%";
const api = async (url, opts) => {
  const r = await fetch(url, opts);
  if (!r.ok) { let m; try { m = (await r.json()).detail; } catch (e) {} throw new Error(m || r.statusText); }
  return r.json();
};
const jpost = (url, body) => api(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body || {}) });

const STATUS = {
  APPROVED: { label: "Approved", stamp: "Approved", outcome: "pass" },
  REVIEW: { label: "Needs review", stamp: "Review", outcome: "warn" },
  HOLD: { label: "On hold", stamp: "On hold", outcome: "block" },
  REJECTED: { label: "Rejected", stamp: "Rejected", outcome: "reject" },
  INFO_NEEDED: { label: "Info needed", stamp: "Info needed", outcome: "missing" },
};
const OUT_COLOR = { pass: "var(--green)", info: "var(--blue)", warn: "var(--amber)", missing: "var(--violet)", block: "var(--orange)", reject: "var(--red)" };
const ICON = { pass: "✓", info: "i", warn: "!", missing: "?", block: "×", reject: "×" };
const state = { app: null, samples: [], runId: null, run: null, timers: {}, stamped: new Set(), filter: "all" };

function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.add("show"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 2600); }
const tag = s => { const st = STATUS[s] || { label: s }; return `<span class="tag c-${String(s).toLowerCase()}">${esc(st.label)}</span>`; };
const stopTimers = () => { Object.values(state.timers).forEach(t => { clearTimeout(t); clearInterval(t); }); state.timers = {}; };

/* ---------------------------------------------------------------- shell */
async function init() {
  state.app = await api("/api/state");
  state.samples = await api("/api/samples");
  const c = state.app.capabilities;
  $("#caps").innerHTML =
    `<span class="${c.llm_provider ? "" : "off"}" title="Extractor in use">Extractor: ${c.llm_provider ? esc(c.llm_model) : "rules parser (offline)"}</span>` +
    `<span class="${c.ocr ? "" : "off"}" title="Scanned-document support">OCR: ${c.ocr ? "ready" : "unavailable"}</span>`;
  $("#drawer-close").onclick = () => closeDrawer();
  window.addEventListener("hashchange", route);
  refreshStats();
  setInterval(refreshStats, 4000);
  route();
}
async function refreshStats() {
  try {
    const s = await api("/api/stats");
    const b = $("#nav-attn");
    b.hidden = !s.needs_attention; b.textContent = s.needs_attention;
    state.stats = s;
  } catch (e) {}
}
function route() {
  stopTimers();
  const h = location.hash || "#/process";
  document.querySelectorAll("[data-nav]").forEach(a => a.classList.toggle("on", h.startsWith("#/" + a.dataset.nav) || (a.dataset.nav === "process" && h.startsWith("#/run/"))));
  closeDrawer();
  const m = h.match(/^#\/run\/(\d+)/);
  if (m) { state.runId = +m[1]; state.run = null; renderProcess(); loadRun(); }
  else if (h.startsWith("#/runs")) renderRuns();
  else if (h.startsWith("#/data")) renderData();
  else { state.runId = null; state.run = null; renderProcess(); }
  window.scrollTo(0, 0);
}
function openDrawer(title, html) { $("#drawer-title").textContent = title; $("#drawer-body").innerHTML = html; $("#drawer").classList.add("open"); }
function closeDrawer() { $("#drawer").classList.remove("open"); $("#drawer-body").innerHTML = ""; }

/* ---------------------------------------------------------------- process view */
function renderProcess() {
  const groups = [["happy", "Happy path"], ["edge", "Edge cases"], ["image", "Photos and scans (JPG / PNG)"], ["extra", "More scenarios"]];
  const rows = groups.map(([k, label]) => {
    const items = state.samples.filter(s => s.kind === k);
    return `<div class="sgroup">${label}</div>` + items.map(s => `
      <div class="sample">
        <h4>${esc(s.title)}</h4>
        <button class="btn ghost go" data-sample="${s.id}">Run</button>
        <p>${esc(s.description)}</p>
        <span class="exp">Expected: ${esc(STATUS[s.expect].label.toLowerCase())} · <a href="${s.url}" target="_blank" rel="noopener">${/\.pdf$/i.test(s.file) ? "view PDF" : "view image"}</a></span>
      </div>`).join("");
  }).join("");
  $("#view").innerHTML = `
  <div class="proc">
    <section class="sheet inbox" aria-label="Inbox">
      <div class="drop" id="drop">
        <strong>Drop an invoice here</strong>
        <p>PDF, PNG or JPG. Text PDFs, scans and phone photos all work.</p>
        <button class="btn" id="pick">Upload invoice</button>
        <input type="file" id="file" accept=".pdf,.png,.jpg,.jpeg" hidden>
      </div>
      <div class="inbox-tools">
        <button class="btn ghost" id="runall" title="Processes all samples in order">Run full demo set</button>
        <button class="btn ghost" id="reset" title="Clears runs and PO balances">Reset demo data</button>
      </div>
      <div class="samples">${rows}
        <div class="sgroup" style="border-top:1px solid var(--rule)">Order matters</div>
        <p class="small muted" style="padding:6px 14px 14px;margin:0">Later invoices depend on earlier ones: PO balances shrink as invoices are approved, and duplicates are only detected against invoices already processed. Run them top to bottom, or use Reset demo data to start clean.</p>
      </div>
    </section>
    <section class="sheet" id="ws" aria-live="polite"></section>
  </div>`;
  const drop = $("#drop"), file = $("#file");
  $("#pick").onclick = () => file.click();
  file.onchange = () => file.files[0] && upload(file.files[0]);
  ["dragover", "dragenter"].forEach(e => drop.addEventListener(e, ev => { ev.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(e => drop.addEventListener(e, ev => { ev.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", ev => ev.dataTransfer.files[0] && upload(ev.dataTransfer.files[0]));
  document.querySelectorAll("[data-sample]").forEach(b => b.onclick = async () => {
    b.disabled = true;
    try { const r = await api(`/api/samples/${b.dataset.sample}/run`, { method: "POST" }); location.hash = "#/run/" + r.id; } catch (e) { toast(e.message); }
    b.disabled = false;
  });
  $("#runall").onclick = async () => { await api("/api/samples/run-all", { method: "POST" }); toast("Processing all samples in order"); location.hash = "#/runs"; };
  $("#reset").onclick = async () => { if (!confirm("Delete all runs and reset PO balances and policy?")) return; await api("/api/demo/reset", { method: "POST" }); state.app = await api("/api/state"); toast("Demo data reset"); location.hash = "#/process"; refreshStats(); };
  renderWorkspace();
}
async function upload(f) {
  const fd = new FormData(); fd.append("file", f);
  try { const r = await api("/api/runs", { method: "POST", body: fd }); location.hash = "#/run/" + r.id; } catch (e) { toast(e.message); }
}
async function loadRun() {
  const id = state.runId;
  try {
    const r = await api("/api/runs/" + id);
    if (id !== state.runId) return;
    state.run = r;
    renderWorkspace();
    if (r.state !== "done" && r.state !== "error") state.timers.run = setTimeout(loadRun, 420);
    else refreshStats();
  } catch (e) { $("#ws") && ($("#ws").innerHTML = `<div class="empty"><h2>Run not found</h2><p>${esc(e.message)}</p></div>`); }
}

function stageInfo(run, key) {
  const evs = (run.events || []).filter(e => e.stage === key);
  const last = s => evs.filter(e => e.status === s).pop();
  const done = last("done"), skipped = last("skipped"), running = last("running");
  const st = done ? "done" : skipped ? "skipped" : running ? "running" : "pending";
  return { st, done, skipped, running, infos: evs.filter(e => e.status === "info"),
           ms: done && running ? Math.round((done.ts - running.ts) * 1000) : null,
           findings: (done && done.data && done.data.findings) || [],
           outcome: (done && done.data && done.data.outcome) || "pass" };
}

function renderWorkspace() {
  const ws = $("#ws"); if (!ws) return;
  const run = state.run;
  if (!run) {
    ws.innerHTML = state.runId ? `<div class="working"><span class="spin"></span>Loading run...</div>` : `
      <div class="empty"><h2>Invoice in, decision out</h2>
      <p>Drop a vendor invoice or run a sample. You will watch each stage execute - reading, extraction, vendor and duplicate checks, PO matching - and get a decision with the reasoning behind it.</p></div>`;
    return;
  }
  const stages = state.app.stages;
  const done = run.state === "done";
  const shown = run.final_status || run.decision;
  const stepper = stages.map(([k, label]) => {
    const si = stageInfo(run, k);
    let st = si.st, outcome = si.outcome;
    if (k === "decide") { st = done ? "done" : "pending"; outcome = done ? STATUS[run.decision].outcome : "pass"; }
    const clickable = st !== "pending" ? " clickable" : "";
    return `<div class="step ${st} ${st === "done" ? outcome : ""}${clickable}" style="--c:${OUT_COLOR[outcome] || "var(--green)"}" data-jump="${k}"><span class="dot"></span>${esc(label.replace("Receive & fingerprint", "Intake").replace("Read document", "Read").replace("Extract fields", "Extract").replace("Verify extraction", "Verify").replace("Validate vendor", "Vendor").replace("Duplicate screening", "Duplicates").replace("Find purchase order", "Find PO").replace("Match against PO", "Match").replace("Policy decision", "Decide"))}</div>`;
  }).join("");

  const walk = stages.filter(([k]) => k !== "decide").map(([k, label]) => stageSection(run, k, label)).join("");
  ws.innerHTML = `
    <div class="runhead">
      <h2>${esc(run.filename)}</h2><span class="muted small num">Run #${run.id}${run.duration_ms ? " · " + (run.duration_ms / 1000).toFixed(1) + " s" : ""}</span>
      <span class="sp"></span>
      <button class="btn ghost" id="viewdoc">View document</button>
      <button class="btn ghost" id="rerun" ${done ? "" : "disabled"} title="Process again with the current policy">Re-run</button>
      <button class="btn ghost" id="exportj" ${done ? "" : "disabled"}>Export JSON</button>
    </div>
    <div class="stepper" role="list">${stepper}</div>
    ${done ? decisionPanel(run, shown) : `<div class="working"><span class="spin"></span><span>${esc(currentMsg(run))}</span></div>`}
    <div class="walk">${walk}</div>
    ${done ? tools(run) : ""}`;

  $("#viewdoc").onclick = () => openDrawer(run.filename, /^image\//.test(run.mime) ? `<img alt="Invoice" src="${run.file_url}">` : `<iframe title="Invoice" src="${run.file_url}"></iframe>`);
  $("#rerun").onclick = async () => { await api(`/api/runs/${run.id}/reprocess`, { method: "POST" }); state.stamped.delete(run.id + ":" + shown); state.run = null; loadRun(); };
  $("#exportj").onclick = () => { const b = new Blob([JSON.stringify(run, null, 2)], { type: "application/json" }); const a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = `invoice-run-${run.id}.json`; a.click(); };
  ws.querySelectorAll("[data-jump]").forEach(el => el.onclick = () => { const t = document.getElementById("st-" + el.dataset.jump); if (t) t.scrollIntoView({ behavior: "smooth", block: "start" }); });
  const ap = $("#act-approve"), rj = $("#act-reject"), ro = $("#act-reopen");
  const act = async a => { await jpost(`/api/runs/${run.id}/action`, { action: a, note: ($("#act-note") || {}).value || "" }); toast(a === "approve" ? "Approved" : a === "reject" ? "Rejected" : "Reviewer decision cleared"); refreshStats(); loadRun(); };
  if (ap) ap.onclick = () => act("approve");
  if (rj) rj.onclick = () => act("reject");
  if (ro) ro.onclick = () => act("reopen");
}
function currentMsg(run) {
  const ev = (run.events || []).filter(e => e.status === "running").pop();
  const lab = ev && Object.fromEntries(state.app.stages)[ev.stage];
  return ev ? `${lab}: ${ev.message || "working..."}` : "Queued...";
}

function decisionPanel(run, shown) {
  const key = run.id + ":" + shown;
  const land = state.stamped.has(key) ? "" : " land";
  state.stamped.add(key);
  const needsHuman = run.decision !== "APPROVED";
  const note = run.resolution_note ? ` - "${esc(run.resolution_note)}"` : "";
  return `
  <div class="decision">
    <div class="stampbox"><div class="stamp c-${shown.toLowerCase()}${land}">${esc(STATUS[shown].stamp)}${run.final_status ? "<small>by reviewer</small>" : ""}</div></div>
    <div>
      <p class="sum">${run.final_status ? `Reviewer ${run.final_status === "APPROVED" ? "approved" : "rejected"} this invoice${note}. ` : ""}${esc(run.summary)}</p>
      ${run.recommended_action && needsHuman ? `<div class="action"><b>Recommended action</b><br>${esc(run.recommended_action)}</div>` : ""}
      ${needsHuman ? (run.final_status ? `<div class="resolve"><button class="link" id="act-reopen">Clear reviewer decision</button></div>` : `
        <div class="resolve"><input id="act-note" type="text" placeholder="Reviewer note (optional)" aria-label="Reviewer note">
        <button class="btn good" id="act-approve">Approve</button><button class="btn bad" id="act-reject">Reject</button></div>`) : ""}
    </div>
  </div>`;
}

function stageSection(run, key, label) {
  const si = stageInfo(run, key);
  const hdrIcon = si.st === "running" ? `<span class="spin"></span>` : si.st === "done" ? `<span class="ico s-${si.outcome}" style="width:16px;height:16px;font-size:10px;margin:0">${ICON[si.outcome]}</span>` : "";
  const msg = si.st === "done" ? si.done.message : si.st === "skipped" ? si.skipped.message : si.st === "running" ? (si.running.message || "working...") : "Waiting";
  let extra = "";
  if (si.st === "done") {
    const d = si.done.data || {};
    if (key === "read" && d.preview) extra = `<details><summary class="small muted" style="cursor:pointer">Text read from the document</summary><pre class="tape" style="margin:6px 0 0;white-space:pre-wrap">${esc(d.preview)}</pre></details>`;
    if (key === "extract") extra = extractionTables(run, d.extraction);
    if (key === "po" && d.candidates && d.candidates.length) extra = candTable(d.candidates);
    if (key === "match" && d.po_match) extra = matchTable(d.po_match);
  }
  return `<div class="stage ${si.st}" id="st-${key}">
    <div class="stage-h">${hdrIcon}<h3>${esc(label)}</h3><span class="t num">${si.ms != null ? si.ms + " ms" : ""}</span></div>
    <div class="stage-m">${esc(msg)}</div>
    ${si.infos.map(e => `<div class="logline">${esc(e.message)}</div>`).join("")}
    ${si.findings.length ? `<ul class="finds">${si.findings.map(findingLi).join("")}</ul>` : ""}
    ${extra}
  </div>`;
}
const findingLi = f => `<li class="find s-${f.sev}"><span class="ico">${ICON[f.sev]}</span><div><b>${esc(f.title)}</b>${f.detail ? `<div class="d">${esc(f.detail)}</div>` : ""}${f.action && f.sev !== "pass" ? `<div class="a">${esc(f.action)}</div>` : ""}</div></li>`;

function extractionTables(run, ex) {
  ex = ex || run.extraction; if (!ex) return "";
  const d = ex.data, c = ex.conf || {}, floor = state.app.policy.min_field_confidence;
  const cb = k => { if (c[k] == null) return `<span class="faint">-</span>`; const v = Math.round(c[k] * 100); return `<span class="cbar ${c[k] < floor ? "low" : ""}"><i style="width:${v}%"></i></span><span class="num small">${v}%</span>`; };
  const row = (lab, val, k) => `<tr><td>${lab}</td><td>${val == null || val === "" ? `<span class="faint">not found</span>` : esc(val)}</td><td>${k ? cb(k) : ""}</td></tr>`;
  return `<div class="scroll-x"><table class="t"><thead><tr><th style="width:150px">Field</th><th>Value</th><th style="width:130px">Confidence</th></tr></thead><tbody>
    ${row("Vendor", d.vendor_name, "vendor_name")}${row("Vendor tax ID", d.vendor_tax_id, "vendor_tax_id")}
    ${row("Invoice number", d.invoice_number, "invoice_number")}${row("Invoice date", d.invoice_date, "invoice_date")}${row("Due date", d.due_date)}
    ${row("PO reference", d.po_reference, "po_reference")}${row("Subtotal", d.subtotal != null ? fmt$(d.subtotal) : null)}
    ${row("Tax", d.tax_amount != null ? fmt$(d.tax_amount) + (d.tax_rate ? ` (${(d.tax_rate * 100).toFixed(1)}%)` : "") : null)}
    ${row("Total", d.total != null ? fmt$(d.total) : null, "total")}${d.prices_include_tax ? row("Pricing", "Line prices include tax") : ""}
  </tbody></table></div>
  <div class="scroll-x"><table class="t"><thead><tr><th>Line item</th><th class="n">Qty</th><th class="n">Unit price</th><th class="n">Amount</th></tr></thead><tbody>
    ${d.lines.length ? d.lines.map(l => `<tr><td>${esc(l.description)}</td><td class="n num">${l.quantity}</td><td class="n num">${fmt$(l.unit_price)}</td><td class="n num">${fmt$(l.amount)}</td></tr>`).join("") : `<tr><td colspan="4" class="faint">No line items found</td></tr>`}
  </tbody></table></div>
  <div class="small faint" style="margin-top:6px">Extractor: ${esc(ex.method)}${(ex.notes || []).length ? " · " + esc(ex.notes.join("; ")) : ""}</div>`;
}
function candTable(c) {
  return `<div class="scroll-x"><table class="t"><thead><tr><th>Candidate PO</th><th>Scope</th><th class="n">Line match</th><th class="n">Amount fit</th><th class="n">Score</th></tr></thead><tbody>
  ${c.map((x, i) => `<tr><td><b>${esc(x.po_number)}</b>${i === 0 ? " (best)" : ""}</td><td>${esc(x.description)}</td><td class="n num">${(x.line_sim * 100).toFixed(0)}%</td><td class="n num">${(x.amount_fit * 100).toFixed(0)}%</td><td class="n num">${x.score.toFixed(2)}</td></tr>`).join("")}</tbody></table></div>`;
}
function balBar(b, color) {
  const max = Math.max(b.po_total, b.projected) || 1, w = x => (Math.max(0, x) / max * 100).toFixed(2) + "%";
  const within = Math.max(0, Math.min(b.projected, b.po_total) - b.committed_before), over = Math.max(0, b.projected - Math.max(b.po_total, b.committed_before));
  return `<div class="bal"><div class="bal-track">
    <div class="bal-seg" style="left:0;width:${w(b.committed_before)};background:#6d7e93"></div>
    <div class="bal-seg" style="left:${w(b.committed_before)};width:${w(within)};background:${color}"></div>
    ${over ? `<div class="bal-seg hatch" style="left:${w(Math.max(b.po_total, b.committed_before))};width:${w(over)}"></div>` : ""}
    <div class="bal-po" style="left:${w(b.po_total)}" title="PO value"></div></div>
    <div class="bal-cap"><span><i style="background:#6d7e93"></i>Already approved ${fmt$(b.committed_before)}</span><span><i style="background:${color}"></i>This invoice ${fmt$(b.this_invoice)}</span>
    ${over ? `<span><i class="hatch"></i>Over PO ${fmt$(over)}</span>` : ""}<span>PO value ${fmt$(b.po_total)}</span></div></div>`;
}
function matchTable(m) {
  const colors = { ok: "var(--green)", warn: "var(--amber)", block: "var(--orange)" };
  const over = m.balance.overrun > 0.005;
  const head = `<div class="small muted" style="margin-top:6px"><b>${esc(m.po_number)}</b> - ${esc(m.po_description)} · matched ${esc(m.method)} · ${esc(m.mode)}</div>`;
  const rows = m.rows.map(r => `<tr><td>${esc(r.invoice_line)}</td><td>${r.po_line ? esc(r.po_line) : `<span class="faint">not on PO</span>`}</td>
    <td class="n num">${r.qty}${r.po_remaining_qty != null ? ` / ${r.po_remaining_qty} left` : ""}</td>
    <td class="n num">${fmt$(r.unit)}${r.po_unit != null ? ` vs ${fmt$(r.po_unit)}` : ""}</td>
    <td class="n num">${r.price_var_pct != null ? pct(r.price_var_pct, 2) : "-"}</td>
    <td><span class="tag" style="color:${colors[r.status] || "var(--ink2)"}">${r.status === "ok" ? "ok" : r.status === "warn" ? "check" : "stop"}</span></td></tr>`).join("");
  return head + `<div class="scroll-x"><table class="t"><thead><tr><th>Invoice line</th><th>PO line</th><th class="n">Qty billed</th><th class="n">Unit (net)</th><th class="n">Price Δ</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
    + balBar(m.balance, over ? "var(--orange)" : "var(--blue)");
}

function tools(run) {
  const em = run.email_draft;
  const emailHtml = em ? `<details class="fold" open><summary>Drafted message (${em.audience === "vendor" ? "to the vendor" : "internal"})</summary><div class="body"><div class="email"><div class="hd">To: ${esc(em.to)}<br>Subject: ${esc(em.subject)}</div>${esc(em.body)}</div>
      <p style="margin:8px 0 0"><button class="btn ghost" id="copyem">Copy message</button></p></div></details>` : "";
  const tape = (run.events || []).filter(e => e.status !== "queued").map(e => `<div><span class="ts">${new Date(e.ts * 1000).toISOString().slice(11, 23)}</span> ${esc(e.stage.padEnd(9))} ${esc(e.status.padEnd(7))} ${esc(e.message || "")}</div>`).join("");
  setTimeout(() => { const b = $("#copyem"); if (b) b.onclick = () => { navigator.clipboard && navigator.clipboard.writeText(`To: ${em.to}\nSubject: ${em.subject}\n\n${em.body}`); toast("Message copied"); }; }, 0);
  return emailHtml + `<details class="fold"><summary>Audit log</summary><div class="body"><div class="tape">${tape}</div></div></details>`;
}

/* ---------------------------------------------------------------- runs dashboard */
async function renderRuns() {
  $("#view").innerHTML = `<h1>Runs</h1><p class="muted" style="margin:4px 0 0">Every invoice the process has handled, newest first.</p>
    <div class="sheet kpis" id="kpis"></div>
    <div class="bar-row"><label class="small muted" for="flt">Show</label>
      <select id="flt"><option value="all">All runs</option><option value="attn">Needs attention</option>${Object.entries(STATUS).map(([k, v]) => `<option value="${k}">${v.label}</option>`).join("")}</select>
      <span class="sp"></span><button class="btn ghost" id="runall2">Run full demo set</button></div>
    <div class="sheet scroll-x"><table class="t" style="margin:0"><thead><tr><th class="n">#</th><th>File</th><th>Vendor</th><th>Invoice</th><th>PO</th><th class="n">Total</th><th>Status</th><th class="n">Time</th></tr></thead><tbody id="runs"></tbody></table></div>`;
  $("#flt").value = state.filter;
  $("#flt").onchange = e => { state.filter = e.target.value; paintRuns(); };
  $("#runall2").onclick = async () => { await api("/api/samples/run-all", { method: "POST" }); toast("Processing all samples in order"); };
  const tick = async () => {
    try { state.runs = await api("/api/runs"); state.stats = await api("/api/stats"); paintRuns(); } catch (e) {}
    state.timers.runs = setTimeout(tick, 1400);
  };
  tick();
}
function paintRuns() {
  const s = state.stats, rows = state.runs || [];
  if (!$("#kpis")) return;
  $("#kpis").innerHTML = `
    <div class="kpi"><b>${s.touchless_rate}%</b><span>Touchless rate</span><em>${s.auto_approved} of ${s.total} approved with no human</em></div>
    <div class="kpi"><b>${s.needs_attention}</b><span>Waiting for a person</span><em>review, hold or info needed</em></div>
    <div class="kpi"><b>${fmt$(s.approved_value)}</b><span>Approved for payment</span><em>auto + reviewer approved</em></div>
    <div class="kpi"><b>${fmt$(s.held_value)}</b><span>Held back from payment</span><em>hold, rejected, info needed</em></div>
    <div class="kpi"><b>${s.avg_seconds}s</b><span>Average processing time</span><em>${s.running ? s.running + " running now" : "per invoice"}</em></div>`;
  const f = state.filter;
  const list = rows.filter(r => f === "all" || (f === "attn" ? (["REVIEW", "HOLD", "INFO_NEEDED"].includes(r.decision) && !r.final_status) : (r.status === f)));
  $("#runs").innerHTML = list.length ? list.map(r => `<tr class="clickable" tabindex="0" data-id="${r.id}">
    <td class="n num">${r.id}</td><td>${esc(r.filename)}</td><td>${esc(r.vendor_name || "-")}</td><td>${esc(r.invoice_number || "-")}</td>
    <td>${esc(r.po_number || "-")}</td><td class="n num">${fmt$(r.total)}</td>
    <td>${r.state === "done" ? tag(r.status) + (r.resolved_by ? ' <span class="small faint">by reviewer</span>' : "") : `<span class="small muted"><span class="spin" style="display:inline-block;width:11px;height:11px;vertical-align:-2px;margin-right:6px"></span>${r.state}</span>`}</td>
    <td class="n num">${r.duration_ms ? (r.duration_ms / 1000).toFixed(1) + "s" : ""}</td></tr>`).join("")
    : `<tr><td colspan="8" style="padding:30px;text-align:center" class="muted">No runs yet. Go to Process and run an invoice, or use Run full demo set.</td></tr>`;
  document.querySelectorAll("#runs tr[data-id]").forEach(tr => { tr.onclick = () => location.hash = "#/run/" + tr.dataset.id; tr.onkeydown = e => e.key === "Enter" && tr.click(); });
}

/* ---------------------------------------------------------------- procurement + policy */
async function renderData() {
  state.app = await api("/api/state");
  const a = state.app, P = a.policy;
  const pos = a.pos.map(p => {
    const v = a.vendors.find(v => v.id === p.vendor_id) || {};
    const b = { po_total: p.net_total, committed_before: p.committed, this_invoice: 0, projected: p.committed };
    return `<div class="po"><div class="po-h"><b>${esc(p.po_number)}</b><span>${esc(v.name || "")}</span><span class="muted small">${esc(p.description)} · ${p.currency} · tax ${(p.tax_rate * 100).toFixed(0)}%</span></div>
      ${balBar(b, "var(--blue)")}
      <table class="t"><thead><tr><th>Line</th><th class="n">Ordered</th><th class="n">Billed</th><th class="n">Left</th><th class="n">Unit price</th></tr></thead><tbody>
      ${p.lines.map(l => `<tr><td>${esc(l.desc)}</td><td class="n num">${l.qty}</td><td class="n num">${l.invoiced_qty}</td><td class="n num">${l.remaining_qty}</td><td class="n num">${fmt$(l.unit_price)}</td></tr>`).join("")}</tbody></table></div>`;
  }).join("");
  const pol = Object.entries(a.policy_labels).map(([k, [lab, hint]]) => `<div class="pol"><div><label for="p-${k}">${esc(lab)}</label><small>${esc(hint)}</small></div><input id="p-${k}" data-k="${k}" type="number" step="any" value="${P[k]}"></div>`).join("");
  $("#view").innerHTML = `<h1>Procurement and policy</h1><p class="muted" style="margin:4px 0 16px">The stand-in for the company's ERP, and the rules the process applies. Change a rule, then re-run any invoice to see the decision change.</p>
  <div class="two"><div>
    <section class="sheet" style="margin-bottom:20px"><div class="pad" style="padding-bottom:6px"><h2>Approved vendors</h2></div><div class="scroll-x"><table class="t" style="margin:0"><thead><tr><th>ID</th><th>Name</th><th>Tax ID</th><th>Terms</th><th class="n">Tax rate</th></tr></thead><tbody>
      ${a.vendors.map(v => `<tr><td>${esc(v.id)}</td><td>${esc(v.name)}</td><td>${esc(v.tax_id)}</td><td>${esc(v.payment_terms)}</td><td class="n num">${(v.expected_tax_rate * 100).toFixed(0)}%</td></tr>`).join("")}</tbody></table></div></section>
    <section class="sheet"><div class="pad" style="padding-bottom:6px"><h2>Purchase orders and balances</h2><p class="small muted" style="margin:2px 0 0">Balances move only when an invoice is approved.</p></div>${pos}</section>
  </div><section class="sheet pad"><h2>Approval policy</h2><p class="small muted" style="margin:2px 0 8px">Applies to the next run.</p>${pol}
    <div style="display:flex;gap:8px;margin-top:14px"><button class="btn" id="savepol">Save policy</button><button class="btn ghost" id="defpol">Restore defaults</button></div></section></div>`;
  $("#savepol").onclick = async () => { const body = {}; document.querySelectorAll("[data-k]").forEach(i => body[i.dataset.k] = i.value); try { await api("/api/policy", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }); toast("Policy saved"); } catch (e) { toast(e.message); } };
  $("#defpol").onclick = async () => { await api("/api/policy/reset", { method: "POST" }); toast("Defaults restored"); renderData(); };
}

init();
