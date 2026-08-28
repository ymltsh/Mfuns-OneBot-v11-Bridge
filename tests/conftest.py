"""共享测试夹具：Mfuns Notify 数据结构（2026-08-27 真实 API 抓包确认）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mfuns_onebot import config


@pytest.fixture
def tmp_config(tmp_path, monkeypatch):
    """隔离的配置文件：写一份带 token 的最小配置并切换全局配置路径。"""
    cfg = {
        "base_url": "https://api.mfuns.net",
        "account": {
            "account": "testuser",
            "password": "",
            "token": "test-token",
            "user_id": 17627,
            "user_name": "Bridge",
        },
        "onebot": {
            "url": "ws://127.0.0.1:6199/ws",
            "access_token": "",
            "self_id": 10001,
            "reconnect_interval": 500,
            "reconnect_max_interval": 1000,
        },
        "poll": {"interval": 0.5, "page_size": 20},
        "dedup": {"seen_file": str(tmp_path / "seen.json"), "max_seen": 100},
        "log_level": "INFO",
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    config.set_config_path(path)
    yield path
    config.set_config_path(None)


@pytest.fixture
def comment_notify() -> dict:
    """收到的评论通知（notify/get type=2 真实结构）。"""
    return {
        "id": 2299098,
        "user_id": 17627,
        "sender_user_id": 32278,
        "content_id": 122777,
        "content_type": 0,
        "notify_type": 2,
        "notify_params": {
            "text": "Mfuns Flutter v1.2.x 新增了……（评论内容）",
            "comment_id": 1216957,
            "reply_text": "",
            "comment_is_reply": False,
        },
        "status": 1,
        "created_at": 1750000000,
        "updated_at": 1750000000,
        "user": {"id": 32278, "name": "小蓝TheBlueFire", "avatar": "/static/x.png"},
    }


@pytest.fixture
def reply_notify() -> dict:
    """收到的回复评论通知（comment_is_reply=true，回复对象无独立 ID）。"""
    return {
        "id": 2297419,
        "user_id": 17627,
        "sender_user_id": 76258,
        "content_id": 1216592,
        "content_type": 4,
        "notify_type": 2,
        "notify_params": {
            "text": "你说得对哦\n",
            "comment_id": 1216619,
            "reply_text": "被回复的评论内容[family-3]\n",
            "comment_is_reply": True,
        },
        "status": 1,
        "created_at": 1750000100,
        "updated_at": 1750000100,
        "user": {"id": 76258, "name": "桃乃木_teto39"},
    }


@pytest.fixture
def mention_notify() -> dict:
    """@提及通知（notify/get type=3 真实结构，无 at 用户 ID 字段）。"""
    return {
        "id": 2291070,
        "user_id": 17627,
        "sender_user_id": 75939,
        "content_id": 1215365,
        "content_type": 4,
        "notify_type": 3,
        "notify_params": {
            "text": "回复@微信没烦恼:嗯嗯，好的[s-7]\n",
            "type": "评论回复@",
        },
        "status": 1,
        "created_at": 1750000200,
        "updated_at": 1750000200,
        "user": {"id": 75939, "name": "落樱梦"},
    }


@pytest.fixture
def like_notify() -> dict:
    """收到的赞通知（notify/get type=1 真实结构，带 count 连赞数）。"""
    return {
        "id": 2299226,
        "user_id": 17627,
        "sender_user_id": 76258,
        "content_id": 122777,
        "content_type": 0,
        "notify_type": 1,
        "notify_params": {"text": "Mfuns Flutter v1.2.7 新增了……点赞了你的……", "count": 6},
        "status": 1,
        "created_at": 1750000300,
        "updated_at": 1750000300,
        "user": {"id": 76258, "name": "桃乃木_teto39"},
    }


@pytest.fixture
def conversation() -> dict:
    """私信会话（message/list 真实结构，last_msg 含稳定 msg_id）。"""
    return {
        "user": {"id": 38461, "name": "小蓝斯", "avatar": "/static/04c.jpg"},
        "last_msg": {
            "data": {"type": 2, "message": "[s-2]\n", "time": 1750000400},
            "uid": 38461,
            "msg_id": "1787666906211-0",
        },
        "no_read": 0,
    }


@pytest.fixture
def private_message() -> dict:
    """私信 last_msg（含 Quill 图片消息），供 parser.parse_message_item 使用。"""
    return {
        "user": {"id": 38461, "name": "小蓝斯"},
        "uid": 38461,
        "data": {
            "type": 0,
            "message": json.dumps(
                {
                    "ops": [
                        {"insert": "你好，桥接测试"},
                        {"insert": {"image": "/static/2026/08/27/abc.png"}},
                        {"insert": "！\n"},
                    ]
                },
                ensure_ascii=False,
            ),
            "time": 1750000400,
        },
        "msg_id": "1787666906211-0",
    }


@pytest.fixture
def own_message() -> dict:
    """自己发出的私信（last_msg.uid == 自己 user_id，应被过滤）。"""
    return {
        "user": {"id": 38461, "name": "小蓝斯"},
        "uid": 17627,
        "data": {"type": 0, "message": "我自己发的", "time": 1750000500},
        "msg_id": "1787666907000-0",
    }
