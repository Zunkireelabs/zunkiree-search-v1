import hmac
import json
import logging
import time

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select, text
from sqlalchemy.exc import TimeoutError as SATimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Customer, QueryLog, DocumentChunk, WidgetConfig
from app.api.origin_guard import require_allowed_origin
from app.utils.rate_limit import CHAT_LIMIT, enforce as enforce_rate_limit, enforce_session as enforce_session_limit
from app.utils.log_redaction import question_for_log
from app.services.search_timing import start_timer
from app.services.query import get_query_service
from app.services.verification import (
    get_or_create_session,
    handle_email_submission,
    handle_code_verification,
    handle_post_verification,
    handle_name_submission,
    handle_phone_submission,
    handle_location_submission,
    handle_custom_field_submission,
    lookup_user_profile,
    looks_like_email,
    looks_like_code,
)
from app.services.personalization import classify_query, parse_lead_intents, _is_registration_query
from app.services.language_detection import detect_language
from app.config import get_settings

logger = logging.getLogger("zunkiree.query.api")

# Raised when the Supavisor pooler or SQLAlchemy's local pool has no
# connection to hand out AND the individual checkout wait exceeds
# pool_timeout (database.py). Surfaced as a clean 503 instead of a raw 500.
# This only catches genuine exhaustion (a single checkout that times out) —
# an undersized pool under moderate concurrency does NOT hit this path.
# Measured on stage: 5 concurrent requests against a 2-socket budget
# returned all HTTP 200s, several taking 15-65s, because each individual
# checkout stayed under the 10s timeout while waits queued up across a
# request's multiple checkouts. See database.py's pool_timeout comment.
_POOL_EXHAUSTED_ERRORS = (SATimeoutError, asyncpg.exceptions.TooManyConnectionsError, asyncpg.exceptions.InternalServerError)

# SBAL demo-hardening: a visitor-facing stream failure (both clinic-agent
# LLM attempts failing, or any other unhandled exception) used to say "An
# error occurred processing your request" — honest about nothing. Voice is
# unchanged (Orca has its own turn-failure handling); every other channel
# gets a friendly, truthful message in the turn's own language.
_STREAM_FAILURE_MESSAGE = {
    "en": "Sorry, I took too long to answer. Could you send that again?",
    "ne_romanized": "Maaf garnuhos, jawaph dina dherai samaya lagyo. Feri sodhna milcha?",
    "ne_devanagari": "माफ गर्नुहोस्, जवाफ दिन धेरै समय लाग्यो। फेरि सोध्न मिल्छ?",
}


def _stream_failure_message(question: str) -> str:
    lang = detect_language(question or "")
    # Review on #131: mixed_ne_en is Latin-script code-switching — those
    # visitors type romanized, not Devanagari.
    if lang in ("ne_romanized", "mixed_ne_en"):
        return _STREAM_FAILURE_MESSAGE["ne_romanized"]
    if lang == "ne_devanagari":
        return _STREAM_FAILURE_MESSAGE["ne_devanagari"]
    return _STREAM_FAILURE_MESSAGE["en"]


def _is_pool_exhausted(exc: Exception) -> bool:
    if not isinstance(exc, _POOL_EXHAUSTED_ERRORS):
        return False
    if isinstance(exc, asyncpg.exceptions.InternalServerError):
        # Supavisor's EMAXCONNSESSION isn't a standard SQLSTATE, so asyncpg
        # surfaces it as a generic InternalServerError — only treat it as
        # pool exhaustion when the message actually says so, so we don't
        # mask a genuine unrelated server error as "service busy".
        return "max clients" in str(exc).lower() or "EMAXCONNSESSION" in str(exc)
    return True

router = APIRouter(prefix="/query", tags=["query"])
settings = get_settings()

GREETING_WORDS = {
    "hi", "hello", "hey", "yo",
    "good morning", "good afternoon",
    "good evening", "hola",
    "namaste", "namaskar", "नमस्ते", "नमस्कार",
}

GREETING_RESPONSES = {
    "ne": "नमस्ते! म {brand_name} हुँ। आज तपाईंलाई कसरी मद्दत गर्न सक्छु?",
    "hi": "नमस्ते! मैं {brand_name} हूँ। आज आपकी कैसे मदद कर सकता हूँ?",
}


import re

# Pattern to detect PII in query log entries — these should NEVER appear in autocomplete
_PII_PATTERNS = [
    re.compile(r'[\w.+-]+@[\w-]+\.[\w.]+'),           # email
    re.compile(r'\b\d{6,}\b'),                          # phone numbers / verification codes (6+ digits)
    re.compile(r'\b\d{3}[-.\s]?\d{3,4}[-.\s]?\d{4}\b'),# formatted phone
    re.compile(r'^\d+$'),                                # pure numbers
]

def _looks_like_pii(text: str) -> bool:
    """Check if a query looks like personal data rather than a real question."""
    t = text.strip().lower()
    # Too short to be a real question (likely a name, code, or single word)
    word_count = len(t.split())
    if word_count <= 2 and '?' not in t:
        return True
    # Contains email, phone, or digit patterns
    for pat in _PII_PATTERNS:
        if pat.search(t):
            return True
    return False


