"""A tap that arrives as typed text (the EdgeX Inbox chat can only send text): a message that exactly equals the label of a chip,
tile or option shown in the LAST assistant turn is treated as that tap. Anything else stays a normal question."""
import logging

import pytest

from app.config import get_settings
from app.services.education_label_echo import match_shown_label, normalise_label
from tests.test_education_actions import CHIPS, CHOICE, JOURNEY, MATCHES, MULTI, PROFILE, _block
from tests.test_education_agent import _chunk, _catalog, make_agent, run  # noqa: F401  (_catalog is the autouse fixture)


def test_normalise_label_ignores_case_spacing_and_punctuation():
    assert normalise_label("  Master's!! ") == "masters" == normalise_label("MASTERS")
    assert normalise_label("U.K.") == "uk"
    assert normalise_label("FIND  the right   country.") == "find the right country"
    assert normalise_label("") == "" and normalise_label("?!") == "" and normalise_label(None) == ""


# ---- each block type's label -> the right action ----

def test_chip_label_becomes_the_chip_action():
    assert match_shown_label("visa", [CHIPS]) == {"blockId": "blk-1", "blockType": "quick_chips", "actionId": "visa", "values": {}}


def test_tile_title_becomes_start_with_the_journey_id():
    assert match_shown_label("Find", [JOURNEY]) == {"blockId": "blk-1", "blockType": "journey_cards", "actionId": "start", "values": {"journey": "find"}}


def test_choice_option_label_becomes_a_single_select_with_the_field():
    assert match_shown_label("Master's", [CHOICE]) == {
        "blockId": "blk-1", "blockType": "choice_cards", "actionId": "select", "values": {"field": "study_level", "selected": ["master"]}}
    # multi-select: one label is one selection
    assert match_shown_label("australia", [MULTI])["values"] == {"field": "countries", "selected": ["au"]}


def test_case_and_punctuation_tolerant():
    assert match_shown_label("  MASTERS ", [CHOICE])["values"]["selected"] == ["master"]
    assert match_shown_label("master's.", [CHOICE])["values"]["selected"] == ["master"]
    assert match_shown_label("MASTER'S", [CHOICE])["values"]["selected"] == ["master"]


# ---- near misses and non-matches stay questions ----

@pytest.mark.parametrize("text", ["", "   ", "?!", "Visa help", "visas", "I want a visa", "visa please", "Find the", "Masters degree"])
def test_near_misses_stay_questions(text):
    assert match_shown_label(text, [CHIPS, JOURNEY]) is None


def test_other_scripts_are_unaffected_and_never_crash():
    assert match_shown_label("मलाई भिसा चाहिन्छ", [CHIPS, JOURNEY, CHOICE]) is None
    assert match_shown_label("mero IELTS 6 cha", [CHIPS, JOURNEY, CHOICE]) is None
    nepali = _block("quick_chips", {"chips": [{"id": "visa", "label": "भिसा"}]})
    assert match_shown_label("भिसा", [nepali])["actionId"] == "visa"       # an exact label in any script still matches


def test_only_tappable_types_count_and_no_blocks_means_no_match():
    assert match_shown_label("Budget", [PROFILE]) is None
    assert match_shown_label("UK", [MATCHES]) is None                      # match cards have their own 'explore' button, not a label echo
    assert match_shown_label("visa", []) is None and match_shown_label("visa", None) is None


def test_malformed_stored_blocks_never_crash():
    junk = [{"type": "quick_chips"}, {"block_id": "x", "type": "quick_chips", "data": {"chips": [{"label": "visa"}]}},
            {"block_id": "y", "type": "choice_cards", "data": {"options": [{"id": "a", "label": "visa"}]}}, {"block_id": "z", "type": "journey_cards", "data": None}]
    assert match_shown_label("visa", junk) is None


def test_first_match_in_block_order_wins():
    other = _block("quick_chips", {"chips": [{"id": "dup", "label": "Find"}]}, block_id="blk-2")
    assert match_shown_label("find", [JOURNEY, other])["blockId"] == "blk-1"
    assert match_shown_label("find", [other, JOURNEY])["blockId"] == "blk-2"


