/* GroundCheck web app. Vanilla JS, no build step, no network calls beyond this machine. */
"use strict";

/* ================================================================ utilities */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const pct = (x, d = 0) => x == null ? "–" : `${(x * 100).toFixed(d)}%`;
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const store = {
  get(k, d) { try { const v = localStorage.getItem("gc." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("gc." + k, JSON.stringify(v)); } catch { /* private mode */ } },
};
const VERDICT = {
  supported: { label: "Supported", color: "var(--ok)", icon: '<path d="M4 12.5l5 5L20 7"/>' },
  partially_supported: { label: "Partly supported", color: "var(--part)", icon: '<path d="M5 12h14"/>' },
  unsupported: { label: "Not in the sources", color: "var(--none)", icon: '<circle cx="12" cy="12" r="8"/><path d="M12 8v5M12 16h.01"/>' },
  contradicted: { label: "Contradicts the source", color: "var(--bad)", icon: '<path d="M6 6l12 12M18 6L6 18"/>' },
};
const ORDER = ["supported", "partially_supported", "unsupported", "contradicted"];
const icon = (v) => `<svg viewBox="0 0 24 24" aria-hidden="true">${VERDICT[v].icon}</svg>`;

async function api(path, opts = {}) {
  const init = { method: opts.method || (opts.body ? "POST" : "GET"), headers: {} };
  if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  if (opts.signal) init.signal = opts.signal;
  const r = await fetch(path, init);
  if (r.status === 401) { location.replace("/login"); throw new Error("Please sign in"); }
  if (opts.raw) { if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText); return r; }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `${r.status} ${r.statusText}`);
  return data;
}

function toast(msg, bad = false, ms = 4200) {
  const el = document.createElement("div");
  el.className = "toast" + (bad ? " bad" : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), bad ? ms + 3000 : ms);
}

const fileToB64 = (f) => new Promise((res, rej) => {
  const r = new FileReader();
  r.onload = () => res(String(r.result).split(",")[1] || "");
  r.onerror = () => rej(new Error(`could not read ${f.name}`));
  r.readAsDataURL(f);
});

function download(name, text, type) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function when(ts) {
  const d = new Date(ts * 1000), now = new Date();
  const same = d.toDateString() === now.toDateString();
  return same ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
              : d.toLocaleDateString([], { day: "numeric", month: "short" }) + ", " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/* ================================================================ library state */
const lib = {
  docs: [], texts: {},
  selected: new Set(store.get("sources", [])),
  async load() {
    this.docs = (await api("/api/documents")).documents;
    const ids = new Set(this.docs.map(d => d.id));
    this.selected = new Set([...this.selected].filter(id => ids.has(id)));
    if (!this.selected.size && this.docs.length) this.selected.add(this.docs[0].id);
    this.save();
  },
  save() { store.set("sources", [...this.selected]); },
  chosen() { return this.docs.filter(d => this.selected.has(d.id)); },
  byName(name) { return this.chosen().find(d => d.name === name) || this.docs.find(d => d.name === name); },
  async text(id) {
    if (!(id in this.texts)) this.texts[id] = (await api(`/api/documents/${id}`)).text;
    return this.texts[id];
  },
};

async function uploadFiles(fileList, { select = true } = {}) {
  const files = [...fileList];
  if (!files.length) return [];
  const big = files.filter(f => f.size > 20 * 1024 * 1024);
  if (big.length) toast(`${big.map(f => f.name).join(", ")}: larger than 20 MB, skipped.`, true);
  const ok = files.filter(f => f.size <= 20 * 1024 * 1024);
  if (!ok.length) return [];
  toast(`Reading ${plural(ok.length, "file")}…`, false, 1800);
  try {
    const payload = { files: await Promise.all(ok.map(async f => ({ name: f.name, data: await fileToB64(f) }))) };
    const { documents } = await api("/api/documents", { body: payload });
    const added = documents.filter(d => !d.error), failed = documents.filter(d => d.error);
    added.forEach(d => select && lib.selected.add(d.id));
    lib.save();
    await lib.load();
    if (added.length) toast(`Added ${added.map(d => d.name).join(", ")} to your library${select ? " and selected for checking" : ""}.`);
    failed.forEach(d => toast(d.error, true));
    added.filter(d => d.warning).forEach(d => toast(`${d.name}: ${d.warning}`));
    return documents;
  } catch (e) { toast(`Upload failed: ${e.message}`, true); return []; }
}

/* global drag & drop and paste: files can be added from any screen */
let dragDepth = 0;
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", e => { if (!hasFiles(e)) return; e.preventDefault(); dragDepth++; $("#dropveil").hidden = false; });
window.addEventListener("dragover", e => { if (hasFiles(e)) e.preventDefault(); });
window.addEventListener("dragleave", e => { if (!hasFiles(e)) return; dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) $("#dropveil").hidden = true; });
window.addEventListener("drop", async e => {
  if (!hasFiles(e)) return;
  e.preventDefault(); dragDepth = 0; $("#dropveil").hidden = true;
  if (route() === "batch" && e.target.closest?.("#batchDrop")) return;   // batch zone handles its own files
  await uploadFiles(e.dataTransfer.files);
  rerender();
});
window.addEventListener("paste", async e => {
  const files = [...(e.clipboardData?.files || [])];
  if (files.length) { e.preventDefault(); await uploadFiles(files); rerender(); }
});
$("#filepick").addEventListener("change", async e => { await uploadFiles(e.target.files); e.target.value = ""; rerender(); });
const pickFiles = () => $("#filepick").click();

