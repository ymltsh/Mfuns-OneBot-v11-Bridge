"""OneBot v11 Event / Segment 数据模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class MessageSegment(BaseModel):
    """OneBot v11 消息段：{"type": "text", "data": {"text": "..."}}。"""

    model_config = ConfigDict(extra="allow")

    type: str
    data: dict[str, Any] = {}


class Sender(BaseModel):
    """OneBot v11 发送者信息。"""

    model_config = ConfigDict(extra="allow")

    user_id: int
    nickname: str = ""
    card: str = ""
    role: str = ""


class OneBotEvent(BaseModel):
    """OneBot v11 事件基类。"""

    model_config = ConfigDict(extra="allow")

    time: int
    self_id: int
    post_type: str


class MessageEvent(OneBotEvent):
    """OneBot v11 消息事件（post_type = message）。"""

    post_type: Literal["message"] = "message"
    message_type: Literal["private", "group"]
    sub_type: str = "normal"
    message_id: int
    user_id: int
    message: list[MessageSegment] | str
    raw_message: str
    sender: Sender
    group_id: int | None = None
    font: int = 0


class NoticeEvent(OneBotEvent):
    """OneBot v11 通知事件（post_type = notice）。"""

    post_type: Literal["notice"] = "notice"
    notice_type: str
    sub_type: str = ""
    user_id: int
    group_id: int | None = None
    target_id: int | None = None


def event_to_json(event: OneBotEvent) -> str:
    """事件 → OneBot v11 JSON 报文（消息段保持数组形式）。"""
    return event.model_dump_json(exclude_none=True)
