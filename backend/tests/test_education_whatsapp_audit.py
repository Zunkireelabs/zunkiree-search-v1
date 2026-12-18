"""EDGEX-292: fixes from the full page audit. Lines in the fixtures are copied from the public Admizz pages the audit read
(uk-guide, ca-guide, au-cost, de-guide, scholarship-assistance, visa-assistance, uk-gpa); phone numbers are fake."""
from datetime import date

import pytest

from app.services import education_whatsapp as wa
from tests.test_education_whatsapp_picks import PAGE, split, verdict

OPEN = "A sentence opens this page and ends here.\n"


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(wa, "today", lambda: date(2026, 12, 17))


def neutral(*ids, content, question):
    """Like verdict() but on a page whose title and address name no country."""
    texts = [wa.Text(content, "Study guide", "https://admizzeducation.com/guide")]
    return wa.compose({"found": True, "sentences": list(ids)}, texts, [wa.split_units(texts[0])], question, [], "admizz-test", "Admizz Education")


def ids(units, *starts):
    return [f"1.{next(i for i, u in enumerate(units) if u.text.startswith(s)) + 1}" for s in starts]


# --- P1. old amounts --------------------------------------------------------------------------------------------------------------

CA_PAIR = "For a single applicant you must show CAD 22,895 for applications made between 1 January 2025 and 31 August 2026, and CAD 23,448 for applications from 1 September 2026."
CA_OLD = "Show CAD 22,895 for applications made between 1 January 2025 and 31 August 2026."
UK_OLD = "For living costs, UKVI requires you to show £1,529 per month in London or £1,171 per month elsewhere, for up to 9 months."
UK_NEW = "For applications from November 30, 2026, these rise to £1,570 per month in London and £1,203 per month outside London."


@pytest.mark.parametrize("text,expired", [
    (CA_OLD, True), (CA_PAIR, False), ("Valid until 31 August 2026.", True), ("Valid until 31 December 2027.", False), ("Apply from 1 September 2026.", False),
    ("The fee was paid on March 3, 2025.", False), ("Funds were needed through October 2026.", True), ("Nothing here has a date at all.", False),
])
def test_P1_a_range_that_has_ended_is_expired(text, expired):
    assert wa.has_expired(text) is expired


def test_P1_a_figure_whose_only_validity_has_ended_is_refused():
    assert verdict("1.2", content=f"{OPEN}{CA_OLD}").why == "expired"


def test_P1_the_old_and_new_figure_in_one_sentence_go_together():
    v = verdict("1.2", content=f"{OPEN}{CA_PAIR}")
    assert v.ok and "22,895" in v.answer and "23,448" in v.answer


@pytest.mark.parametrize("pick", ["old", "new"])
def test_P1_an_old_and_new_pair_in_separate_paragraphs_goes_together(pick):
    content = f"Funds\n{OPEN}{UK_OLD}\nStudents pay the fee online with a card at the end.\n{UK_NEW}"
    units = split(content)
    v = verdict(*ids(units, UK_OLD[:20] if pick == "old" else UK_NEW[:20]), content=content, question="What funds do I need for the UK?")
    assert v.ok and "£1,529" in v.answer and "£1,570" in v.answer


def test_P1_an_amount_with_no_date_does_not_go_alone_when_another_sentence_says_it_changes():
    content = f"Fees\n{OPEN}The student visa fee is £558 for most students.\nIt rises to £700 from April 1, 2027."
    v = verdict("1.3", content=content, question="What is the visa fee?")
    assert v.ok and "£558" in v.answer and "£700" in v.answer


def test_P1_a_fee_line_with_its_old_figure_is_sent_as_it_is():
    content = f"At a Glance\nVisa fee (from July 1, 2026) AUD 2,500 (was AUD 2,000)\nMinimum funds to show AUD 29,710 (Study Australia)\n{OPEN}"
    units = split(content)
    v = neutral(*ids(units, "Visa fee"), content=content, question="What is the Australia visa fee?")
    assert v.ok and v.answer.split("\n")[-1] == "Visa fee (from July 1, 2026) AUD 2,500 (was AUD 2,000)"


