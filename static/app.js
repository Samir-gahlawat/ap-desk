/* AP Desk front end. Plain JavaScript, no libraries, no network calls except to this server.
   Everything that comes from a PDF is untrusted: it is only ever inserted as text, never as HTML. */
"use strict";

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------
const $ = (sel, el = document) => el.querySelector(sel);

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (["value", "checked", "disabled", "selected"].includes(k)) el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  let body = null;
  try { body = await r.json(); } catch (_) { /* not json */ }
  if (!r.ok) throw new Error((body && body.error) || `Request failed (${r.status})`);
  return body;
}

const SYM = { USD: "$", EUR: "€", GBP: "£", INR: "₹" };
function money(n, cur) {
  if (n == null || Number.isNaN(n)) return "-";
  const s = Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const sym = SYM[cur] || (cur ? cur + " " : "");
  return (n < 0 ? "-" : "") + sym + s;
}
const pct = (x, d = 0) => (x == null ? "-" : (x * 100).toFixed(d) + "%");
function when(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  const today = new Date();
  const t = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  return d.toDateString() === today.toDateString() ? t : d.toLocaleDateString([], { day: "numeric", month: "short" }) + " " + t;
}
function dur(ms) { return ms == null ? "-" : ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(1) + " s"; }

function toast(msg) {
  const t = h("div", { class: "toast", role: "status" }, msg);
  document.body.append(t);
  setTimeout(() => t.remove(), 4200);
}

const DEC = {
  APPROVED: { label: "Approved", glyph: "✓" },
  NEEDS_REVIEW: { label: "Needs review", glyph: "!" },
  REJECTED: { label: "Rejected", glyph: "✕" },
  RUNNING: { label: "Running", glyph: "…" },
  QUEUED: { label: "Queued", glyph: "…" },
};
function mark(decision) {
  const d = DEC[decision] || DEC.RUNNING;
  return h("span", { class: `mark ${decision}` }, h("span", { class: "g", "aria-hidden": "true" }, d.glyph), d.label);
}

// tooltips for chart marks
const tip = $("#tip");
document.addEventListener("mouseover", (e) => {
  const t = e.target.closest("[data-tip]");
  if (!t) return;
  tip.textContent = t.getAttribute("data-tip");
  tip.hidden = false;
});
document.addEventListener("mousemove", (e) => {
  if (tip.hidden) return;
  tip.style.left = Math.min(e.clientX + 14, window.innerWidth - 300) + "px";
  tip.style.top = e.clientY + 16 + "px";
});
document.addEventListener("mouseout", (e) => { if (e.target.closest("[data-tip]")) tip.hidden = true; });

// ---------------------------------------------------------------------------
// global controls
// ---------------------------------------------------------------------------
const paceBox = $("#pace");
paceBox.checked = localStorage.getItem("apdesk.pace") !== "0";
paceBox.addEventListener("change", () => localStorage.setItem("apdesk.pace", paceBox.checked ? "1" : "0"));
const pace = () => (paceBox.checked ? 1 : 0);

let CONFIG = {};
api("/api/config").then((c) => {
  CONFIG = c;
  const ocr = $("#badge-ocr"), ai = $("#badge-ai");
  ocr.textContent = c.ocr_available ? "OCR ready" : "OCR missing";
  ocr.classList.toggle("on", !!c.ocr_available);
  ai.textContent = c.ai_assist ? "AI assist on" : "AI assist off";
  ai.classList.toggle("on", !!c.ai_assist);
}).catch(() => {});

const resetBtn = $("#reset");
let resetTimer = null;
resetBtn.addEventListener("click", async () => {
  if (!resetBtn.classList.contains("armed")) {
    resetBtn.classList.add("armed");
    resetBtn.textContent = "Click again to clear all runs";
    resetTimer = setTimeout(() => { resetBtn.classList.remove("armed"); resetBtn.textContent = "Reset demo data"; }, 4000);
    return;
  }
  clearTimeout(resetTimer);
  resetBtn.classList.remove("armed");
  resetBtn.textContent = "Reset demo data";
  try {
    await api("/api/reset", { method: "POST" });
    toast("Run history cleared. PO balances are back to their starting values.");
    if (location.hash.startsWith("#/run/")) location.hash = "#/";
    else route();
  } catch (e) { toast(e.message); }
});

// ---------------------------------------------------------------------------
// router
// ---------------------------------------------------------------------------
let cleanup = () => {};
function route() {
  cleanup(); cleanup = () => {};
  const hash = location.hash || "#/";
  const view = $("#view");
  document.querySelectorAll(".nav a").forEach((a) => a.removeAttribute("aria-current"));
  let m;
  if ((m = hash.match(/^#\/run\/(\d+)/))) { viewRun(view, +m[1]); }
  else if (hash.startsWith("#/dashboard")) { setNav("dashboard"); viewDashboard(view); }
  else if (hash.startsWith("#/data")) { setNav("data"); viewData(view); }
  else { setNav("process"); viewProcess(view); }
}
function setNav(name) { const a = $(`.nav a[data-nav="${name}"]`); if (a) a.setAttribute("aria-current", "page"); }
window.addEventListener("hashchange", route);

// ---------------------------------------------------------------------------
// view: process
// ---------------------------------------------------------------------------
async function startUpload(file) {
  if (!file) return;
  if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") { toast("Choose a PDF file."); return; }
  const fd = new FormData();
  fd.append("file", file);
  fd.append("pace", String(pace()));
  try {
    const { run_id } = await api("/api/runs", { method: "POST", body: fd });
    location.hash = `#/run/${run_id}`;
  } catch (e) { toast(e.message); }
}
async function startSample(name) {
  try {
    const { run_id } = await api("/api/runs/sample", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file: name, pace: pace() }),
    });
    location.hash = `#/run/${run_id}`;
  } catch (e) { toast(e.message); }
}

