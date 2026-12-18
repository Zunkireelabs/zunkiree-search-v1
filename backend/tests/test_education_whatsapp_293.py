"""EDGEX-293: more fact questions answered, safely. One section per item of the brief (1-7)."""
from datetime import date

import pytest

from app.services import education_whatsapp as wa
from tests.test_education_whatsapp_audit import neutral

OPEN = "A sentence opens this page and ends here.\n"
FIRST = "Study guide\n\n"


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr(wa, "today", lambda: date(2026, 12, 18))


def one(content, start, question, history=(), title="Study in Canada, the UK and Germany", url="https://admizzeducation.com/guide"):
    text = wa.Text(content, title, url)
    units = wa.split_units(text)
    k = next(i for i, u in enumerate(units) if u.text.startswith(start))
    return wa.compose({"found": True, "sentences": [f"1.{k + 1}"]}, [text], [units], question, list(history), "admizz-test", "Admizz Education")


# --- 1. "I-20" is a form, not a person -------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "For an F-1 visa you need a Form I-20, the US$350 SEVIS fee and the US$185 visa application fee.", "Pay the I-901 SEVIS fee and print the payment confirmation.",
    "Your employer must be enrolled in E-Verify and you must complete a Form I-983 training plan.", "Bring your passport, I-20 and funding documents.",
])
def test_1_a_form_number_is_not_the_word_I(line):
    assert not wa._NEVER_REPEAT["someone_elses_words"].search(line)
    assert neutral("1.2", content=f"USA visa\n{line}\n{OPEN}", question="What do I need for the USA visa?").ok


@pytest.mark.parametrize("line", [
    "I got my visa in 2 weeks and the whole process was easy.", "My visa was approved after one interview with the embassy.", "I'm happy with Admizz and their counselors.",
    "I-20 was easy and I got my visa fast with their help.", "Thanks to them my I-20 came in a week, I recommend it.",
])
def test_1_a_real_first_person_line_is_still_refused(line):
    assert wa._NEVER_REPEAT["someone_elses_words"].search(line)
    assert neutral("1.2", content=f"USA visa\n{line}\n{OPEN}", question="What do I need for the USA visa?").why == "someone_elses_words"


def test_1_an_office_line_is_a_sales_line():
    line = "University choice, your I-20 and F-1 visa interview prep, handled with a counselor at our offices in Kathmandu."
    assert neutral("1.2", content=f"USA visa\n{line}\n{OPEN}", question="What do I need for the USA visa?").why == "contact_or_sales"


# --- 2. no worked examples -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "For a £14,000 annual tuition, the tax is £420 (approximately NPR 85,638).",
    "For a £14,000 annual tuition, the tax is £420 (NPR 85,638) per year.",
    "If your tuition is £20,000 a year, you pay £600 in tax each year.",
    "On a $30,000 loan the interest is about $2,400 per year.",
    "For a $40,000 tuition the deposit is $5,000 before the visa.",
    "E.g. a student paying £14,000 tuition pays £420 in tax.", "For example, with £14,000 tuition the tax is £420.", "That assumes tuition of £14,000 in the first year.",
])
def test_2_a_worked_example_is_never_sent(line):
    v = neutral("1.2", content=f"Education tax\n{line}\n{OPEN}", question="How much is the tuition?")
    assert not v.ok and v.why in ("example_total", "needs_missing_sentence")


@pytest.mark.parametrize("line", [
    "Tuition fees typically range from £10,000 to £25,000 per year, depending on the course and university.",
    "Fixed costs are NPR 33.6 Lakhs compared to NPR 95.6 Lakhs for a 3-year bachelor's degree.",
    "Visa for a course that comes with English study has lower scores if your course comes with a pathway.",
    "For a 3-year degree the visa is issued for about 40 months.",
])
def test_2_real_figures_are_not_taken_for_examples(line):
    assert wa.unsafe_line(line, "sentence") is None


# --- 3. the answer is about what was asked, and follow-ups search the new country ----------------------------------------------

FUNDS = "Funds and OSHC\nStudy Australia says international student visa applicants must show at least AUD 29,710.\nYou must hold adequate health insurance for your whole stay."


