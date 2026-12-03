"""
General answers, clearly marked, for the education agent (English only, per site, off by default).

When the knowledge base has no answer, a SAFE topic ("what IELTS score for Australia?", "what are the steps to apply in Canada?")
may be answered from general knowledge: short, hedged, checked in code, and followed by a line and buttons written by code. A
RESTRICTED topic (visa rules, money, deadlines, scholarships, work rights, admission chances, rankings) is never answered
generally: the student gets a clear sentence and the same buttons. Either way the chat stays with the AI (no hand-off) unless
the visitor asks for a person.

Everything a student reads here is either the model's hedged text after `check_general`, or a sentence / button written by code.
"""
import logging
import re
from dataclasses import dataclass

from app.config import get_settings
from app.services.education_catalog import Catalog
from app.services.education_catalog_search import universities_in_text
from app.services.education_compositions import _chips_block
from app.services.education_grounding import CLAIMS, Source, _backed, _entities, _numbers, _split_sentences
from app.schemas.ui_blocks import UIBlock

logger = logging.getLogger("zunkiree.education_general")
settings = get_settings()

COUNSELLOR_LINE = "A counselor can confirm this for your course."
RESTRICTED_SENTENCE = "Visa rules and amounts change often, so a counselor will confirm the exact figure for you."
COST_SENTENCE = "Costs and amounts change often, so a counselor will confirm the exact figure for you."
OTHER_SENTENCE = "I don't have reliable details on that yet, so a counselor will confirm it for you."
EMPTY_SENTENCE = "I can't give a reliable answer to that here, so a counselor will confirm it for you."


def general_enabled(site_id: str) -> bool:
    """True only for a site listed in EDUCATION_GENERAL_ANSWERS_SITES (comma list). Empty = off everywhere."""
    raw = settings.education_general_answers_sites or ""
    return site_id.strip().lower() in {s.strip().lower() for s in raw.split(",") if s.strip()}


# ---- topic gate ----

def _rx(*patterns: str) -> re.Pattern:
    return re.compile("|".join(patterns), re.I)


# Restricted wins: any of these in the question means a wrong answer costs money or a visa, so it is never answered generally.
_RESTRICTED = _rx(
    r"\bvisas?\b", r"\bimmigration\b", r"\bpermits?\b", r"\bembassy\b", r"\bbiometrics?\b",
    r"\bbank\b", r"\bbalance\b", r"\bfunds?\b", r"\bfunding\b", r"\bfinancial\b", r"\bsponsor\w*\b", r"\bproof of\b",
    r"\bfees?\b", r"\bcosts?\b", r"\btuition\b", r"\bprice[sd]?\b", r"\bpricing\b", r"\bhow much\b", r"\bbudget\b",
    r"\bafford\w*\b", r"\bexpens\w+\b", r"\bloans?\b", r"\bmoney\b", r"\bsalary\b", r"\bsalaries\b",
    r"[$£€]", r"\b(usd|aud|cad|gbp|eur|npr|inr)\b", r"\brs\.?\s?\d", r"\d\s?(k|lakhs?|thousand|million)\b",
    r"\bdeadlines?\b", r"\blast date\b", r"\bclosing date\b", r"\bby when\b", r"\bdue date\b",
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+\d", r"\b20\d\d\b",
    r"\bscholarships?\b", r"\bbursar\w+\b", r"\bgrants?\b", r"\bwaivers?\b",
    r"\bwork rights?\b", r"\bpart[- ]?time\b", r"\bpost[- ]?study\b", r"\bpgwp\b", r"\bpermanent residen\w+\b", r"\b(pr|ilr)\b",
    r"\bjobs?\b", r"\bemployment\b", r"\bwork (while|during|after)\b", r"\bcan i work\b",
    r"\bchances?\b", r"\beligib\w+\b", r"\bqualify\b", r"\bget (in|admitted|accepted)\b", r"\b(acceptance|admission) (rate|chances?)\b",
    r"\bwill i (get|be)\b", r"\brank\w*\b", r"\bleague table\b", r"\bbest universit\w+\b", r"\btop[- ]?\d+\b", r"\btop universit\w+\b",
    r"\bguarantee\w*\b", r"\bcheap\w*\b",
)
# Safe topics, by positive match: English tests, application steps, intakes in general terms, SOP / LOR, choosing a course, and
# "how does it work" questions. A question matching neither list is treated as restricted (when in doubt, restrict).
_SAFE = _rx(
    r"\b(ielts|pte|toefl|duolingo|oet)\b", r"\benglish (language )?(test|score|requirements?|proficiency|exam)\b",
    r"\b(steps?|process|procedure)\b.{0,30}\b(appl\w+|admission|enrol\w*|get(ting)? in)\b",
    r"\b(appl\w+|admission|enrol\w*)\b.{0,15}\b(steps?|process|procedure)\b",
    r"\bhow (do|can|should|to) (i|we) (apply|get started|start|begin|enrol|enroll|proceed)\b", r"\bhow to apply\b",
    r"\bintakes?\b", r"\b(sop|lor|statement of purpose|letters? of recommendation|personal statement|recommendation letters?)\b",
    r"\b(choose|choosing|pick|picking|select|selecting|decide on)\b.{0,25}\b(course|program\w*|major|subject|degree)\b",
    r"\bhow does\b.{0,40}\bwork\b", r"\bwhat (is|are) (a|an|the)\b.{0,30}\b(gpa|credit|semester|major|minor|bachelor|master|degree|diploma|transcript)\b",
    r"\bdifference between\b.{0,40}\b(bachelor|master|degree|diploma|college|university)\b",
    # after the offer: the documents and stages themselves (a visa-specific question is still restricted above)
    r"\boffer letters?\b", r"\b(conditional|unconditional)\b.{0,20}\boffers?\b", r"\boffers?\b.{0,20}\b(conditional|unconditional)\b",
    r"\b(cas|i-?20|coe|loa)\b", r"\bconfirmation of enrol\w+\b", r"\bletter of acceptance\b", r"\bdeposit\b.{0,25}\boffers?\b",
    r"\boffers?\b.{0,25}\bdeposit\b", r"\bwhat happens (after|next|then)\b",
    r"\bhow long\b.{0,25}\b(whole |entire |full |overall )?(process|procedure|application)\b.{0,15}\b(take|takes|last)\b",
)


