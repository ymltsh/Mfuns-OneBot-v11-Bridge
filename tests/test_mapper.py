"""NotificationMapper 单元测试：NotifyEvent → OneBot v11 Event。"""

import pytest

from mfuns_onebot.notify.models import ContentPart, NotifyEvent
from mfuns_onebot.notify.parser import NotificationParser
from mfuns_onebot.onebot.mapper import NotificationMapper
from mfuns_onebot.onebot.models import MessageEvent, NoticeEvent

mapper = NotificationMapper(self_id=10001)
parser = NotificationParser()


def _event(**kw) -> NotifyEvent:
    base = dict(
        event_id="test:1",
        event_type="comment",
        timestamp=1750000000,
        sender_user_id=67890,
        sender_name="Alice",
        message_id="555001",
        content="你好",
        content_parts=[ContentPart(type="text", text="你好")],
    )
    base.update(kw)
    return NotifyEvent(**base)


def test_private_to_private_message(private_message):
    ev = parser.parse_message_item(private_message, my_user_id=0)
    result = mapper.map(ev)
    assert isinstance(result, MessageEvent)
    assert result.post_type == "message"
    assert result.message_type == "private"
    assert result.sub_type == "friend"
    assert result.user_id == 38461
    assert result.self_id == 10001
    assert result.time == 1750000400
    assert result.sender.nickname == "小蓝斯"
    assert result.group_id is None
    assert [s.type for s in result.message] == ["text", "image", "text"]


def test_comment_to_group_message(comment_notify):
    ev = parser.parse_notify_item(comment_notify)
    result = mapper.map(ev)
    assert isinstance(result, MessageEvent)
    assert result.message_type == "group"
    assert result.sub_type == "normal"
    assert result.group_id == 122777          # content_id → group_id
    assert result.message_id == 1216957       # comment_id → message_id
    assert result.user_id == 32278            # sender_user_id → user_id
    assert result.sender.nickname == "小蓝TheBlueFire"   # user.name → nickname
    assert result.raw_message == "Mfuns Flutter v1.2.x 新增了……（评论内容）"


def test_reply_comment_to_group_message(reply_notify):
    ev = parser.parse_notify_item(reply_notify)
    result = mapper.map(ev)
    assert isinstance(result, MessageEvent)
    assert result.message_type == "group"
    assert result.group_id == 1216592
    assert result.message[0].type == "text"
    assert result.message[0].data["text"].startswith("回复「")
    assert "你说得对哦" in result.raw_message


def test_mention_to_message(mention_notify):
    ev = parser.parse_notify_item(mention_notify)
    result = mapper.map(ev)
    assert isinstance(result, MessageEvent)
    assert result.message_type == "group"
    assert result.group_id == 1215365
    assert not any(s.type == "at" for s in result.message)   # 实测无 at 用户 ID
    assert "@微信没烦恼" in result.raw_message


def test_like_to_notice(like_notify):
    ev = parser.parse_notify_item(like_notify)
    result = mapper.map(ev)
    assert isinstance(result, NoticeEvent)
    assert result.post_type == "notice"
    assert result.notice_type == "notify"
    assert result.sub_type == "poke"
    assert result.user_id == 76258
    assert result.group_id == 122777
    assert result.target_id == 122777


def test_mapper_dispatch_by_type():
    ev = _event(event_type="like")
    assert isinstance(mapper.map(ev), NoticeEvent)
    ev = _event(event_type="mention")
    assert isinstance(mapper.map(ev), MessageEvent)
    ev = _event(event_type="private_message")
    assert isinstance(mapper.map(ev), MessageEvent)


def test_unknown_type_raises():
    with pytest.raises(ValueError):
        mapper.map(_event(event_type="bogus"))
