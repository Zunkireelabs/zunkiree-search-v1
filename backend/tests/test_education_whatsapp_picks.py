"""WhatsApp answers must pick lines that state the answer (stage, 2026-12-17: "What are the requirements to study in the UK?").

The fixture is the text of the public page https://admizzeducation.com/gpa-required-study-uk-from-nepal-2027 (copied once, by hand,
from the page as a visitor sees it). Two things in it are our reading of how the page is stored, and are marked: the heading and
the sentence under "Always check ..." arrive on one line, and a stat box row arrives as one line. No network, no database."""
import pytest

from app.services import education_whatsapp as wa

HOST = "https://admizzeducation.com"
URL = f"{HOST}/gpa-required-study-uk-from-nepal-2027"
SITE = "admizz-test"

PAGE = """Quick Answer
The post says each UK university converts Nepali results into its own scale, so requirements differ. Indicative entry after +2 is often 2.4-2.8 GPA at many universities and 3.2+ for competitive courses, and after a bachelor's it is often 50-60%+ for a Master's, with typical English at IELTS 6.0-6.5. A foundation year is an option if grades or subjects fall short.
Introduction
GPA Required to Study in the UK from Nepal (2027) | Admizz Education

📊 UK Entry Requirements — Indicative
Bachelor's (After +2)
Often 2.4–2.8 GPA at Many Universities
Competitive Courses
3.2+ GPA / High 2nd Division+
Master's (After Bachelor's)
Often 50–60%+
Typical English
IELTS 6.0–6.5 (Varies)
Your Marks Convert
Each University Sets Its Own Rule
Foundation Year
Option If Grades or Subjects Are Short
How UK Universities Read Nepali Results
Each UK university converts NEB grades and Nepali bachelor's marks into its own scale, so requirements differ. NEB grades map to mark bands: C+ is 50–59 marks, B is 60–69, B+ is 70–79 and A is 80–89. Treat the ranges below as indicative and check each university's Nepal entry page.
⚠️
Always check the university's Nepal page Entry requirements can change each year and differ by course. Confirm in writing before you pay a deposit.
Indicative Entry Levels by University Type
University Type
After +2 (Bachelor's)
After Bachelor's (Master's)
Modern / mid-ranked
About 2.0–2.8 GPA (50–60%)
About 50–55%
Established / strong ranking
About 3.2+ GPA (70%+)
About 60–65%
Highly competitive
3.6+ GPA (80%+)
65–70%+
Specific subjects add rules, such as Math or Physics for engineering, or science subjects for health courses.
If Your GPA Is Low
Foundation or pathway year:
a route into a bachelor's degree if grades or subjects fall short
Modern universities:
often more flexible on grades and strong on support
Strong SOP and work experience:
help Master's applicants
Higher English score:
a good IELTS or PTE score can strengthen a borderline file
Not sure your grades match a UK course?
Admizz Education compares your results with real university requirements.
Get Free Guidance →

Beyond GPA — What Else Counts
English test or accepted alternative
Personal statement or SOP that matches your course
Academic references and CV (Master's)
Clear explanation of any study gap
Passport and complete transcripts
Your Grades Open More Doors Than You Think.
Admizz Education shortlists UK universities that fit your results and goals.
Book Free Consultation →
Explore UK Universities
Frequently Asked Questions
Can I study in the UK with a 2.0 GPA after +2?
Some universities accept lower grades, especially through foundation or pathway routes, but options narrow. Check each course page.
Do backlogs affect a UK application?
They can. Many universities want backlogs cleared, so check requirements and explain them in your application.
Sources
The facts in this guide come from the official pages below. Open them to confirm the latest details before you apply.
port.ac.uk
University of Portsmouth: entry requirements for Nepal
↗
📅 Checked in
November 2026
. Rules change, so confirm on the official site before you apply.
"""
# the same stat box with each row on one line, as a page built from <span>s is stored
JOINED_BOX = PAGE
for _label in ("Bachelor's (After +2)", "Competitive Courses", "Master's (After Bachelor's)", "Typical English"):
    JOINED_BOX = JOINED_BOX.replace(f"{_label}\n", f"{_label} ", 1)