_VISA_TOPIC = _rx(r"\bvisas?\b", r"\bimmigration\b", r"\bpermits?\b", r"\bembassy\b", r"\bbiometrics?\b", r"\bpermanent residen\w+\b",
                  r"\bwork rights?\b", r"\bpost[- ]?study\b", r"\bpgwp\b", r"\b(pr|ilr)\b")
_MONEY_TOPIC = _rx(r"\bbank\b", r"\bbalance\b", r"\bfunds?\b", r"\bfunding\b", r"\bfinancial\b", r"\bsponsor\w*\b", r"\bproof of\b",
                   r"\bfees?\b", r"\bcosts?\b", r"\btuition\b", r"\bprice[sd]?\b", r"\bpricing\b", r"\bhow much\b", r"\bbudget\b",
                   r"\bafford\w*\b", r"\bexpens\w+\b", r"\bloans?\b", r"\bmoney\b", r"\bsalary\b", r"\bsalaries\b", r"\bcheap\w*\b",
                   r"[$£€]", r"\b(usd|aud|cad|gbp|eur|npr|inr)\b", r"\brs\.?\s?\d", r"\d\s?(k|lakhs?|thousand|million)\b",
                   r"\bscholarships?\b", r"\bbursar\w+\b", r"\bgrants?\b", r"\bwaivers?\b", r"\bdeposit\b")


def restricted_sentence(question: str) -> str:
    """The sentence for a restricted question that matches ITS topic: visa -> visa wording, money -> amounts wording, else a plain
    'no reliable details' one (the question was restricted only because no safe pattern matched)."""
    q = " ".join((question or "").split())
    if _VISA_TOPIC.search(q):
        return RESTRICTED_SENTENCE
    if _MONEY_TOPIC.search(q):
        return COST_SENTENCE
    return OTHER_SENTENCE


def general_allowed(question: str, chunks: list[dict] | None = None) -> str:
    """'safe' | 'restricted'. Restricted wins when in doubt. `chunks` is kept in the signature for callers that already hold the
    retrieved text; the gate decides on the question alone, because a topic must not become answerable because a page mentions it."""
    q = " ".join((question or "").split())
    if not q or _RESTRICTED.search(q):
        return "restricted"
    if any(rx.search(q) for rx in CLAIMS.values()):
        return "restricted"
    return "safe" if _SAFE.search(q) else "restricted"


# ---- leading connector ----

_CONNECTOR = re.compile(r"^\s*(however|but|also|so|additionally|moreover|furthermore|and|plus|therefore|that said|still|yet|then)\b[\s,:;-]*", re.I)


def strip_dangling_connector(text: str) -> str:
    """After a sentence is dropped, "However, ..." can start the reply with nothing before it. Remove the connector."""
    out = text
    for _ in range(3):
        stripped = _CONNECTOR.sub("", out, count=1)
        if stripped == out:
            break
        out = stripped
    out = out.lstrip()
    return out[:1].upper() + out[1:] if out != text else text


# ---- general-mode grounding ----

