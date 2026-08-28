"""SeenStore（事件去重持久化）单元测试。"""

import json

from mfuns_onebot.notify.store import SeenStore


def test_add_and_contains(tmp_path):
    store = SeenStore(path=tmp_path / "seen.json", max_seen=10)
    assert store.add("a") is True
    assert store.add("a") is False
    assert store.contains("a")
    assert not store.contains("b")
    assert store.size == 1


def test_persistence(tmp_path):
    path = tmp_path / "seen.json"
    store = SeenStore(path=path, max_seen=10)
    store.add("x")
    store.add("y")
    store2 = SeenStore(path=path, max_seen=10)
    assert store2.contains("x")
    assert store2.contains("y")
    assert store2.size == 2


def test_max_seen_evicts_oldest(tmp_path):
    store = SeenStore(path=tmp_path / "seen.json", max_seen=3)
    for i in range(5):
        store.add(f"e{i}")
    assert store.size == 3
    assert not store.contains("e0")
    assert store.contains("e4")


def test_missing_or_corrupt_file(tmp_path):
    store = SeenStore(path=tmp_path / "nope" / "seen.json")
    assert store.size == 0
    store.add("a")
    assert store.contains("a")
    store2 = SeenStore(path=tmp_path / "corrupt.json")
    store2.path.write_text("not json", encoding="utf-8")
    store2._load()
    assert store2.size == 0


def test_save_format(tmp_path):
    path = tmp_path / "seen.json"
    store = SeenStore(path=path, max_seen=10)
    store.add("abc")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {"primed": False, "seen": ["abc"]}


def test_primed_flag_persists(tmp_path):
    path = tmp_path / "seen.json"
    store = SeenStore(path=path, max_seen=10)
    assert store.is_primed is False
    store.mark_primed()
    assert store.is_primed is True
    store2 = SeenStore(path=path, max_seen=10)
    assert store2.is_primed is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["primed"] is True
