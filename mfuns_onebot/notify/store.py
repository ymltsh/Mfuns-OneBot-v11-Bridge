"""事件去重存储（JSON 文件持久化，风格与 Mfuns MCP 的状态落盘一致）。

保存已成功发送的事件 ID，使 Bridge 重启后不会重复推送已处理过的 Notify。
容量有上限（max_seen），超出后丢弃最旧记录。

文件结构: {"primed": true, "seen": ["notify:10001", "msg:38461:xxx", ...]}
primed 标记表示去重存储已完成首次初始化（历史通知已记录但不推送）。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class SeenStore:
    """已处理事件 ID 集合（线程/事件循环安全：单任务轮询访问）。"""

    def __init__(self, path: str | Path = "logs/seen_notifications.json", max_seen: int = 10000) -> None:
        self.path = Path(path)
        self.max_seen = max_seen
        self._seen: list[str] = []
        self._primed = False
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._primed = bool(data.get("primed"))
                items = data.get("seen")
            else:
                items = data
            if isinstance(items, list):
                self._seen = [str(i) for i in items]
        except (OSError, ValueError):
            self._seen = []
        logger.debug("SeenStore 加载 %d 条已处理事件（primed=%s）: %s",
                     len(self._seen), self._primed, self.path)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {"primed": self._primed, "seen": self._seen[-self.max_seen :]},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError:
            logger.warning("SeenStore 写入失败: %s", self.path)

    @property
    def is_primed(self) -> bool:
        """是否已完成首次初始化（历史通知已记录）。"""
        return self._primed

    def mark_primed(self) -> None:
        """标记初始化完成并持久化。"""
        self._primed = True
        self._save()

    def contains(self, event_id: str) -> bool:
        return event_id in self._seen

    def add(self, event_id: str) -> bool:
        """记录事件 ID；已存在返回 False，新记录返回 True。"""
        if event_id in self._seen:
            return False
        self._seen.append(event_id)
        if len(self._seen) > self.max_seen:
            self._seen = self._seen[-self.max_seen :]
        self._save()
        return True

    @property
    def size(self) -> int:
        return len(self._seen)