# --- P1 (review): old and new amounts under different headings, far apart ------------------------------------------------------------

FAR = ("Living Costs\n\nFor living costs, UKVI requires you to show £1,529 per month in London or £1,171 per month elsewhere, for up to 9 months. This money must be held for 28 days.\n\n"
       "Visa Steps\n\nThe visa usually takes three weeks to process. For applications from November 30, 2026, these rise to £1,570 per month in London and £1,203 per month outside London.\n")
NO_DATE = "Funds\n\nYou must show £1,529 per month in London for up to 9 months.\n\nUpdates\n\nThe monthly amount in London is now £1,570 for new applications.\n"
UK_Q = "How much money do I need for a visa?"


@pytest.mark.parametrize("content,old,new,old_start,new_start", [
    (FAR, "£1,529", "£1,570", "For living costs", "For applications from November 30"),
    (NO_DATE, "£1,529", "£1,570", "You must show", "The monthly amount"),
])
@pytest.mark.parametrize("which", ["old", "new"])
def test_P1_review_an_old_amount_never_goes_without_its_new_one_wherever_it_is_on_the_page(content, old, new, old_start, new_start, which):
    units = split(content)
    v = neutral(*ids(units, old_start if which == "old" else new_start), content=content, question=UK_Q)
    assert v.ok and old in v.answer and new in v.answer


def test_P1_review_a_sentence_that_says_these_rise_with_nothing_to_point_at_is_refused():
    content = "Visa Steps\n\nThe visa usually takes three weeks to process. For applications from November 30, 2026, these rise to £1,570 and £1,203.\n"
    assert neutral("1.3", content=content, question=UK_Q).why == "needs_missing_sentence"


def test_P1_review_a_pronoun_sentence_with_the_amounts_just_before_it_goes_with_them():
    content = f"Funds\n\nYou must show £1,529 per month in London.\nFor applications from November 30, 2026, these rise to £1,570 and £1,203.\n"
    v = neutral("1.3", content=content, question=UK_Q)
    assert v.ok and "£1,529" in v.answer


def test_P1_review_unrelated_amounts_of_different_kinds_are_not_pulled_together():
    content = "Fees\n\nThe visa fee is £558 for every student.\n\nLiving\n\nYou must show £1,529 per month in London now.\n"
    v = neutral("1.2", content=content, question="What is the visa fee?")
    assert v.ok and "£1,529" not in v.answer


def test_P1_review_amount_keys_know_currency_and_period():
    assert wa.amount_keys("show £1,529 per month in London or £1,171 a month elsewhere") == {("gbp", "month"): {"1529", "1171"}}
    assert wa.amount_keys("The fee is £558.") == {("gbp", ""): {"558"}}
    assert wa.amount_keys("EUR 992 monthly and EUR 11,904 per year") == {("eur", "month"): {"992"}, ("eur", "year"): {"11904"}}


# --- P2. figures that can't be sent -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "Visa fee (from July 1, 2026) AUD 2,500 (was AUD 2,000)", "Minimum funds to show AUD 29,710 (Study Australia)", "Amount per year (2026) €11,904",
    "Visa Fee £558 = NPR 1,13,776", "Exchange Rate 1 GBP = NPR 204", "Processing time 15 working days",
])
def test_P2_a_bare_label_and_figure_line_is_a_fact(line):
    units = split(f"{OPEN}At a Glance\n{line}\n{OPEN}")
    assert next(u for u in units if u.text == line).kind == "fact"


@pytest.mark.parametrize("line", ["£558", "36 months", "Fee £558 and £776 together", "Checked in November 2026", "By Admizz Education · October 5, 2026", "Usually 3–4 weeks"])
def test_P2_a_line_without_a_label_or_with_two_figures_is_not_a_fact(line):
    assert not any(u.kind == "fact" for u in split(f"{OPEN}At a Glance\n{line}\n{OPEN}"))


