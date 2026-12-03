"""Fixes from the 88-question scorecard: the country the student names is remembered, no lead-in promises a slider the bubble can't
draw, a per-site assistant name, formal Nepali, the nearest real options when no course matches, and the speed limits."""
import asyncio
import json
import time
from pathlib import Path

import pytest

from app.config import get_settings
from app.services import education_agent, education_kb_blocks
from app.services.education_catalog import Catalog, register_catalog
from app.services.education_compositions import chip_intent, course_alternatives
from app.services.education_kb_blocks import classify_shape, classify_shape_rules, extract_block
from app.services.education_leadins import KB_MISS, NO_COURSE, NO_COURSE_NEAREST, assistant_name, leadin_for
from app.services.education_profile import new_profile
from app.services.education_tools import execute_education_tool
from app.services.education_ui_registry import detect_intent
from tests.test_education_agent import FakeLLM, _chunk, make_agent, run, types
from tests.test_education_consistency import make_catalog
from tests.test_education_courses import make_course_catalog


@pytest.fixture(autouse=True)
def _reset():
    education_kb_blocks._llm_shape_cache.clear()
    education_kb_blocks._shared_cache.clear()
    cat = make_catalog()
    cat.site_id = "edu-agent-test"
    register_catalog(cat)
    courses = make_course_catalog()
    courses.site_id = "edu-agent-courses"
    register_catalog(courses)


# ---- A1: remember the country ----

def test_a_stated_country_is_saved_and_the_next_question_is_the_level():
    catalog = make_catalog()
    intent, args = detect_intent("I want to study in Canada", catalog, new_profile())
    assert intent == "choice" and args["kind"] == "study_level"          # not "where would you like to study?" again
    assert args["profile_updates"] == {"focus_country": "ca", "countries": ["ca"]}


def test_a_stated_country_and_level_skip_to_the_budget():
    catalog = make_catalog()
    intent, args = detect_intent("I want to go to UK for masters", catalog, new_profile())
    assert intent == "budget"
    assert args["profile_updates"] == {"focus_country": "uk", "countries": ["uk"], "study_level": "master"}


def test_no_country_named_still_asks_for_the_country():
    assert detect_intent("I want to study abroad", make_catalog(), new_profile()) == ("choice", {"kind": "countries"})


def test_two_countries_named_do_not_pick_one():
    intent, args = detect_intent("I want to study in UK or Canada", make_catalog(), new_profile())
    assert "profile_updates" not in args


@pytest.mark.asyncio
async def test_the_cost_question_after_naming_a_country_uses_that_country():
    agent = make_agent([])
    events = await run(agent, "I want to study in Canada")
    profile = agent.memory.profiles[(None, "s1")]
    assert profile["focus_country"] == "ca" and profile["countries"] == ["ca"]
    assert next(e["block"] for e in events if e["type"] == "ui_block")["data"]["field"] == "study_level"

    events = await run(agent, "what about the cost?")
    block = next(e["block"] for e in events if e["type"] == "ui_block")
    assert block["type"] == "cost_calculator" and "Canada" in block["title"]       # no "which country?"


@pytest.mark.asyncio
async def test_country_and_level_in_one_sentence_are_both_saved():
    agent = make_agent([])
    events = await run(agent, "I want to go to UK for masters")
    profile = agent.memory.profiles[(None, "s1")]
    assert (profile["focus_country"], profile["study_level"]) == ("uk", "master")
    assert next(e["block"] for e in events if e["type"] == "ui_block")["type"] == "range_slider"


# ---- A2: no promise of interaction the bubble can't do ----

def test_the_cost_lead_in_does_not_promise_sliders():
    catalog = make_catalog()
    block = execute_education_tool("show_cost_calculator", {"country": "ca"}, new_profile(), catalog).block
    text = leadin_for("cost_calculator", {"country": "ca"}, block, catalog, "Admizz")
    assert text == "Here's a cost estimate for Canada."
    assert not any(w in text.lower() for w in ("drag", "slider", "adjust"))


# ---- A3: the assistant's name per site ----

def test_the_site_name_wins_and_other_sites_keep_brand_ai():
    catalog = make_catalog()
    assert assistant_name(catalog, "Admizz Education") == "Admizz Education AI"       # unchanged for a site without one
    catalog.assistant_name = "Admizz AI"
    assert assistant_name(catalog, "Admizz Education") == "Admizz AI"
    block = execute_education_tool("show_welcome", {}, new_profile(), catalog).block
    assert leadin_for("welcome", {}, block, catalog, "Admizz Education").startswith("Hi! I'm Admizz AI.")


def test_the_admizz_test_catalog_names_the_assistant():
    path = Path(__file__).parent.parent / "app" / "data" / "education_catalogs" / "admizz-test.json"
    assert json.loads(path.read_text())["assistant_name"] == "Admizz AI"


