"""NotificationDispatcher：解析 → 去重 → 映射 → 推送。

收到 Notify 后：
    raw → NotificationParser → NotifyEvent
        → SeenStore 去重
            → NotificationMapper → OneBot Event
                → OneBotWebSocket.send_event（成功才记录 seen）

注意：OneBot 组件延迟导入，避免 notify ↔ onebot 包级循环导入。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, TYPE_CHECKING

from .models import NotifyEvent
from .parser import NotificationParser
from .store import SeenStore

if TYPE_CHECKING:
    from ..onebot.mapper import NotificationMapper
    from ..onebot.websocket import OneBotWebSocket

logger = logging.getLogger(__name__)


class NotificationDispatcher:
    def __init__(
        self,
        parser: NotificationParser,
        mapper: NotificationMapper,
        websocket: OneBotWebSocket,
        store: SeenStore,
        dry_run: bool = False,
        my_user_id: int = 0,
        on_event: Callable[[NotifyEvent], None] | None = None,
    ) -> None:
        self._parser = parser
        self._mapper = mapper
        self._websocket = websocket
        self._store = store
        self._dry_run = dry_run
        self._my_user_id = my_user_id
        self._on_event = on_event

    async def dispatch(
        self,
        raw: Any,
        kind: str = "notify",
        peer_name: str = "",
    ) -> bool:
        """处理一条原始数据；返回是否成功发送了新的 OneBot 事件。

        kind: notify = /v1/notify/get 条目, message = 私信会话 last_msg
        """
        if kind == "message":
            event = self._parser.parse_message_item(raw, my_user_id=self._my_user_id)
        else:
            event = self._parser.parse_notify_item(raw)
        if event is None:
            return False
        if self._store.contains(event.event_id):
            logger.debug("已处理过，跳过: %s", event.event_id)
            return False
        if self._on_event:
            self._on_event(event)
        onebot = self._mapper.map(event)
        if self._dry_run:
            logger.info("[dry-run] %s → %s", event.event_type, onebot.model_dump_json())
            self._store.add(event.event_id)
            return True
        if await self._websocket.send_event(onebot):
            self._store.add(event.event_id)
            logger.info(
                "已推送 %s 事件（%s → user_id=%s）",
                event.event_type,
                event.event_id,
                event.sender_user_id,
            )
            return True
        logger.warning("OneBot 推送失败，下轮重试: %s", event.event_id)
        return False

    def prime_item(self, raw: Any, kind: str = "notify", peer_name: str = "") -> bool:
        """初始化去重存储：解析并记录事件 ID，但不推送（用于跳过历史存量）。

        返回是否为新记录。
        """
        if kind == "message":
            event = self._parser.parse_message_item(raw, my_user_id=self._my_user_id)
        else:
            event = self._parser.parse_notify_item(raw)
        if event is None:
            return False
        return self._store.add(event.event_id)

    @property
    def primed(self) -> bool:
        """去重存储是否已完成首次初始化。"""
        return self._store.is_primed

    def mark_primed(self) -> None:
        self._store.mark_primed()

    def handle(self, event: NotifyEvent) -> bool:
        """同步入口（调试/测试用）：仅当已处理过返回 True，不推送。"""
        return self._store.contains(event.event_id)
