import asyncio

from agent.tools import TOOL_HANDLERS, TOOL_SCHEMAS


def test_route_planner_is_not_exposed_as_text_agent_tool():
    tool_names = {schema["function"]["name"] for schema in TOOL_SCHEMAS}

    assert "plan_route" not in tool_names
    assert "plan_route" not in TOOL_HANDLERS


def _schema(name):
    return next(schema["function"] for schema in TOOL_SCHEMAS if schema["function"]["name"] == name)


def test_social_tool_takes_only_the_intent():
    # The model would otherwise write a message the system throws away, and wait for it.
    params = _schema("respond_social")["parameters"]

    assert list(params["properties"]) == ["intent"]
    assert params["required"] == ["intent"]
    assert "intent" not in _schema("respond_directly")["parameters"]["properties"]


def test_social_tool_speaks_a_sentence_from_the_pool():
    from tools.intent_rules import DIRECT_RESPONSE_POOL

    reply = asyncio.run(TOOL_HANDLERS["respond_social"](intent="thanks"))

    assert reply in DIRECT_RESPONSE_POOL["thanks"]