const STAGE_TITLES = [["receive", "Receive file"], ["read", "Read document"], ["extract", "Extract fields"], ["validate", "Validate invoice"],
  ["vendor", "Identify vendor"], ["duplicates", "Duplicate check"], ["po", "Match purchase order"], ["decide", "Decide"]];

async function viewProcess(root) {
  const input = h("input", { type: "file", accept: "application/pdf,.pdf", hidden: true, id: "file-in" });
  input.addEventListener("change", () => startUpload(input.files[0]));
  const drop = h("div", { class: "drop", tabindex: "0", role: "button", "aria-label": "Choose an invoice PDF to process" },
    h("strong", null, "Drop an invoice PDF here"),
    h("span", { class: "muted" }, "or click to choose a file. Text PDFs and scanned images both work."));
  drop.addEventListener("click", () => input.click());
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => startUpload(e.dataTransfer.files[0]));

  const bench = h("div", { class: "card", id: "bench" }, h("div", { class: "card-pad muted" }, "Loading sample invoices..."));
  root.replaceChildren(
    h("div", { class: "page-head" },
      h("div", null,
        h("h1", null, "Process an invoice"),
        h("p", { class: "lede" }, "Upload a vendor invoice. The process reads it, checks it, matches it to a purchase order, and returns a decision with its reasons. Every stage is shown while it runs."))),
    h("div", { class: "bench" },
      h("div", null, drop, input,
        h("ul", { class: "chain", "aria-label": "Stages" }, STAGE_TITLES.map(([, t]) => h("li", null, t)))),
      bench));

  try {
    const samples = await api("/api/samples");
    const groups = [
      ["happy", "Happy path", "A clean invoice that should pass every check."],
      ["edge", "Edge cases", "Run these in the order shown. The split-PO and duplicate cases rely on earlier runs."],
      ["extra", "More rules", "Each one trips a different rule."],
    ];
    bench.replaceChildren(h("div", { class: "card-pad" },
      h("div", { class: "row", style: { justifyContent: "space-between", marginBottom: ".4rem" } },
        h("h2", null, "Test bench"),
        h("span", { class: "muted tiny" }, "Each button runs the real pipeline on a bundled PDF."))),
      ...groups.map(([g, title, note]) => {
        const items = samples.filter((s) => s.group === g);
        if (!items.length) return null;
        return h("div", { class: "sample-group", style: { padding: "0 1.25rem 1rem" } },
          h("h3", null, title, h("span", { class: "muted tiny", style: { fontWeight: 400 } }, note)),
          h("div", { class: "card", style: { background: "var(--surface-2)" } },
            items.map((s) => h("div", { class: "sample" },
              h("div", { class: "t" }, s.title),
              h("div", { class: "d" }, s.watch_for),
              h("button", { class: "btn small", type: "button", "aria-label": `Run: ${s.title}`, onclick: () => startSample(s.file) }, "Run")))));
      }));
  } catch (e) { bench.replaceChildren(h("div", { class: "card-pad" }, e.message)); }
}

// ---------------------------------------------------------------------------
// view: run (live trace + decision)
// ---------------------------------------------------------------------------
function newModel(run) {
  const m = {
    run, order: STAGE_TITLES.map(([s]) => s), titles: Object.fromEntries(STAGE_TITLES), stages: {}, seen: new Set(),
    finished: run.status === "done" || run.status === "error", open: {}, decision: run.decision, landed: false,
  };
  for (const s of m.order) m.stages[s] = { status: "pending", summary: "", logs: [], data: null, duration: null };
  m.apply = (ev) => {
    if (m.seen.has(ev.seq)) return;
    m.seen.add(ev.seq);
    if (ev.type === "run_start") {
      if (ev.data.stages) { m.order = ev.data.stages; m.titles = ev.data.titles || m.titles; }
      for (const s of m.order) if (!m.stages[s]) m.stages[s] = { status: "pending", summary: "", logs: [], data: null, duration: null };
    } else if (ev.type === "stage_start" && m.stages[ev.stage]) {
      m.stages[ev.stage].status = "running";
    } else if (ev.type === "log" && m.stages[ev.stage]) {
      m.stages[ev.stage].logs.push({ msg: ev.msg, level: (ev.data && ev.data.level) || "info" });
    } else if (ev.type === "stage_end" && m.stages[ev.stage]) {
      const st = m.stages[ev.stage];
      st.status = ev.status; st.summary = ev.msg; st.data = ev.data || {}; st.duration = st.data.duration_ms;
    } else if (ev.type === "run_end") {
      m.finished = true; m.decision = ev.data && ev.data.decision;
      if (ev.data && ev.data.result) {          // the result travels with the event: no second request needed
        m.run = Object.assign({}, m.run, { result: ev.data.result, status: "done", decision: ev.data.decision,
          effective_decision: m.run.resolution ? m.run.effective_decision : ev.data.decision });
      }
    }
  };
  return m;
}

