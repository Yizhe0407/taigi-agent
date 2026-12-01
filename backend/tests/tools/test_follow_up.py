import json

import pytest

from agent.router import ConvState, Intent, IntentRouter
from tools.intent_rules import FOLLOW_UP_RE, follow_up_args


def asked(name, args, reply, call_id="c1"):
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}],
        },
        {"role": "tool", "tool_call_id": call_id, "content": "..."},
        {"role": "assistant", "content": reply},
    ]


@pytest.mark.parametrize("text", ["還有別台嗎", "還有其他車嗎", "有沒有別的公車", "另外一班呢", "還有嗎", "其他路線呢"])
def test_follow_up_phrases_match(text):
    assert FOLLOW_UP_RE.search(text)


@pytest.mark.parametrize("text", ["還有車嗎", "201幾分鐘到", "我要去西螺", "下一班幾點"])
def test_new_questions_do_not_match(text):
    assert not FOLLOW_UP_RE.search(text)


def test_route_query_excludes_the_route_asked():
    messages = asked("get_arrivals_here", {"route": "201"}, "201往雲林科技大學約五分鐘後到這站。")
    assert follow_up_args(messages) == {"destination": None, "said": ["201"]}


def test_destination_query_keeps_destination_and_buses_told():
    messages = asked("get_arrivals_to_destination", {"destination": "西螺"}, "最快的是7132，約101分鐘後到這站，預計10:20抵達。")
    # 101 and 10:20 are times, not routes.
    assert follow_up_args(messages) == {"destination": "西螺", "said": ["7132"]}


def test_chained_follow_ups_accumulate():
    messages = asked("get_arrivals_to_destination", {"destination": "西螺"}, "最快的是7132。")
    messages += asked("get_other_arrivals", {"destination": "西螺", "said": ["7132"]}, "還有一班是7000D，約八十九分鐘後到這站。", "c2")
    assert follow_up_args(messages) == {"destination": "西螺", "said": ["7132", "7000D"]}


def test_social_turns_in_between_are_skipped():
    messages = asked("get_arrivals_here", {"route": "201"}, "201約五分鐘後到這站。")
    messages += asked("respond_directly", {"message": "不會啦", "intent": "thanks"}, "不會啦，路上小心喔。", "c2")
    assert follow_up_args(messages) == {"destination": None, "said": ["201"]}


def test_no_follow_up_after_a_non_arrival_query():
    messages = asked("get_arrivals_here", {"route": "201"}, "201約五分鐘後到這站。")
    messages += asked("check_stop_on_route", {"route": "201", "stop_name": "斗六"}, "有，201有停斗六。", "c2")
    assert follow_up_args(messages) is None


def test_router_names_the_follow_up_tool_only_after_a_query():
    router = IntentRouter()
    messages = asked("get_arrivals_here", {"route": "201"}, "201約五分鐘後到這站。")

    decision = router.classify("還有別台嗎", ConvState(), messages)
    assert decision.intent == Intent.FOLLOW_UP
    assert decision.tool_call == ("get_other_arrivals", {"destination": None, "said": ["201"]})

    new_place = router.classify("有沒有別條路線會到虎尾", ConvState(), messages)
    assert new_place.intent == Intent.UNKNOWN

    fresh = router.classify("還有別台嗎", ConvState(), [])
    assert fresh.intent == Intent.UNKNOWN and fresh.fallback_to_llm


def test_social_tool_turns_in_between_are_skipped():
    messages = asked("get_arrivals_here", {"route": "201"}, "201約五分鐘後到這站。")
    messages += asked("respond_social", {"intent": "thanks"}, "不會啦，路上小心喔。", "c2")
    assert follow_up_args(messages) == {"destination": None, "said": ["201"]}
