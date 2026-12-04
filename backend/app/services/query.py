from __future__ import annotations
import asyncio
import time
import hashlib
import logging
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text

from app.models import Customer, WidgetConfig, Domain, QueryLog, DocumentChunk, IngestionJob
from app.models.business_profile import BusinessProfile
from app.services.embeddings import get_embedding_service
from app.services.vector_store import get_vector_store_service
from app.services.llm import get_llm_service
from app.services.search_timing import timed
from app.utils.chunking import count_tokens
from app.config import get_settings

logger = logging.getLogger("zunkiree.query.service")

settings = get_settings()

# Maximum tokens of context to feed the LLM (prevents exceeding model limits)
MAX_CONTEXT_TOKENS = 4000


class QueryService:
    def __init__(self):
        self.embedding_service = get_embedding_service()
        self.vector_store = get_vector_store_service()
        self.llm_service = get_llm_service()

    async def _check_ingestion_status(self, db: AsyncSession, customer_id) -> str:
        """
        Check ingestion status for a customer.
        Returns: "ready" | "processing" | "empty"
        """
        from sqlalchemy import func, case
        result = await db.execute(
            select(
                func.count().label("total"),
                func.sum(case((IngestionJob.status == "completed", 1), else_=0)).label("completed"),
                func.sum(case((IngestionJob.status == "processing", 1), else_=0)).label("processing"),
            ).where(IngestionJob.customer_id == customer_id)
        )
        row = result.one()
        total = row.total or 0
        completed = int(row.completed or 0)
        processing = int(row.processing or 0)

        if total == 0:
            return "empty"
        if completed > 0:
            return "ready"
        if processing > 0:
            return "processing"
        return "empty"

    async def _retrieve_and_rank(
        self,
        db: AsyncSession,
        customer: Customer,
        config: WidgetConfig | None,
        site_id: str,
        question: str,
        user_email: str | None = None,
        *,
        skip_rerank: bool = False,
        key_site_id: str | None = None,
    ) -> dict:
        """
        Shared retrieval pipeline used by both streaming and non-streaming paths.

        Returns dict with keys:
            chunks_for_llm, top_score, avg_score, threshold, rerank_triggered,
            retrieval_mode, retrieval_empty, no_data_status (None | "processing" | "empty")
        """
        # A site on its own OpenAI key (education agent passes key_site_id) embeds and reranks with that key; everyone else keeps the
        # shared global-key services. Same embedding model either way, so stored vectors still match.
        embedding_service = get_embedding_service(key_site_id) if key_site_id else self.embedding_service
        llm_service = get_llm_service(site_id=key_site_id) if key_site_id else self.llm_service

        # Hybrid retrieval: vector + keyword
        initial_fetch_k = 8
        keyword_query = f"{question} {user_email}" if user_email else question

        # The query embedding is a network call (OpenAI) that does not touch the database, and the keyword search is a database
        # query that does not need the embedding: run them side by side instead of one after the other. The database session is
        # only used by the keyword search while the embedding is in flight, so no second connection is needed. The keyword result
        # is the same list as before; only its timing moved.
        async def _embed() -> list[float]:
            with timed("embed"):
                return await embedding_service.create_embedding(question)

        async def _keyword() -> list[str]:
            # List B: Postgres full-text keyword search (boost with email if verified)
            with timed("keyword"):
                return await self._keyword_search(db, customer.id, keyword_query, limit=initial_fetch_k)

        embedded, keyword_found = await asyncio.gather(_embed(), _keyword(), return_exceptions=True)
        # Same error precedence as when they ran one after the other: an embedding failure was always raised first.
        if isinstance(embedded, BaseException):
            raise embedded
        if isinstance(keyword_found, BaseException):
            raise keyword_found
        query_embedding, keyword_ids = embedded, keyword_found

        logger.warning("[QUERY-TRACE] pinecone_namespace=%s site_id_filter=%s initial_fetch_k=%s embedding_dim=%d", site_id, site_id, initial_fetch_k, len(query_embedding))

        # List A: Pinecone vector search
        with timed("vector"):
            vector_matches = await self.vector_store.query_vectors(
                query_vector=query_embedding,
                namespace=site_id,
                top_k=initial_fetch_k,
                site_id=site_id,
            )
        vector_ids = [match["id"] for match in vector_matches]
        logger.warning("[QUERY-TRACE] vector_results_ids=%s", vector_ids[:5])

        # Compute retrieval score metrics
        vector_scores = [match["score"] for match in vector_matches]
        top_score = max(vector_scores) if vector_scores else None
        avg_score = sum(vector_scores) / len(vector_scores) if vector_scores else None

        # Confidence threshold
        threshold = (
            config.confidence_threshold
            if config and config.confidence_threshold is not None
            else settings.confidence_threshold
        )

        if top_score is not None and top_score < threshold:
            logger.info(
                "[CONFIDENCE-GUARD] site_id=%s top_score=%.3f threshold=%.2f allowing_llm_general_knowledge=True",
                site_id, top_score, threshold,
            )

        # Adaptive top_k based on score distribution
        if top_score is not None and top_score > 0.6:
            adaptive_top_k = 3
        elif top_score is not None and top_score >= 0.4:
            adaptive_top_k = 5
        else:
            adaptive_top_k = 8

        # Reranking triggers in the ambiguous zone (widened from 0.45 to 0.60)
        rerank_needed = (
            top_score is not None
            and top_score > threshold
            and top_score < 0.60
        )

        # If reranking, fuse to 8 candidates first; otherwise fuse to adaptive_top_k
        fusion_top_n = 8 if rerank_needed else adaptive_top_k

        logger.info(
            "[ADAPTIVE] site_id=%s top_score=%.3f adaptive_top_k=%d rerank_needed=%s fusion_top_n=%d",
            site_id, top_score or 0, adaptive_top_k, rerank_needed, fusion_top_n,
        )

        logger.warning("[QUERY-TRACE] keyword_results_ids=%s", keyword_ids[:5])

        # Fuse results via Reciprocal Rank Fusion
        fused_ids = _reciprocal_rank_fusion(vector_ids, keyword_ids, k=60, top_n=fusion_top_n)
        logger.warning("[QUERY-TRACE] fused_results_ids=%s", fused_ids[:5])

        # No-data detection
        if not fused_ids:
            status = await self._check_ingestion_status(db, customer.id)
            if status in ("processing", "empty"):
                return {
                    "chunks_for_llm": [],
                    "top_score": top_score,
                    "avg_score": avg_score,
                    "threshold": threshold,
                    "rerank_triggered": False,
                    "retrieval_mode": "hybrid",
                    "retrieval_empty": not vector_matches,
                    "no_data_status": status,
                }
            logger.info("[QUERY-TRACE] No fused matches, LLM will attempt general knowledge answer site_id=%s", site_id)

        # Fetch full chunk content from PostgreSQL (defense-in-depth: filter by customer_id)
        with timed("chunks"):
            db_chunks = await self._fetch_chunks_by_vector_ids(db, fused_ids, customer.id)

        logger.warning("[QUERY-TRACE] postgres_chunks=%d customer_id=%s vector_ids_requested=%d", len(db_chunks), customer.id, len(fused_ids))
        if len(db_chunks) < len(fused_ids):
            found_vector_ids = {chunk.vector_id for chunk in db_chunks}
            missing_ids = [vid for vid in fused_ids if vid not in found_vector_ids]
            # Log every missing id (capped at 50) -- previously only the
            # count was logged, which was enough to see a mismatch but not
            # to diagnose which vectors were orphaned (vector orphans brief,
            # 2026-09-24 session 53).
            logger.warning(
                "[QUERY-TRACE] CHUNK_MISMATCH missing_count=%d missing_ids=%s",
                len(missing_ids), missing_ids[:50],
            )

        # Build ordered chunk list preserving RRF fusion ranking
        fused_rank = {vid: idx for idx, vid in enumerate(fused_ids)}
        chunks_for_llm = []
        for chunk in db_chunks:
            chunks_for_llm.append({
                "content": chunk.content,
                "source_url": chunk.source_url or "",
                "source_title": chunk.source_title or "Source",
                "score": len(fused_ids) - fused_rank.get(chunk.vector_id, len(fused_ids)),
            })
        chunks_for_llm.sort(key=lambda c: c["score"], reverse=True)

        # Adaptive reranking for ambiguous queries (dynamic top_n based on adaptive_top_k)
        rerank_triggered = False
        retrieval_mode = "hybrid"
        rerank_top_n = min(adaptive_top_k, len(chunks_for_llm))
        # Reranking is one more LLM call (~3 s). It only pays when it can change WHICH chunks are kept, i.e. when there are more
        # candidates than slots (8 candidates, 5 slots in the 0.40-0.60 score band). With no more candidates than slots (a clearly
        # low top score keeps all 8; a small knowledge base returns 3) it could only reorder them, so it is skipped. Set
        # SEARCH_RERANK_SKIP_NO_TRIM=false to restore the old always-rerank behaviour.
        rerank_can_trim = len(chunks_for_llm) > rerank_top_n
        if rerank_needed and not skip_rerank and len(chunks_for_llm) > 1 and not rerank_can_trim and settings.search_rerank_skip_no_trim:
            logger.info("[ADAPTIVE] site_id=%s rerank_skipped=no_trim candidates=%d slots=%d", site_id, len(chunks_for_llm), rerank_top_n)
        elif rerank_needed and not skip_rerank and len(chunks_for_llm) > 1:
            with timed("rerank"):
                chunks_for_llm = await llm_service.rerank_chunks(
                    question=question,
                    chunks=chunks_for_llm,
                    top_n=rerank_top_n,
                )
            rerank_triggered = True
            retrieval_mode = "hybrid_rerank"
            logger.info(
                "[ADAPTIVE] site_id=%s rerank_triggered=True rerank_top_n=%d chunks_after_rerank=%d",
                site_id, rerank_top_n, len(chunks_for_llm),
            )

        return {
            "chunks_for_llm": chunks_for_llm,
            "top_score": top_score,
            "avg_score": avg_score,
            "threshold": threshold,
            "rerank_triggered": rerank_triggered,
            "retrieval_mode": retrieval_mode,
            "retrieval_empty": not vector_matches,
            "no_data_status": None,
        }

    def _build_llm_params(
        self,
        config: WidgetConfig | None,
        customer: Customer,
        business_profile: BusinessProfile | None = None,
    ) -> dict:
        """Build shared LLM parameters from config, customer, and business profile."""
        contact_info = None
        if config:
            parts = []
            if config.contact_email:
                parts.append(config.contact_email)
            if config.contact_phone:
                parts.append(config.contact_phone)
            if parts:
                contact_info = ", ".join(parts)

        return {
            "brand_name": config.brand_name if config else customer.name,
            "tone": config.tone if config else "neutral",
            "fallback_message": config.fallback_message if config else "I don't have that information yet.",
            "max_tokens": config.max_response_length if config else 500,
            "show_suggestions": config.show_suggestions if config else True,
            "contact_info": contact_info,
            "website_type": customer.website_type,
            "business_context": business_profile.system_prompt_block if business_profile and business_profile.system_prompt_block else None,
        }

    @staticmethod
    def _build_sources(chunks_for_llm: list[dict], config: WidgetConfig | None) -> list[dict]:
        """Build deduplicated sources list from chunks."""
        if config and not config.show_sources:
            return []
        sources = []
        seen_urls = set()
        for chunk in chunks_for_llm:
            url = chunk["source_url"]
            title = chunk["source_title"]
            if url and url not in seen_urls:
                sources.append({"title": title, "url": url})
                seen_urls.add(url)
        return sources

    async def process_query(
        self,
        db: AsyncSession,
        site_id: str,
        question: str,
        origin: str | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
        user_email: str | None = None,
        user_profile: dict | None = None,
        language: str | None = None,
    ) -> dict:
        """
        Process a user query end-to-end (non-streaming).
        """
        start_time = time.time()

        customer = await self._get_customer(db, site_id)
        if not customer:
            raise ValueError("Invalid site_id")

        if origin and not await self._validate_origin(db, customer.id, origin):
            raise PermissionError("Origin domain not allowed")

        config = await self._get_widget_config(db, customer.id)
        profile = await self._get_business_profile(db, customer.id)

        # Release the pooler connection before retrieval: _retrieve_and_rank's
        # first call is the embeddings request (bounded, but still a network
        # call), and leaving the session's transaction open across it pins
        # the connection idle-in-transaction for the whole call. Reacquired
        # lazily by _retrieve_and_rank's own db.execute calls (keyword
        # search, chunk fetch). See P2 brief §7c B4.
        await db.commit()

        # Shared retrieval pipeline
        retrieval = await self._retrieve_and_rank(db, customer, config, site_id, question, user_email)

        # Handle no-data status
        if retrieval["no_data_status"]:
            msg = (
                "I'm still learning about this website. Content is being indexed — please check back in a few minutes!"
                if retrieval["no_data_status"] == "processing"
                else "I'm still setting up and don't have information about this website yet. Please check back soon!"
            )
            return {"answer": msg, "suggestions": [], "sources": []}

        chunks_for_llm = retrieval["chunks_for_llm"]
        llm_params = self._build_llm_params(config, customer, profile)

        # Generate answer
        result = await self.llm_service.generate_answer(
            question=question,
            context_chunks=chunks_for_llm,
            user_email=user_email,
            user_profile=user_profile,
            language=language,
            **llm_params,
        )

        # Calculate metrics
        response_time_ms = int((time.time() - start_time) * 1000)
        fallback_message = llm_params["fallback_message"]
        context_tokens = result.get("context_tokens", 0)
        llm_declined = result["answer"] == fallback_message and context_tokens > 0
        fallback_triggered = retrieval["retrieval_empty"] or llm_declined

        # Log query
        query_log_id = await self._log_query(
            db=db,
            customer_id=customer.id,
            question=question,
            answer=result["answer"],
            chunks_used=len(chunks_for_llm),
            response_time_ms=response_time_ms,
            origin=origin,
            user_agent=user_agent,
            ip_address=ip_address,
            top_score=retrieval["top_score"],
            avg_score=retrieval["avg_score"],
            fallback_triggered=fallback_triggered,
            retrieval_mode=retrieval["retrieval_mode"],
            context_tokens=context_tokens,
            confidence_threshold=retrieval["threshold"],
            rerank_triggered=retrieval["rerank_triggered"],
            retrieval_empty=retrieval["retrieval_empty"],
            llm_declined=llm_declined,
        )

        logger.info(
            "[RAG-METRICS] site_id=%s top_score=%.3f avg_score=%.3f fallback=%s mode=%s rerank=%s llm_declined=%s empty=%s context_tokens=%s",
            site_id, retrieval["top_score"] or 0, retrieval["avg_score"] or 0, fallback_triggered,
            retrieval["retrieval_mode"], retrieval["rerank_triggered"], llm_declined,
            retrieval["retrieval_empty"], context_tokens,
        )

        return {
            "answer": result["answer"],
            "suggestions": result["suggestions"] if llm_params["show_suggestions"] else [],
            "sources": self._build_sources(chunks_for_llm, config),
            "_meta": {
                "top_score": retrieval["top_score"],
                "fallback_triggered": fallback_triggered,
                "llm_declined": llm_declined,
                "chunks_used": len(chunks_for_llm),
                "query_log_id": query_log_id,
            },
        }

    async def process_query_stream(
        self,
        db: AsyncSession,
        site_id: str,
        question: str,
        origin: str | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
        user_email: str | None = None,
        user_profile: dict | None = None,
        language: str | None = None,
    ):
        """
        Stream a query response. Yields SSE events:
        - {"type": "token", "data": "..."} for each text token
        - {"type": "done", "answer": "...", "suggestions": [...], "sources": [...]} at end
        """
        start_time = time.time()

        customer = await self._get_customer(db, site_id)
        if not customer:
            yield {"type": "error", "message": "Invalid site_id"}
            return

        if origin and not await self._validate_origin(db, customer.id, origin):
            yield {"type": "error", "message": "Origin domain not allowed"}
            return

        config = await self._get_widget_config(db, customer.id)
        profile = await self._get_business_profile(db, customer.id)

        # Release the pooler connection before retrieval: _retrieve_and_rank's
        # first call is the embeddings request (bounded, but still a network
        # call), and leaving the session's transaction open across it pins
        # the connection idle-in-transaction for the whole call. Reacquired
        # lazily by _retrieve_and_rank's own db.execute calls (keyword
        # search, chunk fetch). See P2 brief §7c B4 — reproduced live on
        # stage 2026-09-24: a stalled embeddings call held a business_profiles
        # transaction open (idle in transaction) for 50+s on a 2-socket pool.
        await db.commit()

        # Shared retrieval pipeline
        retrieval = await self._retrieve_and_rank(db, customer, config, site_id, question, user_email)

        # Handle no-data status
        if retrieval["no_data_status"]:
            msg = (
                "I'm still learning about this website. Content is being indexed — please check back in a few minutes!"
                if retrieval["no_data_status"] == "processing"
                else "I'm still setting up and don't have information about this website yet. Please check back soon!"
            )
            yield {"type": "token", "data": msg}
            yield {"type": "done", "answer": msg, "suggestions": [], "sources": []}
            return

        chunks_for_llm = retrieval["chunks_for_llm"]
        llm_params = self._build_llm_params(config, customer, profile)

        # Release the pooler connection before the LLM call (can run several
        # seconds); reacquired lazily by `_log_query` below. See C1 notes.
        await db.commit()

        # Stream the LLM response
        full_answer = ""
        suggestions = []
        async for event in self.llm_service.generate_answer_stream(
            question=question,
            context_chunks=chunks_for_llm,
            user_email=user_email,
            user_profile=user_profile,
            language=language,
            **llm_params,
        ):
            if event["type"] == "token":
                yield event
            elif event["type"] == "done":
                full_answer = event["answer"]
                suggestions = event["suggestions"]

        # Log query. The answer has already been streamed to the client in
        # full at this point, so a log-write failure (e.g. pool exhaustion)
        # must never surface as a stream error — that would make the client
        # discard an answer it already received. Degrade to a skipped log
        # instead; a missing query_logs row is an acceptable loss, a dropped
        # answer is not.
        response_time_ms = int((time.time() - start_time) * 1000)
        log_id = None
        try:
            log_id = await self._log_query(
                db=db, customer_id=customer.id, question=question, answer=full_answer,
                chunks_used=len(chunks_for_llm), response_time_ms=response_time_ms,
                origin=origin, user_agent=user_agent, ip_address=ip_address,
                top_score=retrieval["top_score"],
            )
        except Exception:
            logger.exception("[QUERY] failed to persist query log, answer already streamed")

        yield {
            "type": "done",
            "answer": full_answer,
            "suggestions": suggestions if llm_params["show_suggestions"] else [],
            "sources": self._build_sources(chunks_for_llm, config),
            "query_log_id": log_id,
        }

    async def _keyword_search(
        self,
        db: AsyncSession,
        customer_id,
        question: str,
        limit: int = 5,
    ) -> list[str]:
        """
        Full-text keyword search on document_chunks.
        Returns ranked list of vector_ids.
        """
        result = await db.execute(
            text("""
                SELECT vector_id,
                       ts_rank(search_vector, plainto_tsquery('english', :query)) AS rank
                FROM document_chunks
                WHERE customer_id = :customer_id
                  AND search_vector @@ plainto_tsquery('english', :query)
                ORDER BY rank DESC
                LIMIT :limit
            """),
            {"query": question, "customer_id": str(customer_id), "limit": limit},
        )
        return [row[0] for row in result.fetchall()]

    async def _fetch_chunks_by_vector_ids(
        self,
        db: AsyncSession,
        vector_ids: list[str],
        customer_id,
    ) -> list[DocumentChunk]:
        """
        Fetch full chunk content from PostgreSQL by vector IDs.
        Defense-in-depth: always filter by customer_id to prevent cross-tenant leakage.
        """
        if not vector_ids:
            return []

        result = await db.execute(
            select(DocumentChunk).where(
                DocumentChunk.vector_id.in_(vector_ids),
                DocumentChunk.customer_id == customer_id,
            )
        )
        return list(result.scalars().all())

    async def _get_customer(self, db: AsyncSession, site_id: str) -> Customer | None:
        """Get customer by site_id."""
        result = await db.execute(
            select(Customer).where(
                Customer.site_id == site_id,
                Customer.is_active == True,
            )
        )
        return result.scalar_one_or_none()

    async def _get_widget_config(self, db: AsyncSession, customer_id) -> WidgetConfig | None:
        """Get widget config for customer."""
        result = await db.execute(
            select(WidgetConfig).where(WidgetConfig.customer_id == customer_id)
        )
        return result.scalar_one_or_none()

    async def _get_business_profile(self, db: AsyncSession, customer_id) -> BusinessProfile | None:
        """Get completed business profile for customer."""
        result = await db.execute(
            select(BusinessProfile).where(
                BusinessProfile.customer_id == customer_id,
                BusinessProfile.status == "completed",
            )
        )
        return result.scalar_one_or_none()

    async def _validate_origin(self, db: AsyncSession, customer_id, origin: str) -> bool:
        """Validate that origin domain is allowed for customer."""
        # Extract domain from origin
        try:
            from urllib.parse import urlparse
            parsed = urlparse(origin)
            domain = parsed.netloc.lower()
            # Remove port if present
            domain = domain.split(":")[0]
            # Remove www. prefix
            if domain.startswith("www."):
                domain = domain[4:]
        except Exception:
            return False

        # Check if domain is allowed
        result = await db.execute(
            select(Domain).where(
                Domain.customer_id == customer_id,
                Domain.is_active == True,
            )
        )
        allowed_domains = result.scalars().all()

        for allowed in allowed_domains:
            allowed_domain = allowed.domain.lower().strip().rstrip("/")
            # If stored value is a full URL, extract just the hostname
            if allowed_domain.startswith("http://") or allowed_domain.startswith("https://"):
                try:
                    allowed_domain = urlparse(allowed_domain).netloc.split(":")[0]
                except Exception:
                    pass
            if allowed_domain.startswith("www."):
                allowed_domain = allowed_domain[4:]
            if domain == allowed_domain or domain == f"www.{allowed_domain}":
                return True

        # Also allow localhost for development
        if domain in ["localhost", "127.0.0.1"]:
            return True

        return False

    async def _log_query(
        self,
        db: AsyncSession,
        customer_id,
        question: str,
        answer: str,
        chunks_used: int,
        response_time_ms: int,
        origin: str | None,
        user_agent: str | None,
        ip_address: str | None,
        top_score: float | None = None,
        avg_score: float | None = None,
        fallback_triggered: bool = False,
        retrieval_mode: str | None = None,
        context_tokens: int | None = None,
        confidence_threshold: float | None = None,
        rerank_triggered: bool = False,
        retrieval_blocked: bool = False,
        llm_declined: bool = False,
        retrieval_empty: bool = False,
    ) -> str | None:
        """Log query to database. Returns the log ID."""
        ip_hash = None
        if ip_address:
            ip_hash = hashlib.sha256(ip_address.encode()).hexdigest()[:64]

        log = QueryLog(
            customer_id=customer_id,
            question=question,
            answer=answer,
            chunks_used=chunks_used,
            response_time_ms=response_time_ms,
            origin_domain=origin,
            user_agent=user_agent,
            ip_hash=ip_hash,
            top_score=top_score,
            avg_score=avg_score,
            fallback_triggered=fallback_triggered,
            retrieval_mode=retrieval_mode,
            context_tokens=context_tokens,
            confidence_threshold=confidence_threshold,
            rerank_triggered=rerank_triggered,
            retrieval_blocked=retrieval_blocked,
            llm_declined=llm_declined,
            retrieval_empty=retrieval_empty,
        )
        db.add(log)
        await db.commit()
        return str(log.id)


def _reciprocal_rank_fusion(
    list_a: list[str],
    list_b: list[str],
    k: int = 60,
    top_n: int = 5,
) -> list[str]:
    """
    Reciprocal Rank Fusion of two ranked ID lists.
    Score per ID = sum of 1/(k + rank) across lists where it appears.
    """
    scores: dict[str, float] = {}
    for rank, vid in enumerate(list_a):
        scores[vid] = scores.get(vid, 0) + 1.0 / (k + rank)
    for rank, vid in enumerate(list_b):
        scores[vid] = scores.get(vid, 0) + 1.0 / (k + rank)
    sorted_ids = sorted(scores, key=scores.get, reverse=True)
    return sorted_ids[:top_n]


# Singleton instance
_query_service: QueryService | None = None


def get_query_service() -> QueryService:
    global _query_service
    if _query_service is None:
        _query_service = QueryService()
    return _query_service
