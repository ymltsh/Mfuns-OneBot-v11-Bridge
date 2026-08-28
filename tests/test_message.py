"""MessageMapper 单元测试（OneBot 消息段）。"""

from mfuns_onebot.notify.models import ContentPart
from mfuns_onebot.onebot.message import (
    MessageMapper,
    extract_reply_id,
    message_to_text_and_images,
    segments_to_text,
)

mapper = MessageMapper()


def test_text_segment():
    segs = mapper.to_segments(parts=[ContentPart(type="text", text="你好")])
    assert [s.model_dump() for s in segs] == [{"type": "text", "data": {"text": "你好"}}]


def test_image_segment():
    segs = mapper.to_segments(parts=[ContentPart(type="image", url="https://x/a.png")])
    assert segs[0].model_dump() == {"type": "image", "data": {"url": "https://x/a.png"}}


def test_base64_image_segment_uses_file_field():
    """base64 图片必须走 file 字段（url 会被当远程地址下载）。"""
    segs = mapper.to_segments(parts=[ContentPart(type="image", url="base64://iVBORw0KGgo=")])
    assert segs[0].model_dump() == {"type": "image", "data": {"file": "base64://iVBORw0KGgo="}}


def test_at_segment():
    segs = mapper.to_segments(mentions=[123456])
    assert segs[0].model_dump() == {"type": "at", "data": {"qq": "123456"}}


def test_reply_segment():
    segs = mapper.to_segments(reply_comment_id=555000)
    assert segs[0].model_dump() == {"type": "reply", "data": {"id": "555000"}}


def test_mixed_message():
    segs = mapper.to_segments(
        parts=[
            ContentPart(type="text", text="你好"),
            ContentPart(type="image", url="https://x/a.png"),
        ],
        mentions=[1, 2],
        reply_comment_id=555000,
    )
    assert [(s.type, s.data) for s in segs] == [
        ("reply", {"id": "555000"}),
        ("at", {"qq": "1"}),
        ("at", {"qq": "2"}),
        ("text", {"text": "你好"}),
        ("image", {"url": "https://x/a.png"}),
    ]


def test_fallback_content_segment():
    segs = mapper.to_segments(content="仅文本兜底")
    assert segs == [{"type": "text", "data": {"text": "仅文本兜底"}}] or segs[0].model_dump() == {
        "type": "text",
        "data": {"text": "仅文本兜底"},
    }


def test_to_raw_message():
    raw = mapper.to_raw_message(
        parts=[
            ContentPart(type="text", text="回复内容"),
            ContentPart(type="image", url="https://x/a.png"),
        ],
        mentions=[1],
        content="",
    )
    assert raw == "[CQ:at,qq=1]回复内容"


def test_segments_to_text_list():
    msg = [
        {"type": "reply", "data": {"id": "2509316528"}},
        {"type": "text", "data": {"text": "看得到哦\n"}},
        {"type": "at", "data": {"qq": "123"}},
        {"type": "image", "data": {"url": "https://x/a.png"}},
    ]
    assert segments_to_text(msg) == "看得到哦\n@123https://x/a.png"


def test_segments_to_text_cq_string():
    msg = "[CQ:reply,id=123]你好 [CQ:image,url=https://x/a.png]结束"
    assert segments_to_text(msg) == "你好 https://x/a.png结束"


def test_segments_to_text_empty():
    assert segments_to_text([]) == ""
    assert segments_to_text("") == ""
    assert segments_to_text([{"type": "reply", "data": {"id": "1"}}]) == ""


def test_extract_reply_id():
    msg = [
        {"type": "reply", "data": {"id": "2299391"}},
        {"type": "text", "data": {"text": "你好"}},
    ]
    assert extract_reply_id(msg) == 2299391
    assert extract_reply_id([]) is None
    assert extract_reply_id("字符串") is None
    assert extract_reply_id([{"type": "text", "data": {"text": "x"}}]) is None
    assert extract_reply_id([{"type": "reply", "data": {"id": "abc"}}]) is None


def test_message_to_text_and_images():
    msg = [
        {"type": "reply", "data": {"id": "2299391"}},
        {"type": "text", "data": {"text": "哎呀谢谢"}},
        {"type": "at", "data": {"qq": "123"}},
        {"type": "image", "data": {"url": "https://x/a.png"}},
        {"type": "image", "data": {"file": "file:///home/gen/x.png"}},
        {"type": "image", "data": {"url": ""}},
        {"type": "image", "data": {"file": "base64://iVBORw0KGgo="}},
    ]
    text, images = message_to_text_and_images(msg)
    assert text == "哎呀谢谢@123"
    assert images == ["https://x/a.png", "file:///home/gen/x.png", "base64://iVBORw0KGgo="]


def test_message_to_text_and_images_cq():
    text, images = message_to_text_and_images("[CQ:reply,id=1]你好 [CQ:image,url=https://x/a.png]")
    assert text == "你好"
    assert images == ["https://x/a.png"]
