from pathlib import Path

from groundcheck.verify import check, worst_verdict

REFERENCE = (Path(__file__).resolve().parent.parent / "data" / "policy.txt").read_text(encoding="utf-8")


def verdict(claim: str, **kw) -> str:
    return worst_verdict(check(REFERENCE, claim, **kw))


def first(claim: str, **kw) -> dict:
    return check(REFERENCE, claim, **kw)["claims"][0]
