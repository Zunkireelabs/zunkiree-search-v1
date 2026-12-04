"""Admizz education chats use their own OpenAI key; every other client keeps the global key.

A site uses EDUCATION_OPENAI_API_KEY only when it is listed in EDUCATION_OPENAI_KEY_SITES AND the key is set. Every OpenAI call made
while serving such a site must use it (chat, understanding, shape, blocks, general reply, retrieval embeddings, rerank, personalization,
ingestion embeddings, profile builder). A failing education key is NOT retried on the global key. The key never appears in a log.
No network: clients are scripted fakes or are inspected for the api_key they were built with."""
import json
import logging
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import openai
import pytest

from app.config import get_settings
from app.services import education_agent, education_general, embeddings, llm, openai_keys, personalization
from app.services import query as query_module
from app.services.openai_client import get_openai_client
from app.services.openai_keys import (
    get_site_client, key_profile_for_site, log_key_profile, openai_key_for_site, reset_site_clients,
)
from tests.test_education_agent import _catalog, _chunk, make_agent, run  # noqa: F401 (autouse fixture registers the test catalog)
from tests.test_education_general_answers import UK_VISA_CHUNKS

ADMIZZ_KEY = "sk-admizz-SECRET-0123456789"
GLOBAL_KEY = "sk-test"          # tests/conftest.py
LISTED = "edu-agent-test"       # the education catalog the test fixture registers
OTHER = "edu-empty"


@pytest.fixture(autouse=True)
def _clean_caches():
    reset_site_clients()
    embeddings._site_embedding_services.clear()
    llm._site_llm_services.clear()
    yield
    reset_site_clients()
    embeddings._site_embedding_services.clear()
    llm._site_llm_services.clear()


@pytest.fixture(autouse=True)
def _scripted_llm_leadins(monkeypatch):
    """Same switches the legacy agent tests use: the LLM writes the lead-in (so a card turn makes a call we can attribute), single blocks."""
    monkeypatch.setattr(education_agent.settings, "education_template_leadins", False)
    monkeypatch.setattr(education_agent.settings, "education_compositions", False)
    monkeypatch.setattr(education_agent.settings, "education_validate_block_actions", False)


@pytest.fixture
def admizz_on(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "education_openai_api_key", ADMIZZ_KEY)
    monkeypatch.setattr(s, "education_openai_key_sites", LISTED)
    return s


class Recorder:
    """A scripted fake OpenAI client that remembers every create() call (and can raise instead)."""

    def __init__(self, script=(), *, api_key, raises=None):
        self.api_key, self.script, self.calls, self.raises = api_key, list(script), [], raises
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        if self.raises is not None:
            raise self.raises
        chunks = self.script.pop(0)
        if isinstance(chunks, str):
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=chunks))])

        async def gen():
            for c in chunks:
                yield c
        return gen()


def install_site_client(kind, site, fake):
    openai_keys._site_clients[(kind, site)] = fake
    return fake


# ---- which key a site gets ----

def test_listed_site_with_the_key_set_gets_the_admizz_key(admizz_on):
    assert openai_key_for_site(LISTED) == ADMIZZ_KEY
    assert key_profile_for_site(LISTED) == "education"


def test_listed_site_with_the_key_empty_keeps_the_global_key(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "education_openai_api_key", "")
    monkeypatch.setattr(s, "education_openai_key_sites", LISTED)
    assert openai_key_for_site(LISTED) is None and key_profile_for_site(LISTED) == "global"


def test_default_settings_change_nothing():
    s = get_settings()
    assert s.education_openai_api_key == "" and s.education_openai_key_sites == ""
    assert openai_key_for_site(LISTED) is None


def test_a_site_not_in_the_list_keeps_the_global_key_even_with_the_key_set(admizz_on):
    assert openai_key_for_site(OTHER) is None and openai_key_for_site("clinic-demo") is None
    assert openai_key_for_site(None) is None and openai_key_for_site("") is None


def test_the_site_list_is_comma_separated_and_tolerates_spaces(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "education_openai_api_key", ADMIZZ_KEY)
    monkeypatch.setattr(s, "education_openai_key_sites", " admizz-test , admizz ,, ")
    assert openai_key_for_site("admizz") == ADMIZZ_KEY and openai_key_for_site("admizz-test") == ADMIZZ_KEY
    assert openai_key_for_site("kasa") is None


def test_a_whitespace_only_key_counts_as_not_set(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "education_openai_api_key", "   ")
    monkeypatch.setattr(s, "education_openai_key_sites", LISTED)
    assert openai_key_for_site(LISTED) is None