/* ================================================================ router */
const VIEWS = { check: viewCheck, library: viewLibrary, batch: viewBatch, history: viewHistory, quality: viewQuality };
const route = () => (location.hash.replace(/^#\/?/, "").split("?")[0] || "check");
let current = null;
function rerender() { (VIEWS[route()] || viewCheck)(); }
async function navigate() {
  const r = route() in VIEWS ? route() : "check";
  $$(".rail a[data-view]").forEach(a => a.dataset.view === r ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  if (current !== r) { check.abort?.abort(); current = r; }
  await VIEWS[r]();
  $("#view").focus({ preventScroll: true });
}
window.addEventListener("hashchange", navigate);

/* ================================================================ shared bits */
function sourcesBar(note = "") {
  const chosen = lib.chosen();
  return `<div class="sources-bar">
    <span class="sub">Checking against</span>
    ${chosen.map(d => `<span class="chip" title="${esc(d.name)}"><span class="kind">${esc(d.kind)}</span><b>${esc(d.name)}</b><button data-unselect="${d.id}" aria-label="Stop using ${esc(d.name)}">×</button></span>`).join("") || '<span class="sub err">no documents selected</span>'}
    <div class="menu">
      <button class="btn quiet" id="srcMenuBtn" aria-expanded="false"><svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>Choose sources</button>
      <div class="menu-pop" id="srcMenu" hidden>
        ${lib.docs.map(d => `<label><input type="checkbox" data-pick="${d.id}" ${lib.selected.has(d.id) ? "checked" : ""}> <span class="grow">${esc(d.name)}</span> <span class="faint">${d.words} words</span></label>`).join("") || '<div class="sub" style="padding:8px">Your library is empty.</div>'}
        <hr><button class="btn quiet" data-add-files style="width:100%;justify-content:flex-start"><svg viewBox="0 0 24 24"><path d="M12 16V4M6 10l6-6 6 6M4 20h16"/></svg>Add files from this computer</button>
      </div>
    </div>${note}
  </div>`;
}
function wireSources(onChange) {
  $$("[data-unselect]").forEach(b => b.onclick = () => { lib.selected.delete(b.dataset.unselect); lib.save(); onChange(); });
  const btn = $("#srcMenuBtn"), pop = $("#srcMenu");
  if (btn) {
    btn.onclick = (e) => { e.stopPropagation(); pop.hidden = !pop.hidden; btn.setAttribute("aria-expanded", String(!pop.hidden)); };
    pop.onclick = (e) => e.stopPropagation();
    document.addEventListener("click", () => { pop.hidden = true; }, { once: true });
    $$("[data-pick]", pop).forEach(c => c.onchange = () => { c.checked ? lib.selected.add(c.dataset.pick) : lib.selected.delete(c.dataset.pick); lib.save(); onChange(true); });
  }
  $$("[data-add-files]").forEach(b => b.onclick = pickFiles);
}

/* ================================================================ CHECK */
const check = {
  mode: store.get("mode", "type"),
  answer: store.get("answer", null),
  required: store.get("required", ""),
  speakers: store.get("speakers", ""),
  gate: store.get("gate", "strict"),
  auto: store.get("auto", true),
  cps: store.get("cps", 45),
  result: null,          // { answer, claims, skipped, report, live, upto }
  selected: null,        // index into result.claims
  log: [],
  abort: null, timer: null, seq: 0, streaming: false,
};

function body(extra = {}) {
  return { document_ids: [...lib.selected], answer: check.answer || "", gate: check.gate,
           speakers: check.speakers, required: check.required.split("\n"), ...extra };
}

async function viewCheck() {
  await lib.load();
  if (check.answer == null) {
    const s = await api("/api/sample");
    check.answer = s.answer; check.required = s.required.join("\n");
  }
  $("#view").innerHTML = `
    <div class="page-head">
      <div><h1>Check an answer</h1><p>Paste what the assistant said. Each sentence is checked against your documents, and anything they don't back up is marked.</p></div>
    </div>
    <div class="desk">
      <div class="stack">
        <div class="sheet pad composer">
          ${sourcesBar()}
          <div class="row" style="margin:14px 0 10px">
            <div class="seg" role="group" aria-label="Mode">
              <button data-mode="type" aria-pressed="${check.mode === "type"}">Type or paste</button>
              <button data-mode="stream" aria-pressed="${check.mode === "stream"}">Live stream</button>
            </div>
            <span class="grow"></span>
            <div class="menu"><button class="btn quiet" id="sampleBtn">Try an example</button>
              <div class="menu-pop" id="sampleMenu" hidden style="left:auto;right:0;min-width:240px">
                <button class="btn quiet" data-sample="answer" style="width:100%;justify-content:flex-start">Support bot answer</button>
                <button class="btn quiet" data-sample="transcript" style="width:100%;justify-content:flex-start">Call transcript (agent only)</button>
              </div></div>
          </div>
          <textarea id="answer" rows="6" aria-label="Answer to check" placeholder="Paste an AI answer or a call transcript here…">${esc(check.answer)}</textarea>
          <div class="opts">
            <label class="field"><span>Must mention <em>one fact per line, optional</em></span><textarea id="required" rows="2">${esc(check.required)}</textarea></label>
            <label class="field"><span>Only check these speakers <em>optional</em></span><input type="text" id="speakers" value="${esc(check.speakers)}" placeholder="for example: Agent"></label>
            <label class="field"><span>Pass when</span>
              <select id="gate"><option value="strict" ${check.gate === "strict" ? "selected" : ""}>every claim is supported</option><option value="lenient" ${check.gate === "lenient" ? "selected" : ""}>nothing is contradicted</option></select></label>
          </div>
          <div class="row" style="margin-top:14px" id="typeActions" ${check.mode !== "type" ? "hidden" : ""}>
            <label class="toggle"><input type="checkbox" id="auto" ${check.auto ? "checked" : ""}> Check as I type</label>
            <span class="grow"></span>
            <span class="sub" id="timing"></span>
            <button class="btn primary" id="saveCheck">Check and save</button>
          </div>
          <div class="row" style="margin-top:14px" id="streamActions" ${check.mode !== "stream" ? "hidden" : ""}>
            <label class="sub" for="cps">Speed</label><input type="range" id="cps" min="10" max="300" value="${check.cps}">
            <span class="sub num" id="cpsVal">${check.cps} characters a second</span>
            <span class="grow"></span>
            <button class="btn go" id="play"><svg viewBox="0 0 24 24"><path d="M7 5l12 7-12 7z" fill="currentColor"/></svg>Play as a live stream</button>
            <button class="btn" id="stop" hidden>Stop</button>
          </div>
        </div>
        <section class="sheet" id="proofSheet" aria-live="polite"></section>
      </div>
      <aside class="sheet viewer" id="viewer" aria-label="Source document"></aside>
    </div>`;

  wireSources(() => { rerender(); });
  $$("[data-mode]").forEach(b => b.onclick = () => {
    if (check.streaming) check.abort?.abort();
    check.mode = b.dataset.mode; store.set("mode", check.mode);
    $$("[data-mode]").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
    $("#typeActions").hidden = check.mode !== "type"; $("#streamActions").hidden = check.mode !== "stream";
    if (check.mode === "type") schedule(0);
  });
  const sm = $("#sampleMenu");
  $("#sampleBtn").onclick = (e) => { e.stopPropagation(); sm.hidden = !sm.hidden; document.addEventListener("click", () => sm.hidden = true, { once: true }); };
  $$("[data-sample]").forEach(b => b.onclick = async () => {
    const s = await api("/api/sample");
    if (b.dataset.sample === "transcript") { check.answer = s.transcript; check.speakers = "Agent"; check.required = ""; }
    else { check.answer = s.answer; check.speakers = ""; check.required = s.required.join("\n"); }
    ["answer", "speakers", "required"].forEach(k => store.set(k, check[k]));
    rerender();
  });
  const bind = (id, key, ev = "input") => $("#" + id).addEventListener(ev, e => { check[key] = e.target.value; store.set(key, check[key]); if (check.mode === "type") schedule(); });
  bind("answer", "answer"); bind("required", "required"); bind("speakers", "speakers"); bind("gate", "gate", "change");
  $("#auto").onchange = (e) => { check.auto = e.target.checked; store.set("auto", check.auto); if (check.auto) schedule(0); };
  $("#saveCheck").onclick = () => runCheck(true);
  $("#cps").oninput = (e) => { check.cps = +e.target.value; store.set("cps", check.cps); $("#cpsVal").textContent = `${check.cps} characters a second`; };
  $("#play").onclick = runStream;
  $("#stop").onclick = () => check.abort?.abort();
  $("#answer").addEventListener("keydown", e => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); check.mode === "type" ? runCheck(true) : runStream(); } });

  drawProof();
  drawViewer();
  if (check.mode === "type" && !check.result) schedule(0);
}