# ---- A4: formal Nepali ----

def test_the_prompt_asks_for_formal_nepali():
    from app.services.education_politeness import NEPALI_RULE
    assert "{nepali_rule}" in education_agent.EDUCATION_SYSTEM_PROMPT
    assert "tapai" in NEPALI_RULE and "hajur" in NEPALI_RULE
    assert all(w in NEPALI_RULE for w in ("timi", "timro", "timilai"))
    assert "NEVER use the informal" in NEPALI_RULE


# ---- A5: a course that isn't there ----

def test_nearest_options_are_real_and_end_with_a_counselor():
    catalog = make_course_catalog()
    ids = course_alternatives({"country": "ca", "query": "MBA in Canada"}, catalog)
    assert ids == ["courses:uk", "lead"]                  # only the UK has an MBA; Canada has no courses at all
    ids = course_alternatives({"country": "au", "query": "nursing in Australia"}, catalog)
    assert ids == ["courses:au", "courses:uk", "lead"]    # same country's other courses, and where nursing exists
    assert all(chip_intent(i, catalog) for i in ids)


def test_no_catalog_courses_means_no_alternatives():
    assert course_alternatives({"country": "uk", "query": "mba"}, make_catalog()) == []


@pytest.mark.asyncio
async def test_a_missing_course_offers_buttons_and_a_counselor_without_inventing_one():
    agent = make_agent([])
    events = await run(agent, "MBA in Canada", site="edu-agent-courses")
    blocks = [e["block"] for e in events if e["type"] == "ui_block"]
    assert [b["type"] for b in blocks] == ["quick_chips"]
    labels = [c["label"] for c in blocks[0]["data"]["chips"]]
    assert labels == ["Browse courses in U.K.", "Talk to a counselor"]
    assert events[-1]["answer"] == NO_COURSE_NEAREST
    assert "MBA" not in events[-1]["answer"]


@pytest.mark.asyncio
async def test_when_nothing_is_near_only_the_counselor_is_offered():
    catalog = Catalog(site_id="edu-agent-courses", countries=make_catalog().countries,
                      universities=make_course_catalog().universities[:1],
                      courses=[c for c in make_course_catalog().courses if c.id == "a3"])
    register_catalog(catalog)
    events = await run(make_agent([]), "MBA in Canada", site="edu-agent-courses")
    assert events[-1]["answer"] == NO_COURSE
    assert [c["id"] for c in next(e["block"] for e in events if e["type"] == "ui_block")["data"]["chips"]] == ["lead"]


# ---- A6: speed ----

@pytest.mark.parametrize("question,shape", [
    ("what documents do I need for a UK visa", "checklist"),
    ("what paperwork is needed to apply", "checklist"),
    ("what are the steps to apply", "process"),
    ("how does the visa process work", "process"),
    ("how long does the visa take", "timeline"),
    ("how many weeks until I get my offer", "timeline"),
    ("what is the processing time for a visa", "timeline"),
])
def test_common_shapes_are_decided_by_rules_without_the_llm(question, shape):
    assert classify_shape_rules(question) == shape


@pytest.mark.asyncio
async def test_a_rule_shape_makes_no_llm_call():
    llm = FakeLLM([])
    assert await classify_shape(llm, "m", "how long does the visa take") == "timeline"
    assert llm.calls == []


class _SlowClient:
    def __init__(self, delay):
        self.delay = delay
        self.chat = type("C", (), {"completions": type("X", (), {"create": self._create})()})()

    async def _create(self, **kwargs):
        await asyncio.sleep(self.delay)
        raise AssertionError("should have been cancelled")


@pytest.mark.asyncio
async def test_the_shape_classifier_gives_up_after_its_timeout(monkeypatch):
    monkeypatch.setattr(get_settings(), "education_shape_timeout_s", 0.05)
    started = time.perf_counter()
    assert await classify_shape(_SlowClient(5), "m", "Is it possible to take a gap year before starting?") is None
    assert time.perf_counter() - started < 1


@pytest.mark.asyncio
async def test_card_extraction_gives_up_after_its_timeout(monkeypatch):
    monkeypatch.setattr(get_settings(), "education_kb_block_timeout_s", 0.05)
    started = time.perf_counter()
    assert await extract_block(_SlowClient(5), "m", "checklist", "what documents", [{"content": "Passport", "source_title": "Docs"}]) is None
    assert time.perf_counter() - started < 1


@pytest.mark.asyncio
async def test_the_turn_ends_within_the_budget_with_an_honest_answer(monkeypatch):
    monkeypatch.setattr(get_settings(), "education_turn_budget_s", 0.3)
    agent = make_agent([])

    async def stalled(**kwargs):
        async def gen():
            await asyncio.sleep(5)
            yield _chunk("too late")
        return gen()
    agent.client.chat.completions.create = stalled
    started = time.perf_counter()
    events = await run(agent, "Is a gap year allowed before I start my degree?")
    assert time.perf_counter() - started < 2
    assert types(events)[-1] == "done"
    assert events[-1]["answer"] == KB_MISS
    assert any(e["type"] == "ui_block" and e["block"]["type"] == "quick_chips" for e in events)   # the counselor button


