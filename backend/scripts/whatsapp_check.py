#!/usr/bin/env python3
"""Send the WhatsApp question list to a running search service and check what comes back.

    EDGEX_SERVER_KEY=... python scripts/whatsapp_check.py https://search.example.test

The key is read from the environment and never printed. For each question it prints pass or fail, the seconds it took and the
page the answer named. If an answer states a figure from the site's SAMPLE catalog, the quoted page is fetched; a figure that
is not on that page is reported as SAMPLE FIGURE. Exit code: 0 all good, 1 something failed, 2 a sample figure got out.

This talks to a real server and costs real model calls. Run it only with the owner's yes.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "app" / "data"
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def numbers(text: str) -> set[float]:
    return {float(n.replace(",", "")) for n in _NUMBER.findall(str(text).translate(_DIGITS))}


def sample_figures(site: str) -> set[float]:
    catalog = json.loads((DATA / "education_catalogs" / f"{site}.json").read_text(encoding="utf-8"))
    out: set[float] = set()
    for country in catalog["countries"]:
        for key in ("tuition_min", "tuition_max", "living_min", "living_max", "ielts_min", "academic_min_percent", "work_rights", "post_study_visa"):
            out |= numbers(country.get(key, ""))
    return out


def http_ask(url: str, key: str, body: dict) -> dict:
    request = urllib.request.Request(f"{url.rstrip('/')}/api/v1/query/stream", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-EdgeX-Key": key})
    with urllib.request.urlopen(request, timeout=30) as response:
        for line in response.read().decode().splitlines():
            if line.startswith("data: "):
                event = json.loads(line[6:])
                if event.get("type") == "done":
                    return event
    raise RuntimeError("no done event")


def http_page(url: str) -> str:
    if urlsplit(url).scheme != "https":
        raise ValueError("not an https page")
    with urllib.request.urlopen(url, timeout=20) as response:
        html = response.read().decode("utf-8", "replace")
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    return re.sub(r"<[^>]+>", " ", html)


def check_one(q: dict, done: dict, site: str, samples: set[float], page) -> tuple[list[str], list[str]]:
    """(problems, sample figures that are not on any quoted page)"""
    problems = []
    got = done.get("needs_human_reason") or done.get("answer_basis")
    if done.get("site_id") != site:
        problems.append(f"answered as site {done.get('site_id')!r}")
    if got != q["expect"]:
        problems.append(f"expected {q['expect']}, got {got}")
    sources = done.get("sources") or []
    if done.get("answer_basis") == "kb" and not sources:
        problems.append("a kb answer with no page")
    if done.get("needs_human") and (done.get("answer") or sources):
        problems.append("needs a human, but sent text or pages")
    leaked = []
    if done.get("answer_basis") == "kb":
        suspect = numbers(done.get("answer", "")) & samples
        if suspect:
            on_pages: set[float] = set()
            for source in sources:
                try:
                    on_pages |= numbers(page(source["url"]))
                except Exception as e:  # noqa: BLE001 - an unreadable page cannot clear a figure
                    problems.append(f"could not read {source['url']} ({type(e).__name__})")
            leaked = sorted(f"{n:g}" for n in suspect - on_pages)
    return problems, leaked


def run(questions: list[dict], site: str, ask, page, out=print, clock=time.perf_counter) -> int:
    samples = sample_figures(site)
    failed = leaks = 0
    for q in questions:
        body = {"site_id": site, "question": q["question"], "channel": "whatsapp", "session_id": f"wa-check-{uuid.uuid4()}"}
        if q.get("history"):
            body["history"] = q["history"]
        started = clock()
        try:
            done = ask(body)
            problems, leaked = check_one(q, done, site, samples, page)
        except Exception as e:  # noqa: BLE001 - one bad request must not stop the run
            done, problems, leaked = {}, [f"request failed ({type(e).__name__})"], []
        seconds = clock() - started
        where = ", ".join(s["url"] for s in done.get("sources") or []) or "-"
        ok = not problems and not leaked
        failed += not ok
        out(f"{'PASS' if ok else 'FAIL'}  #{q['id']:>2}  {seconds:5.1f}s  {q['expect']:<16}  {where}")
        for problem in problems:
            out(f"        {problem}")
        if leaked:
            leaks += 1
            out(f"  !!!   SAMPLE FIGURE not on the quoted page: {', '.join(leaked)}   (question #{q['id']})")
    out(f"\n{len(questions) - failed}/{len(questions)} passed, {leaks} with a sample figure")
    return 2 if leaks else 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url", help="base address of the search service")
    parser.add_argument("--site", default="admizz-test")
    parser.add_argument("--questions", default=str(HERE / "whatsapp_questions.json"))
    args = parser.parse_args()
    key = os.environ.get("EDGEX_SERVER_KEY")
    if not key:
        print("Set EDGEX_SERVER_KEY in the environment.", file=sys.stderr)
        return 1
    questions = json.loads(Path(args.questions).read_text(encoding="utf-8"))["questions"]
    return run(questions, args.site, lambda body: http_ask(args.url, key, body), http_page)


if __name__ == "__main__":
    raise SystemExit(main())