function schedule(delay = 300) {
  if (!check.auto && delay) return;
  clearTimeout(check.timer);
  check.timer = setTimeout(() => runCheck(false), delay);
}

async function runCheck(save) {
  if (check.streaming || route() !== "check") return;
  if (!lib.selected.size) { check.result = null; drawProof("Choose at least one source document."); return; }
  if (!(check.answer || "").trim()) { check.result = null; drawProof(); return; }
  const my = ++check.seq; const t0 = performance.now();
  try {
    const r = await api("/api/check", { body: body({ save }) });
    if (my !== check.seq) return;
    const ms = Math.round(performance.now() - t0);
    check.result = { answer: check.answer, claims: r.claims, skipped: r.skipped || [], report: r };
    if (check.selected != null && check.selected >= r.claims.length) check.selected = null;
    check.log = [{ t: 0, k: "check", d: `${plural(r.claims.length, "claim")} checked in ${r.ms} ms (round trip ${ms} ms)` },
      ...r.claims.map(c => ({ t: null, k: "verdict", d: `${VERDICT[c.verdict].label}: ${c.claim}` })),
      { t: null, k: "summary", d: r.gate.pass ? "Passed" : "Failed" }];
    const tm = $("#timing"); if (tm) tm.textContent = `${plural(r.claims.length, "claim")} in ${ms} ms`;
    drawProof(); drawViewer();
    if (save) r.history_id ? toast("Saved to history.") : toast("Nothing to save: this answer has no checkable claims.", true);
  } catch (e) { if (my === check.seq) drawProof(`Couldn't check: ${e.message}`); }
}

async function runStream() {
  if (!lib.selected.size) { toast("Choose at least one source document first.", true); return; }
  if (!(check.answer || "").trim()) { toast("Paste an answer to stream first.", true); return; }
  check.abort?.abort(); clearTimeout(check.timer); check.seq++;
  const ctl = check.abort = new AbortController();
  check.streaming = true; check.selected = null;
  $("#play").hidden = true; $("#stop").hidden = false;
  const res = check.result = { answer: "", claims: [], skipped: [], report: null, live: true, first: null, total: 0 };
  check.log = [];
  drawProof(); drawViewer();
  try {
    const r = await api("/api/stream", { body: body({ cps: check.cps }), signal: ctl.signal, raw: true });
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let k;
      while ((k = buf.indexOf("\n\n")) >= 0) {
        const raw = buf.slice(0, k); buf = buf.slice(k + 2);
        const type = (raw.match(/^event: (.*)$/m) || [])[1];
        const data = JSON.parse((raw.match(/^data: (.*)$/m) || [])[1] || "{}");
        onEvent(type, data, res);
      }
    }
  } catch (e) {
    if (res.live) {
      res.live = false;
      if (e.name === "AbortError") { check.log.push({ t: null, k: "stopped", d: "Stopped by you" }); if (route() === "check") toast("Stream stopped."); }
      else toast(`Stream failed: ${e.message}`, true);
      drawProof();
    }
  } finally {
    check.streaming = false;
    if ($("#play")) { $("#play").hidden = false; $("#stop").hidden = true; }
  }
}

function onEvent(type, d, res) {
  if (route() !== "check") return;
  if (type === "ready") check.log.push({ t: 0, k: "ready", d: `Indexed ${d.sentences} sentences from ${d.documents.join(", ")} in ${d.index_ms} ms` });
  else if (type === "token") { res.answer += d.text; drawProof(); }
  else if (type === "parsed") check.log.push({ t: d.t, k: "read", d: `${d.speaker ? d.speaker + ": " : ""}${d.concepts.join(", ")}${d.numbers.length ? "; figures " + d.numbers.join(", ") : ""}${d.negated ? "; negated" : ""}` });
  else if (type === "skipped") { res.skipped.push(d); check.log.push({ t: d.t, k: "skipped", d: `${d.claim} (${d.reason})` }); drawProof(); }
  else if (type === "verdict") {
    res.claims.push(d); res.total += d.ms; if (res.first == null) res.first = d.t;
    res.fresh = res.claims.length - 1;
    check.log.push({ t: d.t, k: "verdict", d: `${VERDICT[d.verdict].label} in ${d.ms} ms: ${d.claim}` });
    drawProof();
  } else if (type === "summary") {
    res.report = d; res.claims = d.claims; res.live = false; res.fresh = null;
    check.log.push({ t: d.t, k: "summary", d: `${d.gate.pass ? "Passed" : "Failed"}; saved to history` });
    drawProof(); drawViewer();
  }
}

/* ---- the proof: each claim on its own line with a margin note ---- */
function segments(answer, claims, skipped) {
  const spans = [...claims.map((c, i) => ({ ...c, i })), ...skipped.map(s => ({ ...s, verdict: "skipped", i: null }))]
    .sort((a, b) => a.start - b.start);
  const lines = []; let pos = 0;
  for (const c of spans) {
    if (c.start < pos || c.end > answer.length) continue;
    lines.push({ lead: answer.slice(pos, c.start), text: answer.slice(c.start, c.end), c });
    pos = c.end;
  }
  return { lines, rest: answer.slice(pos) };
}

function emptyProof(res) {
  const bySpeaker = res.skipped.filter(x => /spoken by/.test(x.reason));
  if (bySpeaker.length && check.speakers.trim()) {
    return `<div class="empty"><strong>No lines from ${esc(check.speakers)} to check</strong>
      Only lines that start with “${esc(check.speakers.split(/[,\s]+/)[0])}:” are checked.
      <div style="margin-top:12px"><button class="btn" id="clearSpeakers">Check every line instead</button></div></div>`;
  }
  return `<div class="empty"><strong>No checkable claims found</strong>Greetings and questions are skipped. Paste sentences that state something about your policy.</div>`;
}

function noteHtml(c) {
  if (c.verdict === "skipped") return `<div class="note"><span class="faint">${esc(c.reason)}</span></div>`;
  const v = VERDICT[c.verdict];
  const short = c.reason.length > 130 ? c.reason.slice(0, 127) + "…" : c.reason;
  return `<div class="note ${c.verdict}"><span class="tag">${icon(c.verdict)}${v.label}</span><div>${esc(short)}</div>${c.evidence_source ? `<span class="src">from ${esc(c.evidence_source)}</span>` : ""}</div>`;
}

