"""
Label echo: a tap that arrives as typed text.

The EdgeX Inbox chat can only send text, so tapping a welcome tile, a choice option or a next-step chip reaches the agent as the
label typed out ("Find the right country"). When the text EXACTLY equals (ignoring case, spacing and punctuation) the label of a
chip, tile or option in the assistant's LAST turn, it is converted into the same `block_action` the branded widget would have
sent, and goes through the same validation and routing. Anything else, including a label from an older turn, is a normal question.

Pure functions, no I/O: the caller passes the blocks of the last assistant message.
"""
import re

from app.services.money import normalize_currency

_JOINING = re.compile(r"[.'\u2019`]")      # inside a word these join it up: "U.K." = "UK", "Master's" = "Masters"
_NOT_WORD = re.compile(r"[^\w]+", re.UNICODE)


def normalise_label(text: str) -> str:
    """casefold, drop periods and apostrophes, turn any other punctuation or symbol into a space, collapse spaces."""
    return _NOT_WORD.sub(" ", _JOINING.sub("", str(text or "").casefold())).strip()


# "15000 USD" / "$15,000" / "15000": what the Inbox chat sends when the visitor sets the budget slider and presses Send.
_SLIDER_TEXT = re.compile(
    r"^\s*(?P<c1>[$£€₹]|[a-z]{3})?\s*(?P<n>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?P<c2>[a-z]{3})?\s*(?:/\s*(?:year|yr)|per year|a year|yearly)?\s*$",
    re.I)


def slider_value(question: str, data: dict) -> float | None:
    """The number in a typed slider answer, or None when the text is anything else (a different currency included)."""
    m = _SLIDER_TEXT.match(str(question or ""))
    if not m:
        return None
    unit = normalize_currency(str(data.get("unit") or ""))
    for cur in (m["c1"], m["c2"]):
        if cur and normalize_currency(cur) != unit:
            return None
    value = float(m["n"].replace(",", ""))
    return int(value) if value.is_integer() else value


def match_shown_label(question: str, blocks: list[dict] | None) -> dict | None:
    """The block_action for a typed label that equals one shown in `blocks`, else None. First match in block order wins."""
    wanted = normalise_label(question)
    if not wanted or not blocks:
        return None
    for block in blocks:
        if block.get("type") == "range_slider" and block.get("block_id") and (data := block.get("data") or {}).get("field"):
            if (value := slider_value(question, data)) is not None:
                return {"blockId": block["block_id"], "blockType": "range_slider", "actionId": "set_value",
                        "values": {"field": data["field"], "value": value}}
            continue
        block_id, block_type, data = block.get("block_id"), block.get("type"), block.get("data") or {}
        if not block_id:
            continue
        base = {"blockId": block_id, "blockType": block_type}
        if block_type == "quick_chips":
            for chip in data.get("chips") or []:
                if chip.get("id") and normalise_label(chip.get("label")) == wanted:
                    return {**base, "actionId": chip["id"], "values": {}}
        elif block_type == "journey_cards":
            for tile in data.get("tiles") or []:
                if tile.get("id") and normalise_label(tile.get("title")) == wanted:
                    return {**base, "actionId": "start", "values": {"journey": tile["id"]}}
        elif block_type == "choice_cards" and data.get("field"):
            for option in data.get("options") or []:
                if option.get("id") and normalise_label(option.get("label")) == wanted:
                    return {**base, "actionId": "select", "values": {"field": data["field"], "selected": [option["id"]]}}
    return None
