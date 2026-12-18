"""EDGEX-293: the 41 fact questions of the 2026-12-18 stage check, replayed offline.

Each case in tests/data/whatsapp_more_facts_cases.json is a few lines of the real public Admizz page that holds the answer (copied from
the page as ingestion stores it), the question as asked (with its history for the follow-ups), and the sentences a model would pick. The
model is stubbed: compose() is run with those ids. A case marked send must be sent with the page's own words; the "-stage" cases are
the answers stage really sent for #1, #16, #22, #52 and #54, and they must now be refused. No network, no database, no AI."""
import json
import re
from pathlib import Path

import pytest

from app.services import education_whatsapp as wa

CASES = json.loads((Path(__file__).parent / "data" / "whatsapp_more_facts_cases.json").read_text(encoding="utf-8"))
SITE = "admizz-test"


def run(case):
    text = wa.Text(case["content"], case["title"], case["url"])
    units = wa.split_units(text)
    ids = []
    for rx in case["picks"]:
        k = next((i for i, u in enumerate(units) if re.search(rx, u.text)), None)
        assert k is not None, f"{case['id']}: no unit matches {rx!r}"
        ids.append(f"1.{k + 1}")
    return wa.compose({"found": True, "sentences": ids}, [text], [units], case["question"], case["history"], SITE, "Admizz Education")


@pytest.mark.parametrize("case", CASES, ids=[f"#{c['id']}" for c in CASES])
def test_replay(case):
    v = run(case)
    if case["send"]:
        assert v.ok, f"#{case['id']} refused: {v.why}"
        for want in case["contains"]:
            assert want in v.answer
        for bad in case["absent"]:
            assert bad not in v.answer
        assert v.answer.startswith(wa.first_line(case["question"], "Admizz Education"))
    else:
        assert not v.ok and v.why == case["why"], f"#{case['id']}: {v.ok} {v.why}"
        assert v.answer == ""


def test_every_country_and_topic_is_covered_by_a_case():
    sent = [c for c in CASES if c["send"]]
    assert len(sent) >= 29
    text = " ".join(c["question"] for c in sent)
    for country in ("UK", "Australia", "Canada", "USA", "Germany"):
        assert country in text
    for topic in ("tuition", "IELTS", "work", "stay and work", "scholarships", "documents", "blocked account", "fee"):
        assert topic.lower() in text.lower(), topic
