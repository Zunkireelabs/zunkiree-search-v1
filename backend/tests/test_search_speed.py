"""Search speed (B1/B2): the per-step timing line, the query-embedding cache, keyword search alongside the embedding, the rerank skip
that never changes which chunks are kept, long-lived OpenAI connections, and Pinecone's direct index host."""
import asyncio
import logging
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

import app.services.query as query_module
from app.services.embeddings import EmbeddingService, QueryEmbeddingCache, normalize_query
from app.services.openai_client import KEEPALIVE_EXPIRY_SECONDS, get_openai_client
from app.services.query import QueryService
from app.services.search_timing import STEPS, StepTimer, current_timer, record, start_timer, timed
from tests.test_education_agent import _catalog, _chunk, make_agent, run  # noqa: F401 (autouse fixture registers the test catalog)


# ---- B1: the timing line ----

def test_the_timing_line_has_every_step_ids_and_numbers_only():
    t = StepTimer("admizz-test", "edgex_rich")
    t.add("embed", 1710.4)
    t.add("llm_total", 400)
    t.add("llm_total", 700)      # two LLM calls in one turn add up
    line = t.line()
    assert line.startswith("site_id=admizz-test channel=edgex_rich shape=- embed=1710ms vector=- keyword=- chunks=- rerank=- kb_block=- ")
    assert "llm_total=1100ms" in line and line.split()[-1].startswith("total=")
    assert all(f"{s}=" in line for s in STEPS)


def test_steps_are_a_no_op_without_a_timer_and_record_into_the_current_one():
    from app.services import search_timing
    search_timing._current.set(None)
    with timed("embed"):
        pass
    record("embed", 5)
    assert current_timer() is None
    timer = start_timer("s", "c")
    with timed("vector"):
        time.sleep(0.01)
    record("rerank", 12)
    assert timer.ms["vector"] >= 9 and timer.ms["rerank"] == 12
    search_timing._current.set(None)


# ---- B2: the query-embedding cache ----

class FakeEmbeddings:
    def __init__(self):
        self.calls = []
        self.embeddings = SimpleNamespace(create=self._create)

    async def _create(self, **kw):
        self.calls.append(kw["input"])
        return SimpleNamespace(data=[SimpleNamespace(embedding=[float(len(self.calls)), 0.5])])


def _service(kind="embeddings", cache=None):
    svc = EmbeddingService(kind=kind, cache=cache)
    svc.client = FakeEmbeddings()
    return svc


@pytest.mark.asyncio
async def test_the_same_question_is_embedded_once_and_whitespace_does_not_matter():
    svc = _service()
    first = await svc.create_embedding("What is the visa process?")
    again = await svc.create_embedding("  What is   the visa\nprocess? ")
    assert first == again and svc.client.calls == ["What is the visa process?"]


@pytest.mark.asyncio
async def test_case_is_kept_so_a_hit_is_exactly_what_a_fresh_call_would_return():
    svc = _service()
    await svc.create_embedding("Hello")
    await svc.create_embedding("hello")
    assert len(svc.client.calls) == 2
    assert normalize_query(" a  b ") == "a b"


@pytest.mark.asyncio
async def test_the_cache_returns_copies_so_a_caller_cannot_corrupt_it():
    svc = _service()
    first = await svc.create_embedding("q")
    first.append(99.0)
    assert await svc.create_embedding("q") == [1.0, 0.5]


@pytest.mark.asyncio
async def test_entries_expire_after_an_hour_and_the_cache_is_bounded():
    now = [1000.0]
    cache = QueryEmbeddingCache(max_entries=2, ttl_seconds=3600, clock=lambda: now[0])
    svc = _service(cache=cache)
    await svc.create_embedding("a")
    now[0] += 3599
    await svc.create_embedding("a")
    assert len(svc.client.calls) == 1
    now[0] += 3601
    await svc.create_embedding("a")
    assert len(svc.client.calls) == 2                     # expired -> fresh call
    for q in ("b", "c", "d"):
        await svc.create_embedding(q)
    assert len(cache) == 2                                # LRU: never more than max_entries


