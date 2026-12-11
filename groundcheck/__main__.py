"""Command line.

  python -m groundcheck                         demo on the sample answer
  python -m groundcheck check -r REF [-r REF2] -a ANSWER
                                                check an answer; REF can be .txt .md .html .docx .pdf .csv .json
  python -m groundcheck watch -r REF [--follow FILE | --simulate FILE] [--speaker agent]
                                                real time: verdicts appear as each sentence ends
  python -m groundcheck eval [--split test]     accuracy, ablation, confusion matrix
  python -m groundcheck stress                  break correct answers, count catches
  python -m groundcheck serve [--port 8000]     local web page
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import time

from . import evaluate, stress
from .loaders import LoadError, load_path
from .stream import StreamingChecker, tokens
from .verify import check

DATA = Path(__file__).resolve().parent.parent / "data"

# Windows consoles: allow any character in documents to print, and turn on colour support
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
if os.name == "nt":
    os.system("")                      # enables ANSI colour codes in cmd.exe / PowerShell
_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None
_TAG = {"supported": ("32", "SUPPORTED"), "partially_supported": ("33", "PARTIAL  "),
        "unsupported": ("90", "UNSUPPORTED"), "contradicted": ("31", "CONTRADICTED")}


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def render(report: dict) -> str:
    g = report["gate"]
    head = _c("42;30" if g["pass"] else "41;37", " PASS " if g["pass"] else " FAIL ")
    lines = [f"{head} {report['overall']}  ({g['policy']} gate)"]
    lines += [f"       - {r}" for r in g["reasons"]]
    for c in report["claims"]:
        code, tag = _TAG[c["verdict"]]
        lines.append(f"\n  {_c(code, tag.strip()):<12} {c['score']:.2f}  {c['claim']}")
        lines.append(f"      why: {c['reason']}")
        if c["evidence"]:
            src = f" [{c['evidence_source']}]" if c.get("evidence_source") else ""
            lines.append(f"      evidence{src}: {c['evidence']}")
    for fact in report["missing_required"]:
        lines.append(f"\n  {_c('35', 'MISSING')}  required fact not in the answer: {fact}")
    return "\n".join(lines)


def _read(path: str) -> str:
    return sys.stdin.read() if path == "-" else load_path(path).text


def _references(paths: list) -> list:
    docs = [load_path(p) for p in paths]
    for d in docs:
        pages = f", {d.pages} pages" if d.pages else ""
        print(_c("90", f"loaded {d.name} ({d.kind}, {d.words} words{pages})"), file=sys.stderr)
    return docs


def _live_line(ev: dict, t0: float) -> str:
    stamp = _c("90", f"[{time.perf_counter() - t0:6.2f}s]")
    if ev["type"] == "skipped":
        return f"{stamp} {_c('90', 'skip')}         {ev['claim']}  {_c('90', '(' + ev['reason'] + ')')}"
    code, tag = _TAG[ev["verdict"]]
    detail = _c("90", f"{ev['reason']}  ({ev['ms']} ms)")
    return f"{stamp} {_c(code, tag.strip()):<12} {ev['claim']}\n{' ' * 23}{detail}"


def watch(args) -> int:
    """Check text live: a file that is still being written, a simulated stream, or stdin."""
    docs = _references(args.reference)
    checker = StreamingChecker(docs, args.require, gate=args.gate, speakers=args.speaker or None)
    print(_c("90", f"indexed {len(checker.ref.units)} sentences in {checker.index_ms} ms; waiting for text...  (Ctrl+C to stop)"))
    t0 = time.perf_counter()

    def show(events):
        for ev in events:
            if ev["type"] in ("verdict", "skipped"):
                print(_live_line(ev, t0), flush=True)

    try:
        if args.simulate:
            for tok in tokens(_read(args.simulate)):
                time.sleep(len(tok) / args.cps)
                show(checker.feed(tok))
        elif args.follow:
            path = Path(args.follow)
            pos = 0
            while True:
                if path.exists():
                    size = path.stat().st_size
                    if size < pos:
                        pos = 0                                  # file was replaced
                    if size > pos:
                        with path.open("rb") as f:
                            f.seek(pos)
                            chunk = f.read()
                        pos += len(chunk)
                        show(checker.feed(chunk.decode("utf-8", "replace")))
                time.sleep(0.25)
        else:
            for line in sys.stdin:
                show(checker.feed(line))
    except KeyboardInterrupt:
        pass
    events = checker.finish()
    show(events)
    print("\n" + render(events[-1]))
    return 0 if events[-1]["gate"]["pass"] else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="groundcheck", description="Check which claims in an AI answer a reference supports.")
    sub = ap.add_subparsers(dest="cmd")

    c = sub.add_parser("check", help="check an answer against a reference")
    c.add_argument("-r", "--reference", required=True, action="append", help="policy file (repeat for several)")
    c.add_argument("-a", "--answer", required=True, help="answer file, or '-' for stdin")
    c.add_argument("--require", action="append", default=[], help="a fact the answer must contain (repeatable)")
    c.add_argument("--gate", choices=["strict", "lenient"], default="strict")
    c.add_argument("--json", action="store_true")

    w = sub.add_parser("watch", help="real-time: verdicts appear as each sentence is completed")
    w.add_argument("-r", "--reference", required=True, action="append", help="policy file (repeat for several)")
    src = w.add_mutually_exclusive_group()
    src.add_argument("--follow", metavar="FILE", help="watch a transcript file that is still being written")
    src.add_argument("--simulate", metavar="FILE", help="replay a file as a live stream")
    w.add_argument("--cps", type=float, default=40, help="characters per second for --simulate (default 40)")
    w.add_argument("--speaker", action="append", help="only check lines from this speaker, e.g. --speaker Agent")
    w.add_argument("--require", action="append", default=[])
    w.add_argument("--gate", choices=["strict", "lenient"], default="strict")

    e = sub.add_parser("eval", help="score the checker on the labelled set")
    e.add_argument("--split", choices=["dev", "test", "all"], default="all")
    e.add_argument("--json", action="store_true")

    sub.add_parser("stress", help="mutate correct answers and count how many are caught")

    s = sub.add_parser("serve", help="local web page")
    s.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8080)))
    s.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 to allow other devices on your network")
    s.add_argument("--db", help="library/history database (default ~/.groundcheck/groundcheck.db; ':memory:' = keep nothing)")
    s.add_argument("--open", action="store_true", help="open the app in your browser")
    s.add_argument("--auth", action="store_true", help="require the access key even on this computer "
                                                       "(always on when --host makes it reachable from the network)")
    s.add_argument("--token", default=os.environ.get("GROUNDCHECK_TOKEN"), help="access key (default: random each start)")
    s.add_argument("--allow-host", action="append", default=[], help="extra host name allowed in requests, e.g. my-pc.local")
    s.add_argument("--cert", help="TLS certificate file (PEM) to serve over HTTPS")
    s.add_argument("--key", help="TLS private key file (PEM)")
    s.add_argument("--public", action="store_true", help="open to anyone (for hosting a demo): no access key, a private "
                                                         "workspace per visitor, storage limits")
    s.add_argument("--behind-proxy", action="store_true", help="running behind a hosting proxy that terminates HTTPS "
                                                               "(trust X-Forwarded-For / X-Forwarded-Proto)")

    args = ap.parse_args(argv)

    try:
        return _run(args)
    except (LoadError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _run(args) -> int:
    if args.cmd == "watch":
        return watch(args)
    if args.cmd == "check":
        report = check(_references(args.reference), _read(args.answer), args.require, gate=args.gate)
        print(json.dumps(report, indent=2) if args.json else render(report))
        return 0 if report["gate"]["pass"] else 1
    if args.cmd == "eval":
        result = evaluate.evaluate(args.split)
        print(json.dumps(result, indent=2) if args.json else evaluate.render(result))
        return 0
    if args.cmd == "stress":
        print(stress.render(stress.run()))
        return 0
    if args.cmd == "serve":
        from .server import serve
        if bool(args.cert) != bool(args.key):
            print("error: --cert and --key go together", file=sys.stderr)
            return 2
        hosts = args.allow_host + [os.environ.get("RENDER_EXTERNAL_HOSTNAME", "")]
        serve(args.port, args.host, args.db, args.open, auth=True if args.auth or args.token else None,
              token=args.token, allowed_hosts=hosts, cert=args.cert, key=args.key,
              public=args.public, behind_proxy=args.behind_proxy)
        return 0

    # default: demo
    reference = (DATA / "policy.txt").read_text(encoding="utf-8")
    answer = (DATA / "sample_answer.txt").read_text(encoding="utf-8")
    print("Reference: data/policy.txt\nAnswer:    data/sample_answer.txt\n")
    print(render(check(reference, answer, ["Items must be unused and in their original packaging."])))
    print("\nMore: python -m groundcheck eval | stress | serve | check -r REF -a ANSWER")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:            # output piped into `head` etc.
        sys.exit(0)
