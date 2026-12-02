"""Requirement / visa / how-to-apply questions are answered from the knowledge base (never a course search), and a
checklist/process card that cannot be built still gets a grounded text answer when the knowledge base returned chunks."""
import json

import pytest

from app.services.education_leadins import KB_MISS
from app.services.education_ui_registry import detect_intent
from tests.test_education_agent import PROCESS_CHUNKS, _chunk, blocks_of, make_agent, run
from tests.test_education_courses import make_course_catalog


@pytest.fixture
def catalog():
    return make_course_catalog()


@pytest.mark.parametrize("question", [
    "What IELTS score do I need for a masters in Australia?",
    "What are the steps to apply to a university in Canada?",
    "IELTS requirement for UK",
    "how do I apply to a UK university",
    "visa documents for Canada",
    "What documents do I need for a UK student visa?",
    "entry requirements for MSc computer science in UK",
    "list the visa documents for UK",
    "show me the steps to apply to a university in Canada",
])
def test_requirement_and_how_to_apply_questions_never_become_a_course_search(catalog, question):
    result = detect_intent(question, catalog)
    assert result is None or result[0] not in ("courses", "university")


@pytest.mark.parametrize("question", [
    "MSc data science in the UK", "which universities offer law", "masters in nursing", "what are the fees for the MBA",
    "masters in business process management in UK", "Show me courses in UK with IELTS 6",
    "courses with no IELTS requirement in UK", "universities in UK that accept PTE",
])
def test_real_course_searches_still_work(catalog, question):
    result = detect_intent(question, catalog)
    assert result is not None and result[0] == "courses"


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["What documents do I need for a UK student visa?",
                                      "What are the steps to apply to a university in Canada?"])
async def test_card_miss_with_chunks_gives_a_grounded_text_answer_not_kb_miss(question):
    agent = make_agent([json.dumps({"found": False}), [_chunk("You need your passport and a bank statement.")]],
                       chunks=PROCESS_CHUNKS)
    events = await run(agent, question)
    assert blocks_of(events) == []
    notes = [m["content"] for m in agent.client.calls[1]["messages"] if m["role"] == "system"]
    assert any("ONLY the documents, requirements or steps" in n and "general knowledge" in n for n in notes)
    assert not any("does NOT contain a clear answer" in n for n in notes)


@pytest.mark.asyncio
async def test_card_miss_with_no_chunks_is_still_a_kb_miss():
    agent = make_agent([], chunks=[])      # no LLM call at all: the reply is the fixed KB_MISS line
    events = await run(agent, "What documents do I need for a UK student visa?")
    assert agent.client.calls == []
    assert events[-1]["answer"].startswith(KB_MISS)
    assert [b["block"]["type"] for b in events if b["type"] == "ui_block"] == ["quick_chips"]   # the counselor button


@pytest.mark.asyncio
async def test_a_good_grounded_answer_is_not_flagged_for_a_person():
    agent = make_agent([json.dumps({"found": False}), [_chunk("The process includes booking a consultation.")]], chunks=PROCESS_CHUNKS)
    events = await run(agent, "What are the steps to apply?")
    assert [b for b in events if b["type"] == "ui_block"] == []


@pytest.mark.asyncio
async def test_a_decline_on_the_fallback_path_is_a_miss_with_the_counselor_button():
    agent = make_agent([json.dumps({"found": False}), [_chunk("I don't have that detail; a counselor can help.")]], chunks=PROCESS_CHUNKS)
    events = await run(agent, "What documents do I need for a UK student visa?")
    assert [b["block"]["type"] for b in events if b["type"] == "ui_block"] == ["quick_chips"]