def test_the_default_cache_holds_1000_entries_for_an_hour_and_only_the_query_service_has_it():
    assert QueryEmbeddingCache().max_entries == 1000 and QueryEmbeddingCache().ttl_seconds == 3600
    assert EmbeddingService(kind="embeddings").cache is not None
    assert EmbeddingService(kind="background").cache is None    # ingestion never caches


# ---- B2: keep-alive and Pinecone's index host ----

def test_openai_connections_stay_open_between_requests():
    client = get_openai_client("embeddings")
    assert isinstance(client._client, httpx.AsyncClient)
    assert KEEPALIVE_EXPIRY_SECONDS == 120.0
    pool = getattr(client._client._transport, "_pool", None)
    if pool is not None and hasattr(pool, "_keepalive_expiry"):
        assert pool._keepalive_expiry == KEEPALIVE_EXPIRY_SECONDS
    assert client.timeout == 8.0 and client.max_retries == 1       # the bounded profile is unchanged


def test_pinecone_is_addressed_by_its_index_host_so_no_lookup_happens_per_call():
    from app.config import get_settings
    import app.services.vector_store as vs
    with patch.object(vs, "Pinecone") as pc:
        vs.VectorStoreService()
    kwargs = pc.return_value.Index.call_args.kwargs
    assert kwargs["host"] == get_settings().pinecone_host and kwargs["name"] == get_settings().pinecone_index_name
    pc.return_value.describe_index.assert_not_called()


# ---- B2: retrieval ----

def _customer():
    c = MagicMock()
    c.id = uuid.uuid4()
    return c


def _chunk_row(vid):
    c = MagicMock()
    c.vector_id, c.content, c.source_url, c.source_title = vid, f"content {vid}", "", "Source"
    return c


def _service_with(scores, *, embed_delay=0.0, keyword_delay=0.0, keyword_ids=()):
    svc = QueryService()
    ids = [f"v{i}" for i in range(len(scores))]

    async def embed(q):
        await asyncio.sleep(embed_delay)
        return [0.1] * 4

    async def keyword(*a, **k):
        await asyncio.sleep(keyword_delay)
        return list(keyword_ids)

    svc.embedding_service.create_embedding = embed
    svc.vector_store.query_vectors = AsyncMock(return_value=[{"id": i, "score": s, "metadata": {}} for i, s in zip(ids, scores)])
    svc._keyword_search = keyword
    svc._fetch_chunks_by_vector_ids = AsyncMock(side_effect=lambda db, vids, cid: [_chunk_row(v) for v in vids])
    svc.llm_service.rerank_chunks = AsyncMock(side_effect=lambda question, chunks, top_n: list(reversed(chunks))[:top_n])
    return svc


async def _retrieve(svc, **kw):
    return await svc._retrieve_and_rank(db=AsyncMock(), customer=_customer(), config=None, site_id="admizz-test", question="q", **kw)


@pytest.mark.asyncio
async def test_keyword_search_runs_alongside_the_embedding_not_after_it():
    svc = _service_with([0.7, 0.6, 0.5], embed_delay=0.25, keyword_delay=0.25)
    start = time.perf_counter()
    await _retrieve(svc)
    assert time.perf_counter() - start < 0.42      # ~0.25 in parallel; ~0.5 if sequential


@pytest.mark.asyncio
async def test_the_embedding_error_still_wins_when_both_fail():
    svc = _service_with([0.7])
    svc.embedding_service.create_embedding = AsyncMock(side_effect=RuntimeError("embedding down"))
    svc._keyword_search = AsyncMock(side_effect=ValueError("db down"))
    with pytest.raises(RuntimeError, match="embedding down"):
        await _retrieve(svc)
    svc.embedding_service.create_embedding = AsyncMock(return_value=[0.1])
    with pytest.raises(ValueError, match="db down"):
        await _retrieve(svc)


