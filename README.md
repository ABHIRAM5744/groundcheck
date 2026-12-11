# GroundCheck

**Is this AI answer grounded in the policy, or did the assistant make something up?**

**Live server: https://groundcheck-worp.onrender.com** (every feature, including the live API; each visitor gets a private workspace)
**Live demo without a server: https://abhiram5744.github.io/groundcheck/** (runs in your browser; nothing you add is uploaded)

GroundCheck checks what a support assistant (or a human agent on a call) says against your own documents: policies, FAQs, scripts. Every claim gets a verdict, the exact sentence of evidence, the file it came from, and a plain-English reason. A pass/fail gate decides whether the answer is safe to send.

It is a complete local app: a proof-reading desk with margin notes, a document library, real-time checking of streaming answers and live call transcripts, batch checking of exported conversations, a history dashboard, and a quality page with its own measured accuracy.

No paid API, no model, no dependencies: Python 3.10+ standard library only. It runs on your computer, keeps everything in a local SQLite file, takes milliseconds per answer (even against a 120-page PDF), and is fully deterministic. It is **secure by default** (see [Security](#security)).

![The check screen: each claim marked like a proof, with the evidence highlighted in the source PDF](docs/check.png)

## Start

```bash
python -m groundcheck serve --open     # the app, at http://127.0.0.1:8080
python -m unittest                     # 112 tests
```
On Windows use `py` instead of `python` if needed. The first run puts a sample returns policy in your library.

## What it does

| Screen | What it does |
|---|---|
| **Check** | Paste an answer and it is checked as you type. Each sentence is marked like a proof (wavy red: contradicts the source; dotted ochre: partly supported; dashed grey: not in the sources) with a margin note explaining why. Click a sentence and the source document opens beside it with the evidence highlighted. **Live stream** replays the answer token by token and marks each claim the moment its sentence ends; the stamp switches to FAILING at the first contradiction, and "What the checker did" lists every step with timings. Speaker filter for transcripts (`Agent:` lines only), required facts, strict or lenient gate, export as a Markdown report or JSON. |
| **Library** | Your documents. You can drop files **anywhere in the app**, use the file picker, or paste text. Formats: PDF, Word (.docx and older .doc), Excel, PowerPoint, OpenDocument, RTF, TXT, Markdown, HTML, CSV and JSON, up to 20 MB each. You can preview exactly what text was extracted. Images and scanned PDFs get a clear message rather than a silent failure. |
| **Batch** | Check a whole export at once (CSV / JSONL / JSON / text). It shows the pass rate, verdicts across all answers, the **policy lines most often contradicted**, and expandable rows, and can export to CSV. |
| **History** | Every saved check and stream, with search and pass/fail filters, a 14-day chart and the most contradicted policy lines. Click a row to reopen it. |
| **Quality** | The checker's own measured accuracy on a held-out labelled set: catch rate, precision, a confusion matrix, an ablation of each step, the stress test, and every mistake. |

![Live stream of a call transcript: only the agent's lines are checked, and the gift-card claim is caught as an exception to the 30-day rule](docs/live-stream.png)

![Batch: eight support tickets, with the policy lines the bot gets wrong most](docs/batch.png)

## Live versions

**https://groundcheck-worp.onrender.com** runs the real server on Render's free plan, started from [`render.yaml`](render.yaml) with `serve --public --behind-proxy`. Every feature works there, including the live-session API that a chatbot or call system can push text into, and all of the security controls. Because it is public, there is no access key; instead each visitor gets a **private workspace** (a random, HttpOnly cookie). Other visitors can't see your documents or history (tested in `tests/test_public.py`), and each workspace has storage limits. Idle workspaces are deleted after a day, and the free plan's disk is cleared when the service restarts. The free plan sleeps when unused, so the first visit can take up to a minute to wake it.

**https://abhiram5744.github.io/groundcheck/** is the same app, deployed to GitHub Pages on every push. There is no server: `site/backend.js` loads Python in the browser with [Pyodide](https://pyodide.org) and runs the real `groundcheck` package, answering the app's API calls through `groundcheck/browser.py`. Your library and history are kept in that browser's local storage, and no document or answer is ever uploaded. The first visit downloads Python once (about 10 MB). Because it runs entirely in the visitor's browser, the server-side controls (access key, rate limits) are not needed there; the page still sets a strict Content-Security-Policy.

## Command line

```bash
# check an answer against your files (exit code 1 if the gate fails, for pipelines)
python -m groundcheck check -r returns-policy.pdf -r faq.docx -a answer.txt [--json] [--gate lenient] [--require "..."]

# real time: replay an answer, follow a transcript that is still being written, or pipe text in
python -m groundcheck watch -r policy.pdf --simulate data/sample_answer.txt
python -m groundcheck watch -r policy.pdf --follow call.txt --speaker Agent
some-transcriber | python -m groundcheck watch -r policy.pdf

python -m groundcheck eval [--split test]     # accuracy, ablation, confusion matrix
python -m groundcheck stress                  # break correct answers on purpose, count catches
python -m groundcheck serve [--port 8080] [--db FILE] [--open]
python -m groundcheck serve --host 0.0.0.0 --cert cert.pem --key key.pem --token "<long key>"   # share on your network
```

## API

Everything the app does is available over HTTP (see `groundcheck/server.py` for the full list).

| | |
|---|---|
| `POST /api/check` | `document_ids` (or `documents` / `reference`), `answer`, `required`, `gate`, `speakers`, `save`: returns the report |
| `POST /api/stream` | same, plus `cps`: returns Server-Sent Events (`ready`, `token`, `parsed`, `verdict`, `skipped`, `summary`) |
| `POST /api/sessions`, `POST /api/sessions/<id>/feed` | push a live transcript in chunk by chunk and get verdicts back as each sentence completes |
| `POST /api/batch` | `items` or a `file` (CSV / JSONL / JSON / text): returns per-answer results and a summary |
| `GET/POST/DELETE /api/documents` | the library (upload as base64 or pasted text) |
| `GET /api/history`, `/api/stats`, `/api/quality` | history, dashboard numbers, measured quality |

In Python:

```python
from groundcheck.loaders import load_path
from groundcheck.stream import StreamingChecker

checker = StreamingChecker([load_path("policy.pdf")], speakers=["agent"])
for chunk in transcript_chunks:
    for event in checker.feed(chunk):
        if event["type"] == "verdict" and event["verdict"] == "contradicted":
            alert(event["claim"], event["evidence"], event["evidence_source"])
report = checker.finish()[-1]
```

## Security

GroundCheck handles documents a company may treat as confidential, so it is safe by default. [SECURITY.md](SECURITY.md) has the full threat model.

| Threat | Control |
|---|---|
| Another website you visit drives the app through your browser (CSRF, DNS rebinding) | host-name allowlist (`421`); every change must be same-origin JSON (`403` / `415`); no CORS |
| Script injection through a document, file name or answer | everything HTML-escaped; strict Content-Security-Policy (`script-src 'self'`, no inline script, no `eval`, `frame-ancestors 'none'`) |
| Someone on your network | an access key is required automatically when the app listens beyond `127.0.0.1`: constant-time check, signed `HttpOnly; SameSite=Strict` session cookie, lockout after 5 wrong keys, optional HTTPS with HSTS |
| Hostile uploads | zip-bomb and PDF-bomb budgets, content-type checks, safe file names, no XML entity expansion |
| Flooding | per-address rate limit (`429`), size caps on every field, 30-second read timeout, a cap on requests in flight (`503`) |
| Information leaks | generic `500` errors with no stack traces; no version in headers; database private to your user account; parameterised SQL |

`tests/test_security.py` proves each control with real requests (20 tests). GitHub runs CodeQL on every push.

The source code is deliberately **not** obfuscated. Browser code can always be read by the browser that runs it, so hiding it adds no security, and a reviewer must be able to read every line. The protection lives on the server, where it can't be bypassed.

## How it works

```
answer or transcript (whole, or streamed: each claim is checked the moment it ends)
   │
   ├─ split into claims, skip greetings and other speakers
   │
   └─ for each claim:
        1. normalise   synonyms, units, comparators, quantifiers, speaker label
        2. retrieve    best sentence across all documents (coverage → number kind → BM25)
        3. topic       < 50% coverage → unsupported (off topic < 20%)
        4. exceptions  another sentence covers the claim's specific subject with the
                       opposite meaning ("gift cards cannot be returned") → contradicted
           polarity    negated on one side only → contradicted
        5. scope       "all" vs "most" → contradicted
        6. numbers     same kind, different value or limit → contradicted
        7. coverage    ≥ 75% → supported, else partial
```

The normalisation step does the work that plain word-overlap can't:

| Problem | Example | Handled by |
|---|---|---|
| Paraphrase | "send products back" = "return items" | phrase + concept lexicon (`text.py`) |
| Units | "two weeks" = 14 days ≠ "30 days"; "a month" = 30 days | number words, unit conversion |
| Times and money | "5pm" ≠ "6pm"; "$50" = "50 dollars" | clock and money parsing |
| Limits | "a $75 order" satisfies "orders over $50" | comparator check |
| Negation logic | "can't be returned **after** 30 days" = "can return **within** 30 days" | negated limits flip (`>` ↔ `≤`) |
| Overgeneralising | "**all** items can be returned" vs "**most** items" | quantifier check |
| Exceptions | "gift cards can be returned within 30 days" vs a 30-day rule **plus** "gift cards cannot be returned" | exception check |

Every step can be switched off through `Config`, which is how the ablation below is measured.

## How well it works

`data/labelled.json` holds 65 single-claim answers, each labelled by hand. Measuring honestly took two rounds:

- **Round 1.** I built the checker on 21 claims (d01–d21) and held out 22 (t01–t22). It scored 64% exact on them and caught 93% of wrong claims. I then studied its mistakes, so those 22 claims stopped being a fair test and became development data.
- **Round 2.** Before running anything on them, I wrote 22 **new** claims (t23–t44) as the test set. I measured the old checker on them once (41% exact, 92% caught, 67% precision). Then I added four general rules that had been planned from the round-1 mistakes, and scored the test set once more. Nothing has been tuned against it.

**Held-out test set, round 2** (`python -m groundcheck eval --split test`):

| config | accuracy | macro-F1 | catch rate | precision |
|---|---|---|---|---|
| **full** | **55%** | **0.58** | **92%** | **67%** |
| − synonyms | 45% | 0.49 | 92% | 63% |
| − units | 45% | 0.49 | 92% | 67% |
| − comparators | 50% | 0.57 | 92% | 67% |
| − quantifiers | 55% | 0.58 | 92% | 67% |
| − windows | 55% | 0.58 | 92% | 67% |
| baseline (words only) | 36% | 0.40 | 92% | 63% |

*Catch rate* is the share of wrong claims the gate flags. *Precision* is the share of flags that were right. On new wordings it still flags 92% of wrong claims, but only two thirds of its flags are right. False alarms on paraphrases are the main weakness, as described below. On development data the same code gets 91% exact, 100% caught and 96% precision; the gap between the two is the honest measure of how much a hand-written lexicon generalises.

The four round-2 rules lifted exact accuracy on the new claims from 41% to 55%:

| Rule | Example it fixes |
|---|---|
| Opposite words | "used items can be returned" vs "items must be **un**used" |
| Days of the week | "phone support on Saturdays" or "24/7" vs "9am to 6pm on **weekdays**" |
| Price vs free | "exchanges cost $5" vs "at **no extra cost**" |
| Wrong figure in loose wording | "refunds go back to your card within **3** business days" vs "**5** business days" |

**Stress test** (`python -m groundcheck stress`): 17 correct development answers, each broken in up to 7 ways.

| mutation | caught |
|---|---|
| number swap (30 → 60 days) | 8/9 |
| unit swap (days → weeks) | 3/3 |
| negation flip (can ↔ cannot) | 9/9 |
| quantifier escalation (most → all) | 2/2 |
| time shift (9am → 11am) | 2/2 |
| channel swap (email → WhatsApp) | 3/3 |
| invented promise appended | 17/17 |
| **total** | **44/45 (98%)** |

The one "miss" is really correct behaviour. Doubling "$75 order" to "$150 order" still qualifies for free shipping over $50, so passing it is right.

## Where it gets it wrong

These are the 10 errors on the round-2 test set, grouped by cause:

1. **False alarms on new wordings** (5 of 10). Correct answers phrased in ways the lexicon doesn't know are flagged:
   - "final sale" and "items must be in their original packaging to be returned" are called *contradicted*, because the exception rule and the negation check over-fire on them.
   - "may not be refunded", "24 hours a day" and "after we receive the item" come out only *partially* supported.
   - "the card you paid with" isn't matched to "original payment method", so that claim is *unsupported*.
2. **Rules the policy implies but never states** (3). "Refunds are paid as store credit" isn't recognised as clashing with "refunds go to the original payment method". "Orders on Sunday ship the same day" and "$8 shipping under $50" are called *contradicted* when the policy is really silent on them.
3. **A conditional read as universal** (1). "Return shipping is always free" passes, although it's only free over $50.
4. **Paraphrase of the main subject** (1). "card you paid with" vs "payment method" (also counted above).

Also: the thresholds (50% / 75%) are hard cut-offs; the lexicon is hand-written for this domain; and the labelled set is small and labelled by one person.

## What I'd change with more time

**Add a small local entailment (NLI) model as a second opinion, and keep the rule layer as a hard check.** With real-time checking, the fast rule layer would flag instantly and the model would confirm or clear the flag a moment later. Most remaining errors are implied rules and open-vocabulary paraphrase, which is exactly what NLI models are trained on. The rule layer should stay on top, because models are unreliable on precise numbers, units and times, which is where the rules are strongest. The evaluation harness is already built to measure that change: add the model as another `Config` flag and compare it in the ablation table.

Next after that: grow the labelled set with real (anonymised) transcripts and have a second person label it, so agreement between labellers can be measured.

## Project layout

```
groundcheck/
  text.py        sentence → concepts, quantities, negation, quantifier; claim splitting; speaker labels
  verify.py      multi-document reference, retrieval, verdict rules, required facts, gate
  stream.py      StreamingChecker: incremental, real-time checking (same verdicts as batch)
  loaders.py     PDF (built-in reader, or pypdf if installed), DOCX, DOC, XLSX, PPTX, ODT, RTF, HTML, MD, TXT, CSV, JSON
  batch.py       many answers at once
  store.py       SQLite library and history (~/.groundcheck/groundcheck.db)
  evaluate.py    metrics, ablation, confusion matrix, quality report
  stress.py      mutation-based stress test
  server.py      web app + JSON / Server-Sent Events API + live sessions
  security.py    headers, host check, CSRF, access key and sessions, rate limiting
  static/        the app (vanilla HTML, CSS, JS; no build step, no external requests)
  browser.py     the same API answered inside the browser, for the live demo
  __main__.py    CLI: serve, check, watch, eval, stress
data/            sample policy, answer, call transcript, batch CSV, labelled evaluation set
tests/           112 tests: rules, every file format, streaming == batch, watch command, every security control,
                 library/history/batch/quality API, and regression guards on held-out quality
site/            live demo: loads the real Python package with Pyodide (WebAssembly) on GitHub Pages
docs/            screenshots
SECURITY.md      threat model and every control
```

## Where this connects to frty2

A real-time pass/fail gate with evidence is the same shape as the checks frty2 describes. Assure's pass-or-fail checks could verify what an agent said on a call against the script or policy (the transcript is the "answer"). Academy's tutor answers could be grounded against course material. WAWM's assistants could gate a reply before it is sent. Live sessions (`/api/sessions/<id>/feed`) take a call transcript as it is produced, with only the agent's lines checked; `/api/check` and the CLI exit code fit a pre-send pipeline.

## How I used the coding agent

I used Claude (Anthropic) instead of Codex. I gave it the brief and asked it to plan and build a deterministic checker, then pushed for more: real-time checking, policy file uploads, a full web app, batch checking, a quality report and security hardening. It wrote the code, tests and evaluation; I reviewed, ran and tested it. During verification a new "exception" rule wrongly flagged "non-refundable" as a contradiction, so it was narrowed to prohibitions only, and a slow path on large documents was fixed with an index. I chose to keep the checker's mistakes on the held-out test set visible instead of tuning the code to hide them.
