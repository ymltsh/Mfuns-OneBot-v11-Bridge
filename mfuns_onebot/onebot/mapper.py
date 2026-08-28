"""NotificationMapper：Mfuns NotifyEvent → OneBot v11 Event（纯数据转换层）。

映射规则：
- 私信        → message_type=private, sub_type=friend
- 评论/回复   → message_type=group, group_id=帖子/视频/动态 ID, message_id=评论 ID
- @提及       → message_type=group（同评论，含 at 段与回复上下文）
- 点赞        → notice（notice_type=notify, sub_type=poke），最接近"他人互动"的标准通知
"""

from __future__ import annotations

import time

from ..notify.models import NotifyEvent
from .message import MessageMapper
from .models import MessageEvent, NoticeEvent, OneBotEvent, Sender


class NotificationMapper:
    def __init__(self, self_id: int, message_mapper: MessageMapper | None = None) -> None:
        self.self_id = self_id
        self._msg = message_mapper or MessageMapper()

    def map(self, event: NotifyEvent) -> OneBotEvent:
        """按事件类型分发映射。"""
        if event.event_type == "private_message":
            return self.map_private_message(event)
        if event.event_type == "comment":
            return self.map_comment(event)
        if event.event_type == "mention":
            return self.map_mention(event)
        if event.event_type == "like":
            return self.map_like(event)
        raise ValueError(f"未知事件类型: {event.event_type}")

    def _time(self, event: NotifyEvent) -> int:
        return int(event.timestamp or time.time())

    def _nickname(self, event: NotifyEvent) -> str:
        return event.sender_name or f"用户{event.sender_user_id}"

    def _sender(self, event: NotifyEvent) -> Sender:
        return Sender(user_id=event.sender_user_id, nickname=self._nickname(event))

    def _group_id(self, event: NotifyEvent) -> int:
        """帖子/评论区 → OneBot group_id（无资源 ID 时用消息 ID 兜底保持稳定）。"""
        if event.resource_id is not None:
            return event.resource_id
        try:
            return int(event.message_id)
        except ValueError:
            return abs(hash(event.message_id))

    def map_private_message(self, event: NotifyEvent) -> MessageEvent:
        return MessageEvent(
            time=self._time(event),
            self_id=self.self_id,
            post_type="message",
            message_type="private",
            sub_type="friend",
            message_id=int(event.message_id),
            user_id=event.sender_user_id,
            message=self._msg.to_segments(event.content_parts, mentions=event.mentions, content=event.content),
            raw_message=self._msg.to_raw_message(event.content_parts, mentions=event.mentions, content=event.content),
            sender=self._sender(event),
        )

    def map_comment(self, event: NotifyEvent) -> MessageEvent:
        return MessageEvent(
            time=self._time(event),
            self_id=self.self_id,
            post_type="message",
            message_type="group",
            sub_type="normal",
            message_id=int(event.message_id),
            user_id=event.sender_user_id,
            group_id=self._group_id(event),
            message=self._msg.to_segments(
                event.content_parts,
                mentions=event.mentions,
                reply_comment_id=event.reply_comment_id,
                content=event.content,
            ),
            raw_message=self._msg.to_raw_message(event.content_parts, mentions=event.mentions, content=event.content),
            sender=self._sender(event),
        )

    def map_mention(self, event: NotifyEvent) -> MessageEvent:
        return MessageEvent(
            time=self._time(event),
            self_id=self.self_id,
            post_type="message",
            message_type="group",
            sub_type="normal",
            message_id=int(event.message_id),
            user_id=event.sender_user_id,
            group_id=self._group_id(event),
            message=self._msg.to_segments(
                event.content_parts,
                mentions=event.mentions,
                reply_comment_id=event.reply_comment_id,
                content=event.content,
            ),
            raw_message=self._msg.to_raw_message(event.content_parts, mentions=event.mentions, content=event.content),
            sender=self._sender(event),
        )

    def map_like(self, event: NotifyEvent) -> NoticeEvent:
        """点赞 → notice 事件（他人对我的内容点赞 ≈ 戳一戳通知）。"""
        target = event.resource_id or event.comment_id
        return NoticeEvent(
            time=self._time(event),
            self_id=self.self_id,
            post_type="notice",
            notice_type="notify",
            sub_type="poke",
            user_id=event.sender_user_id,
            group_id=event.resource_id,
            target_id=target,
        )