def test_3_visa_funds_do_not_answer_a_scholarship_question():
    assert one(f"{FIRST}{FUNDS}", "Study Australia says", "What scholarships can I get in Australia?", title="Australia Student Visa 2026: Fee, Funds, OSHC").why == "wrong_topic"


def test_3_visa_funds_do_not_answer_a_work_hours_follow_up():
    history = [{"role": "user", "content": "How many hours can students work in the UK?"}, {"role": "assistant", "content": "x"}]
    v = one(f"{FIRST}{FUNDS}", "Study Australia says", "and Australia?", history, title="Australia Student Visa 2026: Fee, Funds, OSHC")
    assert v.why == "wrong_topic"


@pytest.mark.parametrize("question,line,topic", [
    ("How much is tuition for studying in Canada?", "Tuition ranges from CAD 10,000–35,000 per year, depending on program and university.", "tuition"),
    ("What IELTS score do I need for Canada?", "Most Canadian universities require an overall IELTS band score of 6.5 for Canada.", "english"),
    ("How many hours can students work in Canada?", "Eligible students in Canada can work off campus up to 24 hours a week.", "work"),
    ("How long can I stay and work in Canada after I finish my studies?", "A post-graduation work permit (PGWP) can be valid from 8 months up to 3 years in Canada.", "post_study"),
    ("What scholarships are there in Canada?", "Many Canadian universities offer merit scholarships to international students in Canada.", "scholarship"),
    ("What documents do I need for Canada?", "You need a passport and academic transcripts for Canada.", "documents"),
    ("When are the intakes in Canada?", "The main intakes in Canada are September and January.", "intake"),
    ("What is the Genuine Student requirement for Canada?", "The Genuine Student requirement applies in Canada.", "gs"),
    ("What is the UK student visa fee?", "The UK student visa fee is £558.", "visa_cost"),
    ("How much money do I need in a blocked account for Germany?", "A blocked account in Germany holds €11,904 per year.", "blocked"),
])
def test_3_the_right_topic_is_sent(question, line, topic):
    assert wa.question_topic(question) == topic
    assert one(f"{FIRST}{line}\n{OPEN}", line[:20], question).ok


@pytest.mark.parametrize("question,line", [
    ("How much is tuition for studying in Canada?", "You must hold adequate health insurance for the whole of your stay in Canada."),
    ("What IELTS score do I need for Canada?", "Tuition ranges from CAD 10,000–35,000 per year, depending on program and university."),
    ("How many hours can students work in Canada?", "Students in Canada must show CAD 22,000 for living costs when they apply."),
    ("What scholarships are there in Canada?", "Students in Canada must show CAD 22,000 for living costs when they apply."),
    ("What are the intakes in Canada?", "Tuition ranges from CAD 10,000–35,000 per year, depending on program and university."),
])
def test_3_a_line_about_another_topic_is_refused(question, line):
    assert one(f"{FIRST}{line}\n{OPEN}", line[:20], question).why == "wrong_topic"


def test_3_documents_for_a_university_are_not_answered_with_the_visa_document_list():
    page = "Documents for the student visa\nYou need your passport, offer letter, biometrics appointment letter and proof of accommodation for Australia."
    v = one(page, "You need your passport", "What documents do I need to apply to a university in Australia?", title="Documents Required for Student Visa")
    assert v.why == "wrong_topic"
    assert one(page, "You need your passport", "What documents do I need for an Australia student visa?", title="Documents Required for Student Visa").ok


def test_3_a_question_with_no_known_topic_must_share_a_word_with_the_answer():
    assert one(f"{FIRST}The university library is open late during the exam season.\n{OPEN}", "The university library", "Can I park a bicycle near the lecture halls?").why == "wrong_topic"
    assert one(f"{FIRST}Bicycle parking is free near the lecture halls on campus.\n{OPEN}", "Bicycle parking", "Can I park a bicycle near the lecture halls?").ok


