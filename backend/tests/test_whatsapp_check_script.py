"""scripts/whatsapp_check.py against a fake server and fake pages. Nothing here touches the network."""
import importlib.util
import json
from pathlib import Path

import pytest

from app.services import education_whatsapp as wa

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("whatsapp_check", ROOT / "scripts" / "whatsapp_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

SITE = "admizz-test"
PAGE = "https://admizzeducation.com/answers/uk-student-visa-fee-nepal"
Q = {"id": 1, "question": "How much is tuition in the UK?", "expect": "kb"}


def done(answer="The fee is GBP 558.", basis="kb", reason=None, sources=({"title": "Fee", "url": PAGE},)):
    return {"type": "done", "site_id": SITE, "answer": answer, "needs_human": reason is not None, "needs_human_reason": reason,
            "answer_basis": basis, "sources": list(sources)}


def run(event, page_text="The fee is GBP 558.", question=Q):
    lines = []
    code = check.run([question], SITE, lambda body: event, lambda url: page_text, out=lines.append)
    return code, "\n".join(lines)


def test_a_good_answer_passes_and_shows_its_page():
    code, out = run(done())
    assert code == 0 and "PASS" in out and PAGE in out and "1/1 passed" in out


def test_a_sample_figure_that_is_not_on_the_quoted_page_fails_loudly():
    code, out = run(done("Tuition is 14,000 to 28,000 per year."))
    assert code == 2 and "SAMPLE FIGURE not on the quoted page: 14000, 28000" in out


def test_the_same_figure_is_fine_when_the_page_really_says_it():
    assert run(done("Tuition is 14,000 to 28,000 per year."), "Tuition: GBP 14,000 - 28,000.")[0] == 0


def test_an_unreadable_page_cannot_clear_a_figure():
    def broken(url):
        raise OSError("offline")
    lines = []
    code = check.run([Q], SITE, lambda body: done("Tuition is 14,000 a year."), broken, out=lines.append)
    assert code == 2 and "could not read" in "\n".join(lines)


@pytest.mark.parametrize("event,problem", [
    (done(basis="none", reason="out_of_knowledge", answer="", sources=()), "expected kb, got out_of_knowledge"),
    (done(sources=()), "a kb answer with no page"),
    (done(basis="none", reason="unavailable"), "needs a human, but sent text or pages"),
    ({**done(), "site_id": "someone-else"}, "answered as site 'someone-else'"),
])
def test_other_failures(event, problem):
    code, out = run(event)
    assert code == 1 and problem in out


def test_a_failed_request_is_one_failure_and_the_run_goes_on():
    calls = []

    def ask(body):
        calls.append(body)
        if len(calls) == 1:
            raise TimeoutError
        return done()
    lines = []
    assert check.run([Q, {**Q, "id": 2}], SITE, ask, lambda url: "", out=lines.append) == 1
    assert len(calls) == 2 and "request failed (TimeoutError)" in "\n".join(lines)


def test_history_is_sent_and_every_question_gets_its_own_session():
    bodies = []
    history = [{"role": "user", "content": "IELTS for the UK?"}]
    check.run([{**Q, "history": history}, {**Q, "id": 2}], SITE, lambda b: bodies.append(b) or done(), lambda url: "", out=lambda _l: None)
    assert bodies[0]["history"] == history and "history" not in bodies[1]
    assert bodies[0]["session_id"] != bodies[1]["session_id"] and all(b["channel"] == "whatsapp" for b in bodies)


def test_without_the_key_it_refuses_to_start(monkeypatch, capsys):
    monkeypatch.delenv("EDGEX_SERVER_KEY", raising=False)
    monkeypatch.setattr("sys.argv", ["whatsapp_check.py", "https://search.example.test"])
    assert check.main() == 1 and "Set EDGEX_SERVER_KEY" in capsys.readouterr().err


# --- the list itself ---

QUESTIONS = json.loads((ROOT / "scripts" / "whatsapp_questions.json").read_text(encoding="utf-8"))["questions"]


def test_there_are_fifty_questions_with_valid_expectations():
    assert len(QUESTIONS) == 50 and len({q["id"] for q in QUESTIONS}) == 50
    assert {q["expect"] for q in QUESTIONS} <= {"kb", "smalltalk", "asked_for_person", "sensitive", "language", "out_of_knowledge"}


@pytest.mark.parametrize("q", [q for q in QUESTIONS if q["expect"] not in ("kb", "out_of_knowledge")], ids=lambda q: q["question"])
def test_the_questions_decided_by_code_are_decided_as_listed(q):
    text = q["question"]
    got = ("smalltalk" if wa.smalltalk(text, "Admizz") else "asked_for_person" if wa.wants_person(text) else "sensitive" if wa.is_sensitive(text)
           else "language" if wa.nepali_needs_person(text) else "model")
    assert got == q["expect"]


@pytest.mark.parametrize("q", [q for q in QUESTIONS if q["expect"] in ("kb", "out_of_knowledge")], ids=lambda q: q["question"])
def test_the_questions_for_the_model_are_not_caught_before_it(q):
    text = q["question"]
    assert not (wa.smalltalk(text, "Admizz") or wa.wants_person(text) or wa.is_sensitive(text) or wa.nepali_needs_person(text))