@pytest.mark.asyncio
async def test_a_partly_written_answer_is_kept_when_the_budget_runs_out(monkeypatch):
    monkeypatch.setattr(get_settings(), "education_turn_budget_s", 0.3)
    monkeypatch.setattr(get_settings(), "education_grounding_check", False)
    agent = make_agent([])

    async def slow(**kwargs):
        async def gen():
            yield _chunk("Here is the start.")
            await asyncio.sleep(5)
            yield _chunk(" and the rest")
        return gen()
    agent.client.chat.completions.create = slow
    events = await run(agent, "Is a gap year allowed before I start my degree?")
    assert events[-1]["type"] == "done" and events[-1]["answer"] == "Here is the start."


# ---- B2: the budget sent as text from the Inbox slider ----

@pytest.mark.asyncio
async def test_the_slider_value_sent_as_text_is_saved_as_the_budget_and_the_flow_moves_on():
    agent = make_agent([])
    events = await run(agent, "I want to go to UK for masters")
    slider = next(e["block"] for e in events if e["type"] == "ui_block")
    assert slider["type"] == "range_slider" and slider["data"]["unit"] == "USD"
    value = int(slider["data"]["min"] + slider["data"]["step"] * 3)

    events = await run(agent, f"{value} USD")
    assert agent.memory.profiles[(None, "s1")]["budget"] == value                   # saved as the budget answer
    block = next(e["block"] for e in events if e["type"] == "ui_block")
    assert block["data"]["field"] == "intake"                                         # study level and country were already known


# ---- general answers: matching restricted sentence, more safe topics, link country ----

from app.services.education_general import (  # noqa: E402
    COST_SENTENCE, OTHER_SENTENCE, RESTRICTED_SENTENCE, general_allowed, link_country_mismatch, restricted_sentence,
)


@pytest.mark.parametrize("question,sentence", [
    ("how long does the UK visa take", RESTRICTED_SENTENCE),
    ("do I need a permit to study in Canada", RESTRICTED_SENTENCE),
    ("how much are the tuition fees", COST_SENTENCE),
    ("what bank balance do I need", COST_SENTENCE),
    ("is there a scholarship", COST_SENTENCE),
    ("which university is the best", OTHER_SENTENCE),
    ("can you guarantee admission", OTHER_SENTENCE),
])
def test_the_restricted_sentence_matches_the_topic(question, sentence):
    assert restricted_sentence(question) == sentence
    assert general_allowed(question) == "restricted"


def test_the_sentences_are_exactly_as_agreed():
    assert COST_SENTENCE == "Costs and amounts change often, so a counselor will confirm the exact figure for you."
    assert OTHER_SENTENCE == "I don't have reliable details on that yet, so a counselor will confirm it for you."


@pytest.mark.parametrize("question", [
    "what happens after I get an offer letter",
    "what is a conditional offer",
    "conditional vs unconditional offer",
    "what is a CAS",
    "what is an I-20",
    "what is a CoE",
    "what is the LOA",
    "do I pay a deposit after the offer",
    "what happens after I apply",
    "how long does the whole process take",
    "how long does the application process take",
])
def test_offer_and_process_questions_are_safe_topics(question):
    assert general_allowed(question) == "safe"


@pytest.mark.parametrize("question", [
    "how long does the visa process take",
    "what is a CAS for the visa",
    "visa after the offer letter",
    "how much is the deposit after the offer, in dollars",
])
def test_visa_and_money_versions_stay_restricted(question):
    assert general_allowed(question) == "restricted"


@pytest.mark.asyncio
async def test_the_reply_for_an_unsafe_non_visa_question_is_the_plain_sentence():
    from app.services.education_general import general_reply
    result = await general_reply(None, "m", question="which university is the best", chunks=[], docs=[], catalog=make_catalog(),
                                 brand_name="Admizz", topic="restricted", site_id="s")
    assert result.text == OTHER_SENTENCE


def test_a_link_naming_another_country_is_a_mismatch():
    catalog = make_catalog()
    au = "More on Admizz: [Australia Student Visa](https://x.example/au-visa)"
    assert link_country_mismatch("visa process for New Zealand", au, catalog)           # a country the catalog does not list
    assert link_country_mismatch("visa process for Canada", au, catalog)
    assert not link_country_mismatch("visa process for Australia", au, catalog)
    assert not link_country_mismatch("what is the visa process", au, catalog)           # no country asked: not a mismatch
    assert not link_country_mismatch("visa for Canada", "More on Admizz: [Student Visa Guide](https://x.example/v)", catalog)
