"""Deterministic intent router for the kiosk bus agent.

Classifies user input into one of N intents using regex/keyword rules —
no LLM call. Rules 1-3 answer with canned text; Rule 4 names a tool for the
session to run and speak verbatim. Everything else (UNKNOWN) goes to the LLM.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import Enum

from pipeline.normalize import to_halfwidth
from tools.intent_rules import FOLLOW_UP_RE, FOLLOW_UP_TOOL, NEW_PLACE_RE, TIMETABLE_CANNED_RESPONSE, TIMETABLE_RE, follow_up_args


class Intent(Enum):
    """Each enum value names a kiosk-bus decision-rule outcome."""

    ROUTE_ONLY = "route_only"
    REMOTE_DESTINATION = "remote_destination"
    TIMETABLE_UNSUPPORTED = "timetable_unsupported"
    FOLLOW_UP = "follow_up"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ConvState:
    """Typed conversation state, computed after each turn.

    Preserved across turns so canned-response rules (Rules 1-3) can
    carry forward context without touching LLM messages.
    """

    last_intent: Intent | None = None


@dataclass(frozen=True)
class Decision:
    """Outcome of `IntentRouter.classify`.

    Exactly one of `canned_response`, `tool_call` or `fallback_to_llm` is
    set. `tool_call` is (tool name, arguments) whose result is the reply.
    `next_state` (when not None) replaces the session's ConvState after this
    turn.
    """

    intent: Intent
    canned_response: str | None = None
    tool_call: tuple[str, dict] | None = None
    fallback_to_llm: bool = False
    next_state: ConvState | None = None


# ── Patterns ─────────────────────────────────────────────────────────────────

# Pure route number, optionally suffixed with 路. Examples: 201 / 201路 /
# 7000b / Y01. Bounded digit count prevents matching arbitrary numbers like
# years or amounts.
_ROUTE_ONLY_RE = re.compile(r"^([A-Za-z]?\d{2,4}[A-Za-z]?)路?$")

# Breeze-ASR often transcribes a spoken route number digit by digit in Chinese
# numerals ("七零一二"), which _ROUTE_ONLY_RE would miss. Only a whole-input,
# digit-by-digit run is converted, so ordinary text containing 一/二 is untouched.
_CHINESE_ROUTE_ONLY_RE = re.compile(r"^([零〇一二三四五六七八九]{2,4})路?$")
_CHINESE_DIGITS = str.maketrans("零〇一二三四五六七八九", "00123456789")

# Remote (cross-county) destinations the kiosk cannot route to directly —
# user must use a map planner instead. 嘉義/彰化/南投 excluded: TDX InterCity
# endpoint (see providers/tdx_bus.py) has direct Yunlin routes there (e.g.
# 7000 series to 嘉義, 西螺-彰化), so those queries must reach the tool
# instead of being short-circuited here.
_REMOTE_CITIES = (
    "台北",
    "臺北",
    "台中",
    "臺中",
    "高雄",
    "新北",
    "桃園",
    "新竹",
    "宜蘭",
    "花蓮",
    "台東",
    "臺東",
    "屏東",
)


def _is_remote_destination(text: str) -> bool:
    """True when input names a remote city or asks about 轉乘.

    「轉乘」 by itself implies a multi-leg trip the kiosk can't plan, so it
    triggers the same redirect regardless of which destination is named.
    """
    if "轉乘" in text:
        return True
    return any(city in text for city in _REMOTE_CITIES)


# ── Router ───────────────────────────────────────────────────────────────────


class IntentRouter:
    """Deterministic classifier: user_input + ConvState -> Decision."""

    def classify(self, user_input: str, state: ConvState, messages: Sequence[dict] = ()) -> Decision:
        text = to_halfwidth(user_input).strip()
        if not text:
            return Decision(intent=Intent.UNKNOWN, fallback_to_llm=True)

        # Rule 1: pure route number → ask the user what about it.
        # Highest priority — even Rule 2 keywords matter less than "user
        # just said a route number with no question".
        chinese = _CHINESE_ROUTE_ONLY_RE.match(text)
        if chinese:
            text = chinese.group(1).translate(_CHINESE_DIGITS)
        match = _ROUTE_ONLY_RE.match(text)
        if match:
            route = match.group(1)
            return Decision(
                intent=Intent.ROUTE_ONLY,
                canned_response=(f"{route}您想查什麼，到站時間還是有沒有停某個地方？"),
                next_state=replace(state, last_intent=Intent.ROUTE_ONLY),
            )

        # Rule 2: remote destination / transfer → explain the actual service boundary.
        if _is_remote_destination(text):
            return Decision(
                intent=Intent.REMOTE_DESTINATION,
                canned_response="目前只能規劃雲林縣內行程，跨縣市請改用其他地圖服務查詢。",
                next_state=replace(state, last_intent=Intent.REMOTE_DESTINATION),
            )

        # Rule 3: timetable / inter-stop ETA → unsupported, offer alternative.
        if TIMETABLE_RE.search(text):
            return Decision(
                intent=Intent.TIMETABLE_UNSUPPORTED,
                canned_response=TIMETABLE_CANNED_RESPONSE,
                next_state=replace(state, last_intent=Intent.TIMETABLE_UNSUPPORTED),
            )

        # Rule 4: 「還有別台嗎」 after a bus query → next bus from that query.
        if FOLLOW_UP_RE.search(text) and not NEW_PLACE_RE.search(text):
            args = follow_up_args(list(messages))
            if args is not None:
                return Decision(intent=Intent.FOLLOW_UP, tool_call=(FOLLOW_UP_TOOL, args))

        # Everything else → LLM loop (tool dispatch handled by LLM).
        return Decision(intent=Intent.UNKNOWN, fallback_to_llm=True)
