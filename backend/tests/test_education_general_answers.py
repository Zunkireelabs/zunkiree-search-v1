"""General answers, clearly marked (education_general.py): topic gate, per-site switch, hedge enforcement, restricted topics never
answered generally, no dangling "However", link relevance, answer_basis, non-English unchanged."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import education_general
from app.services.education_catalog import Catalog
from app.services.education_general import (
    COUNSELLOR_LINE, EMPTY_SENTENCE, RESTRICTED_SENTENCE, check_general, general_allowed, general_enabled, link_matches_topic,
    strip_dangling_connector,
)
from app.services.education_grounding import build_support
from app.services.education_profile import new_profile
from tests.test_education_agent import _catalog, _chunk, make_agent  # noqa: F401 (autouse fixture registers the test catalog)
from tests.test_education_consistency import make_catalog

SITE = "edu-agent-test"
UK_VISA_CHUNKS = [{"source_title": "Documents Required for a Student Visa from Nepal",
                   "content": "You need a valid passport, your CAS letter and proof of funds for a UK student visa.",
                   "source_url": None}]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(education_general.settings, "education_general_answers_sites", SITE)


async def run_rich(agent, question, site=SITE, channel="edgex_rich"):
    events = []
    db = SimpleNamespace(commit=AsyncMock())
    async for e in agent.process_agent_stream(db=db, site_id=site, session_id="s1", question=question, customer_id=None,
                                              customer=None, config=None, brand_name="Admizz", channel=channel):
        events.append(e)
    return events


def text_of(events):
    return "".join(e["data"] for e in events if e["type"] == "token")


def chips_of(events):
    return [[c["id"] for c in e["block"]["data"]["chips"]] for e in events if e["type"] == "ui_block" and e["block"]["type"] == "quick_chips"]


def done_of(events):
    return events[-1]


# ---- topic gate ----

@pytest.mark.parametrize("question", [
    "What IELTS score do I need for a masters in Australia?",
    "Is PTE accepted instead of IELTS?",
    "What are the steps to apply to a university in Canada?",
    "How do I apply to study abroad?",
    "What is the application process?",
    "What are the intakes in general?",
    "What is a statement of purpose?",
    "What is an LOR and who writes it?",
    "How do I choose a course?",
    "How does the admission process work?",
    "Do I need TOEFL or Duolingo?",
])
def test_safe_topics(question):
    assert general_allowed(question, []) == "safe"


@pytest.mark.parametrize("question", [
    "What is the UK student visa bank balance requirement?",
    "How much is the IELTS exam?",
    "IELTS for a scholarship",
    "What is the deadline for the September intake?",
    "Can I work after my studies in Canada?",
    "What are my chances of getting into a UK university?",
    "Which are the best universities in Australia?",
    "How much does it cost to study in Canada?",
    "What documents do I need for a UK student visa?",
    "Do I need a visa for Australia?",
    "Tell me about post-study work rights",
    "tuition fees for the MBA",
    "Is the UK better than Canada?",
    "what is the weather like",
    "",
])
def test_restricted_topics_win_when_in_doubt(question):
    assert general_allowed(question, []) == "restricted"


# ---- switch ----

def test_the_switch_is_per_site_and_empty_means_off(monkeypatch):
    monkeypatch.setattr(education_general.settings, "education_general_answers_sites", "")
    assert not general_enabled("admizz-test")
    monkeypatch.setattr(education_general.settings, "education_general_answers_sites", " Admizz-Test , other ")
    assert general_enabled("admizz-test") and general_enabled("other") and not general_enabled("admizz")


@pytest.mark.asyncio
async def test_switch_off_a_kb_miss_is_exactly_today(monkeypatch):
    monkeypatch.setattr(education_general.settings, "education_general_answers_sites", "")
    agent = make_agent([], chunks=[])
    events = await run_rich(agent, "What are the steps to apply to a university in Canada?")
    done = done_of(events)
    assert done["needs_human"] is True and done["needs_human_reason"] == "out_of_knowledge"
    assert "answer_basis" not in done
    assert chips_of(events) == [["lead"]]


@pytest.mark.asyncio
async def test_a_site_not_in_the_list_is_unchanged(on):
    agent = make_agent([], chunks=[])
    done = done_of(await run_rich(agent, "What are the steps to apply to a university in Canada?", site="edu-empty"))
    assert "answer_basis" not in done


# ---- general answers ----

CANADA_STEPS = ("In general, the steps to apply are usually:\n- Choose a course and shortlist universities.\n"
                "- Prepare your documents, most universities ask for transcripts and an English test.\n"
                "- Submit the application online and wait for the offer.")


@pytest.mark.asyncio
async def test_canada_steps_with_no_article_get_a_hedged_general_answer_and_the_ai_stays_on(on):
    agent = make_agent([CANADA_STEPS], chunks=[])
    events = await run_rich(agent, "What are the steps to apply to a university in Canada?")
    done = done_of(events)
    assert done["needs_human"] is False and done["needs_human_reason"] is None and done["answer_basis"] == "general"
    text = text_of(events)
    assert text.startswith("In general, the steps to apply are usually:") and text.endswith(COUNSELLOR_LINE)
    assert chips_of(events) == [["lead", "cost:ca", "facts:ca"]]
    print("\nCANADA STEPS:", repr(text), chips_of(events), {k: done[k] for k in ("needs_human", "needs_human_reason", "answer_basis")})


@pytest.mark.asyncio
async def test_ielts_australia_does_not_start_with_however_and_is_marked_general(on):
    agent = make_agent([json.dumps({"shape": "none"}),
                        [_chunk("Masters applicants usually need IELTS 7.5 overall. However, requirements vary by course.")],
                        "Most universities in Australia usually ask for an IELTS score of around 6.5 for a master's course, though it varies."],
                       chunks=UK_VISA_CHUNKS)
    events = await run_rich(agent, "What IELTS score do I need for a masters in Australia?")
    done = done_of(events)
    text = text_of(events)
    assert not text.lstrip().lower().startswith(("however", "but", "also", "so "))
    assert "6.5" in text and text.endswith(COUNSELLOR_LINE)
    assert done["answer_basis"] == "general" and done["needs_human"] is False
    assert chips_of(events) == [["lead", "cost:au", "facts:au"]]
    print("\nIELTS AUSTRALIA:", repr(text), chips_of(events), {k: done[k] for k in ("needs_human", "needs_human_reason", "answer_basis")})


@pytest.mark.asyncio
async def test_restricted_topic_on_a_miss_is_a_clear_sentence_never_a_general_answer(on):
    agent = make_agent([], chunks=[])      # no LLM call may happen at all
    events = await run_rich(agent, "What is the bank balance requirement for the UK student visa?")
    done = done_of(events)
    assert text_of(events).startswith(RESTRICTED_SENTENCE)
    assert done["answer_basis"] == "none" and done["needs_human"] is False and done["needs_human_reason"] is None
    assert chips_of(events) == [["lead", "cost:uk", "facts:uk"]]
    assert agent.client.calls == []
    print("\nUK BANK BALANCE:", repr(text_of(events)), chips_of(events), {k: done[k] for k in ("needs_human", "needs_human_reason", "answer_basis")})


@pytest.mark.asyncio
async def test_a_person_asked_for_keeps_the_handoff_even_when_the_site_is_on(on):
    agent = make_agent([json.dumps({"shape": "none"})], chunks=[])
    done = done_of(await run_rich(agent, "I want to talk to a counsellor about Canada"))
    assert done["needs_human"] is True and done["needs_human_reason"] == "asked_for_person"


@pytest.mark.asyncio
async def test_a_kb_answer_is_marked_kb(on):
    agent = make_agent([[_chunk("Here you go.")]])
    done = done_of(await run_rich(agent, "I want to study abroad"))
    assert done["answer_basis"] == "kb" and done["needs_human"] is False


@pytest.mark.asyncio
async def test_non_english_is_unchanged(on):
    agent = make_agent([json.dumps({"shape": "none"}), [_chunk("ठीक छ।")]], chunks=[])
    events = await run_rich(agent, "मलाई क्यानडामा आवेदन गर्ने चरणहरू भन्नुहोस्?")
    done = done_of(events)
    assert "answer_basis" not in done and COUNSELLOR_LINE not in text_of(events)


# ---- hedge / policy ----

def _docs(chunks=()):
    return build_support(list(chunks), make_catalog(), new_profile(), [], "q")


def test_sentences_without_a_hedge_are_dropped():
    out = check_general("Most universities usually want an English test. You must submit everything in January.", _docs(), make_catalog(), "Admizz")
    assert out.text == "Most universities usually want an English test." and out.dropped == 1


def test_restricted_claims_money_dates_and_visa_need_kb_backing():
    answer = ("Most universities usually charge around $20,000 a year. Typically the visa takes 3 weeks. "
              "Many offer scholarships. In general the deadline is in March. Usually an English test is needed.")
    out = check_general(answer, _docs(), make_catalog(), "Admizz")
    assert out.text == "Usually an English test is needed." and out.dropped == 4


def test_a_restricted_claim_the_kb_states_is_kept():
    docs = _docs([{"content": "The UK student visa usually takes 3 weeks to process.", "source_title": "x"}])
    out = check_general("The UK student visa usually takes 3 weeks.", docs, make_catalog(), "Admizz")
    assert out.dropped == 0


def test_a_test_score_only_counts_in_a_hedged_sentence_next_to_the_test_name():
    ok = check_general("Most universities usually ask for IELTS 6.5.", _docs(), make_catalog(), "Admizz")
    no_hedge = check_general("You need IELTS 6.5.", _docs(), make_catalog(), "Admizz")
    other_number = check_general("Most universities usually ask for 6.5 overall.", _docs(), make_catalog(), "Admizz")
    assert ok.dropped == 0 and no_hedge.empty and other_number.empty


def test_claims_about_the_brand_and_named_universities_are_dropped():
    out = check_general("We usually help with every application. Most students usually start with a shortlist.", _docs(), make_catalog(), "Admizz")
    assert out.text == "Most students usually start with a shortlist."


def test_list_items_ride_on_an_earlier_hedge():
    out = check_general("The steps are usually:\n- Pick a course.\n- Apply online.", _docs(), make_catalog(), "Admizz")
    assert out.text == "The steps are usually:\n- Pick a course.\n- Apply online." and out.dropped == 0
    assert check_general("- Pick a course.\n- Apply online.", _docs(), make_catalog(), "Admizz").empty


@pytest.mark.asyncio
async def test_if_nothing_survives_the_reply_is_a_clear_sentence_not_however(on):
    agent = make_agent(["You must apply by 5 March. However, fees are $30,000."], chunks=[])
    events = await run_rich(agent, "What are the steps to apply to a university in Canada?")
    text = text_of(events)
    assert text.startswith(EMPTY_SENTENCE) and not text.lower().startswith("however")
    assert done_of(events)["answer_basis"] == "none" and done_of(events)["needs_human"] is False


# ---- dangling connector (all modes) ----

@pytest.mark.parametrize("raw,fixed", [
    ("However, requirements vary.", "Requirements vary."), ("But it depends.", "It depends."), ("Also, check the page.", "Check the page."),
    ("So the process is simple.", "The process is simple."), ("Additionally, apply early.", "Apply early."),
    ("Requirements vary.", "Requirements vary."), ("Sometimes it varies.", "Sometimes it varies."),
])
def test_dangling_connector_is_removed(raw, fixed):
    assert strip_dangling_connector(raw) == fixed


@pytest.mark.asyncio
async def test_connector_fix_applies_even_when_the_switch_is_off(monkeypatch):
    monkeypatch.setattr(education_general.settings, "education_general_answers_sites", "")
    agent = make_agent([json.dumps({"shape": "none"}), [_chunk("Masters need IELTS 7.5. However, requirements vary by course.")]],
                       chunks=UK_VISA_CHUNKS)
    text = text_of(await run_rich(agent, "What IELTS score do I need for a masters in Australia?"))
    assert text.startswith("Requirements vary by course.")


# ---- links ----

def test_link_needs_a_shared_topic_word_beyond_the_country():
    cat = make_catalog()
    visa_docs = "More on Admizz: [Documents Required for a Student Visa from Nepal](https://x.test/visa)"
    assert not link_matches_topic("What are the steps to apply to a university in Canada?", visa_docs, cat)
    assert not link_matches_topic("What IELTS score do I need for a masters in Australia?", visa_docs, cat)
    assert link_matches_topic("What documents do I need for a UK student visa?", visa_docs, cat)
    assert link_matches_topic("IELTS for Australia", "More on Admizz: [IELTS Preparation Guide](https://x.test/i)", cat)


# ---- other paths ----

@pytest.mark.asyncio
async def test_a_decline_on_the_no_card_path_becomes_a_general_answer_on_a_safe_topic(on):
    from tests.test_education_agent import PROCESS_CHUNKS
    agent = make_agent([json.dumps({"found": False}), [_chunk("I don't have that detail; a counselor can help.")],
                        "In general, you usually pick a course, prepare documents and then apply online."], chunks=PROCESS_CHUNKS)
    events = await run_rich(agent, "What are the steps to apply?")
    done = done_of(events)
    assert done["answer_basis"] == "general" and done["needs_human"] is False
    assert text_of(events).startswith("In general, you usually pick a course") and "don't have that detail" not in text_of(events)


@pytest.mark.asyncio
async def test_a_restricted_answer_that_only_loses_a_sentence_keeps_today_s_behaviour(on):
    agent = make_agent([json.dumps({"shape": "none"}), [_chunk("The UK visa takes 3 weeks. Please check with the embassy.")]], chunks=UK_VISA_CHUNKS)
    events = await run_rich(agent, "How long does the UK visa take?")
    done = done_of(events)
    assert text_of(events).startswith("Please check with the embassy.")      # dropped sentence gone, no connector, no general call
    assert done["answer_basis"] == "kb" and len(agent.client.calls) == 2