QUESTION = "What are the requirements to study in the UK?"


def split(content=PAGE):
    return wa.split_units(wa.Text(content, "GPA Required to Study in the UK from Nepal (2027)", URL))


def at(units, start, kind=None):
    """The 1-based id of the first unit whose text starts with `start`."""
    return next(f"1.{i + 1}" for i, u in enumerate(units) if u.text.startswith(start) and (kind is None or u.kind == kind))


def verdict(*ids, content=PAGE, question=QUESTION):
    texts = [wa.Text(content, "GPA Required to Study in the UK from Nepal (2027)", URL)]
    return wa.compose({"found": True, "sentences": list(ids)}, texts, [wa.split_units(texts[0])], question, [], SITE, "Admizz Education")


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    from datetime import date
    monkeypatch.setattr(wa, "today", lambda: date(2026, 12, 17))


# --- A. plain lists ----------------------------------------------------------------------------------------------------------

def test_A_short_plain_lines_in_a_row_are_a_list_not_headings():
    units = split()
    items = ["English test or accepted alternative", "Personal statement or SOP that matches your course", "Academic references and CV (Master's)",
             "Clear explanation of any study gap", "Passport and complete transcripts"]
    assert [u.kind for u in units if u.text in items] == ["item"] * 5
    assert next(u for u in units if u.text.startswith("Beyond GPA")).kind == "listhead"


def test_A_a_list_item_is_never_the_context_line_of_what_follows():
    units = split()
    items = {u.text for u in units if u.kind == "item" and not u.text.endswith(":") and u.heading.startswith("Beyond GPA")}
    assert len(items) == 5
    for i, u in enumerate(units):
        if u.pickable and u.kind != "listhead":
            assert not set(verdict(f"1.{i + 1}").answer.split("\n")) & items


def test_A_picking_the_lists_heading_sends_the_heading_and_the_whole_list():
    v = verdict(at(split(), "Beyond GPA"))
    assert v.ok
    assert v.answer.split("\n") == ["From Admizz Education's website:", "Beyond GPA — What Else Counts", "English test or accepted alternative",
                                    "Personal statement or SOP that matches your course", "Academic references and CV (Master's)",
                                    "Clear explanation of any study gap", "Passport and complete transcripts"]


def test_A_a_list_cut_off_by_the_end_of_the_search_piece_is_not_sent():
    cut = "Beyond GPA — What Else Counts\nEnglish test or accepted alternative\nPersonal statement or SOP that matches your course\nClear explanation of any study gap"
    assert verdict("1.2", content=f"A sentence comes first on this page.\n\n{cut}").why == "needs_missing_sentence"


def test_A_two_lines_are_not_a_list():
    units = split("A sentence comes first on this page.\nWhat you need\nA valid passport\nBring the original documents to the office when you visit us.")
    assert [u.kind for u in units[:3]] == ["sentence", "heading", "heading"]


# --- B. calls to action ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sentence", [
    "Admizz Education shortlists UK universities that fit your results and goals.",
    "Admizz Education compares your results with real university requirements.",
    "Your Grades Open More Doors Than You Think.",
])
def test_B_the_sentences_around_a_button_cannot_be_picked(sentence):
    unit = next(u for u in split() if u.text == sentence)
    assert not unit.pickable
    assert verdict(f"1.{split().index(unit) + 1}").why == "bad_id"


def test_B_it_does_not_depend_on_who_the_company_is():
    units = split("Overview\nWe will find you the best plan today.\nWe are friendly and fast at helping you.\nStart now →\nNext steps\nThe fee is paid once, in full, at the office.")
    assert [u.pickable for u in units] == [False, False, False, False, False, True]


