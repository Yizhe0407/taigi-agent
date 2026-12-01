import pytest

from tools.intent_rules import DIRECT_RESPONSE_POOL
from tools.reply_guard import UNSURE_REPLY, ReplyGuard

check_reply = ReplyGuard().check

ARRIVALS = "往高鐵雲林站：約十二分鐘後到這站\n201 往斗六：預計 09:58 抵達斗六，車程約 23 分鐘"
RESCUE = "最接近的是「201」，確認句要問「你是要問201嗎？」。201的狀態：\n未發車"


def context(tool_text, user="201幾分鐘到"):
    return [
        {"role": "user", "content": user},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "get_arrivals_here", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": tool_text},
    ]


@pytest.mark.parametrize(
    "piece",
    [
        "搭201約十二分鐘後就到這站。",
        "約12分鐘後到喔。",
        "預計09:58到斗六，車程大約二十三分鐘。",
        "預計9點58分到斗六。",
        "預計九點五十八分到斗六。",
        "車快到了，動作快一點喔。",
        "即將到站囉，準備一下。",
        "今天的班次都已經走了喔。",
        "我也沒辦法呢。",
    ],
)
def test_grounded_statements_pass(piece):
    assert check_reply([], piece, context(ARRIVALS)) is None


@pytest.mark.parametrize(
    ("piece", "reason"),
    [
        ("約五分鐘後到這站。", "unknown_time"),
        ("預計10:15會到。", "unknown_time"),
        ("搭7121也可以喔。", "unknown_number"),
        ("斗六火車站有這麼多路線停靠，要去哪一站呢？", "question"),
        ("你要去哪裡？", "question"),
        ("你要搭201嗎。", "question"),
        ("有什麼需要幫忙的嗎", "question"),
    ],
)
def test_ungrounded_or_question_rejected(piece, reason):
    assert check_reply([], piece, context(ARRIVALS)) == reason


def test_rescue_confirmation_is_the_only_allowed_question():
    assert check_reply([], "你是要問201嗎？", context(RESCUE, user="二零幾")) is None
    assert check_reply([], "你是要問701嗎？", context(RESCUE, user="二零幾")) == "question"


def test_route_the_model_queried_counts_as_grounded():
    messages = [
        {"role": "user", "content": "二零幾路什麼時候來"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "get_arrivals_here", "arguments": '{"route": "201"}'}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "往雲林科技大學：末班駛離"},
    ]
    assert check_reply([], "201的末班已經走了喔。", messages) is None
    assert check_reply([], "202的末班已經走了喔。", messages) == "unknown_number"


def test_numbers_the_user_said_may_be_echoed():
    assert check_reply([], "這邊沒有7126可以搭喔。", context("查無路線", user="7126會來嗎")) is None


@pytest.mark.parametrize("name", ["respond_directly", "respond_social"])
def test_direct_reply_tools_cannot_vouch_for_their_own_message(name):
    messages = [
        {"role": "user", "content": "今天好熱"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "d1", "type": "function", "function": {"name": name, "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "d1", "content": "下一班約五分鐘後到。"},
    ]
    assert check_reply([], "下一班約五分鐘後到。", messages) == "unknown_time"


def test_third_sentence_is_too_long():
    spoken = ["搭201約十二分鐘後就到這站。", "準備一下喔。"]
    assert check_reply(spoken, "路上小心。", context(ARRIVALS)) == "too_long"


def test_blocked_question_falls_back_to_asking_again():
    guard = ReplyGuard()
    assert guard.fallback("question") in DIRECT_RESPONSE_POOL["unclear"]
    assert guard.fallback("unknown_time") == UNSURE_REPLY


def test_a_clock_said_as_hours_and_minutes_matches_the_tool_time():
    tool = "7127 往竹山：未發車（預計 17:50）"
    assert check_reply([], "搭7127的話，約17點50分到這站。", context(tool, user="我想要去清水溪")) is None
    assert check_reply([], "搭7127的話，約17點55分到這站。", context(tool, user="我想要去清水溪")) == "unknown_time"
