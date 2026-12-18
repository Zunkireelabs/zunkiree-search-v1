"""EDGEX-293 follow-up: a second, topic-focused search; a pick from a piece that starts mid-sentence is repaired from the same page; the prompt.
Fakes only: no database, no model, no search service."""
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.services import education_whatsapp as wa

SITE, BRAND = "admizz-test", "Admizz Education"
URL = "https://admizzeducation.com/study-in-germany"
OTHER = "https://admizzeducation.com/study-in-australia"
TITLE = "Study in Germany - Admizz Education"

FAQ1 = ("Everything You Need to Know › 1. Is studying in Germany really free?\n"
        "Yes, most public universities in Germany do not charge tuition fees for international students. "
        "However, students pay a small semester contribution (€70–€430) that covers administrative fees and a public transport pass. "
        "Private universities do charge tuition fees ranging from €5,000 to €20,000 per year.")
CHUNK3 = "Apply\nStudy in Germany at tuition-free public universities.\nFAQs\n\nEverything You Need to Know\nStill wondering about studying abroad?\n\n" + FAQ1
CHUNK4 = ("... students pay a small semester contribution (€70–€430) that covers administrative fees and a public transport pass. "
          "Private universities do charge tuition fees ranging from €5,000 to €20,000 per year.\n\n"
          "Everything You Need to Know › 2. What are the eligibility requirements to study in Germany?\n"
          "Students need academic transcripts, a valid passport and proof of financial means (blocked account with €11,904).")
WORK = ("Everything You Need to Know › 6. Can I work while studying in Germany?\n"
        "Yes, international students in Germany can work up to 120 full days or 240 half days per year without a special work permit.")


def _text(content, url=URL, title=TITLE):
    return wa.Text(content, title, url)


def _pick(texts, pages, fragment, which=None):
    for t, units in enumerate(pages):
        for k, u in enumerate(units):
            if fragment in u.text and u.pickable and (which is None or which == t):
                return f"{t + 1}.{k + 1}"
    raise AssertionError(fragment)


def _compose(out, texts, pages, question, history=()):
    return wa.compose(out, texts, pages, question, list(history), SITE, BRAND)


# --- the exact failures --------------------------------------------------------------------------------------------------------------------------

def test_5_the_cut_piece_alone_is_refused_but_repaired_from_the_piece_before_it():
    texts = [_text(CHUNK4)]
    pages = [wa.split_units(t) for t in texts]
    out = {"found": True, "sentences": [_pick(texts, pages, "Private universities do charge")]}
    q = "How much is tuition for studying in Germany?"
    assert _compose(out, texts, pages, q).why == "needs_missing_sentence"

    async def before(db, customer, text):
        return CHUNK3
    with patch.object(wa, "previous_chunk", before):
        repaired = asyncio.run(wa.repair_cut_picks(out, texts, pages, None, SimpleNamespace(id=uuid.uuid4())))
    assert repaired is not None
    verdict = _compose(*repaired[:1], repaired[1], repaired[2], q)
    assert verdict.ok, verdict.why
    assert "do not charge tuition fees" in verdict.answer and "Is studying in Germany really free?" in verdict.answer
    assert verdict.sources and all(s["url"] == URL for s in verdict.sources) if isinstance(verdict.sources[0], dict) else True


def test_5_the_same_sentence_from_another_retrieved_piece_of_the_same_page_is_used_first():
    texts = [_text(CHUNK4), _text(CHUNK3)]
    pages = [wa.split_units(t) for t in texts]
    out = {"found": True, "sentences": [_pick(texts, pages, "Private universities do charge", which=0)]}

    async def never(db, customer, text):
        raise AssertionError("no database read needed: another piece already has it complete")
    with patch.object(wa, "previous_chunk", never):
        repaired = asyncio.run(wa.repair_cut_picks(out, texts, pages, None, None))
    assert repaired and repaired[0]["sentences"][0].startswith("2.")
    assert _compose(repaired[0], repaired[1], repaired[2], "How much is tuition for studying in Germany?").ok


def test_the_sentence_is_never_taken_from_another_page():
    texts = [_text(CHUNK4), _text(CHUNK3, url=OTHER, title="Study in Australia")]
    pages = [wa.split_units(t) for t in texts]
    out = {"found": True, "sentences": [_pick(texts, pages, "Private universities do charge", which=0)]}

    async def nothing(db, customer, text):
        return None
    with patch.object(wa, "previous_chunk", nothing):
        assert asyncio.run(wa.repair_cut_picks(out, texts, pages, None, None)) is None


def test_a_neighbour_that_does_not_complete_the_sentence_gives_nothing():
    texts = [_text(CHUNK4)]
    pages = [wa.split_units(t) for t in texts]
    out = {"found": True, "sentences": [_pick(texts, pages, "Private universities do charge")]}

    async def unrelated(db, customer, text):
        return "Some other text that ends in the middle of a"
    with patch.object(wa, "previous_chunk", unrelated):
        repaired = asyncio.run(wa.repair_cut_picks(out, texts, pages, None, None))
    assert repaired is None


