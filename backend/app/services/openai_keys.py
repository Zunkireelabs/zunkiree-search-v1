"""
Which OpenAI key a site's calls use.

Every client uses the global key (`settings.openai_api_key`) except the sites named in `EDUCATION_OPENAI_KEY_SITES` (e.g. Admizz), which use
`EDUCATION_OPENAI_API_KEY` so their spend lands on their own budget. The decision lives here and only here: callers pass a `site_id` and
get the right client back. A site gets the education key only when it is listed AND the key is set; otherwise `openai_key_for_site`
returns None, which every call site reads as "use the global key" (exactly today's behaviour).

There is NO fallback to the global key: a failed education-key call (429 budget, 401) fails the normal way. The education key is never
logged. A non-2xx answer on an education-key client logs `openai_key_profile=education site=<id> status=<code>`.
"""
from __future__ import annotations

import logging

from openai import AsyncOpenAI

from app.config import get_settings
from app.services.openai_client import get_openai_client

logger = logging.getLogger("zunkiree.openai_keys")

PROFILE_EDUCATION = "education"
PROFILE_GLOBAL = "global"


def _listed_sites() -> set[str]:
    raw = get_settings().education_openai_key_sites or ""
    return {part.strip() for part in raw.split(",") if part.strip()}


def openai_key_for_site(site_id: str | None) -> str | None:
    """The education key when `site_id` is listed and the key is set, else None (= the global key)."""
    if not site_id:
        return None
    key = (get_settings().education_openai_api_key or "").strip()
    if not key or site_id not in _listed_sites():
        return None
    return key


def key_profile_for_site(site_id: str | None) -> str:
    return PROFILE_EDUCATION if openai_key_for_site(site_id) else PROFILE_GLOBAL


def log_key_profile(site_id: str | None) -> str:
    """One line per request saying which key profile served it (never the key itself)."""
    profile = key_profile_for_site(site_id)
    logger.info("openai_key_profile=%s site=%s", profile, site_id)
    return profile


# One client per (profile kind, site): keeps connections warm like the global client does. Holds the key in memory only.
_site_clients: dict[tuple[str, str], AsyncOpenAI] = {}


def get_site_client(kind: str, site_id: str | None, default: AsyncOpenAI) -> AsyncOpenAI:
    """The client for this site: `default` (the global-key client the caller already has) unless the site uses the education key."""
    key = openai_key_for_site(site_id)
    if key is None:
        return default
    cache_key = (kind, site_id or "")
    client = _site_clients.get(cache_key)
    if client is None:
        client = get_openai_client(kind, api_key=key, key_profile_site=site_id)
        _site_clients[cache_key] = client
    return client


def reset_site_clients() -> None:
    """Test hook: forget the cached education clients (settings changed)."""
    _site_clients.clear()
