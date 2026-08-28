"""桥接配置读写（JSON，风格与 Mfuns MCP 一致）。

config.json 结构:
    {
      "base_url": "https://api.mfuns.net",
      "account": {
        "account": "手机号/用户名",
        "password": "密码",
        "token": "登录 token（可选，留空自动登录）",
        "user_id": 38461,
        "user_name": "Sincerely"
      },
      "onebot": {
        "url": "ws://127.0.0.1:6199/ws",
        "access_token": "",
        "self_id": 10001,
        "reconnect_interval": 5000,
        "reconnect_max_interval": 60000
      },
      "poll": {
        "interval": 5.0,
        "page_size": 20
      },
      "dedup": {
        "seen_file": "logs/seen_notifications.json",
        "max_seen": 10000
      },
      "log_level": "INFO"
    }

支持环境变量 MFUNS_ONEOT_CONFIG 指定配置文件路径。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "https://api.mfuns.net"

DEFAULT_ACCOUNT = {
    "account": "",
    "password": "",
    "token": "",
    "user_id": None,
    "user_name": "",
}

DEFAULT_ONEOT = {
    "url": "ws://127.0.0.1:6199/ws",
    "access_token": "",
    "self_id": 10001,
    "reconnect_interval": 5000,      # 毫秒
    "reconnect_max_interval": 60000, # 毫秒
}

DEFAULT_POLL = {
    "interval": 5.0,   # 秒
    "page_size": 20,
}

DEFAULT_DEDUP = {
    "seen_file": "logs/seen_notifications.json",
    "max_seen": 10000,
    "prime_on_start": True,   # 启动时初始化去重存储：只记录存量，之后仅推送新增
}

DEFAULT_CONFIG: dict[str, Any] = {
    "base_url": DEFAULT_BASE_URL,
    "account": dict(DEFAULT_ACCOUNT),
    "onebot": dict(DEFAULT_ONEOT),
    "poll": dict(DEFAULT_POLL),
    "dedup": dict(DEFAULT_DEDUP),
    "log_level": "INFO",
}

_CONFIG_PATH = Path(
    os.environ.get("MFUNS_ONEOT_CONFIG", Path(__file__).resolve().parent.parent / "config.json")
)


def _deep_default(target: dict, template: dict) -> dict:
    """逐键补齐默认值（嵌套 dict 递归，保留用户已配置项）。"""
    for k, v in template.items():
        if k not in target:
            target[k] = v
        elif isinstance(v, dict) and isinstance(target[k], dict):
            _deep_default(target[k], v)
    return target


def _load() -> dict:
    try:
        data = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, json.JSONDecodeError):
        data = {}
    return _deep_default(data, DEFAULT_CONFIG)


def _save(data: dict) -> None:
    try:
        _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CONFIG_PATH.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def get_config_path() -> Path:
    return _CONFIG_PATH


def set_config_path(path: str | Path | None) -> None:
    """测试用：重设配置文件路径。"""
    global _CONFIG_PATH
    _CONFIG_PATH = Path(path) if path else Path(
        os.environ.get("MFUNS_ONEOT_CONFIG", Path(__file__).resolve().parent.parent / "config.json")
    )


def get_base_url() -> str:
    return _load().get("base_url") or DEFAULT_BASE_URL


def get_account() -> dict:
    acc = dict(DEFAULT_ACCOUNT)
    acc.update({k: v for k, v in (_load().get("account") or {}).items() if v is not None})
    return acc


def get_onebot() -> dict:
    ob = dict(DEFAULT_ONEOT)
    ob.update({k: v for k, v in (_load().get("onebot") or {}).items() if v is not None})
    return ob


def get_poll() -> dict:
    p = dict(DEFAULT_POLL)
    p.update({k: v for k, v in (_load().get("poll") or {}).items() if v is not None})
    return p


def get_dedup() -> dict:
    d = dict(DEFAULT_DEDUP)
    d.update({k: v for k, v in (_load().get("dedup") or {}).items() if v is not None})
    return d


def get_log_level() -> str:
    return str(_load().get("log_level") or "INFO")


def save_token(token: str, user_id: int | None = None, user_name: str = "") -> None:
    """登录成功后回写 token 与用户信息（不覆盖其他字段）。"""
    data = _load()
    acc = data.setdefault("account", dict(DEFAULT_ACCOUNT))
    if token:
        acc["token"] = token
    if user_id is not None:
        acc["user_id"] = user_id
    if user_name:
        acc["user_name"] = user_name
    _save(data)