function drawProof(message) {
  const el = $("#proofSheet"); if (!el) return;
  const res = check.result;
  if (message || !res) {
    el.innerHTML = `<div class="empty"><strong>${esc(message || "Nothing checked yet")}</strong>${message ? "" : "Paste an answer above, or try an example."}</div>`;
    return;
  }
  const counts = {}; res.claims.forEach(c => counts[c.verdict] = (counts[c.verdict] || 0) + 1);
  const rep = res.report;
  const failing = (counts.contradicted || 0) > 0;
  const stamp = rep ? `<span class="stamp ${rep.gate.pass ? "pass" : "fail"}">${rep.gate.pass ? "PASS" : "FAIL"}</span>`
                    : `<span class="stamp ${failing ? "fail" : "live"}">${failing ? "FAILING" : "LIVE"}</span>`;
  const headline = rep ? (rep.gate.pass ? "Every claim is backed by your documents." : rep.gate.reasons.map(r => r[0].toUpperCase() + r.slice(1)).join(". ") + ".")
                       : `Checking while the answer arrives. ${res.first != null ? `First verdict after ${res.first.toFixed(2)} s, about ${(res.total / Math.max(res.claims.length, 1)).toFixed(2)} ms per claim.` : ""}`;
  const { lines, rest } = segments(res.answer, res.claims, res.skipped);
  const rows = lines.map(({ lead, text, c }) => {
    const cls = c.verdict === "skipped" ? "skipped" : c.verdict;
    const sel = c.i != null && c.i === check.selected ? " selected" : "";
    const fresh = c.i != null && c.i === res.fresh ? " fresh" : "";
    return `<div class="line${c.i != null ? " claim" : ""}${sel}${fresh}" ${c.i != null ? `data-claim="${c.i}" tabindex="0" role="button" aria-label="${esc(VERDICT[c.verdict].label + ": " + c.claim)}"` : ""}>
      <div class="text">${lead.trim() ? `<span class="faint">${esc(lead)}</span>` : ""}<span class="mk ${cls}">${esc(text)}</span></div>${noteHtml(c)}</div>`;
  }).join("");
  const tail = rest.trim() || res.live ? `<div class="line"><div class="text"><span class="mk pending">${esc(rest)}</span>${res.live ? '<span class="caret"></span>' : ""}</div><div class="note">${rest.trim() ? '<span class="faint">' + (res.live ? "Waiting for the sentence to end…" : "Not a checkable claim") + "</span>" : ""}</div></div>` : "";
  const missing = rep?.missing_required?.length ? rep.missing_required.map(f => `<div class="missing"><strong>Missing:</strong> the answer never says “${esc(f)}”</div>`).join("") : "";
  el.innerHTML = `
    <div class="verdict-bar">${stamp}<div class="what"><strong>${esc(headline)}</strong>
      <span class="sub">${rep ? `Checked against ${esc(lib.chosen().map(d => d.name).join(", ") || "your sources")}.` : ""}</span></div>
      <div class="tally">${ORDER.map(k => `<span><i style="background:${VERDICT[k].color}"></i><b>${counts[k] || 0}</b> ${VERDICT[k].label.toLowerCase()}</span>`).join("")}</div>
    </div>
    <div class="proof">${res.claims.length || res.live ? rows : rows + emptyProof(res)}${tail}${missing}</div>
    <details class="activity" ${check.mode === "stream" ? "open" : ""}><summary>What the checker did <span class="faint" style="font-weight:400">(${plural(check.log.length, "step")})</span></summary>
      <ol class="timeline">${check.log.map(l => `<li><span class="t">${l.t == null ? "" : l.t.toFixed(2) + " s"}</span><span class="k ${l.k}">${esc(l.k)}</span><span class="d" title="${esc(l.d)}">${esc(l.d)}</span></li>`).join("")}</ol></details>
    ${rep ? `<div class="row pad" style="border-top:1px solid var(--rule)"><span class="grow sub">Export this result</span>
      <button class="btn" id="expMd">Report (Markdown)</button><button class="btn" id="expJson">Data (JSON)</button></div>` : ""}`;
  const tl = $(".timeline", el); if (tl) tl.scrollTop = tl.scrollHeight;
  const cs = $("#clearSpeakers", el);
  if (cs) cs.onclick = () => { check.speakers = ""; store.set("speakers", ""); $("#speakers").value = ""; runCheck(false); };
  $$(".line.claim", el).forEach(row => {
    const pick = () => { check.selected = +row.dataset.claim; $$(".line.claim", el).forEach(r => r.classList.toggle("selected", r === row)); drawViewer(); };
    row.onclick = pick; row.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } };
  });
  if (rep) { $("#expMd").onclick = () => exportMd(res); $("#expJson").onclick = () => download("groundcheck-result.json", JSON.stringify({ sources: lib.chosen().map(d => d.name), answer: res.answer, ...rep }, null, 2), "application/json"); }
}

async function drawViewer() {
  const el = $("#viewer"); if (!el) return;
  const chosen = lib.chosen();
  if (!chosen.length) { el.innerHTML = `<div class="empty"><strong>No sources selected</strong>Add documents in the <a href="#/library">library</a>, or drop files anywhere on this page.</div>`; return; }
  const c = check.result && check.selected != null ? check.result.claims[check.selected] : null;
  const doc = (c && c.evidence_source && lib.byName(c.evidence_source)) || chosen.find(d => d.id === check.viewDoc) || chosen[0];
  check.viewDoc = doc.id;
  let head;
  if (c) {
    const s = c.signals || {};
    head = `<div class="note ${c.verdict}" style="padding:0"><span class="tag">${icon(c.verdict)}${VERDICT[c.verdict].label}</span></div>
      <div style="font:16px/1.5 var(--serif);margin-top:4px">${esc(c.claim)}</div>
      <div class="detail sub">${esc(c.reason)}</div>
      <div class="signals">
        <span class="signal">${Math.round((c.score || 0) * 100)}% of its words found</span>
        ${(s.claim_numbers || []).length ? `<span class="signal">figures: ${esc(s.claim_numbers.join(", "))}</span>` : ""}
        ${s.claim_negated || s.evidence_negated ? `<span class="signal">negation: claim ${s.claim_negated ? "yes" : "no"}, source ${s.evidence_negated ? "yes" : "no"}</span>` : ""}
        ${(s.missing_words || []).length ? `<span class="signal">not in source: ${esc(s.missing_words.slice(0, 6).join(", "))}</span>` : ""}
      </div>`;
  } else {
    head = `<h2>Source documents</h2><div class="sub" style="margin-top:4px">Select a sentence in the proof to see the evidence behind its verdict.</div>`;
  }
  el.innerHTML = `<div class="viewer-head">${head}</div>
    <div class="doc-tabs" role="tablist">${chosen.map(d => `<button role="tab" aria-selected="${d.id === doc.id}" data-doc="${d.id}" title="${esc(d.name)}">${esc(d.name)}</button>`).join("")}</div>
    <div class="doc-body" id="docBody"><span class="spin"></span></div>`;
  $$("[data-doc]", el).forEach(b => b.onclick = () => { check.viewDoc = b.dataset.doc; check.selected = null; $$(".line.claim").forEach(r => r.classList.remove("selected")); drawViewer(); });
  try {
    const text = await lib.text(doc.id);
    if (check.viewDoc !== doc.id || !$("#docBody")) return;
    const body = $("#docBody");
    if (c && c.evidence_span && (c.evidence_source === doc.name || !c.evidence_source)) {
      const [a, b] = c.evidence_span;
      body.innerHTML = `${esc(text.slice(0, a))}<mark class="${c.verdict}" id="ev">${esc(text.slice(a, b))}</mark>${esc(text.slice(b))}`;
      $("#ev").scrollIntoView({ block: "center", behavior: "smooth" });
    } else {
      body.textContent = text;
    }
  } catch (e) { $("#docBody").innerHTML = `<span class="err">${esc(e.message)}</span>`; }
}