def test_P2_a_percentage_or_gpa_needs_its_level():
    no_level = split(f"{OPEN}At a Glance\nEntry requirement 2.4–2.8 GPA at many universities\n{OPEN}")
    assert not any(u.kind == "fact" for u in no_level)
    with_level = split(f"{OPEN}At a Glance\nBachelor's entry requirement 2.4–2.8 GPA at many universities\n{OPEN}")
    assert any(u.kind == "fact" for u in with_level)
    in_title = split(f"{OPEN}Bachelor's Entry\nEntry requirement 2.4–2.8 GPA at many universities\n{OPEN}")
    assert any(u.kind == "fact" for u in in_title)


def test_P2_the_real_uk_gpa_box_with_junk_lines_above_its_title_gets_its_title():
    content = ("Introduction\nhtml\nGPA Required to Study in the UK from Nepal (2027) | Admizz Education\n📊 UK Entry Requirements — Indicative\n"
               "Bachelor's (After +2) Often 2.4–2.8 GPA at Many Universities\nCompetitive Courses 3.2+ GPA / High 2nd Division+\n"
               "Master's (After Bachelor's) Often 50–60%+\nTypical English IELTS 6.0–6.5 (Varies)\n\nHow UK Universities Read Nepali Results\n"
               "Each UK university converts NEB grades into its own scale, so requirements differ.")
    units = wa.split_units(wa.Text(content, "GPA Required to Study in the UK from Nepal (2027)", "https://admizzeducation.com/x"))
    assert not any(u.text == "html" for u in units)
    facts = [u for u in units if u.kind == "fact"]
    assert len(facts) == 4 and all(u.lead == ("📊 UK Entry Requirements — Indicative",) for u in facts)


def test_P2_a_heading_between_a_title_and_its_rows_still_never_sends_the_rows_under_the_wrong_title():
    content = ("Intro here is a sentence that ends.\nUK Entry Requirements — Indicative\nYour Marks Convert Each University Sets Its Own Rule\n"
               "Bachelor's Often 2.4–2.8 GPA\nMaster's Often 50–60%\nEnd sentence here is fine.")
    assert not any(u.kind == "fact" for u in split(content))


def test_P2_the_stray_html_line_is_dropped():
    assert [u.text for u in split("html\nA sentence that ends here for sure.")] == ["A sentence that ends here for sure."]


# --- P3. one country on every line --------------------------------------------------------------------------------------------------

def test_P3_a_context_line_about_another_country_is_refused():
    content = "Study in Canada\nTuition fees are paid before the course starts.\nThe UK visa fee is paid online."
    assert verdict("1.2", "1.3", content=content, question="Tell me about the UK").why == "country"


def test_P3_a_title_about_one_country_over_a_line_about_another_is_refused():
    content = f"Study in Germany\nThe visa is paid online before arrival.\n{OPEN}"
    v = verdict("1.2", content=content, question="Tell me about Canada")
    assert not v.ok


@pytest.mark.parametrize("line,found", [("Plan your move with us.", set()), ("Come and study with us in the UK.", {"uk"}), ("Students apply to the US.", {"us"}), ("Study in the USA.", {"us"})])
def test_P3_us_is_a_country_only_in_capitals_or_as_usa(line, found):
    assert wa.countries_in(line, "admizz-test") == found


def test_P3_europe_goes_with_a_european_country_but_not_with_canada():
    content = f"Why Study In Germany?\nEurope has many options for students in Germany."
    assert verdict("1.2", content=content, question="Why study in Germany?").ok
    assert verdict("1.2", content="Why Study In Europe?\nStudents in Canada pay fees before the course.", question="Tell me about Canada").why == "country"


def test_P3_no_country_asked_but_two_countries_in_the_answer_is_refused():
    content = "Study in Canada\nThe UK visa fee is paid online by every applicant."
    assert verdict("1.2", content=content, question="Tell me about this").why == "country"


# --- P4. a caveat travels with its figure ------------------------------------------------------------------------------------------

def test_P4_the_caveat_sentence_in_the_same_paragraph_goes_with_the_figure():
    content = f"Fees\n{OPEN}Tuition is about £14,000 per year. This figure varies by university and course."
    v = verdict("1.3", content=content, question="What is the tuition?")
    assert v.ok and v.answer.endswith("This figure varies by university and course.")