# ---- clients and services are built with the right key ----

def test_site_client_is_built_with_the_admizz_key_and_cached(admizz_on):
    default = get_openai_client("chat_retry")
    client = get_site_client("chat_retry", LISTED, default)
    assert client is not default and client.api_key == ADMIZZ_KEY
    assert get_site_client("chat_retry", LISTED, default) is client                 # warm connections are reused
    assert get_site_client("chat_retry", OTHER, default) is default and default.api_key == GLOBAL_KEY


def test_the_profile_timeouts_and_retries_are_kept_on_the_admizz_client(admizz_on):
    from app.services.openai_client import CHAT_RETRY_MAX_RETRIES, CHAT_TIMEOUT_SECONDS
    client = get_site_client("chat_retry", LISTED, get_openai_client("chat_retry"))
    assert client.timeout == CHAT_TIMEOUT_SECONDS and client.max_retries == CHAT_RETRY_MAX_RETRIES


def test_embeddings_use_the_site_key_and_the_same_model(admizz_on):
    keyed, shared = embeddings.get_embedding_service(LISTED), embeddings.get_embedding_service()
    assert keyed.client.api_key == ADMIZZ_KEY and shared.client.api_key == GLOBAL_KEY
    assert keyed is not shared and embeddings.get_embedding_service(LISTED) is keyed
    # Stored vectors (ingestion) and query vectors (chat) must stay in the same space whichever key made them.
    assert (keyed.model, keyed.dimensions) == (shared.model, shared.dimensions) == ("text-embedding-3-large", get_settings().embedding_dimensions)
    assert embeddings.get_background_embedding_service(LISTED).client.api_key == ADMIZZ_KEY
    assert embeddings.get_background_embedding_service(LISTED).model == embeddings.get_background_embedding_service().model
    assert embeddings.get_background_embedding_service().client.api_key == GLOBAL_KEY


def test_embeddings_for_an_unlisted_site_are_the_shared_global_singletons(admizz_on):
    assert embeddings.get_embedding_service(OTHER) is embeddings.get_embedding_service()
    assert embeddings.get_background_embedding_service(OTHER) is embeddings.get_background_embedding_service()
    assert embeddings.get_embedding_service(None).client.api_key == GLOBAL_KEY


def test_llm_service_uses_the_site_key_only_for_the_listed_site(admizz_on):
    assert llm.get_llm_service(site_id=LISTED).provider.client.api_key == ADMIZZ_KEY
    assert llm.get_llm_service(site_id=LISTED) is llm.get_llm_service(site_id=LISTED)
    assert llm.get_llm_service().provider.client.api_key == GLOBAL_KEY
    assert llm.get_llm_service(site_id=OTHER) is llm.get_llm_service()
    assert llm.get_llm_service("premium", site_id=LISTED).provider.model == get_settings().llm_model_premium


def test_listed_site_with_the_key_empty_gets_the_shared_services(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "education_openai_api_key", "")
    monkeypatch.setattr(s, "education_openai_key_sites", LISTED)
    assert embeddings.get_embedding_service(LISTED) is embeddings.get_embedding_service()
    assert llm.get_llm_service(site_id=LISTED) is llm.get_llm_service()


def test_other_agents_keep_the_global_key_even_when_the_admizz_settings_are_set(admizz_on, monkeypatch):
    from app.services.agent import AgentService
    from app.services.clinic_agent import ClinicAgentService
    from app.services.hospitality_agent import HospitalityAgentService
    from app.services.hr_goel_agent import HrGoelAgentService
    from app.services.profile_builder import ProfileBuilderService
    for service in (AgentService(), ClinicAgentService(), HospitalityAgentService(), HrGoelAgentService(), ProfileBuilderService()):
        assert service.client.api_key == GLOBAL_KEY, type(service).__name__
    assert education_agent.EducationAgentService().client.api_key == GLOBAL_KEY      # the base client; per-turn selection is below
    assert personalization._get_client().api_key == GLOBAL_KEY
    assert query_module.QueryService().embedding_service.client.api_key == GLOBAL_KEY
    assert query_module.QueryService().llm_service.provider.client.api_key == GLOBAL_KEY


# ---- personalization ----

@pytest.mark.asyncio
async def test_personalization_classifier_routes_by_site(admizz_on, monkeypatch):
    reply = lambda word: [SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=word))])]   # noqa: E731

    class Fake(Recorder):
        async def _create(self, **kwargs):
            self.calls.append(kwargs)
            return reply(self.script[0])[0]

    shared = Fake(["general"], api_key=GLOBAL_KEY)
    monkeypatch.setattr(personalization, "_client", shared)
    keyed = install_site_client("chat", LISTED, Fake(["general"], api_key=ADMIZZ_KEY))

    await personalization.classify_query("tell me about your programs", None, LISTED)
    assert len(keyed.calls) == 1 and shared.calls == []
    await personalization.classify_query("tell me about your programs", None, OTHER)
    await personalization.classify_query("tell me about your programs")
    assert len(keyed.calls) == 1 and len(shared.calls) == 2