# ---- through the agent ----

@pytest.mark.asyncio
async def test_a_typed_option_label_acts_like_the_tap():
    agent = make_agent([[_chunk("Opening line.")], [_chunk("Next.")]])
    await run(agent, "I want to study abroad")                          # shows the countries choice card
    events = await run(agent, "UK")                                     # typed, not tapped
    assert agent.memory.profiles[(None, "s1")]["countries"] == ["uk"]   # applied by code, exactly like the tap
    assert next(e["block"] for e in events if e["type"] == "ui_block")["data"]["field"] != "countries"   # moved to the next slot


@pytest.mark.asyncio
async def test_a_label_from_an_older_turn_is_a_normal_question(caplog):
    agent = make_agent([[_chunk("Opening line.")], [_chunk("Next.")], [_chunk("Fine.")], [_chunk("x")]])
    await run(agent, "I want to study abroad")                          # turn 1 shows the country options
    await run(agent, "UK")                                              # turn 2 answers it and shows the next card
    agent.memory.profiles[(None, "s1")].pop("countries", None)
    with caplog.at_level(logging.INFO):
        await run(agent, "Australia")                                   # "Australia" was on turn 1's card, not on the LAST turn's
    assert not any("label echo" in r.getMessage() for r in caplog.records)
    assert "countries" not in agent.memory.profiles[(None, "s1")]


@pytest.mark.asyncio
async def test_label_echo_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(get_settings(), "education_label_echo", False)
    agent = make_agent([[_chunk("Opening line.")], [_chunk("Hmm.")], [_chunk("x")]])
    await run(agent, "I want to study abroad")
    await run(agent, "UK")
    assert not any(b for b in [agent.memory.profiles[(None, "s1")].get("countries")] if b == ["uk"])   # not applied as a tap


@pytest.mark.asyncio
async def test_the_echo_is_logged_without_the_visitors_words(caplog):
    agent = make_agent([[_chunk("Opening line.")], [_chunk("Next.")]])
    await run(agent, "I want to study abroad")
    with caplog.at_level(logging.INFO):
        await run(agent, "UK")
    line = next(r.getMessage() for r in caplog.records if "label echo" in r.getMessage())
    assert "choice_cards" in line and "select" in line


# ---- the budget slider answered as text ("15000 USD"): the Inbox chat's Send ----

def _slider(unit="USD", lo=5000, hi=60000):
    return {"block_id": "b-slider", "type": "range_slider", "data": {"field": "budget", "min": lo, "max": hi, "step": 1000, "value": 30000, "unit": unit}}


@pytest.mark.parametrize("text,value", [("15000 USD", 15000), ("15000", 15000), ("$15,000", 15000), ("usd 15,000", 15000),
                                        ("15000 USD per year", 15000), ("  20000.5 USD ", 20000.5)])
def test_a_typed_slider_answer_becomes_the_set_value_tap(text, value):
    assert match_shown_label(text, [_slider()]) == {"blockId": "b-slider", "blockType": "range_slider", "actionId": "set_value",
                                                   "values": {"field": "budget", "value": value}}


@pytest.mark.parametrize("text", ["15000 GBP", "£15000", "my budget is 15000", "15000 dollars maybe", "15k", "about 15000 usd", ""])
def test_other_text_stays_a_question_with_a_slider_on_screen(text):
    assert match_shown_label(text, [_slider()]) is None


def test_the_converted_tap_is_range_checked_by_the_normal_validation():
    from app.services.education_actions import validate_block_action
    tap = match_shown_label("999999 USD", [_slider()])
    assert validate_block_action(tap, _slider()) == "out_of_range"            # out of the slider's range: dropped, normal question
    assert validate_block_action(match_shown_label("15000 USD", [_slider()]), _slider()) is None


def test_a_number_without_a_slider_on_screen_is_a_normal_question():
    assert match_shown_label("15000 USD", [{"block_id": "c", "type": "quick_chips", "data": {"chips": [{"id": "lead", "label": "Talk"}]}}]) is None
