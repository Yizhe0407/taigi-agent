"""Harness 核心：messages + LLM call + tool-call loop + context recovery.

只負責 orchestration。其他關注點各自獨立：
  * `agent.llm_client.call_llm`         — chat-completion 呼叫 / 重試 / context 偵測
  * `agent.tool_dispatch.execute_tool_calls` — tool call 結果 / telemetry
  * `agent.error.summarize_error`       — 對外可讀的錯誤摘要
  * `agent.context`                     — token budget、transcript、compact 規則
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Protocol

from agent.context import (
    LONG_TOOL_RESULT_CHARS,
    MAX_HISTORY_TOKENS,
    compact_long_tool_results,
    trim_history,
)
from agent.diagnostics import log_diagnostic
from agent.llm_client import ContextWindowExceeded, ToolCallFailed, call_llm, call_llm_stream
from agent.router import ConvState, Decision, Intent, IntentRouter
from agent.tool_dispatch import (
    ToolCall,
    ToolCallResult,
    ToolHandler,
    assistant_message,
    execute_tool_calls,
    function_tool_calls,
)
from async_lifecycle import AsyncResourceOwner
from pipeline.normalize import StreamNormalizer, ends_sentence, normalize_llm_output
from telemetry import AgentTelemetry

InputEnricher = Callable[[str], Awaitable[str]]


class ReplyGuard(Protocol):
    def check(self, spoken: list[str], sentence: str, messages: list[dict]) -> str | None: ...

    def fallback(self, reason: str) -> str: ...


_DIRECT_REPLY_TOOLS = {"respond_directly", "respond_social"}


def _find_direct_response(tool_calls: list[ToolCall], tool_results: list[ToolCallResult]) -> str | None:
    """Return the respond_directly message, but only if it's the sole call this round.

    respond_directly's content is generated before the model sees any tool
    results in this batch. If other tools were called alongside it (e.g. a
    real lookup like get_arrivals_here), that content is a guess made in
    parallel — never let it win over real data. Discard it and let the real
    tool result(s) go back to the model for a follow-up round instead.
    """
    if len(tool_calls) != 1:
        return None
    call, result = tool_calls[0], tool_results[0]
    if call.function.name not in _DIRECT_REPLY_TOOLS:
        return None
    # A handler exception or dispatch failure (bad JSON args, missing handler)
    # must never become the final reply; `is_error` is tool_dispatch's
    # structured signal for that. Fall through to a normal LLM round instead.
    if result.is_error:
        return None
    return result.message["content"]


_MAX_CONTEXT_RECOVERY_RETRIES = 1
_DEFAULT_MAX_TOOL_ROUNDS = 8
_TOOL_ROUND_LIMIT_MESSAGE = "查詢逾時，請換個方式再問一次。"
# The model occasionally returns neither text nor a tool call — seen live with
# Qwen3.5-4B under tool_choice="required" on an ASR-garbled off-topic input.
# A turn must never end silently: the kiosk user would just be left waiting.
_EMPTY_REPLY_MESSAGE = "歹勢，我沒聽清楚，麻煩再說一次。"


@dataclass(frozen=True)
class _LlmTurnResult:
    """LLM loop 的單一收斂出口；`error` 非 None 時由呼叫端記錄 metric 後重拋。

    回覆文字不在此傳遞——loop 以 ("chunk", str) 事件串流輸出，
    完整回覆恆等於所有 chunk 串接。"""

    outcome: str  # "ok" | "tool_round_limit" | "error"
    tool_rounds: int
    error: Exception | None = None


class _SentenceGate:
    """Let the reply guard judge whole sentences before any of it is spoken.

    The normalizer may cut a long sentence at 「，」 for TTS latency; speaking
    that head before the rest is judged left half-sentences hanging when the
    rest was blocked. Without a guard, pieces pass straight through.
    """

    def __init__(self, guard: ReplyGuard | None, telemetry: AgentTelemetry, messages: list[dict]) -> None:
        self.guard = guard
        self.telemetry = telemetry
        self.messages = messages
        self.spoken: list[str] = []
        self.reason: str | None = None
        self._pending = ""

    def feed(self, piece: str) -> list[str]:
        if self.guard is None:
            self.spoken.append(piece)
            return [piece]
        if self.reason:
            return []
        self._pending += piece
        return self._release() if ends_sentence(piece) else []

    def flush(self) -> list[str]:
        return self._release() if self._pending and not self.reason else []

    def fallback(self) -> str | None:
        """What to say when the guard blocked the reply before anything was spoken."""
        if self.guard is None or self.reason is None or self.spoken:
            return None
        return self.guard.fallback(self.reason)

    def _release(self) -> list[str]:
        sentence, self._pending = self._pending, ""
        reason = self.guard.check(self.spoken, sentence, self.messages)
        if reason:
            # Later sentences may lean on this one, so the rest of the round stays unsaid.
            self.reason = reason
            self.telemetry.record_reply_rejected(reason=reason, sentence=sentence)
            log_diagnostic("warn", f"回覆被擋下（{reason}）：{sentence}")
            return []
        self.spoken.append(sentence)
        return [sentence]


class AgentSession:
    """一段可持續的 agent 對話，不綁 CLI、語音或其他 I/O。"""

    def __init__(
        self,
        *,
        client: Any,
        llm_http_owner: AsyncResourceOwner[Any],
        model: str,
        system_prompt: str,
        tool_schemas: list,
        tool_handlers: Mapping[str, ToolHandler],
        input_enricher: InputEnricher | None = None,
        reply_guard: ReplyGuard | None = None,
        extra_body: dict | None = None,
        max_tool_rounds: int = _DEFAULT_MAX_TOOL_ROUNDS,
        max_history_tokens: int = MAX_HISTORY_TOKENS,
        compact_tool_result_chars: int = LONG_TOOL_RESULT_CHARS,
        telemetry: AgentTelemetry | None = None,
        router: IntentRouter | None = None,
    ) -> None:
        self.client = client
        self.llm_http_owner = llm_http_owner
        self.model = model
        self.system_prompt = system_prompt
        self.tool_schemas = tool_schemas
        self.tool_handlers = tool_handlers
        self.input_enricher = input_enricher
        self.reply_guard = reply_guard
        self.extra_body = extra_body if extra_body is not None else {}
        self.max_tool_rounds = max_tool_rounds
        self.max_history_tokens = max_history_tokens
        self.compact_tool_result_chars = compact_tool_result_chars
        self.telemetry = telemetry or AgentTelemetry()
        self.router = router or IntentRouter()
        self.messages: list[dict] = []
        self.conv_state = ConvState()

    def _request_messages(self) -> list[dict]:
        return [{"role": "system", "content": self.system_prompt}, *self.messages]

    def _trim(self) -> None:
        self.messages = trim_history(self.messages, self.max_history_tokens)

    def _drop_dangling_tool_call(self) -> None:
        """Remove a trailing assistant(tool_calls) entry with no tool results yet.

        Only the window between appending that entry and extending `messages`
        with `execute_tool_calls`'s results in `_run_llm_loop` can leave this
        half-completed shape — if that call raises, none of the entry's
        tool_call_ids have been answered. Trimming as-is would keep the entry
        (it's always in the newest, always-kept exchange) and freeze an
        orphaned tool_call_id into history. The round never completed, so
        dropping the entry outright is safe.
        """
        if self.messages and self.messages[-1].get("role") == "assistant" and self.messages[-1].get("tool_calls"):
            self.messages.pop()

    def _finish_with_assistant(self, content: str) -> str:
        self.messages.append({"role": "assistant", "content": content})
        self._trim()
        return content

    def _finish_normalized(self, content: str) -> str:
        """Normalize model output, append it as the assistant turn, trim, return it.

        Used by the respond_directly short-circuit path. Must append to history
        (not just return the string) — otherwise history ends on a `role: tool`
        message with no assistant reply, breaking the "assistant content ==
        what was actually said" invariant.
        """
        normalized = self._guarded(normalize_llm_output(content))
        self.messages.append({"role": "assistant", "content": normalized})
        self._trim()
        return normalized

    def _guarded(self, text: str) -> str:
        """Keep the admitted sentences of a whole (non-streamed) reply."""
        if self.reply_guard is None or not text:
            return text
        normalizer = StreamNormalizer()
        gate = _SentenceGate(self.reply_guard, self.telemetry, self.messages)
        for piece in [*normalizer.feed(text), *normalizer.flush()]:
            gate.feed(piece)
        gate.flush()
        return "".join(gate.spoken) or gate.fallback() or ""

    def _compact_and_trim(self, budget: int) -> None:
        self.messages = compact_long_tool_results(
            self.messages,
            max_chars=self.compact_tool_result_chars,
        )
        self.messages = trim_history(self.messages, budget)

    async def _prepare_context(self) -> None:
        self._compact_and_trim(self.max_history_tokens)

    async def _recover_context(self) -> None:
        self._compact_and_trim(max(self.max_history_tokens // 2, 1))

    def _record_canned_turn(self, user_input: str, decision: Decision) -> None:
        """Append user + canned-assistant turn and apply state update.

        Used when the router resolves a turn without an LLM call. Bypasses
        input_enricher (prefetch makes no sense if we already have a final
        answer) and tool dispatch entirely.
        """
        if decision.canned_response is None:
            raise ValueError("_record_canned_turn requires a canned_response")
        self.messages.append({"role": "user", "content": user_input})
        self.messages.append({"role": "assistant", "content": decision.canned_response})
        self._trim()
        if decision.next_state is not None:
            self.conv_state = decision.next_state

    async def respond(self, user_input: str) -> str:
        """完整回覆 = respond_stream 所有 chunk 串接（單一實作路徑，無分岔）。"""
        return "".join([chunk async for chunk in self.respond_stream(user_input)])

    async def respond_stream(self, user_input: str) -> AsyncGenerator[str, None]:
        """串流回覆：yield 可直接播報/顯示的文字片段（已 normalize、句子級）。"""
        # Router gate: canned replies and router-named tools short-circuit
        # before any LLM cost. Everything else goes to the LLM loop.
        decision = self.router.classify(user_input, self.conv_state, self.messages)

        if decision.canned_response is not None:
            with self.telemetry.start_span(
                "agent.turn",
                {
                    "agent.router.intent": decision.intent.value,
                    "agent.router.path": "canned",
                },
            ) as span:
                self._record_canned_turn(user_input, decision)
                self.telemetry.set_content(span, "agent.input.text", user_input)
                self.telemetry.set_content(span, "agent.reply.text", decision.canned_response)
                self.telemetry.record_turn(
                    path="canned",
                    intent=decision.intent.value,
                    outcome="ok",
                )
            yield decision.canned_response
            return

        if decision.tool_call is not None:
            reply = await self._router_tool_turn(user_input, decision)
            if reply is not None:
                yield reply
                return

        async with aclosing(self._llm_respond_stream(user_input, intent=decision.intent)) as stream:
            async for chunk in stream:
                yield chunk

    async def _router_tool_turn(self, user_input: str, decision: Decision) -> str | None:
        """Run the tool the router named and speak its result, without the LLM.

        History gets the same user → tool call → tool result → reply shape as
        an LLM turn, so later turns (and the router itself) can read what was
        asked. A failed tool returns None and leaves history untouched, so
        the LLM handles the turn instead.
        """
        assert decision.tool_call is not None
        name, args = decision.tool_call
        call = SimpleNamespace(
            id=f"router-{uuid.uuid4().hex[:12]}",
            type="function",
            function=SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False)),
        )
        with self.telemetry.start_span(
            "agent.turn",
            {"agent.router.intent": decision.intent.value, "agent.router.path": "router_tool"},
        ) as span:
            [result] = await execute_tool_calls([call], self.tool_handlers, self.telemetry)
            if result.is_error:
                log_diagnostic("warn", f"router 指定的工具 {name} 失敗，改交給 LLM")
                return None
            reply = normalize_llm_output(result.message["content"])
            self.messages.append({"role": "user", "content": user_input})
            self.messages.append(assistant_message(SimpleNamespace(content=""), [call]))
            self.messages.append(result.message)
            self.messages.append({"role": "assistant", "content": reply})
            self._trim()
            self.telemetry.set_content(span, "agent.input.text", user_input)
            self.telemetry.set_content(span, "agent.reply.text", reply)
            self.telemetry.record_turn(path="router_tool", intent=decision.intent.value, outcome="ok", tool_rounds=1)
        return reply

    async def _llm_respond_stream(
        self,
        user_input: str,
        *,
        intent: Intent = Intent.UNKNOWN,
    ) -> AsyncGenerator[str, None]:
        # Prefetch enrichment is best-effort: a failing enricher must not sink
        # the turn (an uncaught exception here would surface as a 500 with no
        # agent.turn metric recorded). Degrade to the raw user input instead.
        try:
            extra = await self.input_enricher(user_input) if self.input_enricher else ""
        except Exception as exc:  # noqa: BLE001 — enrichment is optional
            log_diagnostic("warn", f"input_enricher 失敗，改用原始輸入：{exc}")
            extra = ""
        enriched_content = user_input + extra
        with self.telemetry.start_span(
            "agent.turn",
            {
                "agent.llm.model": self.model,
                "agent.input.enriched": bool(extra),
                "agent.router.intent": intent.value,
                "agent.router.path": "llm",
            },
        ) as span:
            self.telemetry.set_content(span, "agent.input.text", enriched_content)
            self.telemetry.set_content(span, "agent.system_prompt", self.system_prompt)
            self.messages.append({"role": "user", "content": enriched_content})

            reply_parts: list[str] = []
            result: _LlmTurnResult | None = None
            async with aclosing(self._run_llm_loop()) as loop_events:
                async for kind, value in loop_events:
                    if kind == "chunk":
                        reply_parts.append(value)
                        yield value
                    else:
                        result = value
            # 唯一記錄點：loop 的每個出口（含錯誤）都以 _LlmTurnResult 收斂，
            # 新增出口路徑時型別上必須給 outcome，不可能漏記。
            if result is None:
                raise RuntimeError("LLM loop ended without a result event")
            self.telemetry.record_turn(
                path="llm",
                intent=intent.value,
                outcome=result.outcome,
                tool_rounds=result.tool_rounds,
            )
            if result.error is not None:
                raise result.error
            self.telemetry.set_content(span, "agent.reply.text", "".join(reply_parts))

    async def _run_llm_loop(self) -> AsyncGenerator[tuple[str, Any], None]:
        """LLM tool-call loop。以事件串流輸出：("chunk", 可播報文字片段)…
        ("result", `_LlmTurnResult`)。所有出口（含錯誤）都以 result 事件收斂，
        例外帶在 `error` 欄位由 `_llm_respond_stream` 統一記錄 metric 後重拋。

        首輪 forced tool call 不串流（強制 tool call，無可播文字）；後續 auto
        輪走 `call_llm_stream`，content delta 經 `StreamNormalizer` 逐句 yield，
        讓 TTS / SSE 在 LLM 還在生成時就開始輸出。"""
        tool_rounds = 0
        context_retries = 0
        force_required = True  # degraded to False on ToolCallFailed
        try:
            while True:
                await self._prepare_context()
                # First round: force a tool call (prevents free-text hallucinations).
                # Subsequent rounds: allow free text so the model can respond after
                # receiving tool results without being forced into respond_directly.
                force_tool = tool_rounds == 0 and force_required
                normalizer = StreamNormalizer()
                gate = _SentenceGate(self.reply_guard, self.telemetry, self.messages)
                try:
                    if force_tool:
                        response = await call_llm(
                            self.client,
                            self.model,
                            self._request_messages(),
                            self.tool_schemas or None,
                            self.extra_body,
                            self.telemetry,
                            http_owner=self.llm_http_owner,
                            operation="respond",
                            tool_choice="required",
                        )
                    else:
                        response = None
                        llm_events = call_llm_stream(
                            self.client,
                            self.model,
                            self._request_messages(),
                            self.tool_schemas or None,
                            self.extra_body,
                            self.telemetry,
                            http_owner=self.llm_http_owner,
                            operation="respond",
                            tool_choice="auto",
                        )
                        async with aclosing(llm_events):
                            async for kind, value in llm_events:
                                if kind == "delta":
                                    for piece in normalizer.feed(value):
                                        for sentence in gate.feed(piece):
                                            yield ("chunk", sentence)
                                else:
                                    response = value
                except ContextWindowExceeded:
                    # 已播出的內容不可重試——recovery 會整輪重生成、重講一次。
                    if gate.spoken or context_retries >= _MAX_CONTEXT_RECOVERY_RETRIES:
                        raise
                    await self._recover_context()
                    context_retries += 1
                    self.telemetry.record_llm_retry(
                        operation="respond",
                        error_type="context_window",
                    )
                    log_diagnostic("context", "LLM 拒收目前歷史，compact 後重試")
                    continue
                except ToolCallFailed:
                    if not force_required:
                        raise  # already fell back to auto, still failing
                    force_required = False
                    self.telemetry.record_llm_retry(
                        operation="respond",
                        error_type="tool_call_failed",
                    )
                    log_diagnostic("warn", "tool_call_failed，改用 auto 模式重試")
                    continue

                if response is None:
                    raise RuntimeError("LLM stream ended without a completion response")
                message = response.choices[0].message
                tool_calls = function_tool_calls(message)

                if tool_calls:
                    self.telemetry.trace_tool_routing(
                        [call.function.name for call in tool_calls],
                        accepted=tool_rounds < self.max_tool_rounds,
                    )

                # 上限判斷必須在 append tool_calls 前做，避免歷史留下未配對結果。
                if tool_calls and tool_rounds >= self.max_tool_rounds:
                    log_diagnostic(
                        "warn",
                        f"單輪 tool call 達到上限 {self.max_tool_rounds}，強制跳出",
                    )
                    yield ("chunk", self._finish_with_assistant(_TOOL_ROUND_LIMIT_MESSAGE))
                    yield ("result", _LlmTurnResult(outcome="tool_round_limit", tool_rounds=tool_rounds))
                    return

                # Normalize before storing in history: raw content may carry
                # <think> blocks or simplified Chinese (Qwen3 reasoning
                # output), which would waste context budget and few-shot the
                # model into imitating its own dirty output next round.
                entry = assistant_message(message, tool_calls)
                if not tool_calls and not force_tool:
                    # Streamed final round: history must equal what was spoken,
                    # so reuse the incrementally normalized pieces verbatim.
                    for piece in normalizer.flush():
                        for sentence in gate.feed(piece):
                            yield ("chunk", sentence)
                    for sentence in gate.flush():
                        yield ("chunk", sentence)
                    entry["content"] = "".join(gate.spoken)
                else:
                    entry["content"] = normalize_llm_output(entry["content"] or "")
                fallback = gate.fallback() if not tool_calls and not entry["content"] else None
                if fallback:
                    entry["content"] = fallback
                    yield ("chunk", entry["content"])
                elif not tool_calls and not entry["content"]:
                    log_diagnostic("warn", "LLM 未回傳文字也未呼叫工具，改用固定回覆")
                    entry["content"] = _EMPTY_REPLY_MESSAGE
                    yield ("chunk", entry["content"])
                elif not tool_calls and force_tool:
                    # Non-streamed round produced free text (model ignored
                    # tool_choice="required") — emit it as one chunk.
                    entry["content"] = self._guarded(entry["content"])
                    yield ("chunk", entry["content"])
                self.messages.append(entry)
                if not tool_calls:
                    self._trim()
                    yield ("result", _LlmTurnResult(outcome="ok", tool_rounds=tool_rounds))
                    return

                tool_rounds += 1
                tool_results = await execute_tool_calls(
                    tool_calls,
                    self.tool_handlers,
                    self.telemetry,
                )
                self.messages.extend(result.message for result in tool_results)

                # respond_directly short-circuits the loop: no further LLM call needed.
                direct = _find_direct_response(tool_calls, tool_results)
                if direct is not None:
                    yield ("chunk", self._finish_normalized(direct))
                    yield ("result", _LlmTurnResult(outcome="ok", tool_rounds=tool_rounds))
                    return
        except Exception as error:
            # Mirror every other exit path by trimming before yielding — must
            # happen before the "result" event, since the caller re-raises
            # `error` immediately upon receiving it.
            self._drop_dangling_tool_call()
            self._trim()
            yield (
                "result",
                _LlmTurnResult(outcome="error", tool_rounds=tool_rounds, error=error),
            )
