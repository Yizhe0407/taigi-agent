"""Decide whether one sentence of an LLM reply may reach the user.

The 4B model breaks prompt rules a prompt can't enforce: it asks questions,
runs past two sentences, and invents bus times. The LLM server can't
constrain decoding (mlx_lm.server ignores grammar and json_schema), so each
sentence is checked in code before TTS speaks it.
"""

import re

from tools.intent_rules import DIRECT_REPLY_TOOLS, pick_direct_response

MAX_SENTENCES = 2
UNSURE_REPLY = "歹勢，這個我不確定，麻煩再問一次。"

_RESCUE_RE = re.compile(r"你是要問(.+?)嗎[？?]")
_QUESTION_END_RE = re.compile(r"嗎[。！!]?$")

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_MINUTES_RE = re.compile(r"(\d+|[零〇一二兩三四五六七八九十百]+)\s*分鐘")
_CLOCK_RE = re.compile(r"(\d{1,2}):(\d{2})")
_DIGITS_RE = re.compile(r"\d+")


def _cn_to_int(text: str) -> int:
    total, digit = 0, 0
    for ch in text:
        if ch == "百":
            total += (digit or 1) * 100
            digit = 0
        elif ch == "十":
            total += (digit or 1) * 10
            digit = 0
        else:
            digit = _CN_DIGITS[ch]
    return total + digit


def _times(text: str) -> set[str]:
    """Minute counts and clock times, normalized so 「五分鐘」 matches 「5 分鐘」."""
    found = set()
    for m in _MINUTES_RE.finditer(text):
        raw = m.group(1)
        found.add(f"{int(raw) if raw.isdigit() else _cn_to_int(raw)}分鐘")
    for m in _CLOCK_RE.finditer(text):
        found.add(f"{int(m.group(1))}:{m.group(2)}")
    return found


def _other_numbers(text: str) -> set[str]:
    """Digit runs that are not part of a time (route numbers, counts)."""
    text = _CLOCK_RE.sub(" ", _MINUTES_RE.sub(" ", text))
    return set(_DIGITS_RE.findall(text))


def _fact_texts(messages: list[dict]) -> tuple[str, str]:
    """(tool calls and results, user turns) the reply may draw on.

    Call arguments count because a result can omit what was asked: querying
    route 201 returns only 「往斗六：末班駛離」. respond_directly and respond_social are
    left out, since their results are the model's own words or a canned line.
    """
    calls = [
        call for msg in messages if msg.get("role") == "assistant" for call in msg.get("tool_calls") or [] if call["function"]["name"] not in DIRECT_REPLY_TOOLS
    ]
    real_ids = {call["id"] for call in calls}
    tool = [call["function"]["arguments"] for call in calls]
    tool += [m["content"] for m in messages if m.get("role") == "tool" and m.get("tool_call_id") in real_ids]
    user = [m["content"] for m in messages if m.get("role") == "user"]
    return "\n".join(c for c in tool if isinstance(c, str)), "\n".join(c for c in user if isinstance(c, str))


class ReplyGuard:
    def check(self, spoken: list[str], sentence: str, messages: list[dict]) -> str | None:
        """Return why `sentence` must not be spoken, or None when it may.

        `spoken` holds the sentences this reply already said; `messages` is the
        context the model saw, whose tool calls and results are the only
        source of bus facts.
        """
        if len(spoken) >= MAX_SENTENCES:
            return "too_long"

        tool_text, user_text = _fact_texts(messages)
        text = sentence.strip()

        if "？" in text or "?" in text:
            rescue = _RESCUE_RE.search(text)
            if not rescue or rescue.group(1) not in tool_text:
                return "question"
        elif _QUESTION_END_RE.search(text):
            return "question"

        if not _times(text) <= _times(tool_text):
            return "unknown_time"
        if not _other_numbers(text) <= _other_numbers(tool_text) | _other_numbers(user_text):
            return "unknown_number"
        return None

    def fallback(self, reason: str) -> str:
        """What to say instead when the first sentence was blocked.

        A blocked question means the model wanted the user to clarify, so ask
        them to say it again rather than claim the data is uncertain.
        """
        return pick_direct_response("unclear", UNSURE_REPLY) if reason == "question" else UNSURE_REPLY
