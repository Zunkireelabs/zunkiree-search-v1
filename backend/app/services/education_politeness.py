"""
Formal Nepali for every reply the education agent writes in Nepali (Devanagari or Romanized).

The prompt asks the model for "tapai"/"hajur" and never "timi/timro/timilai", but a model sometimes slips, mostly in the short
sentence it writes after a card. This is the code guard: it rewrites the informal forms, so the student never reads them.
"""
import re

NEPALI_RULE = ('NEPALI POLITENESS: When you write Nepali (Devanagari or Romanized), always use the formal "tapai" or "hajur" '
               '(तपाईं / हजुर). NEVER use the informal "timi", "timro", "timilai" (तिमी / तिम्रो / तिमीलाई). '
               'Use "tapai ko", not "timi ko"; "tapailai", not "timilai".')

# longest first, so "timilai" is not read as "timi" + "lai"
_ROMAN = [("timiharulai", "tapaiharulai"), ("timiharu", "tapaiharu"), ("timilai", "tapailai"), ("timile", "tapaile"),
          ("timro", "tapaiko"), ("timrai", "tapaiko"), ("timi", "tapai")]
_ROMAN_RX = re.compile(r"(?<![A-Za-z])(" + "|".join(a for a, _ in _ROMAN) + r")(?![A-Za-z])", re.I)
_ROMAN_MAP = dict(_ROMAN)
_DEVA = [("तिमीहरूलाई", "तपाईंहरूलाई"), ("तिमीलाई", "तपाईंलाई"), ("तिम्रो", "तपाईंको"), ("तिमी", "तपाईं")]


def formalize(text: str) -> str:
    """The text with informal Nepali "you" forms replaced by the formal ones. Anything else is left exactly as written."""
    def roman(m: re.Match) -> str:
        new = _ROMAN_MAP[m.group(1).lower()]
        return new.capitalize() if m.group(1)[0].isupper() else new
    out = _ROMAN_RX.sub(roman, text)
    for informal, formal in _DEVA:
        out = out.replace(informal, formal)
    return out
