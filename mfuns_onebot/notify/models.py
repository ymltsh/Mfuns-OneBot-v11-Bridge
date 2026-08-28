"""Mfuns 通知数据模型（以 /v1/notify/* 与 /v1/message/list 实测结构为准）。

实测结构（2026-08-27，真实 API 抓包确认）：

/v1/notify/get 条目:
    id / user_id(收件人) / sender_user_id(触发者) / content_id(资源 ID) /
    content_type(0 文章, 1 视频, 4 动态) / notify_type(1 赞, 2 评论, 3 提及) /
    notify_params {text, count, comment_id, reply_text, comment_is_reply, type} /
    status / created_at / updated_at / user {id, name, avatar, ...}

/v1/message/list 会话:
    user {id, name, avatar, ...} / last_msg {data {type, message(Quill), time},
    uid(发送者), msg_id(稳定消息 ID)} / no_read
    注：无公开聊天记录接口，只能轮询各会话 last_msg。

未知字段一律放行（extra="allow"）。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class NotifyParams(BaseModel):
    """/v1/notify/get 条目中的 notify_params。"""

    model_config = ConfigDict(extra="allow")

    text: str | None = None            # 通知内容（赞/评论/提及均有）
    count: int | None = None           # 赞：连赞数量
    comment_id: int | None = None      # 评论：本条新评论 ID
    reply_text: str | None = None      # 回复：被回复的评论内容
    comment_is_reply: bool | None = None  # 评论是否为回复
    reply_id: int | None = None        # 预留：被回复评论 ID（当前 API 未提供）
    at_user_ids: list[int] | None = None  # 预留：被 @ 用户列表（当前 API 未提供）
    type: str | None = None            # 提及：类型描述（如"评论回复@"）


class Peer(BaseModel):
    """用户信息（通知发送者 / 会话对方）。"""

    model_config = ConfigDict(extra="allow")

    id: int
    name: str = ""
    avatar: str | None = None


class Notification(BaseModel):
    """/v1/notify/get 条目（赞/评论/提及通知）。"""

    model_config = ConfigDict(extra="allow")

    id: int | None = None
    user_id: int | None = None         # 收件人
    sender_user_id: int | None = None  # 触发者
    content_id: int | None = None      # 资源 ID（帖子/视频/动态）
    content_type: int | None = None    # 0 文章, 1 视频, 4 动态
    notify_type: int = 0               # 1 赞, 2 评论, 3 提及
    notify_params: NotifyParams = Field(default_factory=NotifyParams)
    status: int | None = None
    created_at: int | None = None      # 秒级时间戳
    updated_at: int | None = None
    user: Peer | None = None           # 发送者信息


class MessageData(BaseModel):
    """私信消息内容（message 为 Quill JSON 字符串 / 表情代码，time 秒级）。"""

    model_config = ConfigDict(extra="allow")

    type: int | None = None            # 0 文本, 2 表情等
    message: str = ""
    time: int | None = None


class MessageRecord(BaseModel):
    """会话 last_msg（私信最新一条消息）。"""

    model_config = ConfigDict(extra="allow")

    uid: int | None = None             # 发送者用户 ID
    data: MessageData = Field(default_factory=MessageData)
    msg_id: str = ""                   # 稳定消息 ID（如 "1787666906211-0"）


class Conversation(BaseModel):
    """/v1/message/list 会话条目。"""

    model_config = ConfigDict(extra="allow")

    user: Peer | None = None
    last_msg: MessageRecord | None = None
    no_read: int = 0


# ---- 统一内部事件模型 ----

ContentPartType = Literal["text", "image"]


class ContentPart(BaseModel):
    """有序内容片段（保留文本与图片的相对顺序）。"""

    type: ContentPartType
    text: str = ""
    url: str = ""


NotifyEventType = Literal["private_message", "comment", "mention", "like"]


class NotifyEvent(BaseModel):
    """不同 Notify 类型统一后的内部事件，供 NotificationMapper 映射。"""

    event_id: str                      # 稳定去重键
    event_type: NotifyEventType        # 私信 / 评论 / 提及 / 点赞
    timestamp: int = 0                 # 秒级时间戳
    sender_user_id: int
    sender_name: str = ""
    message_id: str = ""               # 评论 ID / 私信 msg_id / 通知 id
    content: str = ""                  # 纯文本（raw_message 用）
    content_parts: list[ContentPart] = Field(default_factory=list)
    mentions: list[int] = Field(default_factory=list)
    reply_comment_id: int | None = None    # 被回复的评论 ID（reply 段用）
    comment_id: int | None = None          # 本条评论 ID（消息 ID 用）
    resource_type: str | None = None       # article / video / feed
    resource_id: int | None = None         # 帖子/视频/动态 ID（OneBot group_id 用）
    raw: dict[str, Any] = Field(default_factory=dict)
