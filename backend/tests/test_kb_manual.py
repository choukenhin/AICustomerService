"""ナレッジの手動登録（kb_manual.py）の単体テスト。v9。

取得分（knowledge.json）と手動登録を合わせる merge() と、DB 操作を検証する。
API 経由の動作（再取得しても消えない・回答に使われる 等）は test_api.py。
"""

import pathlib
import sqlite3
import sys

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import kb_manual  # noqa: E402

CRAWLED = {
    "source": "https://example.com", "shop": {"name": "店A"}, "products": [], "pages": [],
    "faqs": [
        {"category": "送料", "q": "送料はいくらですか？", "a": "5,000円以上で無料です。"},
        {"category": "返品", "q": "返品できますか？", "a": "開封済みは不可です。"},
    ],
}


def _row(rid, kind, **kw):
    return {"id": rid, "kind": kind, "target_key": kw.get("target_key"), "target_q": "",
            "category": kw.get("category", ""), "q": kw.get("q", ""), "a": kw.get("a", ""),
            "enabled": kw.get("enabled", True)}


def test_faq_key_ignores_width_space_and_question_mark():
    assert kb_manual.faq_key("送料はいくらですか？") == kb_manual.faq_key(" 送料は いくらですか?")
    assert kb_manual.faq_key("ＡＢＣ") == kb_manual.faq_key("abc")
    assert kb_manual.faq_key("送料はいくらですか？") != kb_manual.faq_key("返品できますか？")


def test_merge_without_manual_marks_crawl_and_keeps_input():
    out = kb_manual.merge(CRAWLED, [])
    assert [f["source"] for f in out["faqs"]] == ["crawl", "crawl"]
    assert out["faqs"][0]["key"] == kb_manual.faq_key("送料はいくらですか？")
    assert out["manual"] == {"added": 0, "overridden": 0, "hidden": 0}
    assert "source" not in CRAWLED["faqs"][0]                 # 元の dict は変更しない
    assert out["shop"] == CRAWLED["shop"]


def test_merge_add_override_hide():
    k_ship, k_ret = (kb_manual.faq_key(f["q"]) for f in CRAWLED["faqs"])
    rows = [
        _row(1, "add", q="土曜日は発送しますか？", a="土日祝は休業です。"),
        _row(2, "override", target_key=k_ship, a="全国一律 500 円です。"),
        _row(3, "hide", target_key=k_ret),
    ]
    out = kb_manual.merge(CRAWLED, rows)
    assert [f["q"] for f in out["faqs"]] == ["土曜日は発送しますか？", "送料はいくらですか？"]   # 追加分が先頭
    added, over = out["faqs"]
    assert added["source"] == "manual" and added["category"] == "" and added["manual_id"] == 1
    assert over["a"] == "全国一律 500 円です。" and over["overridden"] is True and over["category"] == "送料"
    assert out["manual"] == {"added": 1, "overridden": 1, "hidden": 1}


def test_merge_ignores_disabled_and_missing_targets():
    rows = [
        _row(1, "add", q="Q", a="A", enabled=False),
        _row(2, "hide", target_key="0000000000000000"),        # 取得分に無い（公式側で質問文が変わった）
    ]
    out = kb_manual.merge(CRAWLED, rows)
    assert len(out["faqs"]) == 2
    assert out["manual"] == {"added": 0, "overridden": 0, "hidden": 0}


@pytest.fixture()
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    c.executescript(kb_manual.KB_MANUAL_SCHEMA)
    yield c
    c.close()


def test_db_crud_bumps_version(conn):
    assert kb_manual.get_version(conn) == 0
    rid = kb_manual.insert_row(conn, kind="add", q="Q", a="A")
    assert kb_manual.get_version(conn) == 1
    assert kb_manual.update_row(conn, rid, {"a": "A2", "enabled": False, "kind": "hide"})   # kind は変更不可
    row = kb_manual.get_row(conn, rid)
    assert (row["kind"], row["a"], row["enabled"]) == ("add", "A2", 0)
    assert kb_manual.get_version(conn) == 2
    assert kb_manual.delete_row(conn, rid)
    assert kb_manual.get_version(conn) == 3
    assert not kb_manual.delete_row(conn, rid)                # 無い行では版を上げない
    assert kb_manual.get_version(conn) == 3


def test_db_one_setting_per_target_and_kind_consistency(conn):
    kb_manual.insert_row(conn, kind="hide", target_key="k1")
    with pytest.raises(sqlite3.IntegrityError):
        kb_manual.insert_row(conn, kind="override", target_key="k1", a="x")   # 同じ FAQ に 2 つ目は不可
    with pytest.raises(sqlite3.IntegrityError):
        kb_manual.insert_row(conn, kind="add", target_key="k2", q="Q", a="A")  # add に target は付けない
    with pytest.raises(sqlite3.IntegrityError):
        kb_manual.insert_row(conn, kind="hide")                               # hide には target が必要