const GLYPH = { ok: "✓", warn: "!", fail: "✕", skipped: "–", running: "", pending: "" };
const LOG_GLYPH = { info: "·", ok: "✓", warn: "!", error: "✕" };

function viewRun(root, id) {
  let es = null, closed = false;
  cleanup = () => { closed = true; if (es) es.close(); };
  root.replaceChildren(h("p", { class: "muted" }, "Loading run..."));

  api(`/api/runs/${id}`).then((run) => {
    if (closed) return;
    const model = newModel(run);
    const stagesEl = h("div", { class: "tape", "aria-label": "Stages" });
    const decisionEl = h("div", { class: "card" });
    const headEl = h("div", { class: "run-head" });
    const pdf = h("object", { class: "pdf", data: `/api/runs/${id}/file#view=FitH`, type: "application/pdf", "aria-label": "The invoice PDF" },
      h("p", { class: "card-pad" }, "The PDF cannot be shown in this browser. ", h("a", { href: `/api/runs/${id}/file`, target: "_blank", rel: "noopener" }, "Open it in a new tab.")));
    root.replaceChildren(headEl, h("div", { class: "run-grid" },
      h("div", null, stagesEl),
      h("div", { style: { display: "grid", gap: "1.25rem" } }, decisionEl, pdf)));
    root.focus({ preventScroll: true });

    const update = () => { renderHead(headEl, model); renderStages(stagesEl, model, update); renderDecision(decisionEl, model, update); };

    if (model.finished) {
      (run.events || []).forEach(model.apply);
      model.landed = true;
      update();
    } else {
      update();
      es = new EventSource(`/api/runs/${id}/stream`);
      for (const t of ["run_start", "stage_start", "log", "stage_end", "run_end", "resolved"]) {
        es.addEventListener(t, (e) => { model.apply(JSON.parse(e.data)); update(); });
      }
      es.addEventListener("close", async () => {
        es.close();
        if (!model.run.result) {                // fallback only: normally run_end already carried the result
          for (let i = 0; i < 3 && !model.run.result && !closed; i++) {
            try { model.run = await api(`/api/runs/${id}`, { signal: AbortSignal.timeout(4000) }); } catch (err) { console.warn("refetch retry", err); }
          }
        }
        model.finished = true;
        try { update(); } catch (err) { console.error("render failed", err); }
      });
      es.onerror = () => { /* the browser retries; events are de-duplicated by sequence number */ };
    }
  }).catch((e) => root.replaceChildren(h("div", { class: "card card-pad" }, h("h2", null, "Run not found"), h("p", { class: "muted" }, e.message),
    h("p", null, h("a", { href: "#/" }, "Start a new run")))));
}

function renderHead(el, model) {
  const r = model.run;
  const eff = r.effective_decision || (model.finished ? model.decision : null) || (r.status === "queued" ? "QUEUED" : "RUNNING");
  el.replaceChildren(
    h("span", { class: "muted mono" }, `Run #${r.id}`),
    h("span", { class: "file" }, r.filename),
    mark(model.finished ? (r.resolution ? eff : model.decision || eff) : eff),
    h("span", { class: "muted tiny" }, r.source ? `via ${r.source}` : ""),
    h("a", { class: "btn ghost small", href: "#/", style: { marginLeft: "auto", textDecoration: "none" } }, "Process another"));
}

function renderStages(el, model, update) {
  el.replaceChildren(...model.order.map((name) => {
    const st = model.stages[name];
    const isOpen = model.open[name] !== undefined ? model.open[name] : (st.status === "running" || st.status === "warn" || st.status === "fail");
    const btn = h("button", { class: "stage-btn", type: "button", "aria-expanded": String(isOpen), onclick: () => { model.open[name] = !isOpen; update(); } },
      h("span", { class: `dot ${st.status}`, "aria-hidden": "true" }, GLYPH[st.status]),
      h("span", null,
        h("div", { class: "stage-title" }, model.titles[name] || name, h("span", { class: "sr-only" }, ` (${st.status})`)),
        h("div", { class: "stage-sum" }, st.status === "pending" ? "Waiting" : st.status === "running" ? "Working..." : st.summary)),
      h("span", { class: "stage-time" }, st.duration != null ? dur(st.duration) : ""));
    const stage = h("section", { class: "stage", "aria-label": model.titles[name] || name }, btn);
    if (isOpen && st.status !== "pending") stage.append(h("div", { class: "stage-body" }, stageDetails(name, st), logBlock(st)));
    return stage;
  }));
}

function logBlock(st) {
  if (!st.logs.length) return null;
  return h("details", { class: "fold", open: st.status === "running" || st.status === "warn" || st.status === "fail" || undefined },
    h("summary", null, `Log (${st.logs.length} lines)`),
    h("ul", { class: "log" }, st.logs.map((l) => h("li", { class: l.level }, h("span", { class: "lg", "aria-hidden": "true" }, LOG_GLYPH[l.level] || "·"), h("span", null, l.msg)))));
}

const FIELD_NAMES = { vendor_name: "Vendor (from header)", vendor_tax_id: "Vendor tax ID", invoice_number: "Invoice number", invoice_date: "Invoice date",
  due_date: "Due date", po_reference: "PO reference", currency: "Currency", payment_terms_days: "Payment terms (days)", subtotal: "Subtotal",
  tax_amount: "Tax amount", tax_rate: "Tax rate (%)", total: "Total" };
