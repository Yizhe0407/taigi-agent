from typing import Any

from tools.intent_rules import DIRECT_RESPONSE_POOL, FOLLOW_UP_TOOL, pick_direct_response
from tools.kiosk_bus import (
    check_stop_on_route,
    get_arrivals_here,
    get_arrivals_to_destination,
    get_other_arrivals,
    get_route_stops,
    get_routes_at_stop,
    get_routes_at_stop_here,
    get_stop_arrival_statuses_here,
)


async def respond_directly(message: str) -> str:
    return message


async def respond_social(intent: str) -> str:
    return pick_direct_response(intent, DIRECT_RESPONSE_POOL["off_topic"][0])


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "respond_directly",
            "description": (
                "把你寫好的話直接回給使用者，只用在重講上一句答覆。"
                "公車相關查詢（到站時間、目的地路線等）必須先呼叫對應的公車工具，不得直接用此工具回答。"
                "非公車情境改用 respond_social。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "要回給使用者的文字。"},
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "respond_social",
            "description": "非公車情境（閒聊、聽不懂、抱怨、道謝）只選類別，系統會挑合適的說法。",
            "parameters": {
                "type": "object",
                "properties": {
                    "intent": {
                        "type": "string",
                        "enum": list(DIRECT_RESPONSE_POOL),
                        "description": "off_topic=非公車閒聊、unclear=聽不懂需再說、complaint=抱怨質疑、thanks=道謝或表示不用了。",
                    },
                },
                "required": ["intent"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_arrivals_here",
            "description": "查詢指定路線下一班抵達本站的即時到站時間。必須提供路線號碼。",
            "parameters": {
                "type": "object",
                "properties": {
                    "route": {
                        "type": "string",
                        "description": "路線號碼字串，例如 '201'、'7126'、'7720'。只填號碼，不加「路」字。",
                    },
                },
                "required": ["route"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_stop_arrival_statuses_here",
            "description": "查詢本站所有路線目前是否還有班次（含末班、尚未到站、已過末班）。適用於「還有車嗎」「末班走了沒」「現在幾路在跑」等查詢。",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_arrivals_to_destination",
            "description": (
                "查詢本站哪些路線能到達目的地，並列出各路線下一班到站時間，依到站時間排序。"
                "使用者問「想去X」「有車去X嗎」「哪台比較快到X」時使用此工具；"
                "結果含時間，不需再呼叫 get_arrivals_here。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "destination": {
                        "type": "string",
                        "description": "目的地名稱，例如 '斗六火車站'、'北港朝天宮'。",
                    },
                },
                "required": ["destination"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_stop_on_route",
            "description": "查詢某路線是否停靠指定站牌。回傳例如「有，201 往高鐵雲林站有停斗六火車站。」或「沒有，201 不停斗六火車站。」",
            "parameters": {
                "type": "object",
                "properties": {
                    "route": {
                        "type": "string",
                        "description": "路線號碼，例如 '201'、'Y01'。",
                    },
                    "stop_name": {
                        "type": "string",
                        "description": "要查詢的站牌或地點名稱，例如 '斗六火車站'。",
                    },
                },
                "required": ["route", "stop_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_routes_at_stop_here",
            "description": "查詢本站有哪些公車路線停靠，回傳路線清單。",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_routes_at_stop",
            "description": "查詢指定站牌有哪些公車路線停靠，回傳路線清單。用於查詢非本站的其他站牌。",
            "parameters": {
                "type": "object",
                "properties": {
                    "stop_name": {
                        "type": "string",
                        "description": "站牌名稱，例如 '斗六火車站'、'北港朝天宮'。",
                    },
                },
                "required": ["stop_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_route_stops",
            "description": "查詢本站有停靠的某路線去程與回程所有站牌名稱（完整清單）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "route": {
                        "type": "string",
                        "description": "路線號碼字串，例如 '7126'、'201'。只填號碼，不加「路」字。",
                    },
                },
                "required": ["route"],
            },
        },
    },
]

TOOL_HANDLERS: dict = {
    "respond_directly": respond_directly,
    "respond_social": respond_social,
    "get_arrivals_here": get_arrivals_here,
    "get_arrivals_to_destination": get_arrivals_to_destination,
    "get_stop_arrival_statuses_here": get_stop_arrival_statuses_here,
    "get_route_stops": get_route_stops,
    "get_routes_at_stop": get_routes_at_stop,
    "get_routes_at_stop_here": get_routes_at_stop_here,
    "check_stop_on_route": check_stop_on_route,
    # No schema: only the router calls it, so the model can't pick it by imitation.
    FOLLOW_UP_TOOL: get_other_arrivals,
}