def test_B_a_real_sentence_that_is_not_next_to_a_button_is_still_pickable():
    unit = next(u for u in split() if u.text.startswith("Specific subjects add rules"))
    assert unit.pickable


# --- C. a sentence that points at something not sent -----------------------------------------------------------------------

def test_C_ranges_below_without_the_ranges_sends_nothing():
    units = split()
    v = verdict(at(units, "Treat the ranges below"))
    assert (v.ok, v.why) == (False, "points_at_something_not_sent")


@pytest.mark.parametrize("sentence", ["See the figures listed below.", "The steps are as follows.", "Use the following table to compare them.", "The list below shows what to bring."])
def test_C_other_ways_of_pointing_down_the_page(sentence):
    assert verdict("1.2", content=f"Overview\n{sentence}\nA separate line follows the sentence on the page.").why == "points_at_something_not_sent"


def test_C_a_pointer_is_refused_even_when_what_it_points_at_is_sent_too():
    v = verdict("1.2", "1.3", content="Overview\nThe rule for PhD students is below.\nPhD students need a research proposal.")
    assert (v.ok, v.why) == (False, "points_elsewhere")      # EDGEX-292 P7: refuse, don't trim


def test_C_below_as_a_comparison_is_not_pointing():
    assert verdict("1.2", content="Overview\nYou need IELTS 6.5 overall with no band below 6.0.").ok


# --- D. a heading glued to its sentence ------------------------------------------------------------------------------------

def test_D_the_glued_heading_is_cut_off_and_the_deposit_sentence_stays_its_own():
    units = split()
    kinds = {u.text: u.kind for u in units}
    assert kinds["Always check the university's Nepal page"] == "heading"
    assert kinds["Entry requirements can change each year and differ by course."] == "sentence"
    assert kinds["Confirm in writing before you pay a deposit."] == "sentence"
    v = verdict(at(units, "Entry requirements can change"), at(units, "Confirm in writing"))
    assert v.ok and v.answer.split("\n")[1:] == ["Always check the university's Nepal page", "Entry requirements can change each year and differ by course.", "Confirm in writing before you pay a deposit."]


@pytest.mark.parametrize("line", [
    "Students applying to the Australian Government need a visa before they travel.",
    "Check with the Home Office for details about your visa before you fly.",
    "You can study at the University of Chester in a foundation year course.",
    "Apply early for the November Intake because places are limited this year.",
    "The Nepal Embassy office opens early in the morning on weekdays.",
])
def test_D_an_ordinary_sentence_is_never_cut(line):
    assert [u.text for u in split(f"Overview\n{line}")][1:] == [line]


# --- E. facts in stat boxes and tables -------------------------------------------------------------------------------------

BOX = "📊 UK Entry Requirements — Indicative"
TABLE = "Indicative Entry Levels by University Type"
HEADER = "University Type | After +2 (Bachelor's) | After Bachelor's (Master's)"


@pytest.mark.parametrize("content", [PAGE, JOINED_BOX], ids=["cells on separate lines", "a row on one line"])
def test_E_a_stat_box_row_is_a_fact_that_carries_its_title(content):
    units = split(content)
    english = next(u for u in units if "IELTS 6.0–6.5" in u.text and u.kind == "fact")
    assert english.lead == (BOX,) and english.pickable
    assert english.full.startswith(BOX) and "(Varies)" in english.full


def test_E_a_table_row_carries_its_title_and_header_row():
    units = split()
    row = next(u for u in units if u.text.startswith("Modern / mid-ranked"))
    assert (row.kind, row.lead) == ("fact", (TABLE, HEADER))
    assert row.text == "Modern / mid-ranked | About 2.0–2.8 GPA (50–60%) | About 50–55%"
    assert sum(u.kind == "fact" for u in units if u.lead and u.lead[0] == TABLE) == 3      # the last row too: "65–70%+" has no letters


