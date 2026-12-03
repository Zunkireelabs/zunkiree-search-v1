"""Admizz client requests: the education agent calls itself "Admizz AI", writes American English, and keeps answers short.
Visitors may still TYPE either spelling ("counsellor" / "counselor"): the routing patterns accept both."""
import inspect
import re

import pytest

from app.services import education_agent, education_leadins, education_ui_registry
from app.services.education_handoff import asks_for_person
from app.services.education_leadins import KB_FOUND, KB_MISS, NEEDS_DETAILS, ai_name

BRITISH = ["counsellor", "colour", "enrol", "programme", "organise", "centre", "favourite", "behaviour", "recognise", "apologise"]


def _british(text: str) -> list[str]:
    return [w for w in BRITISH if re.search(rf"\b{w}(?![a-z])", text, re.I)]


def test_ai_name():
    assert ai_name("Admizz") == "Admizz AI"
    assert ai_name("  Admizz  ") == "Admizz AI"
    assert ai_name("Admizz AI") == "Admizz AI"


def test_fixed_lead_in_texts_are_american_english():
    assert KB_MISS == "I don't have that detail yet. A counselor can help you with it."
    for t in [KB_FOUND, KB_MISS, NEEDS_DETAILS, *education_leadins._CHOICE.values()]:
        assert _british(t) == [], t


def test_the_guard_catches_british_spelling():
    assert _british("Ask a counsellor about the programme") == ["counsellor", "programme"]


def test_system_prompt_names_the_ai_asks_for_american_english_and_short_answers():
    prompt = education_agent.EDUCATION_SYSTEM_PROMPT
    assert "You are {assistant_name}" in prompt
    assert "American English" in prompt
    assert "at most 3 short sentences" in prompt


@pytest.mark.parametrize("text", [
    "can I talk to a counsellor", "can I talk to a counselor", "I want a real counsellor", "I need a counselor",
    "talk to a person", "I want to speak to someone",
])
def test_both_spellings_still_route_to_a_person(text):
    assert asks_for_person(text)


@pytest.mark.parametrize("text", ["counsellor", "counselor", "talk to a counsellor please", "talk to a counselor please"])
def test_both_spellings_hit_the_counselor_pattern(text):
    assert education_ui_registry._COUNSELOR.search(text)


def test_leadins_source_has_no_british_spelling():
    # scraped website text (the extractor matches the page's own "Counsellor" wording) is deliberately out of scope
    assert _british(inspect.getsource(education_leadins)) == []


def test_general_answer_texts_are_american_english():
    from app.services import education_general as g
    for t in (g.COUNSELLOR_LINE, g.RESTRICTED_SENTENCE, g.EMPTY_SENTENCE, g.COST_SENTENCE, g.OTHER_SENTENCE):
        assert _british(t) == [], t
        assert "counselor" in t
