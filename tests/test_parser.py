"""NotificationParser 单元测试（夹具为真实 API 抓包结构）。"""

from mfuns_onebot.notify.parser import (
    NotificationParser,
    html_to_parts,
    quill_to_parts,
    text_to_parts,
)

parser = NotificationParser()


def test_parse_comment(comment_notify):
    ev = parser.parse_notify_item(comment_notify)
    assert ev is not None
    assert ev.event_type == "comment"
    assert ev.sender_user_id == 32278
    assert ev.sender_name == "小蓝TheBlueFire"          # user.name 实测字段
    assert ev.timestamp == 1750000000
    assert ev.comment_id == 1216957
    assert ev.resource_type == "article"                # content_type=0
    assert ev.resource_id == 122777                     # content_id 实测字段
    assert ev.content == "Mfuns Flutter v1.2.x 新增了……（评论内容）"
    assert ev.message_id == "1216957"
    assert ev.event_id == "notify:2299098"


def test_parse_reply_comment(reply_notify):
    ev = parser.parse_notify_item(reply_notify)
    assert ev is not None
    assert ev.event_type == "comment"
    assert ev.resource_type == "feed"                   # content_type=4 动态
    assert ev.reply_comment_id is None                  # 实测无 reply_id
    texts = [p.text for p in ev.content_parts if p.type == "text"]
    assert texts[0] == "回复「被回复的评论内容[family-3]」"
    assert texts[1] == "你说得对哦"
    assert ev.content.startswith("回复「被回复的评论内容[family-3]」")


def test_parse_mention(mention_notify):
    ev = parser.parse_notify_item(mention_notify)
    assert ev is not None
    assert ev.event_type == "mention"
    assert ev.mentions == []                            # 实测无 at 用户 ID 字段
    assert ev.resource_type == "feed"
    assert ev.resource_id == 1215365
    assert ev.comment_id == 1215365                     # 实测 content_id 即评论 ID
    assert ev.message_id == "1215365"                   # 回传 Reply id 命中真实评论
    assert "@微信没烦恼" in ev.content
    assert "[s-7]" in ev.content                        # 表情代码保留原文


def test_parse_like(like_notify):
    ev = parser.parse_notify_item(like_notify)
    assert ev is not None
    assert ev.event_type == "like"
    assert ev.sender_user_id == 76258
    assert ev.sender_name == "桃乃木_teto39"
    assert ev.content == "Mfuns Flutter v1.2.7 新增了……点赞了你的……"
    assert ev.message_id == "2299226"                   # 无 comment_id → 用通知 id


def test_parse_private_message(private_message):
    ev = parser.parse_message_item(private_message, my_user_id=0)
    assert ev is not None
    assert ev.event_type == "private_message"
    assert ev.sender_user_id == 38461
    assert ev.sender_name == "小蓝斯"
    assert ev.timestamp == 1750000400
    assert ev.content == "你好，桥接测试！"
    parts = ev.content_parts
    assert [p.type for p in parts] == ["text", "image", "text"]
    assert parts[1].url == "https://cdn2.mfuns.net/static/2026/08/27/abc.png"
    assert ev.event_id == "msg:38461:1787666906211-0"   # 稳定 msg_id 去重键


def test_parse_own_message_filtered(own_message):
    assert parser.parse_message_item(own_message, my_user_id=17627) is None
    assert parser.parse_message_item(own_message, my_user_id=0) is not None


def test_parse_unknown_type():
    raw = {"id": 9, "notify_type": 99, "sender_user_id": 1, "notify_params": {"text": "x"}}
    assert parser.parse_notify_item(raw) is None


def test_parse_invalid_payloads():
    assert parser.parse_notify_item(None) is None
    assert parser.parse_notify_item("string") is None
    assert parser.parse_notify_item([]) is None
    assert parser.parse_notify_item({"notify_type": 2}) is None  # 缺 sender
    assert parser.parse_notify_item({"notify_type": "bad", "sender_user_id": 1}) is None
    assert parser.parse_message_item(None) is None
    assert parser.parse_message_item({"uid": 1, "data": {}}) is None          # 缺 msg_id
    assert parser.parse_message_item({"uid": 1, "msg_id": "x"}) is not None   # 空消息也合法


def test_parse_notify_without_id_fallback_key():
    raw = {
        "notify_type": 2,
        "sender_user_id": 5,
        "created_at": 1750000000,
        "content_id": 66,
        "notify_params": {"comment_id": 77, "text": "hi"},
    }
    ev = parser.parse_notify_item(raw)
    assert ev is not None
    assert ev.event_id != ""
    assert "notify:2:5:1750000000:77" in ev.event_id


def test_quill_to_parts():
    parts = quill_to_parts('{"ops":[{"insert":"a"},{"insert":{"image":"https://x/y.png"}},{"insert":"b\\n"}]}')
    assert [(p.type, p.text, p.url) for p in parts] == [
        ("text", "a", ""),
        ("image", "", "https://x/y.png"),
        ("text", "b", ""),
    ]


def test_html_to_parts():
    parts = html_to_parts('<p>你好 <img src="https://x/a.png"></p><p>世界</p>')
    assert [(p.type, p.text, p.url) for p in parts] == [
        ("text", "你好", ""),
        ("image", "", "https://x/a.png"),
        ("text", "世界", ""),
    ]


def test_text_to_parts_markdown_image():
    parts = text_to_parts("看图 ![封面](https://x/c.png) 好看")
    assert [(p.type, p.text, p.url) for p in parts] == [
        ("text", "看图 好看", ""),
        ("image", "", "https://x/c.png"),
    ]


def test_text_to_parts_bare_image_url():
    parts = text_to_parts("图片 https://x/photo.jpg 完毕")
    assert [(p.type, p.text, p.url) for p in parts] == [
        ("text", "图片 完毕", ""),
        ("image", "", "https://x/photo.jpg"),
    ]


def test_quill_to_parts_base64_in_text():
    """私信图片实测以 base64:// 数据内嵌于文本 insert，应拆为 image 段。"""
    raw = '{"ops":[{"insert":"这是一张便签纸\\n\\nbase64:///9j/4AAQSkZJRgAAA\\n\\n"}]}'
    parts = quill_to_parts(raw)
    assert [(p.type, p.text, p.url[:14]) for p in parts] == [
        ("text", "这是一张便签纸", ""),
        ("image", "", "base64:///9j/4"),
    ]


def test_text_to_parts_base64():
    parts = text_to_parts("图 base64://iVBORw0KGgo= 完了")
    assert [(p.type, p.text, p.url) for p in parts] == [
        ("text", "图 完了", ""),
        ("image", "", "base64://iVBORw0KGgo="),
    ]