def test_E_the_answer_for_the_uk_requirements_question():
    units = split()
    v = verdict(at(units, "Bachelor's (After +2) |"), at(units, "Master's (After Bachelor's) |"), at(units, "Typical English |"))
    assert v.ok
    assert v.answer.split("\n") == ["From Admizz Education's website:", BOX, "Bachelor's (After +2) | Often 2.4–2.8 GPA at Many Universities",
                                    "Master's (After Bachelor's) | Often 50–60%+", "Typical English | IELTS 6.0–6.5 (Varies)"]


def test_E_table_rows_are_sent_with_the_header_once():
    units = split()
    v = verdict(at(units, "Modern / mid-ranked"), at(units, "Established / strong ranking"))
    assert v.ok and v.answer.split("\n")[1:] == [TABLE, HEADER, "Modern / mid-ranked | About 2.0–2.8 GPA (50–60%) | About 50–55%",
                                                 "Established / strong ranking | About 3.2+ GPA (70%+) | About 60–65%"]


def test_E_a_row_with_two_figures_and_no_header_is_not_a_fact():
    content = "Overview\nIndicative Entry Levels\nModern / mid-ranked About 2.0–2.8 GPA (50–60%) About 50–55%\nEstablished About 3.2+ GPA (70%+) About 60–65%\nThe end of the page."
    assert not any(u.kind == "fact" for u in split(content))


def test_E_one_numbered_line_under_a_heading_is_not_a_table():
    assert not any(u.kind == "fact" for u in split("Overview\nProcessing time\nUsually 3–4 weeks\nThe end of the page is here."))


def test_E_a_fact_about_another_country_is_refused_like_a_sentence():
    units = split()
    assert verdict(at(units, "Typical English |"), question="What are the requirements to study in Canada?").why == "country"


def test_E_a_fact_under_an_old_year_title_is_refused():
    content = "A sentence comes first on this page.\n📊 Entry Requirements in 2019\nTypical English | IELTS 6.0–6.5 (Varies)\nAverage marks | About 50–60%\nThe end of the page is here."
    assert verdict("1.4", content=content, question="Entry requirements?").why == "old_year"


# --- the question that went wrong ------------------------------------------------------------------------------------------

def test_the_four_lines_that_were_sent_can_no_longer_be_sent():
    units = split()
    for start in ("Passport and complete transcripts", "Admizz Education shortlists UK universities"):
        assert not next(u for u in units if u.text.startswith(start)).pickable
    assert verdict(at(units, "Treat the ranges below")).ok is False
    v = verdict(at(units, "Entry requirements can change"), at(units, "Confirm in writing"))
    assert "Passport and complete transcripts" not in v.answer and "Nepal page Entry requirements" not in v.answer


def test_every_single_pick_on_the_page_is_clean():
    units = split()
    for i, u in enumerate(units):
        v = verdict(f"1.{i + 1}") if u.pickable else None
        if v and v.ok:
            for bad in ("shortlists UK universities", "compares your results", "Book Free", "Nepal page Entry", "ranges below"):
                assert bad not in v.answer
            if u.kind != "listhead":
                assert "Passport and complete transcripts" not in v.answer


# --- F. the prompt ---------------------------------------------------------------------------------------------------------

def test_F_the_prompt_asks_for_the_actual_requirement_and_allows_no_answer():
    p = wa._PROMPT
    assert "actual answer" in p and "requirement, number, document" in p
    assert "varies" in p and "not an answer on its own" in p
    assert "sales line" in p and "a person will help" in p
    assert '"found": true' in p and '"found": false' in p


def test_the_model_is_shown_the_facts_with_their_title_and_the_list_with_its_heading():
    shown = {s["text"] for s in wa._for_the_model(split(), 1)}
    assert f"{BOX}\nTypical English | IELTS 6.0–6.5 (Varies)" in shown
    assert f"{TABLE}\n{HEADER}\nHighly competitive | 3.6+ GPA (80%+) | 65–70%+" in shown
    assert "Beyond GPA — What Else Counts\nEnglish test or accepted alternative\nPersonal statement or SOP that matches your course\nAcademic references and CV (Master's)\nClear explanation of any study gap\nPassport and complete transcripts" in shown