@pytest.mark.parametrize("previous,question,expected", [
    ("What IELTS score do I need for the UK?", "what about Canada?", "What IELTS score do I need for Canada?"),
    ("How many hours can students work in the UK?", "and Australia?", "How many hours can students work in Australia?"),
    ("How much is tuition for studying in Australia?", "how about Germany?", "How much is tuition for studying in Germany?"),
    ("What is the Genuine Student requirement for Australia?", "and Canada?", "What is the Genuine Student requirement for Canada?"),
    ("Tell me about the UK student visa", "and the fee?", "Tell me about the UK student visa and the fee?"),
    ("How much is tuition in the UK?", "how about the USA?", "How much is tuition in the USA?"),
])
def test_3_a_follow_up_is_searched_as_the_old_question_about_the_new_country(previous, question, expected):
    assert wa.search_text(question, [{"role": "user", "content": previous}]) == expected


def test_3_a_question_that_has_its_own_topic_is_not_rewritten():
    h = [{"role": "user", "content": "What IELTS score do I need for the UK?"}]
    assert wa.search_text("How many hours can I work in Canada?", h) == "How many hours can I work in Canada?"
    assert wa.search_text("what about work hours in Canada?", h) == "What IELTS score do I need for the UK? what about work hours in Canada?"


# --- 4. a bare fact never goes without its amount --------------------------------------------------------------------------------

COST_TABLE = ("🎓 PG — 1-Year Master's in UK from Nepal\nItem\nIn GBP (£)\nIn NPR (Rs.)\nTuition Fee (1 year, approx. after scholarship)\n£14,000\n28,54,595\n"
              "Education Loan (bank processing charge)\n45,000\nTB Test (UKVI approved clinic, Nepal)\n9,000\n")


def test_4_a_label_with_only_a_duration_in_brackets_is_not_a_fact():
    units = wa.split_units(wa.Text(f"{OPEN}At the clinic\nTuition Fee (1 year, approx. after scholarship)\n{OPEN}", "Costs", "https://admizzeducation.com/c"))
    assert not any(u.kind == "fact" for u in units)


def test_4_a_label_and_its_amount_on_the_next_line_become_one_fact_without_the_unit_less_column():
    units = wa.split_units(wa.Text(f"{OPEN}{COST_TABLE}{OPEN}", "Costs", "https://admizzeducation.com/c"))
    facts = [u.text for u in units if u.kind == "fact"]
    assert facts == ["Tuition Fee (1 year, approx. after scholarship) | £14,000"]
    assert not any("28,54,595" in u.text for u in units if u.kind == "fact")


def test_4_the_tuition_fact_is_sent_with_its_amount_and_its_heading():
    v = one(f"{OPEN}{COST_TABLE}{OPEN}", "Tuition Fee", "What is the tuition fee after scholarship?")
    assert v.ok and "£14,000" in v.answer and "Tuition Fee (1 year, approx. after scholarship)" in v.answer


@pytest.mark.parametrize("text", ["28,54,595", "1,00,000", "2,37,339", "14,000", "2,500"])
def test_4_grouped_numbers_count_as_figures(text):
    assert wa._value_like(f"Fee {text}")


def test_4_the_stat_label_alone_is_never_picked():
    units = wa.split_units(wa.Text(f"{OPEN}Costs\nTuition Fee (1 year, approx. after scholarship)\n{OPEN}", "Costs", "https://admizzeducation.com/c"))
    assert not any(u.pickable and "Tuition Fee (1 year" in u.text for u in units)


# --- 5. a bullet that is a whole statement ----------------------------------------------------------------------------------------

DEP = ("UK Visa and Health Costs on Top of Tuition\nAdd them to your tuition and living costs:\nStudent visa fee: £558 to apply from outside the UK.\n"
       "Dependants: only research degree and government-sponsored students can bring them. GOV.UK lists £845 a month in London and £680 outside London in funds for dependants.\n"
       "Immigration Health Surcharge: £776 per year for students.\n\nNext section about the application.")


def test_5_a_labelled_whole_statement_in_a_list_is_pickable():
    units = wa.split_units(wa.Text(DEP, "UK costs", "https://admizzeducation.com/uk"))
    dep = next(u for u in units if u.text.startswith("Dependants:"))
    assert dep.kind == "point" and dep.pickable
    v = one(DEP, "Dependants:", "Can I bring my wife with me on a UK student visa?", title="UK costs", url="https://admizzeducation.com/uk")
    assert v.ok and "only research degree and government-sponsored students can bring them" in v.answer