@router.get("/autocomplete")
async def autocomplete(
    site_id: str = Query(..., description="Customer site identifier"),
    q: str = Query(..., min_length=2, max_length=200, description="Search prefix"),
    db: AsyncSession = Depends(get_db),
):
    """
    Return autocomplete suggestions based on popular past queries and document titles.
    Only returns genuine questions — never personal data (names, emails, phones, etc.).
    """
    # Resolve customer
    result = await db.execute(
        select(Customer).where(Customer.site_id == site_id, Customer.is_active == True)
    )
    customer = result.scalar_one_or_none()
    if not customer:
        return {"suggestions": []}

    q_lower = q.strip().lower()
    suggestions: list[str] = []
    seen = set()

    # 1. Popular past queries matching the prefix — heavily filtered to exclude PII
    #    Only include entries that look like real questions (3+ words, no PII patterns)
    query_result = await db.execute(
        text("""
            SELECT LOWER(TRIM(question)) AS q, COUNT(*) AS cnt
            FROM query_logs
            WHERE customer_id = :cid
              AND LOWER(question) LIKE :prefix
              AND LENGTH(TRIM(question)) > 15
              AND question NOT LIKE '%%@%%'
              AND question !~ '\\d{6,}'
              AND array_length(string_to_array(TRIM(question), ' '), 1) >= 3
            GROUP BY LOWER(TRIM(question))
            HAVING COUNT(*) >= 1
            ORDER BY cnt DESC
            LIMIT 15
        """),
        {"cid": str(customer.id), "prefix": f"{q_lower}%"},
    )
    for row in query_result.fetchall():
        text_val = row[0].strip()
        # Double-check with Python-side PII filter
        if text_val not in seen and text_val != q_lower and not _looks_like_pii(text_val):
            suggestions.append(text_val)
            seen.add(text_val)
            if len(suggestions) >= 5:
                break

    # 2. Document titles matching the prefix
    if len(suggestions) < 5:
        title_result = await db.execute(
            text("""
                SELECT DISTINCT source_title
                FROM document_chunks
                WHERE customer_id = :cid
                  AND LOWER(source_title) LIKE :prefix
                  AND source_title IS NOT NULL
                LIMIT :lim
            """),
            {"cid": str(customer.id), "prefix": f"%{q_lower}%", "lim": 5 - len(suggestions)},
        )
        for row in title_result.fetchall():
            title = row[0].strip()
            title_lower = title.lower()
            if title_lower not in seen:
                suggestions.append(title)
                seen.add(title_lower)

    # 3. Quick actions from widget config that match
    if len(suggestions) < 5:
        config_result = await db.execute(
            select(WidgetConfig).where(WidgetConfig.customer_id == customer.id)
        )
        config = config_result.scalar_one_or_none()
        if config and config.quick_actions:
            try:
                actions = json.loads(config.quick_actions)
                for action in actions:
                    if isinstance(action, str) and q_lower in action.lower() and action.lower() not in seen:
                        suggestions.append(action)
                        seen.add(action.lower())
                        if len(suggestions) >= 5:
                            break
            except (json.JSONDecodeError, TypeError):
                pass

    return {"suggestions": suggestions[:5]}


class HistoryItem(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., max_length=1000)


class QueryRequest(BaseModel):
    site_id: str = Field(..., description="Customer site identifier")
    question: str = Field(..., max_length=500, description="User question")
    session_id: str | None = Field(None, description="Session identifier for identity verification")
    language: str | None = Field(None, description="Response language code (e.g. 'en', 'ne')")
    image_data: str | None = Field(None, description="Base64-encoded image for visual product search")
    block_action: dict | None = Field(
        None,
        description="Structured tap on a generative-UI block: {blockId, blockType, actionId, values, displayText}",
    )
    channel: str | None = Field(
        None,
        pattern="^(chat|voice|instagram|text|edgex_rich|whatsapp)$",
        description="Response channel: 'chat' (default), 'voice', 'instagram' or 'text' (plain text only, for a server caller such as EdgeX), 'edgex_rich' (EdgeX server caller that draws the cards itself: ui_block events + text-only answer + needs_human signal) — selects a response-shape profile",
    )
    # P4 (Orca A2): tenant context from the gateway. All optional; absent = today's behaviour.
    channel_open: bool | None = Field(None, description="False when the channel is closed (no handoff possible)")
    closed_reason: str | None = Field(None, description="closed_date | closed_weekday | outside_handoff_hours | null")
    spoken_brand_name: str | None = Field(None, description="Brand name as it should be spoken (voice)")
    handoff_target: str | None = Field(None, description="Where a handoff goes; empty/null = no handoff available")
    history: list[HistoryItem] | None = Field(None, max_length=6, description="channel 'whatsapp' only: the last messages of the chat, oldest first")

    @model_validator(mode="after")
    def _history_is_for_whatsapp(self):
        if self.history is not None and self.channel != "whatsapp":
            raise ValueError("history is accepted only with channel 'whatsapp'")
        return self


class SourceInfo(BaseModel):
    title: str
    url: str


class QueryResponse(BaseModel):
    answer: str
    suggestions: list[str] = []
    sources: list[SourceInfo] = []
    session_id: str | None = None