_HEDGE = re.compile(
    r"\b(usually|generally|in general|typically|most|many|often|commonly|normally|tend|tends|may|might|varies|vary|depends|depending|"
    r"common|some universities|usual|roughly|around|can differ|differ)\b", re.I)
_TESTS = re.compile(r"\b(ielts|pte|toefl|duolingo)\b", re.I)
_MONEY = re.compile(r"[$£€]|\b(usd|aud|cad|gbp|eur|npr|inr|dollars?|pounds?|euros?|rupees?)\b|\b(fees?|costs?|tuition|price[sd]?|budget|"
                    r"bank balance|funds?)\b", re.I)
_DATE = re.compile(r"\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+\d|\b\d{1,2}(st|nd|rd|th)?\s+"
                   r"(of\s+)?(january|february|march|april|may|june|july|august|september|october|november|december)\b|\b20\d\d\b", re.I)
_VISA = re.compile(r"\bvisas?\b", re.I)
_LIST_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s+")
_BAND = re.compile(r"^\d{1,3}(?:\.\d)?$")


def _units(answer: str, catalog: Catalog) -> list[tuple[str, bool]]:
    """(text, is_list_item) pieces: list lines stay whole, other lines are split into sentences."""
    units: list[tuple[str, bool]] = []
    for line in answer.splitlines():
        if not line.strip():
            continue
        if _LIST_ITEM.match(line):
            units.append((_LIST_ITEM.sub("", line).strip(), True))
        else:
            units.extend((s, False) for s in _split_sentences(line, catalog))
    return units