# ---- retrieval: query embedding + rerank ----

def _retrieval_service(shared_embed, shared_llm):
    svc = query_module.QueryService.__new__(query_module.QueryService)
    svc.embedding_service, svc.llm_service = shared_embed, shared_llm
    svc.vector_store = MagicMock()
    svc.vector_store.query_vectors = AsyncMock(return_value=[{"id": f"v{i}", "score": 0.55 - i * 0.01, "metadata": {}} for i in range(8)])
    svc._keyword_search = AsyncMock(return_value=[])

    def row(vid):
        r = MagicMock()
        r.vector_id, r.content, r.source_url, r.source_title = vid, f"content {vid}", "", "Source"
        return r
    svc._fetch_chunks_by_vector_ids = AsyncMock(side_effect=lambda db, vids, cid: [row(v) for v in vids])
    return svc


def _services():
    embed = SimpleNamespace(create_embedding=AsyncMock(return_value=[0.1] * 4))
    rerank = SimpleNamespace(rerank_chunks=AsyncMock(side_effect=lambda question, chunks, top_n: list(chunks)[:top_n]))
    return embed, rerank


@pytest.mark.asyncio
async def test_retrieval_embeds_and_reranks_with_the_site_key(monkeypatch):
    shared_embed, shared_llm = _services()
    keyed_embed, keyed_llm = _services()
    asked = []
    monkeypatch.setattr(query_module, "get_embedding_service", lambda site=None: asked.append(("embed", site)) or keyed_embed)
    monkeypatch.setattr(query_module, "get_llm_service", lambda tier="default", site_id=None: asked.append(("llm", site_id)) or keyed_llm)
    svc = _retrieval_service(shared_embed, shared_llm)
    customer = MagicMock(id=uuid.uuid4())

    out = await svc._retrieve_and_rank(db=AsyncMock(), customer=customer, config=None, site_id=LISTED, question="q", key_site_id=LISTED)

    assert out["rerank_triggered"] is True                                   # 8 candidates, 5 slots: the rerank ran
    keyed_embed.create_embedding.assert_awaited_once()
    keyed_llm.rerank_chunks.assert_awaited_once()
    shared_embed.create_embedding.assert_not_awaited()
    shared_llm.rerank_chunks.assert_not_awaited()
    assert ("embed", LISTED) in asked and ("llm", LISTED) in asked


@pytest.mark.asyncio
async def test_retrieval_without_a_key_site_uses_the_shared_services_exactly_as_before(monkeypatch):
    shared_embed, shared_llm = _services()
    monkeypatch.setattr(query_module, "get_embedding_service", lambda *a, **k: pytest.fail("must not look up a keyed service"))
    monkeypatch.setattr(query_module, "get_llm_service", lambda *a, **k: pytest.fail("must not look up a keyed service"))
    svc = _retrieval_service(shared_embed, shared_llm)

    await svc._retrieve_and_rank(db=AsyncMock(), customer=MagicMock(id=uuid.uuid4()), config=None, site_id=LISTED, question="q")

    shared_embed.create_embedding.assert_awaited_once()
    shared_llm.rerank_chunks.assert_awaited_once()


# ---- the education agent: every call of a turn ----

@pytest.fixture
def general_on(monkeypatch):
    monkeypatch.setattr(education_general.settings, "education_general_answers_sites", LISTED)


@pytest.mark.asyncio
async def test_a_card_turn_runs_every_call_on_the_site_key(admizz_on):
    agent = make_agent([])                                                    # the shared client has an empty script: any call to it would raise
    keyed = install_site_client("chat_retry", LISTED, Recorder([[_chunk("Here you go!")]], api_key=ADMIZZ_KEY))

    events = await run(agent, "I want to study abroad", site=LISTED)

    assert events[-1]["type"] == "done" and len(keyed.calls) == 1
    assert agent.client.calls == []
    assert agent.query_service._retrieve_and_rank.await_count == 0


