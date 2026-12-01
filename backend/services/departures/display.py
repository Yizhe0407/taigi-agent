"""What the kiosk screen should show next to a spoken bus answer.

Tool handlers must return ``str`` (that string is all the LLM sees), so the
structured part of an answer travels beside it: a renderer that knows which
bus it is answering about calls ``publish`` and the entry point that runs the
turn (voice pipeline, chat SSE) reads it from ``collect_display``.  The screen
then shows exactly the buses the tool chose, never a guess parsed from the
reply text.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any, Literal

Kind = Literal["arrivals", "route", "highlight"]

# A card answers "which bus"; a highlight only points at rows already on screen.
_RANK: dict[Kind, int] = {"arrivals": 2, "route": 1, "highlight": 0}


@dataclass(frozen=True)
class Card:
    route: str
    go_back: int
    destination: str | None = None


@dataclass(frozen=True)
class Display:
    kind: Kind
    cards: tuple[Card, ...] = ()
    routes: tuple[str, ...] = ()
    append: bool = False
    rescued: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "cards": [{"route": c.route, "goBack": c.go_back, "destination": c.destination} for c in self.cards],
            "routes": list(self.routes),
            "append": self.append,
            "rescued": self.rescued,
        }


class DisplaySink:
    def __init__(self) -> None:
        self.display: Display | None = None


_sink: ContextVar[DisplaySink | None] = ContextVar("display_sink", default=None)


@contextmanager
def collect_display() -> Iterator[DisplaySink]:
    """Collect what this turn's tools publish.

    The sink is a shared object, not a value in the ContextVar, because tools
    run in ``asyncio.gather`` children: their ContextVar writes never reach
    the parent, but a mutation of the object they inherited does.
    """
    sink = DisplaySink()
    with bind_display(sink):
        yield sink


@contextmanager
def bind_display(sink: DisplaySink) -> Iterator[None]:
    """Route publishes to ``sink`` for a span that never crosses a ``yield``.

    An async generator that keeps a ContextVar set across its yields may be
    closed from another context, where the reset fails; such callers bind the
    sink around each pull of the stream instead.
    """
    token = _sink.set(sink)
    try:
        yield
    finally:
        _sink.reset(token)


def publish(display: Display) -> None:
    sink = _sink.get()
    if sink is not None:
        sink.display = _merge(sink.display, display)


def withdraw() -> None:
    """Show nothing for this turn: the reply refused to talk about what the tools found."""
    sink = _sink.get()
    if sink is not None:
        sink.display = None


def _merge(current: Display | None, new: Display) -> Display:
    """Several lookups in one turn (parallel calls, extra rounds) share one screen."""
    if current is None or _RANK[new.kind] > _RANK[current.kind]:
        return new
    if _RANK[new.kind] < _RANK[current.kind]:
        return current
    return replace(
        current,
        cards=tuple(dict.fromkeys(current.cards + new.cards)),
        routes=tuple(dict.fromkeys(current.routes + new.routes)),
        append=current.append and new.append,
        rescued=current.rescued or new.rescued,
    )