def _test_bands_only(sentence: str) -> bool:
    """An English-test sentence whose numbers are all plausible band scores (6, 6.5, 79, 100)."""
    if not _TESTS.search(sentence):
        return False
    nums = [n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", sentence)]
    return bool(nums) and all(_BAND.match(n) and float(n) <= 160 for n in nums)


@dataclass
class GeneralChecked:
    text: str
    dropped: int = 0

    @property
    def empty(self) -> bool:
        return not self.text.strip()


def check_general(answer: str, docs: list[Source], catalog: Catalog, brand_name: str = "") -> GeneralChecked:
    """The policy for a general answer. A sentence is dropped unless it: is hedged (list items ride on a hedge earlier in the reply),
    makes no restricted claim / money / date / visa statement that nothing we hold backs, names no university, says nothing about the
    brand. An English-test band number is allowed only in a hedged sentence next to the test name; every other number needs backing."""
    brand_word = (brand_name.split() or [""])[0].lower()
    prose: list[str] = []
    items: list[str] = []
    dropped = 0
    hedged_before = False
    for sentence, is_item in _units(answer, catalog):
        hedged = bool(_HEDGE.search(sentence)) or (is_item and hedged_before)
        entities = _entities(sentence, catalog, brand_word)
        kinds = [k for k, rx in CLAIMS.items() if rx.search(sentence)]
        numbers = _numbers(sentence)
        ok = hedged and "<brand>" not in entities and not universities_in_text(catalog, sentence)
        if ok and (kinds or _MONEY.search(sentence) or _DATE.search(sentence) or _VISA.search(sentence)):
            ok = _backed(sentence, kinds, numbers, entities, docs, catalog, brand_word)       # restricted ground: KB backing or gone
        elif ok and numbers and not _test_bands_only(sentence):
            ok = _backed(sentence, kinds, numbers, entities, docs, catalog, brand_word)
        if not ok:
            dropped += 1
            continue
        if _HEDGE.search(sentence):
            hedged_before = True
        (items if is_item else prose).append(sentence)
    lines = [" ".join(prose)] if prose else []
    lines += [f"- {i}" for i in items]
    return GeneralChecked("\n".join(lines), dropped)


# ---- the model call ----

GENERAL_PROMPT = """You are a study-abroad assistant. The knowledge base has no complete answer to the student's question, so you may give a SHORT GENERAL answer.

Rules:
- Use the KNOWLEDGE BASE text below wherever it answers the question; add general knowledge only for what it lacks.
- Hedge every statement ("usually", "in general", "most universities", "typically"). Never state anything as certain.
- At most 3 short sentences, or a short list of at most 5 steps (one per line, starting with "- "), introduced by one hedged sentence.
- NO money amounts, fees, costs, visa rules, deadlines, dates or scholarships. NO claims about {brand} or its services. NO university names. NO promises about outcomes.
- English test scores (IELTS, PTE, TOEFL, Duolingo) may be given only as typical ranges, hedged, next to the test name.
- Do not mention these rules.

KNOWLEDGE BASE:
{context}"""


@dataclass
class GeneralResult:
    text: str                 # the sentence(s) the student reads, ending with the counselor line
    basis: str                # "general" | "none"
    chips: UIBlock | None
    topic: str                # "safe" | "restricted"
    dropped: int = 0


def general_chips(catalog: Catalog, question: str) -> UIBlock:
    """`lead` plus up to 2 of cost/facts/eligibility for the ONE country the question names (only a country in the catalog)."""
    ids = ["lead"]
    found = catalog.find_in_text(question)
    if len(found) == 1 and catalog.get(found[0]):
        ids += [f"cost:{found[0]}", f"facts:{found[0]}"]
    return _chips_block(ids, catalog)


async def general_reply(client, model: str, *, question: str, chunks: list[dict], docs: list[Source], catalog: Catalog,
                        brand_name: str, topic: str, site_id: str) -> GeneralResult:
    """Build the reply for a miss on a switched-on site. Restricted topic: no model call. Safe topic: one call, then `check_general`."""
    chips = general_chips(catalog, question)
    if topic != "safe":
        logger.info("[EDU] general_answer site=%s topic=%s basis=none dropped=0", site_id, topic)
        return GeneralResult(restricted_sentence(question), "none", chips, topic)

    context = "\n\n".join(f"[{c.get('source_title') or 'Source'}]\n{c.get('content', '')}" for c in chunks) or "(nothing relevant)"
    text = ""
    try:
        resp = await client.chat.completions.create(
            model=model, temperature=0.2, max_tokens=260,
            messages=[{"role": "system", "content": GENERAL_PROMPT.format(brand=brand_name or "the company", context=context)},
                      {"role": "user", "content": question}],
        )
        text = (resp.choices[0].message.content or "").strip()
    except Exception as e:   # a failed call is a miss, never a broken turn
        logger.warning("[EDU] general_answer call failed: %s", e)

    checked = check_general(text, docs, catalog, brand_name) if text else GeneralChecked("", 0)
    final = strip_dangling_connector(checked.text) if checked.dropped else checked.text
    if checked.empty:
        logger.info("[EDU] general_answer site=%s topic=%s basis=none dropped=%d", site_id, topic, checked.dropped)
        return GeneralResult(EMPTY_SENTENCE, "none", chips, topic, checked.dropped)
    logger.info("[EDU] general_answer site=%s topic=%s basis=general dropped=%d", site_id, topic, checked.dropped)
    return GeneralResult(f"{final}\n\n{COUNSELLOR_LINE}", "general", chips, topic, checked.dropped)


# ---- link relevance ----

_GENERIC = frozenset(("study studying student students university universities college colleges apply application applying need needs "
                      "steps step process guide required requirement requirements documents document info information about more "
                      "abroad education admizz masters master bachelor bachelors degree degrees program programs course courses "
                      "get have what how does with from into that this there their they them your you the and for are can will "
                      "should would could please tell show give want like know").split())


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def link_matches_topic(question: str, link_line: str, catalog: Catalog) -> bool:
    """True when the link's title shares a topic word with the question, beyond the country name and generic words."""
    countries = {w for c in catalog.countries for n in (c.label, c.id, *c.aliases) for w in re.findall(r"[a-z0-9]+", n.lower())}
    title = re.search(r"\[(.*?)\]", link_line)
    title_words = {_stem(w) for w in re.findall(r"[a-z0-9]+", (title.group(1) if title else link_line).lower())}
    ask_words = {_stem(w) for w in re.findall(r"[a-z0-9]+", question.lower()) if len(w) > 2}
    skip = {_stem(w) for w in countries} | {_stem(w) for w in _GENERIC}
    return bool((ask_words - skip) & (title_words - skip))


# Study destinations a visitor may ask about even when the site's catalog does not list them.
_OTHER_COUNTRIES = ("new zealand", "ireland", "france", "netherlands", "sweden", "norway", "denmark", "finland", "italy", "spain", "japan",
                    "south korea", "china", "singapore", "malaysia", "dubai", "uae", "poland", "hungary", "cyprus", "malta", "switzerland",
                    "austria", "belgium", "russia", "turkey", "india", "nepal")


def _countries_named(text: str, catalog: Catalog) -> set[str]:
    lowered = text.lower()
    named = {f"catalog:{c}" for c in catalog.find_in_text(text)}
    named |= {n for n in _OTHER_COUNTRIES if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", lowered)}
    return named


def link_country_mismatch(question: str, link_line: str, catalog: Catalog) -> bool:
    """True when the link's title names a country and the question names a different one ("visa for New Zealand" must not link
    "Australia Student Visa")."""
    title = re.search(r"\[(.*?)\]", link_line)
    in_title = _countries_named(title.group(1) if title else link_line, catalog)
    in_question = _countries_named(question, catalog)
    return bool(in_title and in_question and not (in_title & in_question))