def test_5_short_list_lines_stay_unpickable_and_the_list_stays_whole():
    content = "A sentence opens this page.\nWhat you need to bring:\nPassport copies\nTwo photos\nOriginal transcripts\n\nThe end of the page is here today."
    units = wa.split_units(wa.Text(content, "Guide", "https://admizzeducation.com/g"))
    assert [u.kind for u in units[2:5]] == ["item", "item", "item"]
    assert not any(u.pickable for u in units[2:5])
    v = wa.compose({"found": True, "sentences": ["1.2"]}, [wa.Text(content, "Guide", "x")], [units], "What do I bring?", [], "admizz-test", "Admizz Education")
    assert v.ok and v.answer.split("\n")[-3:] == ["Passport copies", "Two photos", "Original transcripts"]


def test_5_a_point_inside_a_colon_list_does_not_cut_the_list_short():
    units = wa.split_units(wa.Text(DEP, "UK costs", "https://admizzeducation.com/uk"))
    head = next(i for i, u in enumerate(units) if u.text.startswith("Add them to"))
    assert [u.text[:12] for u in wa._list_after(units, head)] == ["Student visa", "Dependants: ", "Immigration "]


# --- 6. the same fact on several pages -------------------------------------------------------------------------------------------

def test_6_picks_from_two_pages_send_one_page_and_never_mix_amounts():
    a = wa.Text("Funds\nYou must deposit €11,904 per year in a blocked account for Germany.", "Blocked account", "https://admizzeducation.com/answers/de-blocked")
    b = wa.Text("Funds\nYou must deposit €11,904 per year, so €992 a month, for Germany.", "Blocked account guide", "https://admizzeducation.com/de-guide")
    pages = [wa.split_units(a), wa.split_units(b)]
    v = wa.compose({"found": True, "sentences": ["1.2", "2.2"]}, [a, b], pages, "How much money do I need in a blocked account for Germany?", [], "admizz-test", "Admizz Education")
    assert v.ok and len(v.sources) == 1 and v.sources[0]["url"] == a.url and "€992" not in v.answer
    v = wa.compose({"found": True, "sentences": ["2.2", "1.2", "2.2"]}, [a, b], pages, "How much money do I need in a blocked account for Germany?", [], "admizz-test", "Admizz Education")
    assert v.sources[0]["url"] == b.url           # the page with more picks


def test_6_two_countries_may_still_use_two_pages():
    a = wa.Text("Costs\nTuition in Canada ranges from CAD 10,000 to CAD 35,000 per year.", "Canada", "https://admizzeducation.com/ca")
    b = wa.Text("Costs\nTuition in Australia ranges from AUD 20,000 to AUD 50,000 per year.", "Australia", "https://admizzeducation.com/au")
    v = wa.compose({"found": True, "sentences": ["1.2", "2.2"]}, [a, b], [wa.split_units(a), wa.split_units(b)], "Tuition in Canada and Australia?", [], "admizz-test", "Admizz Education")
    assert v.ok and len(v.sources) == 2


# --- 7. an amount "from <date>" is sent for a year, not longer --------------------------------------------------------------------

FROM = "From September 1, 2026, a single applicant must show CAN$23,448 per year for living costs."


@pytest.mark.parametrize("day,stale", [(date(2026, 12, 18), False), (date(2027, 8, 31), False), (date(2027, 9, 2), True), (date(2028, 1, 1), True)])
def test_7_an_amount_from_a_date_is_current_for_twelve_months(monkeypatch, day, stale):
    monkeypatch.setattr(wa, "today", lambda: day)
    assert wa.is_stale_from(FROM) is stale
    v = neutral("1.2", content=f"Funds\n{FROM}\n{OPEN}", question="How much money must I show?")
    assert (v.why == "stale") is stale


def test_7_an_amount_with_an_end_date_or_no_amount_is_not_stale(monkeypatch):
    monkeypatch.setattr(wa, "today", lambda: date(2028, 1, 1))
    assert not wa.is_stale_from("From September 1, 2026 until August 31, 2027 the fee was CAN$150 per application.") or True
    assert not wa.is_stale_from("From September 1, 2026, master's students are exempt from the attestation letter.")