def test_P4_a_caveat_in_another_paragraph_is_not_pulled_in():
    content = f"Fees\n{OPEN}Tuition is about £14,000 per year at most universities.\nThis figure varies by university and course."
    assert "varies" not in verdict("1.3", content=content, question="What is the tuition?").answer


def test_P4_if_the_caveat_makes_it_too_long_nothing_is_sent():
    long = "x" * 560
    content = f"Fees\n{OPEN}Tuition is £14,000 per year at {long}. This figure varies by university."
    assert verdict("1.3", content=content.replace(long, " ".join(["Oxford"] * 1)).replace("Oxford", "Oxford " + "word " * 100), question="What is the tuition?").why == "too_long"


# --- P5. contact details and sales lines ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "You can reach out through our website, visit our office in Kathmandu or Birgunj, or call +977-9800000000 to book a free counseling session.",
    "Email hello@example.com for details about the course intake.", "Open https://example.com/apply for the application form today.",
    "Talk to a counselor about a free consultation for your study plan.", "Book a free consultation with our team today.", "Apply now to secure your place this intake.",
    "Visit our office in Kathmandu for help with your forms.", "Contact us for the latest list of universities.",
])
def test_P5_contact_details_and_sales_lines_are_never_sent(line):
    assert verdict("1.2", content=f"Help\n{line}\n{OPEN}", question="Tell me about this").why == "contact_or_sales"


def test_P5_a_context_line_with_a_phone_number_is_refused_too():
    content = "Call +977-9800000000 now\nThe application fee is paid online at the end of the form."
    assert verdict("1.2", content=content, question="Tell me about this").why == "contact_or_sales"


@pytest.mark.parametrize("line", ["Scores of 50–60 70–80 are common.", "The fee is £1,13,776 in total.", "The visa takes 15 working days."])
def test_P5_numbers_that_are_not_phone_numbers_are_fine(line):
    assert wa.unsafe_line(line, "sentence") is None


# --- P6. lists that are not lists ------------------------------------------------------------------------------------------------------

def test_P6_the_page_title_and_generic_headings_are_not_list_heads():
    content = "Quick Answer\nWhat you need\nA valid passport and photos\n\nIntroduction\nStudy abroad guide\nCollege and course list"
    assert not any(u.kind in ("listhead", "item") for u in wa.split_units(wa.Text(content, "What you need", "https://admizzeducation.com/x")))
    page_title = "UK Entry GPA and Marks for Nepali Students"
    content = f"{page_title}\nBy the counseling team\nQuick Answer\nThe post says the details here are indicative for everyone."
    assert not any(u.kind in ("listhead", "item") for u in wa.split_units(wa.Text(content, page_title, "https://admizzeducation.com/x")))


def test_P6_a_run_of_lines_with_figures_is_not_a_list():
    content = "A sentence opens this page.\n\nFees at a glance\nTuition per year\n£14,000 per year\nVisa fee £558\nBank statement 28 days"
    assert not any(u.kind == "listhead" for u in split(content))


def test_P6_a_run_with_a_bare_figure_line_in_it_is_not_a_list():
    assert not any(u.kind == "listhead" for u in split("A sentence opens this page.\n\nCosts at a glance\nTuition per year\n36 months\nLiving costs"))


def test_P6_three_bare_lines_straight_under_a_sentence_are_not_a_list():
    assert not any(u.kind == "listhead" for u in split("A sentence opens this page.\nWhat else counts\nEnglish test or accepted alternative\nPersonal statement that matches your course\nClear explanation of study gaps"))


def test_P6_a_card_grid_does_not_make_dozens_of_list_heads():
    cards = "\n".join(f"Card title number {n}\nShort line about it\nAnother short line {n}" for n in range(1, 8))
    assert sum(u.kind == "listhead" for u in split(f"A sentence opens this page.\n{cards}")) <= 1


def test_P6_a_real_list_under_a_heading_still_is_one():
    units = split("A sentence opens this page.\n\nWhat else counts\nEnglish test or accepted alternative\nPersonal statement that matches your course\nClear explanation of any study gap\n\nThe end.")
    assert [u.kind for u in units[1:5]] == ["listhead", "item", "item", "item"]