const MONEY_FIELDS = new Set(["subtotal", "tax_amount", "total"]);

function confBar(c) {
  return h("span", { class: "conf" + (c < 0.7 ? " low" : "") }, h("i", null, h("b", { style: { width: Math.round(c * 100) + "%" } })), pct(c));
}
function table(head, rows, numeric = []) {
  return h("div", { class: "scroll-x" }, h("table", { class: "t" },
    h("thead", null, h("tr", null, head.map((x, i) => h("th", { class: numeric.includes(i) ? "n" : "" }, x)))),
    h("tbody", null, rows.map((r) => h("tr", null, r.map((c, i) => h("td", { class: numeric.includes(i) ? "n" : "" }, c)))))));
}
function kv(pairs) {
  return h("dl", { class: "kv" }, pairs.filter((p) => p && p[1] != null && p[1] !== "").map(([k, v]) => [h("dt", null, k), h("dd", null, v)]));
}
function findingsBlock(d) {
  const f = (d && d.findings) || [];
  if (!f.length) return null;
  return h("div", null, h("div", { class: "sub" }, "Findings in this stage"),
    h("ul", { class: "reasons" }, f.map((x) => reasonItem(x))));
}

function stageDetails(name, st) {
  const d = st.data;
  if (!d) return null;
  const out = [];
  if (name === "receive") {
    out.push(kv([["File", d.filename], ["Size", d.bytes != null ? d.bytes.toLocaleString() + " bytes" : null], ["SHA-256", d.sha256 ? h("span", { class: "mono" }, d.sha256) : null]]));
  } else if (name === "read" && d.pages) {
    out.push(table(["Page", "Read by", "Characters", "Lines", "Confidence", "Deskew"],
      d.pages.map((p) => [p.page, p.method === "text" ? "Text layer" : "OCR", p.chars, p.lines, pct(p.confidence), p.deskew_degrees != null ? p.deskew_degrees + "°" : "-"]), [0, 2, 3]));
    if (d.lines && d.lines.length) {
      out.push(h("details", { class: "fold" }, h("summary", null, `Text the process read (${d.line_count} lines)`),
        table(["Confidence", "Line"], d.lines.map((l) => [confBar(l.conf), h("span", { class: "mono" }, l.text)]))));
    }
  } else if (name === "extract" && d.fields) {
    const keys = Object.keys(FIELD_NAMES).filter((k) => d.fields[k]);
    out.push(h("div", null, h("div", { class: "sub" }, "Fields found"),
      table(["Field", "Value", "Confidence", "Read how", "Where it came from"],
        keys.map((k) => { const f = d.fields[k];
          return [FIELD_NAMES[k], h("b", null, MONEY_FIELDS.has(k) ? money(f.value) : String(f.value)), confBar(f.confidence),
            f.source === "label" ? "Label" : f.source === "derived" ? "Calculated" : f.source === "llm" ? "AI assist" : "Layout guess",
            h("span", { class: "muted tiny mono" }, f.evidence)]; }))));
    if (d.items && d.items.length) {
      out.push(h("div", null, h("div", { class: "sub" }, `Item rows (${d.items.length})`),
        table(["Description", "Qty", "Unit price", "Amount", "Qty x price"],
          d.items.map((i) => [i.desc, i.qty != null ? i.qty : "-", i.unit_price != null ? money(i.unit_price) : "-", money(i.amount),
            i.qty == null ? "bundled" : i.calc_ok ? "✓" : "✕ does not multiply"]), [1, 2, 3])));
    }
    if (d.rows && d.rows.length) {
      out.push(h("div", null, h("div", { class: "sub" }, "Summary rows"),
        table(["Kind", "Label on invoice", "Amount"], d.rows.map((r) => [r.kind + (r.embedded ? " (included)" : ""), r.label, money(r.amount)]), [2])));
    }
    if (d.ai_assist) out.push(h("p", { class: "muted tiny" }, "AI assist: " + (d.ai_assist.note || d.ai_assist.status)));
  } else if (name === "validate") {
    out.push(kv([["Net amount for PO matching", d.net != null ? money(d.net) : null], ["How it was worked out", d.net_method],
      ["Items add up to", d.items_sum != null ? money(d.items_sum) : null], ["Charges", d.charges ? money(d.charges) : null],
      ["Discounts and credits", d.adjustments ? money(d.adjustments) : null]]));
  } else if (name === "vendor" && d.signals) {
    const sig = Object.entries(d.signals);
    if (sig.length) out.push(table(["Signal", "Points to", "Score", "Why"], sig.map(([k, s]) => [k.replace("_", " "), s.vendor, pct(s.score), s.why])));
    out.push(kv([["Master status", d.status], ["Vendor ID", d.vendor_id]]));
  } else if (name === "duplicates") {
    out.push(kv([["Earlier invoices compared", d.compared], ["Result", d.kind ? d.kind.replace("_", " ") : null]]));
    if (d.best) {
      out.push(h("div", null, h("div", { class: "sub" }, `Closest earlier invoice: ${d.best.invoice_number} (run #${d.best.run_id}), similarity ${d.best.score.toFixed(2)}`),
        table(["Signal", "Points"], Object.entries(d.best.parts).map(([k, v]) => [k, v ? "+" + v.toFixed(2) : "0"]), [1])));
    }
  } else if (name === "po" && d.method) {
    const cur = "";
    out.push(kv([["PO", d.po_number ? `${d.po_number}: ${d.po_description}` : "none"], ["How it was found", d.method === "explicit" ? "PO number on the invoice" : d.method === "inferred" ? `Inferred, confidence ${pct(d.confidence)}` : "Not found"],
      ["PO net amount", d.po_net != null ? money(d.po_net, cur) : null], ["Already billed", d.consumed != null ? money(d.consumed, cur) : null],
      ["Remaining balance", d.remaining != null ? money(d.remaining, cur) : null], ["Invoice net amount", d.invoice_net != null ? money(d.invoice_net, cur) : null],
      ["Difference", d.variance != null ? `${money(d.variance, cur)}${d.variance_pct != null ? ` (${d.variance_pct > 0 ? "+" : ""}${d.variance_pct}%)` : ""}` : null],
      ["Tolerance", d.tolerance_limit != null ? `${money(d.tolerance_limit, cur)} (smaller of ${d.tolerance_pct}% and ${money(d.tolerance_abs, cur)})` : null],
      ["After this invoice", d.remaining_after != null ? money(d.remaining_after, cur) + " left on the PO" : null]]));
    if (d.candidates && d.candidates.length) {
      out.push(h("div", null, h("div", { class: "sub" }, "Candidate POs"),
        table(["PO", "Score", "Amount", "Text", "Date", "Remaining", "Description"],
          d.candidates.map((c) => [c.po_number, pct(c.score), pct(c.amount_score), pct(c.text_score), c.date_score, money(c.remaining), c.description]), [1, 2, 3, 5])));
    }
    if (d.line_checks && d.line_checks.length) {
      out.push(h("div", null, h("div", { class: "sub" }, "Line by line against the PO"),
        table(["Invoice line", "PO line", "Price", "Result"], d.line_checks.map((l) => [l.desc,
          l.po_line ? `${l.po_line.description} (${l.po_line.qty} @ ${money(l.po_line.unit_price)})` : "no match",
          l.price_variance_pct != null ? (l.price_variance_pct > 0 ? "+" : "") + l.price_variance_pct + "%" : "-",
          { ok: "✓ matches", charge: "charge line", price_variance: "✕ price differs", qty_exceeds: "✕ quantity above PO", not_on_po: "✕ not on PO" }[l.status] || l.status]))));
    }
  }
  const fb = (name === "decide") ? null : findingsBlock(d);
  if (fb) out.push(fb);
  return out;
}