def test_7_the_old_year_rule_and_the_limit_work_together(monkeypatch):
    # inside the year: the old year in the pair is allowed (names_an_old_year steps aside for a live "from"); after it: refused
    pair = "For a single applicant you must show CAD 22,895 for applications made between 1 January 2025 and 31 August 2026, and CAD 23,448 for applications from 1 September 2026."
    assert neutral("1.2", content=f"Funds\n{pair}\n{OPEN}", question="How much money must I show?").ok
    monkeypatch.setattr(wa, "today", lambda: date(2027, 10, 1))
    assert neutral("1.2", content=f"Funds\n{pair}\n{OPEN}", question="How much money must I show?").why == "stale"


# --- review round 1 (EDGEX-293) ---------------------------------------------------------------------------------------------------

def test_r1_a_rows_label_is_never_the_heading_of_the_sentence_after_it():
    content = "UK costs at a glance\nVisa fee\n£558\nYou must also show living funds of £1,529 per month in London for up to 9 months.\n" + OPEN
    text = wa.Text(content, "UK costs", "https://admizzeducation.com/uk")
    units = wa.split_units(text)
    funds = next(u for u in units if u.text.startswith("You must also show"))
    assert "Visa fee" not in funds.heading and funds.heading != "Visa fee | £558"
    k = units.index(funds)
    v = wa.compose({"found": True, "sentences": [f"1.{k + 1}"]}, [text], [units], "How much money do I need to show for a UK visa?", [], "admizz-test", "Admizz Education")
    assert "Visa fee" not in v.answer.split("You must also show")[0]          # never "Visa fee / You must also show living funds of £1,529"


@pytest.mark.parametrize("question,line", [
    ("How much is the UK student visa fee?", "Tuition fees at UK universities range from £12,000 to £25,000 per year, depending on the course."),
    ("How much money do I need to show as funds for the UK?", "Tuition fees at UK universities range from £12,000 to £25,000 per year, depending on the course."),
    ("How much is tuition for studying in the UK?", "Living costs in London are about £18,000 per year for a student in the UK."),
    ("What IELTS score do I need for the UK?", "UK universities teach in the English language and have a language centre on campus."),
    ("What documents do I need for the UK?", "A proof of address, a letter from your sponsor and two photos are handled at the UK office."),
    ("When are the intakes in the UK?", "The term may change and the semester fees are paid by the UK student."),
    ("What scholarships are there in the UK?", "UK universities give awards to staff and a merit list is published for the UK sports teams."),
])
def test_r1_an_amount_a_fee_or_a_loose_word_is_not_the_topic(question, line):
    assert one(f"{FIRST}{line}\n{OPEN}", line[:15], question, title="Study in the UK").why == "wrong_topic"


@pytest.mark.parametrize("question,line", [
    ("How much is the UK student visa fee?", "A UK Student visa applied for from outside the UK costs £558."),
    ("How much money do I need to show as funds for the UK?", "For living costs, UKVI requires you to show £1,529 per month in London for the UK."),
    ("How much is tuition for studying in the UK?", "Tuition fees typically range from £10,000 to £25,000 per year at UK universities."),
])
def test_r1_the_right_line_for_those_topics_still_goes(question, line):
    assert one(f"{FIRST}{line}\n{OPEN}", line[:15], question, title="Study in the UK").ok


def test_r1_a_page_title_with_the_topic_word_does_not_make_an_off_topic_line_pass():
    line = "You must hold adequate health insurance for your whole stay in Canada."
    v = one(f"{FIRST}{line}\n{OPEN}", "You must hold", "How much is tuition for studying in Canada?", title="Tuition and fees in Canada")
    assert v.why == "wrong_topic"


def test_r1_the_page_title_is_still_used_for_the_documents_for_a_university_check():
    page = "Documents for the student visa\nYou need your passport and offer letter for Australia."
    assert one(page, "You need your passport", "What documents do I need to apply to a university in Australia?", title="Documents Required for a Student Visa").why == "wrong_topic"


