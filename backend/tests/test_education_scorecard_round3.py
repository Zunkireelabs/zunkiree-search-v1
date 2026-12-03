"""Scorecard run 3: formal Nepali everywhere, a declined safe answer goes to general mode, no link for another country, a wish to study is
a journey (not a course search), a stated intake keeps the country, and "who are you" uses the assistant's name."""
import json

import pytest

from app.services import education_general
from app.services.education_general import RESTRICTED_SENTENCE, link_country_mismatch, link_matches_topic
from app.services.education_politeness import formalize
from app.services.education_profile import new_profile
from app.services.education_ui_registry import asks_who_you_are, detect_intent
from tests.test_education_agent import _catalog, _chunk, make_agent, run  # noqa: F401 (autouse fixture registers the test catalog)
from tests.test_education_consistency import make_catalog
from tests.test_education_general_answers import SITE, run_rich, text_of, done_of  # noqa: F401


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(education_general.settings, "education_general_answers_sites", SITE)


def catalog_with_us():
    from app.services.education_catalog import CountryRecord
    cat = make_catalog()
    cat.countries.append(CountryRecord(id="us", label="U.S.A.", aliases=["USA", "US", "America"], icon="US", tuition_min=20000,
                                       tuition_max=40000, living_min=12000, living_max=20000, ielts_min=6.5))
    return cat


# ---- 1. formal Nepali, whatever the model writes ----

@pytest.mark.parametrize("raw,fixed", [
    ("Timi le UK ko cost calculator herna sakchau.", "Tapai le UK ko cost calculator herna sakchau."),
    ("timro budget kati cha? Timilai help garchu.", "tapaiko budget kati cha? Tapailai help garchu."),
    ("Timile k sochyau, timi ready chau?", "Tapaile k sochyau, tapai ready chau?"),
    ("तिमी कहाँ पढ्न चाहन्छौ? तिम्रो बजेट? तिमीलाई मद्दत गर्छु।", "तपाईं कहाँ पढ्न चाहन्छौ? तपाईंको बजेट? तपाईंलाई मद्दत गर्छु।"),
    ("Tapai le timing ra timeline herna saknuhunchha.", "Tapai le timing ra timeline herna saknuhunchha."),   # "timing" is not "timi"
])
def test_informal_nepali_forms_are_replaced(raw, fixed):
    assert formalize(raw) == fixed


@pytest.mark.asyncio
async def test_a_slipping_lead_in_after_a_card_is_fixed_before_the_student_sees_it():
    agent = make_agent([[_chunk("Timi le UK ko "), _chunk("cost calculator herna sakchau.")]])
    events = await run(agent, "UK ko cost kati cha")
    assert any(e["type"] == "ui_block" and e["block"]["type"] == "cost_calculator" for e in events)
    answer = "".join(e["data"] for e in events if e["type"] == "token")
    assert answer == "Tapai le UK ko cost calculator herna sakchau." and "imi" not in answer.replace("timing", "")
    assert events[-1]["answer"] == answer


@pytest.mark.asyncio
async def test_every_nepali_turn_carries_the_rule_in_the_system_prompt():
    agent = make_agent([[_chunk("Hajur, ok.")]])
    await run(agent, "UK ko cost kati cha")
    system = agent.client.calls[0]["messages"][0]["content"]
    assert system.count("NEVER use the informal") == 2          # in the prompt body and again at the end for a Nepali turn


# ---- 2. a declined answer on a safe topic goes to general mode ----

@pytest.mark.asyncio
async def test_minimum_ielts_for_australia_declined_by_the_kb_gets_a_general_answer(on):
    agent = make_agent([json.dumps({"shape": "none"}),
                        [_chunk("I don't have the exact minimum IELTS score for Australia in our materials.")],
                        "Most universities in Australia usually ask for an IELTS score of around 6.5 for a master's course, though it varies."],
                       chunks=[{"source_title": "Study in Australia", "content": "Australia offers many courses.", "source_url": None}])
    events = await run_rich(agent, "what is the minimum IELTS for Australia")
    assert "6.5" in text_of(events) and "don't have the exact" not in text_of(events)
    assert done_of(events)["answer_basis"] == "general"


# ---- 3. a visa question with another country's link, and a bare referral ----