function reasonItem(x) {
  const ic = { reject: "✕", review: "!", info: "i" }[x.severity];
  return h("li", { class: `reason ${x.severity}` }, h("span", { class: "ic", "aria-hidden": "true" }, ic),
    h("div", null, h("div", { class: "rt" }, h("span", { class: "sr-only" }, x.severity + ": "), x.title),
      h("div", { class: "rd" }, x.detail), h("div", { class: "code" }, x.code)));
}

function renderDecision(el, model, update) {
  const r = model.run;
  const res = r.result;
  if (!model.finished || !res) {
    el.replaceChildren(h("div", { class: "decision" },
      h("div", { class: "waiting" }, h("span", { class: "pulse" }), h("span", null, model.finished ? "Loading the decision..." : "The decision appears here when the last stage ends.")),
      model.stages.read.data && model.stages.read.status === "fail" ? h("p", { class: "muted" }, model.stages.read.summary) : null));
    el.className = "card";
    return;
  }
  const eff = r.effective_decision || res.decision;
  const blocking = res.reasons.filter((x) => x.severity !== "info");
  const infos = res.reasons.filter((x) => x.severity === "info");
  const cur = (res.invoice && res.invoice.currency) || "";

  const stamp = h("div", { class: `stamp ${eff}` + (model.landed ? "" : " land") }, h("span", { "aria-hidden": "true" }, DEC[eff].glyph), DEC[eff].label);
  model.landed = true;

  const parts = [stamp];
  if (r.resolution) {
    parts.push(h("p", { class: "muted" }, `The engine said "${DEC[res.decision].label}". A person ${r.resolution} it ${when(r.resolved_at)}.` + (r.resolution_note ? ` Note: ${r.resolution_note}` : "")));
  }
  parts.push(h("p", { class: "headline" }, res.headline), h("p", { class: "muted" }, res.summary));
  if (blocking.length) parts.push(h("div", null, h("div", { class: "sub" }, `Why (${blocking.length})`), h("ul", { class: "reasons" }, blocking.map(reasonItem))));
  if (infos.length) parts.push(h("details", { class: "fold", open: res.decision === "APPROVED" || undefined }, h("summary", null, `Notes for the record (${infos.length})`), h("ul", { class: "reasons", style: { marginTop: ".4rem" } }, infos.map(reasonItem))));
  if (res.passed_checks && res.passed_checks.length) parts.push(h("details", { class: "fold" }, h("summary", null, `Checks passed (${res.passed_checks.length})`),
    h("ul", { class: "log", style: { marginTop: ".4rem" } }, res.passed_checks.map((c) => h("li", { class: "ok" }, h("span", { class: "lg" }, "✓"), h("span", null, c))))));
  parts.push(h("div", { class: "box" }, h("h3", null, "Next action"), h("p", null, res.next_action)));
  if (res.payment) {
    const p = res.payment;
    parts.push(h("div", { class: "box" }, h("h3", null, "Payment plan"),
      kv([["Pay", money(p.amount, p.currency)], ["To", `${p.vendor} (${p.vendor_id})`], ["Against", p.po_number], ["Pay by", `${p.pay_by} (terms: net ${p.terms_days})`]])));
  }
  if (res.vendor_message) {
    const vm = res.vendor_message;
    parts.push(h("details", { class: "box fold", open: true }, h("summary", { style: { fontWeight: 650, color: "var(--ink)" } }, "Draft message to the vendor"),
      h("p", { class: "tiny muted", style: { marginTop: ".3rem" } }, "Subject: " + vm.subject), h("p", { class: "pre" }, vm.body),
      h("button", { class: "btn ghost small", type: "button", style: { marginTop: ".5rem" }, onclick: async () => {
        try { await navigator.clipboard.writeText(`Subject: ${vm.subject}\n\n${vm.body}`); toast("Message copied."); } catch (_) { toast("Copy is not allowed here. Select the text instead."); }
      } }, "Copy message")));
  }
  if (res.decision === "NEEDS_REVIEW" && !r.resolution) parts.push(resolvePanel(model, update));
  el.className = "card";
  el.replaceChildren(h("div", { class: "decision" }, parts));
}