@pytest.mark.asyncio
async def test_a_knowledge_turn_uses_the_site_key_for_understanding_shape_answer_general_reply_and_retrieval(admizz_on, general_on, monkeypatch):
    monkeypatch.setattr(education_agent.settings, "education_ai_understanding", True)
    understanding = json.dumps({"topic": "other", "country": None, "confidence": 0.9})
    agent = make_agent([], chunks=UK_VISA_CHUNKS)
    keyed = install_site_client("chat_retry", LISTED, Recorder([
        understanding,
        json.dumps({"shape": "none"}),
        [_chunk("Masters applicants usually need IELTS 7.5 overall. However, requirements vary by course.")],
        "Most universities in Australia usually ask for an IELTS score of around 6.5 for a master's course, though it varies.",
    ], api_key=ADMIZZ_KEY))

    events = await run(agent, "What IELTS score do I need for a masters in Australia?", site=LISTED)

    assert events[-1]["type"] == "done"
    assert len(keyed.calls) == 4                                              # understanding, shape, streamed answer, general reply
    assert agent.client.calls == []                                           # nothing went to the global-key client
    assert agent.query_service._retrieve_and_rank.await_args.kwargs["key_site_id"] == LISTED


@pytest.mark.asyncio
async def test_kb_block_extraction_uses_the_site_key(admizz_on):
    from app.services.education_kb_blocks import classify_shape, kb_block
    from app.services.education_profile import new_profile
    keyed = Recorder([json.dumps({"shape": "process"}), json.dumps({"title": "Steps", "steps": [{"title": "a", "body": "b"}]})], api_key=ADMIZZ_KEY)
    shared = Recorder([], api_key=GLOBAL_KEY)
    agent = make_agent([])
    install_site_client("chat_retry", LISTED, keyed)
    client = get_site_client("chat_retry", LISTED, agent.client)
    assert client is keyed and client is not shared
    await classify_shape(client, "m", "Could you possibly explain how one goes about doing this thing?")
    await kb_block(client, "m", new_profile(), "process", "how to apply", UK_VISA_CHUNKS)
    assert len(keyed.calls) >= 1 and shared.calls == []


@pytest.mark.asyncio
async def test_a_site_not_in_the_list_uses_the_global_client_and_no_key_site(admizz_on):
    agent = make_agent([[_chunk("Here you go!")]])
    events = await run(agent, "I want to study abroad", site=OTHER)
    assert events[-1]["type"] == "done" and len(agent.client.calls) == 1
    assert openai_keys._site_clients == {}                                    # no education client was even built


@pytest.mark.asyncio
async def test_a_kb_turn_for_an_unlisted_site_passes_no_key_site(admizz_on, general_on):
    agent = make_agent([json.dumps({"shape": "none"}), [_chunk("Some answer about IELTS.")]], chunks=UK_VISA_CHUNKS)
    await run(agent, "What IELTS score do I need for a masters in Australia?", site=OTHER)
    assert agent.query_service._retrieve_and_rank.await_args.kwargs["key_site_id"] is None


@pytest.mark.asyncio
async def test_a_listed_site_with_the_key_empty_behaves_exactly_as_today(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "education_openai_api_key", "")
    monkeypatch.setattr(s, "education_openai_key_sites", LISTED)
    agent = make_agent([[_chunk("Here you go!")]])
    events = await run(agent, "I want to study abroad", site=LISTED)
    assert events[-1]["type"] == "done" and len(agent.client.calls) == 1 and openai_keys._site_clients == {}


# ---- no fallback when the site key fails ----

def _rate_limit_error():
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return openai.RateLimitError("insufficient_quota", response=httpx.Response(429, request=request), body=None)


@pytest.mark.asyncio
async def test_a_429_on_the_site_key_is_never_retried_with_the_global_key(admizz_on):
    agent = make_agent([[_chunk("never used")]])                              # the global client WOULD answer if anything fell back to it
    keyed = install_site_client("chat_retry", LISTED, Recorder(api_key=ADMIZZ_KEY, raises=_rate_limit_error()))

    try:
        await run(agent, "I want to study abroad", site=LISTED)
    except Exception:           # the turn may surface the failure or end with its own safe message; either way it did not fall back
        pass

    assert len(keyed.calls) >= 1
    assert agent.client.calls == []