# --- review round 1 ------------------------------------------------------------------------------------------------------

TWO_BOXES = ("Intro here is a sentence that ends.\nUK Entry Requirements — Indicative\nBachelor's Often 2.4–2.8 GPA\nMaster's Often 50–60%\n"
             "Australia Entry Levels\nBachelor's About 65–70%\nMaster's About 60–65%\nEnd sentence here is fine.")


def test_each_block_has_its_own_title():
    facts = [(u.text, u.lead) for u in split(TWO_BOXES) if u.kind == "fact"]
    assert facts == [("Bachelor's Often 2.4–2.8 GPA", ("UK Entry Requirements — Indicative",)), ("Master's Often 50–60%", ("UK Entry Requirements — Indicative",)),
                     ("Bachelor's About 65–70%", ("Australia Entry Levels",)), ("Master's About 60–65%", ("Australia Entry Levels",))]


def test_an_australia_row_is_never_sent_under_the_uk_title():
    units = split(TWO_BOXES)
    ids = [f"1.{i + 1}" for i, u in enumerate(units) if u.kind == "fact"]
    v = verdict(ids[2], content=TWO_BOXES, question="What are the requirements to study in the UK?")
    assert not v.ok and v.why == "country"
    v = verdict(ids[0], content=TWO_BOXES, question="What are the requirements to study in the UK?")
    assert v.ok and "Australia" not in v.answer and "UK Entry Requirements — Indicative" in v.answer


def test_a_heading_between_the_title_and_its_rows_gives_no_facts():
    content = ("Intro here is a sentence that ends.\nUK Entry Requirements — Indicative\nYour Marks Convert Each University Sets Its Own Rule\n"
               "Bachelor's Often 2.4–2.8 GPA\nMaster's Often 50–60%\nEnd sentence here is fine.")
    assert not any(u.kind == "fact" for u in split(content))


def test_a_line_without_a_figure_in_the_middle_ends_the_block():
    content = "Intro here is a sentence that ends.\nUK Entry Requirements\nBachelor's Often 2.4–2.8 GPA\nMaster's Often 50–60%\nSee each university\nDoctorate Often 70–75%\nEnd sentence here is fine."
    assert [u.text for u in split(content) if u.kind == "fact"] == ["Bachelor's Often 2.4–2.8 GPA", "Master's Often 50–60%"]


@pytest.mark.parametrize("sentence", [
    "Most Nepali students choose Canada because it offers work rights after study.",
    "Many students now prefer Australia because the visa is quicker to get.",
    "Students who want London should apply before the deadline in March.",
])
def test_an_unglue_never_cuts_before_a_place(sentence):
    assert [u.text for u in split(f"A sentence comes first on this page.\n{sentence}")][1:] == [sentence]


def test_an_unglue_cuts_only_a_word_the_page_also_writes_in_lower_case():
    glued = "Always check the university's Nepal page Entry requirements can change each year and differ by course."
    assert wa._unglue(glued, frozenset({"entry"})) == ["Always check the university's Nepal page", "Entry requirements can change each year and differ by course."]
    assert wa._unglue(glued, frozenset()) == [glued]


@pytest.mark.parametrize("contact", ["Call +977 9800000000", "hello@admizz.com", "www.admizzeducation.com", "Visit https://admizzeducation.com"])
def test_a_contact_block_is_not_a_pickable_list(contact):
    units = split(f"A sentence comes first on this page.\nContact the office\nKathmandu head office\n{contact}\nThe office opens early in the morning on weekdays.")
    assert not any(u.kind in ("listhead", "item") for u in units)


def test_a_place_is_never_cut_before_even_if_the_page_writes_it_in_lower_case():
    sentence = "Most Nepali students choose Canada because it offers work rights after study."
    assert wa._unglue(sentence, frozenset({"canada", "nepali"})) == [sentence]