@router.post("", response_model=QueryResponse)
async def submit_query(
    request: Request,
    query: QueryRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Submit a question and receive an AI-generated answer.
    """
    if not query.question or not query.question.strip():
        raise HTTPException(
            status_code=400,
            detail={"code": "EMPTY_QUESTION", "message": "Question cannot be empty"},
        )

    query_service = get_query_service()

    try:
        customer = await query_service._get_customer(db, query.site_id)
        if not customer:
            raise ValueError("Invalid site_id")
        config = await query_service._get_widget_config(db, customer.id)
    except ValueError as e:
        raise HTTPException(
            status_code=401,
            detail={"code": "INVALID_SITE_ID", "message": str(e)},
        )
    except _POOL_EXHAUSTED_ERRORS as e:
        if not _is_pool_exhausted(e):
            raise
        logger.warning("[QUERY] db pool exhausted site_id=%s", query.site_id)
        raise HTTPException(
            status_code=503,
            detail={"code": "SERVICE_BUSY", "message": "Service is busy, please retry shortly", "retry_after_seconds": 2},
        )

    if query.channel == "whatsapp":
        raise HTTPException(
            status_code=403,
            detail={"code": "CHANNEL_NOT_ENABLED", "message": "This channel is not enabled for this site"},
        )

    if customer.website_type == "education":
        # Education is served by the counselor agent on /query/stream. This generic search path would answer without the
        # agent's grounding and memory, call the AI unmetered, and store the student's question in query_logs.
        raise HTTPException(
            status_code=400,
            detail={"code": "USE_STREAM_ENDPOINT", "message": "Education sites must use POST /api/v1/query/stream"},
        )

    brand_name = config.brand_name if config else customer.name
    logger.warning("[QUERY-TRACE] site_id=%s question=%s origin=%s", query.site_id,
                   question_for_log(customer.website_type, query.question), request.headers.get("origin"))

    # Handle greeting — clinic tenants skip this generic template and go to
    # the clinic agent instead (SBAL-Z4: that's the only place assistant_name
    # self-introduction lives; a bare "hi" must reach it, not dead-end here).
    cleaned = query.question.lower().strip()
    if cleaned in GREETING_WORDS and customer.website_type != "clinic":
        suggestions: list[str] = []
        if config and config.quick_actions:
            try:
                suggestions = json.loads(config.quick_actions)
            except (json.JSONDecodeError, TypeError):
                suggestions = []

        lang = query.language or "en"
        if lang in GREETING_RESPONSES:
            greeting = GREETING_RESPONSES[lang].format(brand_name=brand_name)
        else:
            greeting = f"Hi! I'm {brand_name}. How can I help you today?"

        return QueryResponse(
            answer=greeting,
            suggestions=suggestions,
            sources=[],
            session_id=query.session_id,
        )

    # --- Identity verification + lead capture ---
    user_email: str | None = None
    user_profile_dict: dict | None = None
    welcome_prefix: str | None = None
    verification_enabled = config and config.enable_identity_verification
    lead_intents_config = parse_lead_intents(config.lead_intents) if config else []
    has_lead_intents = bool(lead_intents_config)
    question_to_answer = query.question.strip()
    lead_signup_cta = False

    is_reg_query = _is_registration_query(question_to_answer)
    if (verification_enabled or has_lead_intents or is_reg_query) and query.session_id:
        v_session = await get_or_create_session(db, query.session_id, customer.id)

        # State: code_sent — expect a 6-digit code
        if v_session.state == "code_sent":
            if looks_like_code(question_to_answer):
                code_ok, message = await handle_code_verification(db, v_session, question_to_answer)
                if code_ok:
                    post_msg, profile = await handle_post_verification(db, v_session)
                    if profile:
                        # Returning user — check for missing intent fields
                        if v_session.detected_intent and v_session.intent_signup_fields:
                            intent_fields = json.loads(v_session.intent_signup_fields)
                            existing_custom = {}
                            if profile.custom_fields:
                                try:
                                    existing_custom = json.loads(profile.custom_fields)
                                except (json.JSONDecodeError, TypeError):
                                    existing_custom = {}
                            missing_fields = [
                                f for f in intent_fields
                                if f.get("key") not in existing_custom
                            ]
                            if missing_fields:
                                v_session.state = "fields_requested"
                                v_session.verified_at = None
                                v_session.intent_signup_fields = json.dumps(missing_fields)
                                v_session.pending_custom_fields = json.dumps(existing_custom)
                                v_session.current_field_index = 0
                                v_session.user_name = profile.name
                                await db.commit()
                                first_field = missing_fields[0]
                                label = first_field.get("label", first_field.get("key", "field"))
                                return QueryResponse(
                                    answer=f"Welcome back, {profile.name}! I have a few quick questions to personalize your experience.\n\n{label}",
                                    suggestions=[],
                                    sources=[],
                                    session_id=query.session_id,
                                )
                        # Returning user, all info present — answer pending question
                        if not v_session.pending_question:
                            # No pending question — just welcome them back
                            return QueryResponse(
                                answer=f"Welcome back, {profile.name}! How can I help you today?",
                                suggestions=_get_quick_actions(config),
                                sources=[],
                                session_id=query.session_id,
                            )
                        user_email = v_session.email
                        user_profile_dict = _profile_to_dict(profile)
                        welcome_prefix = post_msg
                        question_to_answer = v_session.pending_question
                    else:
                        # New user — post_msg asks for full name
                        return QueryResponse(
                            answer=post_msg,
                            suggestions=[],
                            sources=[],
                            session_id=query.session_id,
                        )
                else:
                    return QueryResponse(
                        answer=message,
                        suggestions=[],
                        sources=[],
                        session_id=query.session_id,
                    )
            else:
                return QueryResponse(
                    answer=f"I've sent a verification code to {v_session.email}. Please enter the 6-digit code to continue.",
                    suggestions=[],
                    sources=[],
                    session_id=query.session_id,
                )

        # State: name_requested — new user submitting full name
        elif v_session.state == "name_requested":
            msg, profile = await handle_name_submission(db, v_session, question_to_answer)
            if profile:
                return _signup_success_response(profile, query.session_id)
            else:
                return QueryResponse(answer=msg, suggestions=[], sources=[], session_id=query.session_id)

        # State: phone_requested — new user submitting phone
        elif v_session.state == "phone_requested":
            msg, profile = await handle_phone_submission(db, v_session, question_to_answer)
            if profile:
                return _signup_success_response(profile, query.session_id)
            else:
                return QueryResponse(answer=msg, suggestions=[], sources=[], session_id=query.session_id)

        # State: location_requested — new user submitting location
        elif v_session.state == "location_requested":
            msg, profile = await handle_location_submission(db, v_session, question_to_answer)
            if profile:
                return _signup_success_response(profile, query.session_id)
            else:
                return QueryResponse(answer=msg, suggestions=[], sources=[], session_id=query.session_id)

        # State: fields_requested — custom field value
        elif v_session.state == "fields_requested":
            msg, profile = await handle_custom_field_submission(db, v_session, question_to_answer)
            if profile:
                return _signup_success_response(profile, query.session_id)
            else:
                return QueryResponse(answer=msg, suggestions=[], sources=[], session_id=query.session_id)

        # State: email_requested — waiting for email
        elif v_session.state == "email_requested":
            if looks_like_email(question_to_answer):
                message = await handle_email_submission(db, v_session, question_to_answer.strip(), brand_name)
                return QueryResponse(
                    answer=message,
                    suggestions=[],
                    sources=[],
                    session_id=query.session_id,
                )
            else:
                return QueryResponse(
                    answer=(
                        "I'd love to help with that! To access your personalized information, "
                        "please enter your email address to verify your identity."
                    ),
                    suggestions=[],
                    sources=[],
                    session_id=query.session_id,
                )

        # State: anonymous — answer freely, capture lead after 6 questions or on login/signup intent
        elif v_session.state == "anonymous":
            # If user responds with their email (to our lead capture prompt or voluntarily)
            if looks_like_email(question_to_answer):
                if v_session.pending_question or v_session.question_count >= 6:
                    message = await handle_email_submission(db, v_session, question_to_answer.strip(), brand_name)
                    return QueryResponse(
                        answer=message,
                        suggestions=[],
                        sources=[],
                        session_id=query.session_id,
                    )

            # Check if this is a login/signup/status/registration query — ask for email immediately
            if is_reg_query or _is_registration_query(question_to_answer):
                v_session.pending_question = question_to_answer
                v_session.state = "email_requested"
                # Classify for intent fields
                if has_lead_intents:
                    classification = await classify_query(question_to_answer, lead_intents_config or None)
                    if classification["type"] == "lead":
                        v_session.detected_intent = classification["intent"]
                        v_session.intent_signup_fields = json.dumps(classification.get("signup_fields", []))
                await db.commit()
                return QueryResponse(
                    answer=(
                        "I can help you with that! Please enter your email address "
                        "so I can check your account or get you started."
                    ),
                    suggestions=[],
                    sources=[],
                    session_id=query.session_id,
                )

            # Increment question count
            v_session.question_count = (v_session.question_count or 0) + 1
            await db.commit()

            # After 6 questions — ask for email to capture lead
            if v_session.question_count >= 6 and (has_lead_intents or verification_enabled):
                lead_signup_cta = True

        # State: verified — pass through
        elif v_session.state == "verified":
            user_email = v_session.email
            profile = await lookup_user_profile(db, customer.id, v_session.email)
            if profile:
                user_profile_dict = _profile_to_dict(profile)

    # Get request metadata
    origin = request.headers.get("origin")
    user_agent = request.headers.get("user-agent")
    ip_address = request.client.host if request.client else None

    try:
        result = await query_service.process_query(
            db=db,
            site_id=query.site_id,
            question=question_to_answer,
            origin=origin,
            user_agent=user_agent,
            ip_address=ip_address,
            user_email=user_email,
            user_profile=user_profile_dict,
            language=query.language,
        )

        answer = result["answer"]
        if welcome_prefix:
            answer = f"{welcome_prefix} {answer}"
        if lead_signup_cta:
            answer += "\n\nWant our team to reach out and help you further? Just share your email address!"

        return QueryResponse(
            answer=answer,
            suggestions=result["suggestions"],
            sources=[SourceInfo(**s) for s in result["sources"]],
            session_id=query.session_id,
        )

    except ValueError as e:
        raise HTTPException(
            status_code=401,
            detail={"code": "INVALID_SITE_ID", "message": str(e)},
        )
    except PermissionError as e:
        raise HTTPException(
            status_code=403,
            detail={"code": "INVALID_ORIGIN", "message": str(e)},
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail={"code": "INTERNAL_ERROR", "message": "An error occurred processing your request"},
        )


@router.post("/stream")
async def submit_query_stream(
    request: Request,
    query: QueryRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Submit a question and receive a streamed AI-generated answer via SSE.
    """
    request_started = time.perf_counter()      # the per-step timing line's "total" counts from here
    if not query.question or not query.question.strip():
        raise HTTPException(
            status_code=400,
            detail={"code": "EMPTY_QUESTION", "message": "Question cannot be empty"},
        )

    query_service = get_query_service()

    try:
        customer = await query_service._get_customer(db, query.site_id)
        if not customer:
            raise ValueError("Invalid site_id")
        config = await query_service._get_widget_config(db, customer.id)
    except ValueError as e:
        raise HTTPException(
            status_code=401,
            detail={"code": "INVALID_SITE_ID", "message": str(e)},
        )
    except _POOL_EXHAUSTED_ERRORS as e:
        if not _is_pool_exhausted(e):
            raise
        logger.warning("[QUERY] db pool exhausted site_id=%s", query.site_id)
        raise HTTPException(
            status_code=503,
            detail={"code": "SERVICE_BUSY", "message": "Service is busy, please retry shortly", "retry_after_seconds": 2},
        )

    if query.channel == "whatsapp":
        # Its own path, before anything below can log, store or answer (app/services/education_whatsapp.py).
        from app.services import education_whatsapp
        return await education_whatsapp.handle(request, db, query, customer, config, query_service)

    brand_name = config.brand_name if config else customer.name

    # channel is logged here (not just deep in clinic_agent's turn_start) so
    # an Orca-forwarded chat turn and a direct widget turn can be proven to
    # take the same path straight from this one line — brief B3, exit test 1.
    # Logged once the tenant is known so an education student's text stays out of the log.
    logger.warning(
        "[QUERY-STREAM] site_id=%s channel=%s question=%s",
        query.site_id, query.channel or "chat", question_for_log(customer.website_type, query.question),
    )

    if customer.website_type == "education":
        from app.services.education_memory import is_valid_session_id
        await require_allowed_origin(request, db, customer.id, query_service)
        edgex_key = request.headers.get("x-edgex-key")
        server_key = settings.edgex_server_key
        if edgex_key and server_key:
            # A trusted EdgeX server: every chat arrives from one address, so count per chat session instead of per address.
            if not hmac.compare_digest(edgex_key.encode(), server_key.encode()):
                raise HTTPException(status_code=401, detail={"code": "INVALID_SERVER_KEY", "message": "Invalid server key"})
            if not is_valid_session_id(query.session_id):
                raise HTTPException(
                    status_code=400,
                    detail={"code": "INVALID_SESSION_ID", "message": "A non-empty session_id (max 100 characters) is required"},
                )
            enforce_session_limit(query.site_id, "edgex", query.session_id, CHAT_LIMIT)
        else:
            enforce_rate_limit(request, query.site_id, "chat", CHAT_LIMIT)
        if not is_valid_session_id(query.session_id):
            raise HTTPException(
                status_code=400,
                detail={"code": "INVALID_SESSION_ID", "message": "A non-empty session_id (max 100 characters) is required"},
            )

    # Handle greeting — return immediately (no streaming needed). Clinic
    # tenants skip this and go to the clinic agent instead (SBAL-Z4: that's
    # the only place assistant_name self-introduction lives).
    cleaned = query.question.lower().strip()
    if cleaned in GREETING_WORDS and customer.website_type not in ("clinic", "education"):
        suggestions: list[str] = []
        if config and config.quick_actions:
            try:
                suggestions = json.loads(config.quick_actions)
            except (json.JSONDecodeError, TypeError):
                suggestions = []

        async def greeting_stream():
            lang = query.language or "en"
            if lang in GREETING_RESPONSES:
                greeting = GREETING_RESPONSES[lang].format(brand_name=brand_name)
            else:
                greeting = f"Hi! I'm {brand_name}. How can I help you today?"
            yield f"data: {json.dumps({'type': 'token', 'data': greeting})}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'answer': greeting, 'suggestions': suggestions, 'sources': [], 'session_id': query.session_id})}\n\n"

        return StreamingResponse(greeting_stream(), media_type="text/event-stream")

    # --- Identity verification + lead capture (same logic as non-stream) ---
    user_email: str | None = None
    user_profile_dict: dict | None = None
    welcome_prefix: str | None = None
    verification_enabled = config and config.enable_identity_verification
    lead_intents_config = parse_lead_intents(config.lead_intents) if config else []
    has_lead_intents = bool(lead_intents_config)
    question_to_answer = query.question.strip()
    lead_signup_cta = False

    # Clinic tenants have their own agent + booking confirmation flow; the
    # generic "register as a new patient" / "sign me up" phrasing would
    # otherwise be caught by the identity-verification registration gate
    # below and never reach ClinicAgentService. Education tenants likewise:
    # "which countries fit my profile" must reach the counselor agent, and the
    # agent owns contact capture through its own lead form.
    is_reg_query = False if customer.website_type in ("clinic", "education") else _is_registration_query(question_to_answer)
    if (verification_enabled or has_lead_intents or is_reg_query) and query.session_id:
        v_session = await get_or_create_session(db, query.session_id, customer.id)

        # For verification states, return immediate SSE (no streaming LLM needed)
        immediate = await _handle_verification_for_stream(
            db, v_session, question_to_answer, query.session_id, config,
            brand_name, has_lead_intents, lead_intents_config, is_reg_query,
        )
        if immediate is not None:
            # immediate is either a QueryResponse or a dict with stream-through data
            if isinstance(immediate, QueryResponse):
                async def immediate_stream():
                    yield f"data: {json.dumps({'type': 'token', 'data': immediate.answer})}\n\n"
                    yield f"data: {json.dumps({'type': 'done', 'answer': immediate.answer, 'suggestions': immediate.suggestions, 'sources': [], 'session_id': immediate.session_id})}\n\n"
                return StreamingResponse(immediate_stream(), media_type="text/event-stream")
            # dict means we should stream-through with enrichments
            user_email = immediate.get("user_email")
            user_profile_dict = immediate.get("user_profile")
            welcome_prefix = immediate.get("welcome_prefix")
            question_to_answer = immediate.get("question", question_to_answer)
            lead_signup_cta = immediate.get("lead_signup_cta", False)
        else:
            # anonymous state checks
            if v_session.state == "anonymous":
                if looks_like_email(question_to_answer):
                    if v_session.pending_question or v_session.question_count >= 6:
                        message = await handle_email_submission(db, v_session, question_to_answer.strip(), brand_name)
                        async def email_stream():
                            yield f"data: {json.dumps({'type': 'token', 'data': message})}\n\n"
                            yield f"data: {json.dumps({'type': 'done', 'answer': message, 'suggestions': [], 'sources': [], 'session_id': query.session_id})}\n\n"
                        return StreamingResponse(email_stream(), media_type="text/event-stream")

                if is_reg_query or _is_registration_query(question_to_answer):
                    v_session.pending_question = question_to_answer
                    v_session.state = "email_requested"
                    if has_lead_intents:
                        classification = await classify_query(
                            question_to_answer, lead_intents_config or None,
                            site_id=query.site_id if customer.website_type == "education" else None,   # an education site on its own OpenAI key
                        )
                        if classification["type"] == "lead":
                            v_session.detected_intent = classification["intent"]
                            v_session.intent_signup_fields = json.dumps(classification.get("signup_fields", []))
                    await db.commit()
                    msg = "I can help you with that! Please enter your email address so I can check your account or get you started."
                    async def reg_stream():
                        yield f"data: {json.dumps({'type': 'token', 'data': msg})}\n\n"
                        yield f"data: {json.dumps({'type': 'done', 'answer': msg, 'suggestions': [], 'sources': [], 'session_id': query.session_id})}\n\n"
                    return StreamingResponse(reg_stream(), media_type="text/event-stream")

                v_session.question_count = (v_session.question_count or 0) + 1
                await db.commit()

                if v_session.question_count >= 6 and (has_lead_intents or verification_enabled):
                    lead_signup_cta = True

            elif v_session.state == "verified":
                user_email = v_session.email
                profile = await lookup_user_profile(db, customer.id, v_session.email)
                if profile:
                    user_profile_dict = _profile_to_dict(profile)

    origin = request.headers.get("origin")
    user_agent = request.headers.get("user-agent")
    ip_address = request.client.host if request.client else None
    # AGENT-PLATFORM-LATENCY-BREAKDOWN-BRIEF §2/§3: correlate with the
    # gateway's own leg. There's no traceparent HTTP header on this
    # request — orca-gateway/src/orca_gateway/backends/zunkiree.py doesn't
    # send one — but the gateway already puts the same trace-id (its
    # `conversation_id`, itself ElevenLabs' traceparent) in the JSON body
    # as `session_id`, so key off that instead.
    trace_id = query.session_id

    # Release the pooler connection checked out for the lookups above before
    # entering the long LLM/tool phase below (which can run 10-20s for voice
    # turns). `db` stays usable — SQLAlchemy reacquires a connection lazily
    # the next time it's queried. See CLAUDE.md C1 / connection-pool notes.
    await db.commit()

    async def event_stream():
        prefix_sent = False
        # One timing line per request (ids and numbers only; see search_timing.py): where the milliseconds went.
        timer = start_timer(query.site_id, query.channel or "chat")
        timer.started = request_started
        try:
            # Route ecommerce customers to agentic pipeline
            if customer.website_type == "ecommerce":
                from app.services.agent import get_agent_service
                agent_service = get_agent_service()
                async for event in agent_service.process_agent_stream(
                    db=db,
                    site_id=query.site_id,
                    session_id=query.session_id or "",
                    question=question_to_answer,
                    customer_id=customer.id,
                    brand_name=brand_name,
                    image_data=query.image_data,
                ):
                    yield f"data: {json.dumps(event)}\n\n"
                return

            # Route hospitality customers to booking agent
            if customer.website_type == "hospitality":
                from app.services.hospitality_agent import get_hospitality_agent_service
                agent_service = get_hospitality_agent_service()
                async for event in agent_service.process_agent_stream(
                    db=db,
                    site_id=query.site_id,
                    session_id=query.session_id or "",
                    question=question_to_answer,
                    customer_id=customer.id,
                    brand_name=brand_name,
                ):
                    yield f"data: {json.dumps(event)}\n\n"
                return

            # Route HR Goel (it_solutions) customers to the quotation agent
            if customer.website_type == "it_solutions":
                from app.services.hr_goel_agent import get_hr_goel_agent_service
                agent_service = get_hr_goel_agent_service()
                async for event in agent_service.process_agent_stream(
                    db=db,
                    site_id=query.site_id,
                    session_id=query.session_id or "",
                    question=question_to_answer,
                    customer_id=customer.id,
                    customer=customer,
                    config=config,
                    brand_name=brand_name,
                    channel=query.channel or "chat",
                ):
                    yield f"data: {json.dumps(event)}\n\n"
                return

            # Route education customers to the generative-UI counselor agent
            if customer.website_type == "education":
                from app.services.education_agent import get_education_agent_service
                agent_service = get_education_agent_service()
                async for event in agent_service.process_agent_stream(
                    db=db,
                    site_id=query.site_id,
                    session_id=query.session_id or "",
                    question=question_to_answer,
                    customer_id=customer.id,
                    customer=customer,
                    config=config,
                    brand_name=brand_name,
                    channel=query.channel or "chat",
                    block_action=query.block_action,
                ):
                    yield f"data: {json.dumps(event)}\n\n"
                return

            # Route clinic customers to the ClinicMD-backed front-desk agent
            if customer.website_type == "clinic":
                from app.services.clinic_agent import get_clinic_agent_service
                agent_service = get_clinic_agent_service()
                async for event in agent_service.process_agent_stream(
                    db=db,
                    site_id=query.site_id,
                    session_id=query.session_id or "",
                    question=question_to_answer,
                    customer_id=customer.id,
                    customer=customer,
                    config=config,
                    brand_name=brand_name,
                    channel=query.channel or "chat",
                    trace_id=trace_id,
                    channel_open=query.channel_open,
                    closed_reason=query.closed_reason,
                    spoken_brand_name=query.spoken_brand_name,
                    handoff_target=query.handoff_target,
                    handoff_target_sent="handoff_target" in query.model_fields_set,
                ):
                    yield f"data: {json.dumps(event)}\n\n"
                return

            # Standard RAG pipeline for non-ecommerce
            if welcome_prefix:
                yield f"data: {json.dumps({'type': 'token', 'data': welcome_prefix + ' '})}\n\n"
                prefix_sent = True
            async for event in query_service.process_query_stream(
                db=db,
                site_id=query.site_id,
                question=question_to_answer,
                origin=origin,
                user_agent=user_agent,
                ip_address=ip_address,
                user_email=user_email,
                user_profile=user_profile_dict,
                language=query.language,
            ):
                if event["type"] == "token":
                    yield f"data: {json.dumps({'type': 'token', 'data': event['data']})}\n\n"
                elif event["type"] == "done":
                    answer = event["answer"]
                    if lead_signup_cta:
                        answer += "\n\nWant our team to reach out and help you further? Just share your email address!"
                    yield f"data: {json.dumps({'type': 'done', 'answer': answer, 'suggestions': event.get('suggestions', []), 'sources': event.get('sources', []), 'session_id': query.session_id})}\n\n"
                elif event["type"] == "error":
                    yield f"data: {json.dumps({'type': 'error', 'message': event['message']})}\n\n"
        except Exception as e:
            logger.exception("[QUERY-STREAM] Error: %s", e)
            if (query.channel or "chat") == "voice":
                message = "An error occurred processing your request"
            else:
                message = _stream_failure_message(question_to_answer)
            yield f"data: {json.dumps({'type': 'error', 'message': message})}\n\n"
        finally:
            timer.log()

    return StreamingResponse(event_stream(), media_type="text/event-stream")


async def _handle_verification_for_stream(
    db, v_session, question_to_answer, session_id, config,
    brand_name, has_lead_intents, lead_intents_config, is_reg_query,
):
    """
    Handle verification states for the streaming endpoint.
    Returns:
    - QueryResponse for immediate responses (verification prompts, signup success)
    - dict for stream-through with enrichments (verified user with pending question)
    - None to fall through to anonymous/verified state handling
    """
    if v_session.state == "code_sent":
        if looks_like_code(question_to_answer):
            code_ok, message = await handle_code_verification(db, v_session, question_to_answer)
            if code_ok:
                post_msg, profile = await handle_post_verification(db, v_session)
                if profile:
                    if v_session.detected_intent and v_session.intent_signup_fields:
                        intent_fields = json.loads(v_session.intent_signup_fields)
                        existing_custom = {}
                        if profile.custom_fields:
                            try:
                                existing_custom = json.loads(profile.custom_fields)
                            except (json.JSONDecodeError, TypeError):
                                existing_custom = {}
                        missing_fields = [f for f in intent_fields if f.get("key") not in existing_custom]
                        if missing_fields:
                            v_session.state = "fields_requested"
                            v_session.verified_at = None
                            v_session.intent_signup_fields = json.dumps(missing_fields)
                            v_session.pending_custom_fields = json.dumps(existing_custom)
                            v_session.current_field_index = 0
                            v_session.user_name = profile.name
                            await db.commit()
                            first_field = missing_fields[0]
                            label = first_field.get("label", first_field.get("key", "field"))
                            return QueryResponse(
                                answer=f"Welcome back, {profile.name}! I have a few quick questions to personalize your experience.\n\n{label}",
                                suggestions=[], sources=[], session_id=session_id,
                            )
                    if not v_session.pending_question:
                        return QueryResponse(
                            answer=f"Welcome back, {profile.name}! How can I help you today?",
                            suggestions=_get_quick_actions(config), sources=[], session_id=session_id,
                        )
                    return {
                        "user_email": v_session.email,
                        "user_profile": _profile_to_dict(profile),
                        "welcome_prefix": post_msg,
                        "question": v_session.pending_question,
                    }
                else:
                    return QueryResponse(answer=post_msg, suggestions=[], sources=[], session_id=session_id)
            else:
                return QueryResponse(answer=message, suggestions=[], sources=[], session_id=session_id)
        else:
            return QueryResponse(
                answer=f"I've sent a verification code to {v_session.email}. Please enter the 6-digit code to continue.",
                suggestions=[], sources=[], session_id=session_id,
            )

    elif v_session.state == "name_requested":
        msg, profile = await handle_name_submission(db, v_session, question_to_answer)
        if profile:
            return _signup_success_response(profile, session_id)
        return QueryResponse(answer=msg, suggestions=[], sources=[], session_id=session_id)

    elif v_session.state == "phone_requested":
        msg, profile = await handle_phone_submission(db, v_session, question_to_answer)
        if profile:
            return _signup_success_response(profile, session_id)
        return QueryResponse(answer=msg, suggestions=[], sources=[], session_id=session_id)

    elif v_session.state == "location_requested":
        msg, profile = await handle_location_submission(db, v_session, question_to_answer)
        if profile:
            return _signup_success_response(profile, session_id)
        return QueryResponse(answer=msg, suggestions=[], sources=[], session_id=session_id)

    elif v_session.state == "fields_requested":
        msg, profile = await handle_custom_field_submission(db, v_session, question_to_answer)
        if profile:
            return _signup_success_response(profile, session_id)
        return QueryResponse(answer=msg, suggestions=[], sources=[], session_id=session_id)

    elif v_session.state == "email_requested":
        if looks_like_email(question_to_answer):
            message = await handle_email_submission(db, v_session, question_to_answer.strip(), brand_name)
            return QueryResponse(answer=message, suggestions=[], sources=[], session_id=session_id)
        else:
            return QueryResponse(
                answer="I'd love to help with that! To access your personalized information, please enter your email address to verify your identity.",
                suggestions=[], sources=[], session_id=session_id,
            )

    # anonymous or verified — fall through
    return None


def _get_quick_actions(config) -> list[str]:
    """Extract quick action suggestions from widget config."""
    if config and config.quick_actions:
        try:
            return json.loads(config.quick_actions)
        except (json.JSONDecodeError, TypeError):
            pass
    return []


def _signup_success_response(profile, session_id: str | None) -> QueryResponse:
    """Return a signup success message instead of going to RAG."""
    return QueryResponse(
        answer=(
            f"You're all set, {profile.name}! Your sign up is complete.\n\n"
            f"How can I help you today?"
        ),
        suggestions=[],
        sources=[],
        session_id=session_id,
    )


def _profile_to_dict(profile) -> dict:
    """Convert a UserProfile ORM object to a dict for the LLM."""
    import json as _json
    custom = None
    if profile.custom_fields:
        try:
            custom = _json.loads(profile.custom_fields)
        except (ValueError, TypeError):
            custom = None
    return {
        "name": profile.name,
        "email": profile.email,
        "phone": getattr(profile, "phone", None),
        "location": getattr(profile, "location", None),
        "custom_fields": custom,
        "user_type": getattr(profile, "user_type", None),
        "lead_intent": getattr(profile, "lead_intent", None),
    }


# --- Feedback ---

class FeedbackRequest(BaseModel):
    query_log_id: str = Field(..., description="The query log ID")
    vote: int = Field(..., description="1 for thumbs up, -1 for thumbs down")


@router.post("/feedback")
async def submit_feedback(
    request: FeedbackRequest,
    db: AsyncSession = Depends(get_db),
):
    """Submit feedback for a query (thumbs up/down)."""
    import uuid as _uuid
    from datetime import datetime

    if request.vote not in (1, -1):
        raise HTTPException(status_code=400, detail="Vote must be 1 or -1")

    try:
        log_id = _uuid.UUID(request.query_log_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid query_log_id")

    result = await db.execute(select(QueryLog).where(QueryLog.id == log_id))
    log = result.scalar_one_or_none()
    if not log:
        raise HTTPException(status_code=404, detail="Query log not found")

    log.feedback_vote = request.vote
    log.feedback_at = datetime.utcnow()
    await db.commit()
    return {"status": "ok"}