@pytest.mark.asyncio
async def test_a_429_in_retrieval_embeddings_is_not_retried_with_the_global_embedding_service(monkeypatch):
    shared_embed, shared_llm = _services()
    keyed_embed = SimpleNamespace(create_embedding=AsyncMock(side_effect=_rate_limit_error()))
    monkeypatch.setattr(query_module, "get_embedding_service", lambda site=None: keyed_embed)
    svc = _retrieval_service(shared_embed, shared_llm)

    with pytest.raises(openai.RateLimitError):
        await svc._retrieve_and_rank(db=AsyncMock(), customer=MagicMock(id=uuid.uuid4()), config=None, site_id=LISTED,
                                     question="q", key_site_id=LISTED)

    shared_embed.create_embedding.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_status_on_the_site_key_logs_the_profile_site_and_status_without_the_key(caplog):
    client = get_openai_client("chat_retry", api_key=ADMIZZ_KEY, key_profile_site="admizz-test")
    hooks = client._client.event_hooks["response"]
    assert len(hooks) == 1
    with caplog.at_level(logging.INFO):
        await hooks[0](httpx.Response(429))
        await hooks[0](httpx.Response(401))
        await hooks[0](httpx.Response(200))                                   # a success logs nothing
    lines = [r.getMessage() for r in caplog.records if "openai_key_profile" in r.getMessage()]
    assert lines == ["openai_key_profile=education site=admizz-test status=429", "openai_key_profile=education site=admizz-test status=401"]
    assert ADMIZZ_KEY not in caplog.text


def test_the_global_client_has_no_status_logging_hook():
    assert get_openai_client("chat_retry")._client.event_hooks["response"] == []


# ---- logging ----

def test_one_profile_line_per_request_names_the_profile_and_never_the_key(admizz_on, caplog):
    with caplog.at_level(logging.INFO):
        assert log_key_profile(LISTED) == "education"
        assert log_key_profile(OTHER) == "global"
    assert "openai_key_profile=education site=edu-agent-test" in caplog.text
    assert "openai_key_profile=global site=edu-empty" in caplog.text
    assert ADMIZZ_KEY not in caplog.text and "SECRET" not in caplog.text


@pytest.mark.asyncio
async def test_a_whole_listed_turn_logs_the_profile_once_and_the_key_never(admizz_on, caplog):
    agent = make_agent([])
    install_site_client("chat_retry", LISTED, Recorder([[_chunk("Here you go!")]], api_key=ADMIZZ_KEY))
    with caplog.at_level(logging.DEBUG):
        await run(agent, "I want to study abroad", site=LISTED)
    assert caplog.text.count("openai_key_profile=education") == 1
    assert ADMIZZ_KEY not in caplog.text


# ---- ingestion and profile builder ----

def test_ingestion_embeds_with_the_site_key_for_a_listed_site_and_the_shared_service_otherwise(admizz_on):
    from app.services.ingestion import IngestionService
    svc = IngestionService()
    assert svc._embedder(LISTED).client.api_key == ADMIZZ_KEY
    assert svc._embedder(OTHER) is svc.embedding_service and svc.embedding_service.client.api_key == GLOBAL_KEY


@pytest.mark.asyncio
async def test_ingestion_chunks_are_embedded_with_the_site_key(admizz_on, monkeypatch):
    from app.services.ingestion import IngestionService
    svc = IngestionService.__new__(IngestionService)
    svc.embedding_service = SimpleNamespace(create_embeddings=AsyncMock(side_effect=AssertionError("global-key service used")))
    keyed = SimpleNamespace(create_embeddings=AsyncMock(return_value=[[0.1, 0.2]]))
    monkeypatch.setattr("app.services.ingestion.get_background_embedding_service", lambda site=None: keyed)
    svc.vector_store = SimpleNamespace(upsert_vectors=AsyncMock())
    db = SimpleNamespace(add=MagicMock(), flush=AsyncMock(), commit=AsyncMock(), execute=AsyncMock())
    job = SimpleNamespace(id=uuid.uuid4())
    try:
        await svc._process_chunks(db, job, LISTED, [{"content": "hello world", "source_url": None, "source_title": None, "chunk_index": 0}])
    except AssertionError:
        raise
    except Exception:
        pass                                                                  # what happens after the embed call is not under test
    keyed.create_embeddings.assert_awaited_once()


@pytest.mark.asyncio
async def test_profile_builder_extraction_uses_the_site_key_for_a_listed_site(admizz_on):
    from app.services.profile_builder import ProfileBuilderService
    reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))], usage=None)

    class Fake(Recorder):
        async def _create(self, **kwargs):
            self.calls.append(kwargs)
            return reply

    keyed = install_site_client("background", LISTED, Fake(api_key=ADMIZZ_KEY))
    svc = ProfileBuilderService()
    shared = svc.client = Fake(api_key=GLOBAL_KEY)

    await svc._extract_profile("some site text", LISTED)
    assert len(keyed.calls) == 1 and shared.calls == []
    await svc._extract_profile("some site text", OTHER)
    await svc._extract_profile("some site text")
    assert len(keyed.calls) == 1 and len(shared.calls) == 2
