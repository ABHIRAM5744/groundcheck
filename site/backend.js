/* GroundCheck live demo: runs the real Python checker in your browser with Pyodide
   (Python compiled to WebAssembly) and answers the app's /api/* requests locally.
   Your documents and history stay in this browser (localStorage); nothing is uploaded. */
"use strict";
(() => {
  const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.27.2/full/";
  const FILES = ["groundcheck/__init__.py", "groundcheck/text.py", "groundcheck/verify.py", "groundcheck/stream.py",
    "groundcheck/loaders.py", "groundcheck/batch.py", "groundcheck/evaluate.py", "groundcheck/stress.py",
    "groundcheck/browser.py", "data/policy.txt", "data/sample_answer.txt", "data/sample_transcript.txt",
    "data/sample_batch.csv", "data/labelled.json"];
  const KEY = "gc.demo.state";
  const nativeFetch = window.fetch.bind(window);
  const status = (t) => { const el = document.getElementById("bootmsg"); if (el) el.textContent = t; };

  let py, gb;
  const ready = (async () => {
    status("Loading Python…");
    await new Promise((res, rej) => {
      const s = document.createElement("script");
      s.src = PYODIDE + "pyodide.js"; s.crossOrigin = "anonymous"; s.onload = res;
      s.onerror = () => rej(new Error("Could not load Python from the CDN. Check your connection and reload."));
      document.head.appendChild(s);
    });
    py = await window.loadPyodide({ indexURL: PYODIDE });
    status("Loading GroundCheck…");
    py.FS.mkdirTree("/home/pyodide/groundcheck"); py.FS.mkdirTree("/home/pyodide/data");
    await Promise.all(FILES.map(async (f) => {
      const r = await nativeFetch(f, { cache: "no-cache" });
      if (!r.ok) throw new Error(`missing ${f}`);
      py.FS.writeFile("/home/pyodide/" + f, new Uint8Array(await r.arrayBuffer()));
    }));
    py.runPython(`
import sys, json
sys.path.insert(0, "/home/pyodide")
import groundcheck.browser as gb
def _feed(sid, text): return json.dumps(gb.stream_feed(sid, text))
def _finish(sid): return json.dumps(gb.stream_finish(sid))
`);
    let saved = null; try { saved = localStorage.getItem(KEY); } catch { /* private mode */ }
    py.globals.get("gb").import_state(saved);
    gb = py.globals;
    const veil = document.getElementById("boot"); if (veil) veil.remove();
  })().catch((e) => { status(e.message); throw e; });

  const save = () => { try { localStorage.setItem(KEY, py.globals.get("gb").export_state()); } catch { /* full or private */ } };
  const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));

  function stream(body, signal) {
    const g = py.globals.get("gb");
    let start;
    try { start = JSON.parse(py.globals.get("json").dumps(g.stream_start({}, py.toPy(body)))); }
    catch (e) { return json(400, { error: String(e.message || e).split("\n").filter(Boolean).pop() }); }
    const enc = new TextEncoder(), cps = Math.max(5, Math.min(+body.cps || 60, 5000));
    let stopped = false;
    const rs = new ReadableStream({
      async start(ctl) {
        const t0 = performance.now(), t = () => +((performance.now() - t0) / 1000).toFixed(3);
        const emit = (k, d) => ctl.enqueue(enc.encode(`event: ${k}\ndata: ${JSON.stringify(d)}\n\n`));
        signal?.addEventListener("abort", () => { stopped = true; py.globals.get("gb").stream_cancel(start.id);
          try { ctl.error(new DOMException("Stopped", "AbortError")); } catch { /* closed */ } });
        emit("ready", start.ready);
        for (const tok of start.tokens) {
          await sleep(tok.length / cps * 1000);
          if (stopped) return;
          emit("token", { text: tok, t: t() });
          for (const ev of JSON.parse(py.globals.get("_feed")(start.id, tok))) emit(ev.type, { ...ev, t: t() });
        }
        if (stopped) return;
        for (const ev of JSON.parse(py.globals.get("_finish")(start.id))) emit(ev.type, { ...ev, t: t() });
        save(); ctl.close();
      },
      cancel() { stopped = true; },
    });
    return new Response(rs, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  }

  window.fetch = async (input, init = {}) => {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    if (url.origin !== location.origin || !url.pathname.includes("/api/")) return nativeFetch(input, init);
    await ready;
    const path = url.pathname.slice(url.pathname.indexOf("/api/"));
    const method = (init.method || "GET").toUpperCase();
    const body = init.body ? JSON.parse(init.body) : {};
    if (path === "/api/stream") return stream(body, init.signal);
    if (path === "/api/logout" || path === "/api/login") return json(200, { ok: true });
    await sleep(0);                                         // let the page paint before heavy work
    const out = JSON.parse(py.globals.get("gb").handle(method, path, JSON.stringify(Object.fromEntries(url.searchParams)),
                                                       init.body || ""));
    if (method !== "GET") save();
    return json(out.status, out.body);
  };
})();
