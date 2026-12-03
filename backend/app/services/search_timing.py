"""
Per-request step timings for the search path, logged as ONE line so a slow answer can be explained from the logs.

    [SEARCH-TIMING] site_id=admizz-test channel=edgex_rich embed=1710ms vector=1490ms keyword=35ms chunks=22ms rerank=2980ms
                    llm_first_token=640ms llm_total=1100ms grounding=3ms total=8420ms

Steps: shape (the LLM that classifies an open question, when the keyword rules do not), embed, vector, keyword, chunks, rerank
(retrieval, see QueryService._retrieve_and_rank), kb_block (the LLM that builds a card from the retrieved text), llm_first_token,
llm_total, grounding (the answer step, see EducationAgentService), total (request start to the line). A step that did not run is "-".
Steps run in parallel (embed and keyword) are each measured on their own, so they can add up to more than `total`.

The line holds ids, a channel and numbers only: never the visitor's words.

How it reaches the code: a timer is put in a ContextVar at the start of the request, and the steps record into whatever timer
is current. With no timer set (a script, a test, a caller outside a request) every call is a harmless no-op.
"""
import logging
import time
from contextlib import contextmanager
from contextvars import ContextVar

logger = logging.getLogger("zunkiree.search_timing")

STEPS = ("shape", "embed", "vector", "keyword", "chunks", "rerank", "kb_block", "llm_first_token", "llm_total", "grounding")


class StepTimer:
    def __init__(self, site_id: str = "", channel: str = ""):
        self.site_id = site_id
        self.channel = channel
        self.started = time.perf_counter()
        self.ms: dict[str, float] = {}

    def add(self, step: str, ms: float) -> None:
        """Add to a step (a step that runs more than once, such as two LLM calls, sums)."""
        self.ms[step] = self.ms.get(step, 0.0) + ms

    @contextmanager
    def step(self, name: str):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.add(name, (time.perf_counter() - start) * 1000)

    def total_ms(self) -> float:
        return (time.perf_counter() - self.started) * 1000

    def line(self) -> str:
        parts = [f"site_id={self.site_id}", f"channel={self.channel or 'chat'}"]
        for name in STEPS:
            parts.append(f"{name}={self.ms[name]:.0f}ms" if name in self.ms else f"{name}=-")
        parts.append(f"total={self.total_ms():.0f}ms")
        return " ".join(parts)

    def log(self) -> None:
        logger.info("[SEARCH-TIMING] %s", self.line())


_current: ContextVar[StepTimer | None] = ContextVar("search_step_timer", default=None)


def start_timer(site_id: str = "", channel: str = "") -> StepTimer:
    timer = StepTimer(site_id, channel)
    _current.set(timer)
    return timer


def current_timer() -> StepTimer | None:
    return _current.get()


@contextmanager
def timed(step: str):
    """Time a block into the current timer, if there is one."""
    timer = _current.get()
    if timer is None:
        yield
        return
    with timer.step(step):
        yield


def record(step: str, ms: float) -> None:
    timer = _current.get()
    if timer is not None:
        timer.add(step, ms)