function resolvePanel(model, update) {
  const r = model.run, res = r.result;
  const note = h("textarea", { placeholder: "Optional note for the audit trail", "aria-label": "Note" });
  const sel = h("select", { "aria-label": "PO for this invoice" }, h("option", { value: "" }, "Choose a PO..."));
  const needsPo = !(res.invoice && res.invoice.po_number);
  if (needsPo) {
    api("/api/pos").then((pos) => {
      const vid = res.invoice && res.invoice.vendor_id;
      pos.filter((p) => !vid || p.vendor_id === vid).filter((p) => p.status === "open")
        .forEach((p) => sel.append(h("option", { value: p.po_number }, `${p.po_number} - ${p.description} (remaining ${money(p.remaining, p.currency)})`)));
    }).catch(() => {});
  }
  const act = async (action) => {
    try {
      await api(`/api/runs/${r.id}/resolve`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, note: note.value, po_number: needsPo ? sel.value : undefined }) });
      model.run = await api(`/api/runs/${r.id}`);
      (model.run.events || []).forEach(model.apply);
      toast(action === "approve" ? "Invoice approved by a person." : "Invoice rejected by a person.");
      update();
    } catch (e) { toast(e.message); }
  };
  return h("div", { class: "box" }, h("h3", null, "Your decision"),
    h("p", { class: "muted tiny", style: { marginBottom: ".5rem" } }, "A person can approve or reject an invoice that needs review. The choice is saved in the history and counts toward the PO balance."),
    needsPo ? h("div", { style: { marginBottom: ".5rem" } }, sel) : null, note,
    h("div", { class: "row", style: { marginTop: ".5rem" } },
      h("button", { class: "btn good", type: "button", onclick: () => act("approve") }, "Approve invoice"),
      h("button", { class: "btn bad", type: "button", onclick: () => act("reject") }, "Reject invoice")));
}

// ---------------------------------------------------------------------------
// view: dashboard
// ---------------------------------------------------------------------------
const dashState = { decision: "", q: "" };
function viewDashboard(root) {
  let timer = null, closed = false;
  cleanup = () => { closed = true; clearInterval(timer); };
  const tiles = h("div", { class: "tiles" });
  const charts = h("div", { class: "charts" });
  const tableCard = h("div", { class: "card" });
  root.replaceChildren(
    h("div", { class: "page-head" }, h("div", null, h("h1", null, "Dashboard"),
      h("p", { class: "lede" }, "Every run, its decision, and its outcome. Select a row to replay its full trace.")),
      h("a", { class: "btn", href: "#/", style: { textDecoration: "none" } }, "Process an invoice")),
    tiles, charts, tableCard);

  async function load() {
    try {
      const [stats, runs] = await Promise.all([api("/api/stats"), api("/api/runs")]);
      if (closed) return;
      renderTiles(tiles, stats); renderCharts(charts, stats); renderTable(tableCard, runs, load);
    } catch (e) { tableCard.replaceChildren(h("div", { class: "empty" }, e.message)); }
  }
  load();
  timer = setInterval(() => { if (!document.hidden && !$("#dash-q:focus")) load(); }, 3000);
}

function renderTiles(el, s) {
  const tile = (k, v, sub, glyph) => h("div", { class: "card tile" }, h("div", { class: "k" }, glyph ? h("span", { "aria-hidden": "true" }, glyph) : null, k),
    h("div", { class: "v" }, v), h("div", { class: "s" }, sub));
  const bd = s.by_decision, am = s.amount_by_decision;
  el.replaceChildren(
    tile("Invoices processed", String(s.total), s.running ? `${s.running} running now` : "none running"),
    tile("Approved", String(bd.APPROVED), money(am.APPROVED, "USD") + " ready to pay", "✓"),
    tile("Needs review", String(bd.NEEDS_REVIEW), s.awaiting_review ? `${s.awaiting_review} waiting for a person` : "none waiting", "!"),
    tile("Rejected", String(bd.REJECTED), money(am.REJECTED, "USD") + " blocked", "✕"),
    tile("Approved without a person", s.straight_through_rate == null ? "-" : Math.round(s.straight_through_rate * 100) + "%", "of all runs"),
    tile("Time per invoice", s.avg_duration_ms == null ? "-" : dur(s.avg_duration_ms), "average, without demo pacing"));
}