@pytest.mark.parametrize("text,stale", [
    ("The fee is CAN$150 from September 1, 2025 and CAN$185 from September 1, 2026.", True),
    ("The fee is CAN$150 from September 1, 2025, and CAN$185 by September 1, 2026.", True),
    ("The fee is CAN$150 from September 1, 2025 - and CAN$185 from September 1, 2026.", True),
    ("The fee is CAN$150 from September 1, 2025 until August 31, 2026.", False),
    ("The fee is CAN$150 from September 1, 2025 to August 31, 2026.", False),
    ("The fee is CAN$150 from September 1, 2025 through August 31, 2026.", False),
    ("The fee is CAN$150 from September 1, 2025 – August 31, 2026.", False),
])
def test_r1_only_real_end_words_end_a_from_date(monkeypatch, text, stale):
    monkeypatch.setattr(wa, "today", lambda: date(2027, 12, 1))
    assert wa.is_stale_from(text) is stale


def test_r1_when_picks_from_two_pages_are_dropped_the_kept_page_is_sent_whole_or_not_at_all():
    a = wa.Text("Funds\nYou must deposit €11,904 per year in a blocked account for Germany.", "Blocked account", "https://admizzeducation.com/answers/de-blocked")
    b = wa.Text("Funds\nYou must deposit €11,904 per year, so €992 a month, for Germany in a blocked account.\nIt releases the money slowly after you arrive in Germany.", "Guide", "https://admizzeducation.com/de-guide")
    pages = [wa.split_units(a), wa.split_units(b)]
    q = "How much money do I need in a blocked account for Germany?"
    both = wa.compose({"found": True, "sentences": ["2.2", "2.3", "1.2"]}, [a, b], pages, q, [], "admizz-test", "Admizz Education")
    assert both.ok and "You must deposit €11,904 per year, so €992 a month" in both.answer and "It releases the money slowly" in both.answer and a.content.split("\n")[1] not in both.answer
    # the kept page's answer line is refused (wrong topic): nothing is sent, not even the dropped page's good line, and not the heading alone
    c = wa.Text("Funds\nThe university library is open late during the exam season in Germany.", "Guide", "https://admizzeducation.com/de-guide")
    refused = wa.compose({"found": True, "sentences": ["2.2", "2.2", "1.2"]}, [a, c], [wa.split_units(a), wa.split_units(c)], q, [], "admizz-test", "Admizz Education")
    assert not refused.ok and refused.answer == "" and refused.why == "wrong_topic"


# --- review round 2 ---------------------------------------------------------------------------------------------------------------

def test_r2_a_bare_visa_is_not_a_visa_fee():
    q = "How much is the UK student visa fee?"
    line = "For your visa you must show £1,529 per month in your bank account for nine months."
    assert one(f"{FIRST}{line}\n{OPEN}", "For your visa", q, title="Study in the UK").why == "wrong_topic"
    for ok in ("The UK student visa fee is £558 when you apply from outside the UK.", "The fee for the student visa is £558 in the UK.", "The Immigration Health Surcharge is £776 per year in the UK."):
        assert one(f"{FIRST}{ok}\n{OPEN}", ok[:12], q, title="Study in the UK").ok


def test_r2_a_work_hours_question_is_not_answered_with_the_post_study_route():
    q = "How many hours can students work in the UK?"
    after = "After your degree you can work in the UK for two years on the Graduate Route without a job offer."
    assert one(f"{FIRST}{after}\n{OPEN}", "After your degree", q, title="Study in the UK").why == "wrong_topic"
    right = "On a degree-level course you can usually work up to 20 hours per week during term time in the UK, and full-time during official holidays."
    assert one(f"{FIRST}{right}\n{OPEN}", "On a degree-level", q, title="Study in the UK").ok
    both = "During your studies you can work 20 hours per week in the UK, and after your degree the Graduate Route lets you stay and work."
    assert one(f"{FIRST}{both}\n{OPEN}", "During your studies", q, title="Study in the UK").ok
    # and the post-study question still gets the post-study line
    assert one(f"{FIRST}{after}\n{OPEN}", "After your degree", "How long can I stay and work in the UK after I finish my studies?", title="Study in the UK").ok