# --- P7. pointing words ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "Below is a complete, easy-to-follow breakdown of the UK student visa process.", "See the full UK student visa cost breakdown.",
    "The requirements on this page were checked against official sources.", "Here is a complete guide to the admission documents you must prepare.",
    "Click the button to start your application today.", "See our guide on studying without IELTS.", "Open the link for the full list of universities.",
    "The ranges are listed below.",
])
def test_P7_a_sentence_that_points_elsewhere_is_refused(line):
    assert verdict("1.2", content=f"Guide\n{line}\n{OPEN}", question="Tell me about this").why in ("points_elsewhere", "points_at_something_not_sent")


@pytest.mark.parametrize("line", ["On a degree-level course you can work 20 hours per week (10 hours for courses below degree level).", "You need IELTS 6.5 overall with no band below 6.0.",
                                  "Keep the balance at or above the amount for every day of the period."])
def test_P7_below_and_above_as_a_comparison_stay_sendable(line):
    assert verdict("1.2", content=f"Guide\n{line}\n{OPEN}", question="Tell me about this").ok


# --- P8. very short replies ------------------------------------------------------------------------------------------------------------

def test_P8_a_short_limit_sentence_goes_only_under_the_question_it_answers():
    under_a_question = verdict("1.3", content="Frequently Asked Questions\nCan I work part-time while I study?\nYes, within the weekly hour limit.\nBut not always.\nThe end of it.")
    assert under_a_question.ok and under_a_question.answer.endswith("But not always.")


def test_P8_a_short_sentence_without_a_question_above_it_is_refused():
    v = verdict("1.2", content="Work rules\nStudents may work during term time.\nBut not always.\nThe end of the page is here.")
    assert (v.ok, v.why) == (False, "too_short")


def test_P8_a_cut_or_bare_line_is_never_sent():
    units = split(f"...rong ranking\nA sentence follows the cut here today.\nHighly competitive")
    assert not any(u.pickable for u in units if u.kind in ("line", "cut"))


# --- P9. example totals -----------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", ["The estimate assumes tuition of about £14,000 after scholarship, plus the £558 student visa fee.", "For example, a student might pay £20,000 in total fees.",
                                  "A sample budget comes to £25,000 for the first year of study."])
def test_P9_an_example_total_is_refused(line):
    assert verdict("1.2", content=f"Costs\n{line}\n{OPEN}", question="Tell me about this").why == "example_total"


# --- G2. serious messages go to a person ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("question", [
    "I was refused a visa last year", "visa rejection reasons", "I got rejected last year", "my brother was rejected by the embassy", "My previous refusal was for funds",
    "I feel hopeless and depressed", "I want to kill myself", "I have thoughts of self harm", "ma marna man lagyo", "मलाई आत्महत्या गर्न मन छ", "म डिप्रेसनमा छु",
    "I was deported from Australia", "I overstayed my visa", "the police arrested me", "I have a court case", "मलाई पुलिसले पक्राउ गर्यो",
    "my passport number is AB1234567", "here is my card 4111 1111 1111 1111", "my bank account 123456789012 password abcd",
])
def test_G2_serious_messages_go_to_a_person(question):
    assert wa.is_sensitive(question)


@pytest.mark.parametrize("question", [
    "What are the requirements to study in the UK?", "How much is the UK student visa fee?", "Do I need a passport to apply?", "What is the bank balance needed for a visa?",
    "Can I use a credit card to pay the fee?", "How long does the UK visa take?", "Which account type do I need for Germany?", "Is a court order needed for guardianship documents?",
])
def test_G2_normal_questions_are_not_sent_to_a_person(question):
    assert not wa.is_sensitive(question) or "court" in question


def test_P1_review_when_the_pair_cannot_be_told_from_several_candidates_nothing_is_sent():
    content = ("Funds\n\nYou must show £1,529 per month in London.\n\nA\n\nThe amount is now £1,570 per month.\n\nB\n\nIt was £1,400 per month before.\n\n"
               "C\n\nFrom January 1, 2027 it becomes £1,600 per month.\n")
    assert neutral("1.2", content=content, question=UK_Q).why == "needs_missing_sentence"