function renderCharts(el, s) {
  const total = s.total || 0;
  const bd = s.by_decision;
  const split = h("div", { class: "split", role: "img", "aria-label": `Decisions: ${bd.APPROVED} approved, ${bd.NEEDS_REVIEW} need review, ${bd.REJECTED} rejected` },
    total ? ["APPROVED", "NEEDS_REVIEW", "REJECTED"].filter((k) => bd[k]).map((k) =>
      h("span", { class: k, style: { flex: String(bd[k]) }, "data-tip": `${DEC[k].label}: ${bd[k]} of ${total} (${Math.round(bd[k] / total * 100)}%)` })) : h("span", { style: { flex: 1, background: "var(--line)" } }));
  const legend = h("div", { class: "legend" }, ["APPROVED", "NEEDS_REVIEW", "REJECTED"].map((k) =>
    h("span", null, h("i", { style: { background: `var(--${k === "APPROVED" ? "good" : k === "NEEDS_REVIEW" ? "warn" : "bad"})` } }), `${DEC[k].label} ${bd[k]}`)));
  const max = Math.max(1, ...s.top_rules.map((r) => r.count));
  const bars = s.top_rules.length ? s.top_rules.map((r) => h("div", { class: "bar", "data-tip": `${r.code}: raised on ${r.count} invoice(s)` },
    h("span", { class: "lbl" }, r.code.toLowerCase().replace(/_/g, " ")), h("span", { class: "trk" }, h("div", { class: "fill", style: { width: (r.count / max * 100) + "%" } })), h("span", { class: "val" }, r.count)))
    : [h("p", { class: "muted" }, "No rule has stopped an invoice yet.")];
  el.replaceChildren(
    h("div", { class: "card card-pad" }, h("h2", null, "Decisions"), split, legend),
    h("div", { class: "card card-pad" }, h("h2", null, "Most common reasons an invoice was held or refused"), h("div", { class: "bars" }, bars)));
}

function renderTable(el, runs, reload) {
  const q = dashState.q.toLowerCase();
  const rows = runs.filter((r) => (!dashState.decision || (r.effective_decision || r.status.toUpperCase()) === dashState.decision)
    && (!q || [r.filename, r.vendor_name, r.invoice_number, r.po_number, r.headline].join(" ").toLowerCase().includes(q)));
  const sel = h("select", { id: "dash-f", "aria-label": "Filter by decision", onchange: (e) => { dashState.decision = e.target.value; renderTable(el, runs, reload); } },
    [["", "All decisions"], ["APPROVED", "Approved"], ["NEEDS_REVIEW", "Needs review"], ["REJECTED", "Rejected"]].map(([v, t]) => h("option", { value: v, selected: dashState.decision === v }, t)));
  const search = h("input", { type: "search", id: "dash-q", placeholder: "Search vendor, invoice, PO, file", value: dashState.q, "aria-label": "Search runs",
    oninput: (e) => { dashState.q = e.target.value; const pos = e.target.selectionStart; renderTable(el, runs, reload); const n = $("#dash-q"); n.focus(); n.setSelectionRange(pos, pos); } });
  const head = h("div", { class: "toolbar" }, h("h2", null, "History"), h("span", { class: "muted tiny" }, `${rows.length} of ${runs.length}`), h("span", { style: { marginLeft: "auto" } }), sel, search);
  if (!rows.length) {
    el.replaceChildren(head, h("div", { class: "empty" }, runs.length ? "No run matches this filter." : h("span", null, "No runs yet. ", h("a", { href: "#/" }, "Process your first invoice"), ".")));
    return;
  }
  const go = (id) => { location.hash = `#/run/${id}`; };
  el.replaceChildren(head, h("div", { class: "scroll-x" }, h("table", { class: "t runs" },
    h("thead", null, h("tr", null, ["Run", "Received", "Vendor", "Invoice", "PO", "Total", "Decision", "Why", "Time"].map((x, i) => h("th", { class: i === 5 ? "n" : "" }, x)))),
    h("tbody", null, rows.map((r) => {
      const eff = r.effective_decision || (r.status === "queued" ? "QUEUED" : "RUNNING");
      const why = r.headline ? r.headline.replace(/^(Approved for payment|Needs review|Rejected): ?/, "") : "";
      return h("tr", { tabindex: "0", onclick: () => go(r.id), onkeydown: (e) => { if (e.key === "Enter") go(r.id); } },
        h("td", null, h("a", { href: `#/run/${r.id}`, onclick: (e) => e.stopPropagation() }, "#" + r.id)),
        h("td", { class: "nw" }, when(r.created_at)), h("td", null, r.vendor_name || h("span", { class: "muted" }, r.filename)),
        h("td", { class: "nw" }, r.invoice_number || "-"), h("td", { class: "nw" }, r.po_number || "-"), h("td", { class: "n nw" }, money(r.total, r.currency)),
        h("td", { class: "nw" }, mark(eff), r.resolution ? h("span", { class: "muted tiny" }, " by a person") : null),
        h("td", { style: { maxWidth: "28rem" } }, h("span", { class: "tiny muted" }, why.slice(0, 140))), h("td", { class: "mono nw" }, dur(r.duration_ms)));
    })))));
}