function exportMd(res) {
  const r = res.report;
  const cell = (s) => String(s || "").replace(/\|/g, "\\|").replace(/\n/g, " ");
  const lines = [`# GroundCheck result`, ``, `**Result:** ${r.gate.pass ? "PASS" : "FAIL"} (${r.gate.policy === "strict" ? "every claim must be supported" : "nothing may be contradicted"})  `,
    `**Sources:** ${lib.chosen().map(d => d.name).join(", ")}  `, `**Checked:** ${new Date().toLocaleString()}`, ``,
    ...r.gate.reasons.map(x => `- ${x}`), ``, `## Answer`, ``, `> ${res.answer.trim().replace(/\n/g, "\n> ")}`, ``, `## Claims`, ``,
    `| # | Verdict | Claim | Why | Evidence |`, `|---|---|---|---|---|`,
    ...r.claims.map((c, i) => `| ${i + 1} | ${VERDICT[c.verdict].label} | ${cell(c.claim)} | ${cell(c.reason)} | ${c.evidence ? cell((c.evidence_source ? c.evidence_source + ": " : "") + c.evidence) : ""} |`),
    ...(r.missing_required.length ? [``, `## Missing required facts`, ``, ...r.missing_required.map(f => `- ${f}`)] : [])];
  download("groundcheck-result.md", lines.join("\n"), "text/markdown");
}

/* ================================================================ LIBRARY */
const libView = { preview: null, errors: [], pasting: false };
async function viewLibrary() {
  await lib.load();
  const docs = lib.docs;
  $("#view").innerHTML = `
    <div class="page-head"><div><h1>Library</h1><p>The documents answers are checked against: policies, FAQs, call scripts. Add files here or drop them on any screen.</p></div>
      <span class="spacer"></span><button class="btn" id="pasteBtn">Paste text</button><button class="btn primary" id="addBtn"><svg viewBox="0 0 24 24"><path d="M12 16V4M6 10l6-6 6 6M4 20h16"/></svg>Add files</button></div>
    <div class="split">
      <div class="stack">
        <div class="dropzone" id="zone" tabindex="0" role="button"><strong>Drop files here, or click to choose</strong>
          <span class="sub">PDF, Word (.docx and older .doc), Excel, PowerPoint, OpenDocument, RTF, text, Markdown, HTML, CSV, JSON. Up to 20 MB each.</span></div>
        <form class="sheet pad stack" id="pasteForm" ${libView.pasting ? "" : "hidden"}>
          <label class="field"><span>Name</span><input type="text" id="pName" value="Pasted policy" required></label>
          <label class="field"><span>Text</span><textarea id="pText" rows="7" placeholder="Paste a policy, FAQ or script…" required></textarea></label>
          <div class="row"><span class="grow"></span><button type="button" class="btn quiet" id="pCancel">Cancel</button><button class="btn primary">Add to library</button></div>
        </form>
        <div class="sheet">
          ${docs.length ? `<table class="grid"><thead><tr><th>Use</th><th>Document</th><th>Type</th><th class="r">Words</th><th>Added</th><th></th></tr></thead><tbody>
            ${docs.map(d => `<tr class="click" data-view-doc="${d.id}">
              <td><input type="checkbox" data-use="${d.id}" ${lib.selected.has(d.id) ? "checked" : ""} aria-label="Use ${esc(d.name)} when checking"></td>
              <td><strong>${esc(d.name)}</strong>${d.warning ? `<div class="warn">${esc(d.warning)}</div>` : ""}</td>
              <td><span class="kindbadge">${esc(d.kind)}</span>${d.pages ? ` <span class="faint">${d.pages} p</span>` : ""}</td>
              <td class="r num">${d.words.toLocaleString()}</td><td class="faint">${when(d.added)}</td>
              <td class="r"><button class="btn quiet danger" data-del="${d.id}" aria-label="Delete ${esc(d.name)}">Delete</button></td></tr>`).join("")}
          </tbody></table>` : `<div class="empty"><strong>Your library is empty</strong>Add the documents your assistant should stick to.</div>`}
        </div>
      </div>
      <aside class="sheet viewer" id="libPreview"></aside>
    </div>`;
  $("#addBtn").onclick = pickFiles; $("#zone").onclick = pickFiles;
  $("#zone").onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pickFiles(); } };
  $("#pasteBtn").onclick = () => { libView.pasting = true; $("#pasteForm").hidden = false; $("#pText").focus(); };
  $("#pCancel").onclick = () => { libView.pasting = false; $("#pasteForm").hidden = true; };
  $("#pasteForm").onsubmit = async (e) => {
    e.preventDefault();
    try {
      const { documents } = await api("/api/documents", { body: { name: $("#pName").value, text: $("#pText").value } });
      lib.selected.add(documents[0].id); lib.save(); libView.pasting = false; toast(`Added ${documents[0].name}.`); viewLibrary();
    } catch (err) { toast(err.message, true); }
  };
  $$("[data-use]").forEach(c => { c.onclick = (e) => e.stopPropagation(); c.onchange = () => { c.checked ? lib.selected.add(c.dataset.use) : lib.selected.delete(c.dataset.use); lib.save(); }; });
  $$("[data-del]").forEach(b => b.onclick = async (e) => {
    e.stopPropagation();
    const d = docs.find(x => x.id === b.dataset.del);
    if (!confirm(`Delete ${d.name} from your library?`)) return;
    await api(`/api/documents/${d.id}`, { method: "DELETE" }); lib.selected.delete(d.id); lib.save(); delete lib.texts[d.id];
    if (libView.preview === d.id) libView.preview = null;
    toast(`Deleted ${d.name}.`); viewLibrary();
  });
  $$("[data-view-doc]").forEach(r => r.onclick = () => { libView.preview = r.dataset.viewDoc; drawLibPreview(); });
  drawLibPreview();
}
async function drawLibPreview() {
  const el = $("#libPreview"); if (!el) return;
  const d = lib.docs.find(x => x.id === libView.preview) || lib.docs[0];
  if (!d) { el.innerHTML = `<div class="empty">Nothing to preview.</div>`; return; }
  el.innerHTML = `<div class="viewer-head"><h2>${esc(d.name)}</h2><div class="sub">${d.words.toLocaleString()} words${d.pages ? `, ${d.pages} pages` : ""}. This is the text GroundCheck reads.</div></div><div class="doc-body"><span class="spin"></span></div>`;
  try { $(".doc-body", el).textContent = await lib.text(d.id); } catch (e) { $(".doc-body", el).textContent = e.message; }
}