def test_a_link_for_another_country_is_a_mismatch_for_every_alias_of_that_country():
    cat = make_catalog()
    for title in ("UK Student Visa Processing Time", "U.K. Student Visa", "United Kingdom Student Visa"):
        assert link_country_mismatch("how long does Canada visa take", f"More on Admizz: [{title}](https://x.example/v)", cat), title
    assert not link_country_mismatch("how long does UK visa take", "More on Admizz: [UK Student Visa Processing Time](https://x.example/v)", cat)


@pytest.mark.asyncio
async def test_a_bare_counselor_referral_on_a_visa_question_becomes_the_visa_sentence_without_the_other_country_link(on):
    chunks = [{"source_title": "UK Student Visa Processing Time", "content": "UK student visa decisions can take a few weeks.", "source_url": None}]
    agent = make_agent(['{"found": false}', [_chunk("For more specific details, I can connect you with a counselor.")]], chunks=chunks)
    events = await run_rich(agent, "how long does Canada visa take")
    text = text_of(events)
    assert text.startswith(RESTRICTED_SENTENCE)
    assert "UK Student Visa" not in text and "More on Admizz" not in text


# ---- 4 and 5. a wish to study is a journey ----

def _course_catalog_with_us():
    from app.services.education_catalog import CountryRecord
    from tests.test_education_courses import make_course_catalog
    cat = make_course_catalog()
    cat.countries.append(CountryRecord(id="us", label="U.S.A.", aliases=["USA", "US"], icon="US", tuition_min=20000, tuition_max=40000,
                                       living_min=12000, living_max=20000, ielts_min=6.5))
    return cat


def test_bachelors_in_usa_starts_the_journey_instead_of_a_course_search():
    cat = _course_catalog_with_us()
    intent, args = detect_intent("I want to do bachelors in USA", cat, new_profile())
    assert intent == "budget"                                       # country and level known: the next slot
    assert args["profile_updates"] == {"focus_country": "us", "countries": ["us"], "study_level": "bachelor"}


def test_a_subject_in_the_sentence_is_still_a_course_search():
    cat = _course_catalog_with_us()
    assert detect_intent("I want to do msc data science in the UK", cat, new_profile())[0] == "courses"
    assert detect_intent("bachelors in USA", cat, new_profile())[0] == "courses"      # not a wish: a plain search, unchanged


def test_january_intake_australia_keeps_the_country_and_the_intake():
    intent, args = detect_intent("January intake Australia", make_catalog(), new_profile())
    assert intent == "choice" and args["kind"] == "study_level"      # not "which countries?"
    assert args["profile_updates"] == {"focus_country": "au", "countries": ["au"], "intake": "January"}


def test_an_intake_with_no_country_named_is_not_turned_into_a_plan():
    assert detect_intent("January intake", make_catalog(), new_profile()) is None


def test_the_documents_link_is_not_about_a_january_intake():
    cat = make_catalog()
    assert not link_matches_topic("January intake Australia", "More on Admizz: [Documents Required for a Student Visa from Nepal](https://x.example/d)", cat)


@pytest.mark.asyncio
async def test_the_agent_saves_the_intake_and_asks_the_level():
    agent = make_agent([])
    events = await run(agent, "January intake Australia")
    profile = agent.memory.profiles[(None, "s1")]
    assert (profile["focus_country"], profile["intake"]) == ("au", "January")
    assert next(e["block"] for e in events if e["type"] == "ui_block")["data"]["field"] == "study_level"


# ---- 6. who are you ----

@pytest.mark.parametrize("question", ["who are you", "Who are you?", "what are you", "what is your name", "are you a bot", "are you human?"])
def test_who_are_you_is_recognised(question):
    assert asks_who_you_are(question)


@pytest.mark.parametrize("question", ["who are the best universities", "what are you offering", "tell me about the UK"])
def test_other_questions_are_not_who_are_you(question):
    assert not asks_who_you_are(question)


@pytest.mark.asyncio
async def test_who_are_you_answers_with_the_assistants_name_and_no_llm_call():
    from app.services.education_catalog import register_catalog
    cat = make_catalog()
    cat.site_id = SITE
    cat.assistant_name = "Admizz AI"
    register_catalog(cat)
    agent = make_agent([])
    events = await run(agent, "who are you")
    assert events[-1]["answer"].startswith("I'm Admizz AI, Admizz's study-abroad assistant.")
    assert agent.client.calls == []
    agent.query_service._retrieve_and_rank.assert_not_awaited()