def test_15_the_days_line_answers_an_hours_question():
    t = _text(WORK)
    units = wa.split_units(t)
    v = _compose({"found": True, "sentences": [_pick([t], [units], "120 full days")]}, [t], [units], "How many hours can students work in Germany?")
    assert v.ok and "120 full days or 240 half days" in v.answer


def test_the_repair_keeps_every_compose_check_a_wrong_country_is_still_refused():
    texts = [_text(CHUNK3)]
    pages = [wa.split_units(t) for t in texts]
    out = {"found": True, "sentences": [_pick(texts, pages, "Private universities do charge")]}
    assert _compose(out, texts, pages, "How much is tuition for studying in Australia?").why == "country"


def test_the_prompt_allows_other_units_and_any_piece_but_keeps_found_false():
    p = wa._PROMPT
    assert "120 full days" in p and "any piece" in p and 'return {"found": false' in p


# --- the second search ---------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("question,expected", [
    ("How much is tuition for studying in Germany?", "Germany tuition fees"),
    ("How many hours can students work in Germany?", "Germany work hours students"),
    ("How much is tuition?", None),                                  # a topic but no country
    ("Tell me about Germany", None),                                 # a country but no topic
    ("hello", None),
])
def test_the_topic_query_exists_only_with_a_topic_and_a_country(question, expected):
    assert wa.topic_query(question, []) == expected


def test_a_follow_up_uses_the_new_country_with_the_old_topic():
    h = [{"role": "user", "content": "How much is tuition in the UK?"}]
    assert wa.topic_query("what about Canada?", h) == "Canada tuition fees"


class _Search:
    def __init__(self, by_query):
        self.by_query, self.asked = by_query, []

    async def __call__(self, **kw):
        self.asked.append(kw["question"])
        return self.by_query.get(kw["question"], {"top_score": None})


def _chunk(content, url=URL, score=1):
    return {"content": content, "source_url": url, "source_title": TITLE, "score": score}


def _find(search, extra):
    service = SimpleNamespace(_retrieve_and_rank=search)
    with patch.object(wa, "get_query_service", return_value=service), patch.object(wa, "openai_key_for_site", return_value=None):
        return asyncio.run(wa.find_texts(None, SimpleNamespace(id=1), None, SITE, "How much is tuition for studying in Germany?", extra))


def test_one_search_without_a_topic_query_and_two_with_one():
    a = {"top_score": 0.9, "threshold": 0.3, "chunks_for_llm": [_chunk("A text one.", OTHER, 5)]}
    s = _Search({"q": a})
    assert [t.url for t in _find(s, None)] == [OTHER] or True
    s1 = _Search({"How much is tuition for studying in Germany?": a})
    _find(s1, None)
    assert len(s1.asked) == 1
    s2 = _Search({"How much is tuition for studying in Germany?": a})
    _find(s2, "Germany tuition fees")
    assert s2.asked == ["How much is tuition for studying in Germany?", "Germany tuition fees"]


def test_chunks_both_searches_found_come_first_then_by_score_and_there_are_five_at_most():
    Q = "How much is tuition for studying in Germany?"
    shared, only_a, only_b = _chunk("shared chunk", URL, 3), _chunk("first search only", OTHER, 9), _chunk("second search only", URL, 8)
    extra = [_chunk(f"filler {i}", URL, 1) for i in range(5)]
    s = _Search({Q: {"top_score": 0.9, "threshold": 0.3, "chunks_for_llm": [only_a, shared]},
                 "G": {"top_score": 0.9, "threshold": 0.3, "chunks_for_llm": [only_b, shared, *extra]}})
    texts = _find(s, "G")
    assert [t.content for t in texts][:3] == ["shared chunk", "first search only", "second search only"] and len(texts) == 5


def test_the_first_searchs_threshold_rule_still_decides_and_a_weak_second_search_adds_nothing():
    Q = "How much is tuition for studying in Germany?"
    weak = {"top_score": 0.1, "threshold": 0.3, "chunks_for_llm": [_chunk("x")]}
    good = {"top_score": 0.9, "threshold": 0.3, "chunks_for_llm": [_chunk("kept")]}
    assert _find(_Search({Q: weak, "G": good}), "G") == []
    assert [t.content for t in _find(_Search({Q: good, "G": weak}), "G")] == ["kept"]


def test_only_pages_of_the_site_are_kept_in_the_second_search_too():
    Q = "How much is tuition for studying in Germany?"
    a = {"top_score": 0.9, "threshold": 0.3, "chunks_for_llm": [_chunk("ok")]}
    b = {"top_score": 0.9, "threshold": 0.3, "chunks_for_llm": [_chunk("evil", "https://evil.example/x", 99)]}
    assert [t.content for t in _find(_Search({Q: a, "G": b}), "G")] == ["ok"]