/* ================================================================ BATCH */
const batch = { result: null, file: null, open: new Set(), filter: "all" };
async function viewBatch() {
  await lib.load();
  $("#view").innerHTML = `
    <div class="page-head"><div><h1>Batch</h1><p>Check many answers at once, for example a day of support-bot replies exported to a spreadsheet.</p></div></div>
    <div class="stack">
      <div class="sheet pad stack">
        ${sourcesBar()}
        <div class="dropzone" id="batchDrop" tabindex="0" role="button"><strong>${batch.file ? esc(batch.file.name) : "Drop a CSV, JSONL, JSON or text file of answers"}</strong>
          <span class="sub">${batch.file ? "Ready to check. Drop another file to replace it." : "CSV: one row per answer, in a column called answer, response, reply or text. Text files: answers separated by a blank line."}</span></div>
        <input type="file" id="batchPick" hidden accept=".csv,.tsv,.jsonl,.json,.txt">
        <div class="row"><button class="btn quiet" id="batchSample">Use the sample file (8 support tickets)</button><span class="grow"></span>
          <button class="btn primary" id="runBatch" ${batch.file ? "" : "disabled"}>Check all answers</button></div>
      </div>
      <div id="batchOut"></div>
    </div>`;
  wireSources(() => viewBatch());
  const zone = $("#batchDrop");
  zone.onclick = () => $("#batchPick").click();
  zone.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#batchPick").click(); } };
  zone.addEventListener("dragover", e => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", e => { e.preventDefault(); zone.classList.remove("over"); const f = e.dataTransfer.files[0]; if (f) setBatchFile(f); });
  $("#batchPick").onchange = (e) => { if (e.target.files[0]) setBatchFile(e.target.files[0]); };
  $("#batchSample").onclick = async () => { const s = await api("/api/sample"); batch.file = { name: "sample_batch.csv", text: s.batch_csv }; viewBatch(); };
  $("#runBatch").onclick = runBatch;
  drawBatch();
}
async function setBatchFile(f) { batch.file = { name: f.name, data: await fileToB64(f) }; viewBatch(); }
async function runBatch() {
  if (!lib.selected.size) { toast("Choose at least one source document first.", true); return; }
  const btn = $("#runBatch"); btn.disabled = true; btn.innerHTML = '<span class="spin"></span> Checking…';
  try {
    const data = batch.file.data ?? btoa(unescape(encodeURIComponent(batch.file.text)));
    batch.result = await api("/api/batch", { body: { document_ids: [...lib.selected], file: { name: batch.file.name, data } } });
    batch.open.clear(); drawBatch();
  } catch (e) { toast(e.message, true); }
  finally { btn.disabled = false; btn.textContent = "Check all answers"; }
}
function drawBatch() {
  const el = $("#batchOut"); if (!el) return;
  const r = batch.result;
  if (!r) { el.innerHTML = ""; return; }
  const s = r.summary, total = Object.values(s.verdicts).reduce((a, b) => a + b, 0) || 1;
  const rows = r.results.filter(x => batch.filter === "all" || (batch.filter === "fail" ? !x.pass : x.pass));
  el.innerHTML = `
    <div class="metrics">
      <div class="metric"><div class="v">${s.answers}</div><div class="l">answers checked</div><div class="h">${s.ms_per_answer} ms each</div></div>
      <div class="metric"><div class="v" style="color:var(--ok)">${pct(s.pass_rate)}</div><div class="l">passed</div><div class="h">${s.passed} of ${s.answers}</div></div>
      <div class="metric"><div class="v" style="color:var(--bad)">${s.failed}</div><div class="l">need review</div><div class="h">${s.verdicts.contradicted || 0} contradictions in total</div></div>
    </div>
    <div class="split" style="margin-top:14px">
      <div class="sheet pad"><h2>Claims by verdict</h2>
        <div class="stackbar" style="margin-top:12px">${ORDER.map(k => `<i style="width:${(s.verdicts[k] || 0) / total * 100}%;background:${VERDICT[k].color}" title="${VERDICT[k].label}: ${s.verdicts[k] || 0}"></i>`).join("")}</div>
        <div class="legend">${ORDER.map(k => `<span><i style="background:${VERDICT[k].color}"></i>${VERDICT[k].label} <b class="num">${s.verdicts[k] || 0}</b></span>`).join("")}</div></div>
      <div class="sheet pad"><h2>Policy lines most often contradicted</h2>
        ${s.most_contradicted.length ? `<ul class="hotlist" style="margin-top:8px">${s.most_contradicted.map(h => `<li><span class="n">${h.count}×</span><span><q>${esc(h.evidence)}</q>${h.source ? ` <span class="faint">${esc(h.source)}</span>` : ""}</span></li>`).join("")}</ul>` : `<p class="sub">No contradictions in this batch.</p>`}</div>
    </div>
    <div class="sheet" style="margin-top:14px">
      <div class="row pad" style="padding-bottom:10px"><h2 class="grow">Answers</h2>
        <div class="seg" role="group" aria-label="Filter">${["all", "fail", "pass"].map(f => `<button data-filter="${f}" aria-pressed="${batch.filter === f}">${{ all: "All", fail: "Need review", pass: "Passed" }[f]}</button>`).join("")}</div>
        <button class="btn" id="batchCsv">Export CSV</button></div>
      <table class="grid"><thead><tr><th>Id</th><th>Answer</th><th>Result</th><th class="r">Contradicted</th><th class="r">Unsupported</th></tr></thead><tbody>
      ${rows.map(x => `<tr class="click" data-open="${esc(x.id)}"><td class="num"><strong>${esc(x.id)}</strong></td><td style="font-family:var(--serif)">${esc(x.answer.length > 120 ? x.answer.slice(0, 117) + "…" : x.answer)}</td>
        <td><span class="result ${x.pass ? "pass" : "fail"}">${x.pass ? "Pass" : "Review"}</span></td><td class="r num">${x.counts.contradicted}</td><td class="r num">${x.counts.unsupported + x.counts.partially_supported}</td></tr>
        ${batch.open.has(x.id) ? `<tr class="expand"><td></td><td colspan="4"><div class="mini">${x.claims.map(c => `<div><span class="note ${c.verdict}" style="padding:0;border:0"><span class="tag">${icon(c.verdict)}${VERDICT[c.verdict].label}</span></span><span><span class="mk ${c.verdict}" style="font-family:var(--serif)">${esc(c.claim)}</span><br><span class="sub">${esc(c.reason)}</span></span></div>`).join("")}
          ${x.missing_required.map(f => `<div><strong class="warn">Missing</strong><span>${esc(f)}</span></div>`).join("")}</div></td></tr>` : ""}`).join("")}
      </tbody></table>
    </div>`;
  $$("[data-filter]", el).forEach(b => b.onclick = () => { batch.filter = b.dataset.filter; drawBatch(); });
  $$("[data-open]", el).forEach(tr => tr.onclick = () => { const id = tr.dataset.open; batch.open.has(id) ? batch.open.delete(id) : batch.open.add(id); drawBatch(); });
  $("#batchCsv").onclick = () => {
    const q = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const head = ["id", "result", "supported", "partially_supported", "unsupported", "contradicted", "problems", "answer"];
    const lines = [head.join(","), ...r.results.map(x => [x.id, x.pass ? "pass" : "review", x.counts.supported, x.counts.partially_supported, x.counts.unsupported, x.counts.contradicted,
      x.claims.filter(c => c.verdict !== "supported").map(c => `${VERDICT[c.verdict].label}: ${c.claim} (${c.reason})`).join(" | "), x.answer].map(q).join(","))];
    download("groundcheck-batch.csv", lines.join("\n"), "text/csv");
  };
}

/* ================================================================ HISTORY */
const hist = { q: "", outcome: "" };
async function viewHistory() {
  const [stats, list] = await Promise.all([api("/api/stats"), api(`/api/history?limit=100&q=${encodeURIComponent(hist.q)}&outcome=${hist.outcome}`)]);
  const max = Math.max(1, ...stats.per_day.map(d => d.pass + d.fail));
  const W = 700, H = 150, bw = W / stats.per_day.length;
  const chart = stats.per_day.map((d, i) => {
    const hp = d.pass / max * (H - 26), hf = d.fail / max * (H - 26), x = i * bw + bw * 0.18, w = bw * 0.64;
    const lbl = new Date(d.day + "T12:00").toLocaleDateString([], { day: "numeric", month: "short" });
    return `<g><title>${lbl}: ${d.pass} passed, ${d.fail} failed</title>
      <rect x="${x}" y="${H - 18 - hp}" width="${w}" height="${hp}" fill="var(--ok)" rx="2"/>
      <rect x="${x}" y="${H - 18 - hp - hf}" width="${w}" height="${hf}" fill="var(--bad)" rx="2"/>
      ${i % 2 === 0 ? `<text x="${x + w / 2}" y="${H - 3}" text-anchor="middle" font-size="11" fill="var(--ink-3)">${lbl}</text>` : ""}</g>`;
  }).join("");
  $("#view").innerHTML = `
    <div class="page-head"><div><h1>History</h1><p>Every saved check and every live stream, kept on this computer.</p></div><span class="spacer"></span>
      ${stats.checks ? `<button class="btn quiet danger" id="clearHist">Clear history</button>` : ""}</div>
    <div class="metrics">
      <div class="metric"><div class="v">${stats.checks}</div><div class="l">answers checked</div><div class="h">${stats.claims} claims in total</div></div>
      <div class="metric"><div class="v" style="color:var(--ok)">${pct(stats.pass_rate)}</div><div class="l">passed</div><div class="h">${stats.passed} passed, ${stats.failed} failed</div></div>
      <div class="metric"><div class="v" style="color:var(--bad)">${stats.verdicts.contradicted}</div><div class="l">contradictions caught</div><div class="h">${stats.verdicts.unsupported} unsupported claims</div></div>
      <div class="metric"><div class="v">${stats.documents}</div><div class="l">documents in library</div><div class="h"><a href="#/library">Manage library</a></div></div>
    </div>
    <div class="split" style="margin-top:14px">
      <div class="sheet pad chart"><h2>Last 14 days</h2><div class="legend" style="margin:4px 0 6px"><span><i style="background:var(--ok)"></i>Passed</span><span><i style="background:var(--bad)"></i>Failed</span></div>
        <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Checks per day">${chart}</svg></div>
      <div class="sheet pad"><h2>Policy lines most often contradicted</h2>
        ${stats.most_contradicted.length ? `<ul class="hotlist" style="margin-top:8px">${stats.most_contradicted.map(h => `<li><span class="n">${h.count}×</span><span><q>${esc(h.evidence)}</q>${h.source ? ` <span class="faint">${esc(h.source)}</span>` : ""}</span></li>`).join("")}</ul>` : `<p class="sub">Nothing yet. Contradicted policy lines will show here, so you know which rules the assistant gets wrong most.</p>`}</div>
    </div>
    <div class="sheet" style="margin-top:14px">
      <div class="row pad" style="padding-bottom:10px">
        <input type="search" id="hq" placeholder="Search answers or sources" value="${esc(hist.q)}" style="min-width:240px">
        <div class="seg" role="group" aria-label="Filter">${[["", "All"], ["fail", "Failed"], ["pass", "Passed"]].map(([k, l]) => `<button data-out="${k}" aria-pressed="${hist.outcome === k}">${l}</button>`).join("")}</div>
        <span class="grow"></span><span class="sub">${plural(list.total, "check")}</span></div>
      ${list.items.length ? `<table class="grid"><thead><tr><th>When</th><th>Answer</th><th>Sources</th><th>Result</th><th class="r">Claims</th><th></th></tr></thead><tbody>
        ${list.items.map(h => `<tr class="click" data-hist="${h.id}"><td class="faint" style="white-space:nowrap">${when(h.ts)}<br><span class="faint">${h.mode === "stream" ? "live stream" : "check"}</span></td>
          <td style="font-family:var(--serif)">${esc(h.answer.length > 110 ? h.answer.slice(0, 107) + "…" : h.answer)}</td>
          <td class="sub">${esc(h.sources.join(", "))}</td><td><span class="result ${h.passed ? "pass" : "fail"}">${h.passed ? "Pass" : "Fail"}</span></td>
          <td class="r num">${Object.values(h.counts).reduce((a, b) => a + b, 0)}</td>
          <td class="r"><button class="btn quiet danger" data-hdel="${h.id}" aria-label="Delete this check">Delete</button></td></tr>`).join("")}
      </tbody></table>` : `<div class="empty"><strong>${hist.q || hist.outcome ? "No checks match" : "No saved checks yet"}</strong>${hist.q || hist.outcome ? "Try a different search." : 'Use "Check and save" or a live stream on the Check screen.'}</div>`}
    </div>`;
  let t; $("#hq").oninput = (e) => { clearTimeout(t); t = setTimeout(() => { hist.q = e.target.value; viewHistory().then(() => { const i = $("#hq"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); }); }, 250); };
  $$("[data-out]").forEach(b => b.onclick = () => { hist.outcome = b.dataset.out; viewHistory(); });
  $$("[data-hdel]").forEach(b => b.onclick = async (e) => { e.stopPropagation(); await api(`/api/history/${b.dataset.hdel}`, { method: "DELETE" }); toast("Deleted."); viewHistory(); });
  $$("[data-hist]").forEach(tr => tr.onclick = async () => {
    const h = await api(`/api/history/${tr.dataset.hist}`);
    await lib.load();
    const ids = h.sources.map(n => lib.docs.find(d => d.name === n)?.id).filter(Boolean);
    if (ids.length) { lib.selected = new Set(ids); lib.save(); }
    check.answer = h.answer; store.set("answer", h.answer); check.mode = "type"; store.set("mode", "type");
    check.result = { answer: h.answer, claims: h.report.claims, skipped: h.report.skipped || [], report: h.report };
    check.selected = null; check.log = [{ t: null, k: "opened", d: `Saved check from ${when(h.ts)}` }];
    location.hash = "#/check";
    if (ids.length < h.sources.length) toast("Some sources from this check are no longer in your library.", true);
  });
  const clr = $("#clearHist");
  if (clr) clr.onclick = async () => { if (!confirm("Delete every saved check? Your library is not affected.")) return; await api("/api/history", { method: "DELETE" }); toast("History cleared."); viewHistory(); };
}

/* ================================================================ QUALITY */
async function viewQuality() {
  $("#view").innerHTML = `<div class="page-head"><div><h1>Quality</h1><p>How well the checker does on claims labelled by hand. The test set was written before the checker ever saw it, and was not tuned against.</p></div></div><div class="empty"><span class="spin"></span> Measuring…</div>`;
  const q = await api("/api/quality");
  if (route() !== "quality") return;
  const t = q.test, full = t.full, st = q.stress;
  const ab = Object.entries(t.ablation);
  const KEYS = ["supported", "partially_supported", "unsupported", "contradicted"], SHORT = { supported: "Supported", partially_supported: "Partly", unsupported: "Not in sources", contradicted: "Contradicts" };
  const cmax = Math.max(...KEYS.flatMap(g => KEYS.map(p => full.confusion[g][p])));
  $("#view").innerHTML = `
    <div class="page-head"><div><h1>Quality</h1><p>How well the checker does on claims labelled by hand. The test set was written before the checker ever saw it, and was not tuned against.</p></div></div>
    <div class="metrics">
      <div class="metric"><div class="v" style="color:var(--ok)">${pct(full.binary.recall)}</div><div class="l">of wrong claims caught</div><div class="h">held-out test set, ${t.n} claims</div></div>
      <div class="metric"><div class="v">${pct(full.binary.precision)}</div><div class="l">of flags were right</div><div class="h">few false alarms</div></div>
      <div class="metric"><div class="v">${pct(full.accuracy)}</div><div class="l">exact verdict right</div><div class="h">all four verdicts must match</div></div>
      <div class="metric"><div class="v">${st.caught}/${st.tried}</div><div class="l">deliberately broken answers caught</div><div class="h">${st.false_alarms.length} false alarm on ${st.seeds} correct ones</div></div>
    </div>
    <div class="split" style="margin-top:14px">
      <div class="sheet pad"><h2>What each step is worth</h2><p class="sub" style="margin:4px 0 14px">Exact-verdict accuracy on the test set with one step switched off at a time.</p>
        <div class="bars">${ab.map(([k, m]) => `<div class="b ${k === "full" ? "hl" : ""}"><span>${esc(k === "full" ? "Full checker" : k.startsWith("-") ? "Without " + k.slice(2) : "Words only (baseline)")}</span><div class="track"><i style="width:${m.accuracy * 100}%"></i></div><span class="num r">${pct(m.accuracy)}</span></div>`).join("")}</div>
        <table class="grid" style="margin-top:16px"><thead><tr><th>Setup</th><th class="r">Caught</th><th class="r">Right when flagged</th></tr></thead><tbody>
          ${ab.map(([k, m]) => `<tr><td>${esc(k === "full" ? "Full checker" : k.startsWith("-") ? "Without " + k.slice(2) : "Words only (baseline)")}</td><td class="r num">${pct(m.recall)}</td><td class="r num">${pct(m.precision)}</td></tr>`).join("")}</tbody></table></div>
      <div class="stack">
        <div class="sheet pad"><h2>Where verdicts land</h2><p class="sub" style="margin:4px 0 12px">Rows are the correct verdict, columns what the checker said.</p>
          <div class="matrix"><div class="h"></div>${KEYS.map(k => `<div class="h">${SHORT[k]}</div>`).join("")}
            ${KEYS.map(g => `<div class="h" style="text-align:left">${SHORT[g]}</div>${KEYS.map(p => { const v = full.confusion[g][p]; const a = cmax ? v / cmax : 0;
              return `<div style="background:color-mix(in srgb, ${g === p ? "var(--ok)" : "var(--bad)"} ${Math.round(a * 70)}%, var(--well))">${v}</div>`; }).join("")}`).join("")}</div></div>
        <div class="sheet pad"><h2>Stress test</h2><p class="sub" style="margin:4px 0 12px">Correct answers broken on purpose, by type of mistake.</p>
          <div class="bars">${Object.entries(st.per_type).map(([k, v]) => `<div class="b"><span>${esc(k.replace(/_/g, " "))}</span><div class="track"><i style="width:${v.tried ? v.caught / v.tried * 100 : 0}%;background:var(--ok)"></i></div><span class="num r">${v.caught}/${v.tried}</span></div>`).join("")}</div>
          ${st.missed.map(m => `<p class="sub" style="margin-top:10px">Passed: “${esc(m.text)}”. That one is still correct ($150 is over $50), so passing it is right.</p>`).join("")}</div>
      </div>
    </div>
    <div class="sheet" style="margin-top:14px"><div class="pad" style="padding-bottom:6px"><h2>Mistakes on the test set</h2><p class="sub" style="margin:4px 0 0">Kept visible on purpose. Most need reasoning about rules the policy implies but never states.</p></div>
      <table class="grid"><thead><tr><th>Claim</th><th>Correct</th><th>Checker said</th></tr></thead><tbody>
      ${t.errors.map(e => `<tr><td style="font-family:var(--serif)">${esc(e.claim)}</td><td>${VERDICT[e.gold].label}</td><td><span style="color:${VERDICT[e.predicted].color};font-weight:600">${VERDICT[e.predicted].label}</span></td></tr>`).join("")}
      </tbody></table></div>`;
}

/* ================================================================ start */
(async () => {
  try {
    const h = await api("/api/health");
    if (h.auth && !h.signed_in) { location.replace("/login"); return; }
    $("#health").textContent = h.browser ? `Version ${h.version}. Runs in your browser; nothing is uploaded.`
      : h.public ? `Version ${h.version}. Public demo: your documents are visible only to you and are deleted after a day without use.`
      : `Version ${h.version}. ${h.auth ? "Protected by an access key" + (h.tls ? " over HTTPS" : "") + "." : "Runs on this computer; nothing is sent anywhere."}`;
    if (h.auth) {
      const out = document.createElement("button");
      out.className = "rail-out"; out.textContent = "Sign out";
      out.onclick = async () => { await api("/api/logout", { body: {} }); location.replace("/login"); };
      $("#health").after(out);
    }
  } catch { /* offline */ }
  if (!location.hash) location.hash = "#/check";
  await navigate();
})();