// ---------------------------------------------------------------------------
// view: data and rules
// ---------------------------------------------------------------------------
async function viewData(root) {
  root.replaceChildren(h("p", { class: "muted" }, "Loading..."));
  try {
    const [pos, vendors, rules, cfg] = await Promise.all([api("/api/pos"), api("/api/vendors"), api("/api/rules"), api("/api/config")]);
    const how = [
      ["Receive", "Checks the file is a PDF and fingerprints it (SHA-256)."],
      ["Read", "Reads the text layer. If a page is an image, it cleans the image and runs OCR."],
      ["Extract", "Finds vendor, invoice number, dates, PO, lines, charges, tax, and total. Each field keeps a confidence and its source line."],
      ["Validate", "Checks completeness, dates, and that lines, tax, and total add up."],
      ["Identify vendor", "Matches tax ID, name, and e-mail to the vendor master. Blocked or unknown vendors are refused."],
      ["Duplicate check", "Same file, same number, or the same bill under a new number."],
      ["Match PO", "Uses the PO number, or infers the PO. Compares with the remaining balance, lines, currency, and tax."],
      ["Decide", "The worst finding wins. Writes reasons, next action, vendor message, and payment plan."],
    ];
    const byStage = {};
    rules.forEach((r) => (byStage[r.stage] = byStage[r.stage] || []).push(r));
    root.replaceChildren(
      h("div", { class: "page-head" }, h("div", null, h("h1", null, "Data and rules"),
        h("p", { class: "lede" }, "The procurement side of the process: purchase orders with live balances, the vendor master, and every rule the engine can raise."))),
      h("section", { class: "section" }, h("h2", null, "How a run works"), h("div", { class: "how" }, how.map(([t, d]) => h("div", { class: "card" }, h("b", null, t), h("span", { class: "muted" }, d))))),
      h("section", { class: "section" }, h("h2", null, "Tolerances and limits"), h("div", { class: "card card-pad" }, kv([
        ["Amount tolerance", `the smaller of ${cfg.tolerance_pct}% of the PO balance and ${money(cfg.tolerance_abs, "USD")}`],
        ["Unit price tolerance", `${cfg.line_price_tol_pct}%`], ["Tax rate tolerance", `${cfg.tax_rate_tol_points} point`],
        ["Duplicate refused at", `similarity ${cfg.dup_reject_score}`], ["Duplicate sent to review at", `similarity ${cfg.dup_review_score}`],
        ["PO inferred when", `score at least ${pct(cfg.implied_po_min_score)} and ${pct(cfg.implied_po_min_margin)} ahead of the next PO`],
        ["Low confidence below", pct(cfg.low_confidence)], ["Buyer", cfg.buyer], ["Dates checked against", cfg.as_of]]))),
      h("section", { class: "section" }, h("h2", null, "Purchase orders"), h("div", { class: "card" }, pos.map((p) =>
        h("details", { class: "fold", style: { borderTop: "1px solid var(--line)", padding: ".55rem 1rem" } },
          h("summary", { style: { display: "grid", gridTemplateColumns: "7.5rem 3.5rem minmax(10rem,1fr) 7rem 10rem 9rem", alignItems: "baseline", gap: ".6rem", color: "var(--ink)" } },
            h("b", null, p.po_number), h("span", { class: "muted" }, p.vendor_id), h("span", null, p.description),
            h("span", { class: "n", style: { textAlign: "right" } }, money(p.net_amount, p.currency)),
            h("span", { style: { textAlign: "right" }, class: "muted" }, "billed " + money(p.billed, p.currency)),
            h("span", { style: { textAlign: "right", fontWeight: 650 } }, p.status !== "open" ? p.status : p.remaining < 0 ? "over by " + money(-p.remaining, p.currency) : "left " + money(p.remaining, p.currency))),
          h("div", { style: { margin: ".5rem 0 .2rem 1rem" } },
            table(["Line", "Description", "Qty", "Unit price"], p.lines.map((l) => [l.line_no, l.description, l.qty, money(l.unit_price)]), [2, 3]),
            p.invoices.length ? h("p", { class: "tiny muted", style: { marginTop: ".4rem" } }, "Billed by: " + p.invoices.map((i) => `${i.invoice_number} (${money(i.net)}, run #${i.run})`).join(", ")) : null))))),
      h("section", { class: "section" }, h("h2", null, "Vendor master"), h("div", { class: "card" }, table(["ID", "Name", "Tax ID", "E-mail domain", "Status", "Terms", "Note"],
        vendors.map((v) => [v.vendor_id, v.name, v.tax_id, v.email_domain, h("span", { class: "pill " + (v.status === "approved" ? "info" : "reject") }, v.status), "net " + v.payment_terms_days, v.status_note || ""])))),
      h("section", { class: "section" }, h("h2", null, "Rulebook"), h("div", { class: "card" }, h("div", { class: "rule-list" }, rules.map((r) =>
        h("div", { class: "rule-row" }, h("span", { class: "muted" }, r.stage), h("span", { class: "mono" }, r.code),
          h("span", null, h("span", { class: `pill ${r.severity}` }, { reject: "Rejects", review: "Review", info: "Note" }[r.severity])), h("span", null, r.text)))))));
  } catch (e) { root.replaceChildren(h("div", { class: "card card-pad" }, e.message)); }
}

// screen-reader only helper
const style = document.createElement("style");
style.textContent = ".sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}";
document.head.append(style);

route();