@pytest.mark.asyncio
async def test_clearly_low_scores_keep_all_eight_chunks_with_no_rerank_call():
    """top score < 0.40: adaptive top_k = 8 = the candidates, so a rerank could only reorder them."""
    svc = _service_with([0.35, 0.34, 0.33, 0.32, 0.31, 0.30, 0.29, 0.28])
    out = await _retrieve(svc)
    svc.llm_service.rerank_chunks.assert_not_called()
    assert out["rerank_triggered"] is False and len(out["chunks_for_llm"]) == 8


@pytest.mark.asyncio
async def test_few_candidates_skip_the_rerank_but_keep_every_one_of_them():
    svc = _service_with([0.52, 0.50, 0.45])
    out = await _retrieve(svc)
    svc.llm_service.rerank_chunks.assert_not_called()
    assert sorted(c["content"] for c in out["chunks_for_llm"]) == ["content v0", "content v1", "content v2"]


@pytest.mark.asyncio
async def test_when_the_rerank_can_cut_8_to_5_it_still_runs_as_before():
    svc = _service_with([0.55, 0.54, 0.53, 0.52, 0.51, 0.50, 0.49, 0.48])
    out = await _retrieve(svc)
    svc.llm_service.rerank_chunks.assert_awaited_once()
    assert out["rerank_triggered"] is True and len(out["chunks_for_llm"]) == 5


@pytest.mark.asyncio
async def test_high_scores_still_skip_the_rerank():
    svc = _service_with([0.75, 0.7, 0.65, 0.6, 0.55, 0.5, 0.45, 0.4])
    out = await _retrieve(svc)
    svc.llm_service.rerank_chunks.assert_not_called()
    assert len(out["chunks_for_llm"]) == 3


@pytest.mark.asyncio
async def test_the_rollback_switch_restores_always_rerank(monkeypatch):
    monkeypatch.setattr(query_module.settings, "search_rerank_skip_no_trim", False)
    svc = _service_with([0.35, 0.34, 0.33, 0.32, 0.31, 0.30, 0.29, 0.28])
    out = await _retrieve(svc)
    svc.llm_service.rerank_chunks.assert_awaited_once()
    assert out["rerank_triggered"] is True


@pytest.mark.asyncio
async def test_retrieval_records_embed_keyword_vector_chunks_and_rerank_into_the_current_timer():
    timer = start_timer("admizz-test", "text")
    svc = _service_with([0.55, 0.54, 0.53, 0.52, 0.51, 0.50, 0.49, 0.48], embed_delay=0.02, keyword_delay=0.02)
    await _retrieve(svc)
    assert set(timer.ms) >= {"embed", "keyword", "vector", "chunks", "rerank"}
    assert timer.ms["embed"] >= 15 and timer.ms["keyword"] >= 15
    from app.services import search_timing
    search_timing._current.set(None)


# ---- B1: the answer step records its timings ----

@pytest.mark.asyncio
async def test_an_education_turn_records_llm_first_token_llm_total_and_grounding():
    timer = start_timer("edu-agent-test", "chat")
    from tests.test_education_agent import PROCESS_CHUNKS
    agent = make_agent(['{"shape": "none"}', [_chunk("The site doesn't say whether it's free.")]], chunks=PROCESS_CHUNKS)
    await run(agent, "Is Admizz Education free?")
    assert {"shape", "llm_first_token", "llm_total", "grounding"} <= set(timer.ms)
    assert timer.ms["llm_first_token"] <= timer.ms["llm_total"] + 1
    from app.services import search_timing
    search_timing._current.set(None)


def test_the_logged_line_never_contains_the_visitors_words(caplog):
    timer = StepTimer("admizz-test", "edgex_rich")
    timer.add("embed", 10)
    with caplog.at_level(logging.INFO, logger="zunkiree.search_timing"):
        timer.log()
    [rec] = [r for r in caplog.records if "[SEARCH-TIMING]" in r.getMessage()]
    assert "visa" not in rec.getMessage().lower()
    assert rec.getMessage().startswith("[SEARCH-TIMING] site_id=admizz-test channel=edgex_rich shape=- embed=10ms")
