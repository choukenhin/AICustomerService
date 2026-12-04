"""v11：改善候補のまとめ方・AI 分類の読み取り（kb_gaps.py）。"""
import pytest

import kb_gaps


def _row(mid, q, at=0, kinds=("unanswered",), review=None, intent="未識別", sid="s"):
    return {"mid": mid, "session_id": sid, "at": at, "question": q, "intent": intent,
            "kinds": list(kinds), "review": review}


def test_text_key_ignores_width_case_space_punct():
    assert kb_gaps.text_key("ＡＢＣ 送料は？") == kb_gaps.text_key("abc送料は?") == "abc送料は"


def test_similar_groups_variants_but_not_different_topics():
    rows = [_row(1, "駐車場はありますか？", 3), _row(2, "駐車場ありますか", 2), _row(3, "駐車場ありますか", 1),
            _row(4, "駐車場の料金は？", 4)]
    groups = kb_gaps.build_groups(rows, "similar")
    assert [g["count"] for g in groups] == [3, 1]
    assert groups[0]["question"] == "駐車場ありますか"        # いちばん多い言い回しが代表
    assert groups[0]["variants"] == ["駐車場はありますか？"]
    assert groups[0]["message_ids"] == [1, 2, 3]               # 新しい順
    assert len(kb_gaps.build_groups(rows, "text")) == 3


def test_status_counts_and_kinds():
    rows = [_row(1, "a", kinds=["bad", "unanswered"], review="resolved"), _row(2, "a", kinds=["bad"])]
    g = kb_gaps.build_groups(rows, "text")[0]
    assert (g["bad"], g["unanswered"]) == (2, 1)
    assert g["status"] == {"open": 1, "resolved": 1, "ignored": 0}


def test_faq_mode_groups_by_nearest_faq_and_matched_faq():
    faq = {"q": "領収書は発行できますか？", "key": "k1", "source": "crawl"}
    search = lambda q: {"faq": faq, "faq_score": 0.4} if "領収書" in q else {"faq": None, "faq_score": 0}
    rows = [_row(1, "領収書の宛名を変えたい"), _row(2, "宛名変更できますか", intent="FAQ・領収書は発行できますか？"),
            _row(3, "駐車場は？")]
    groups = kb_gaps.build_groups(rows, "faq", search=search, faq_index={faq["q"]: faq})
    assert groups[0]["count"] == 2 and groups[0]["label"] == "近い FAQ：領収書は発行できますか？"
    assert groups[0]["near_faq"]["key"] == "k1"
    assert groups[1]["label"] is None and groups[1]["near_faq"] is None


def test_near_faq_threshold():
    search = lambda q: {"faq": {"q": "x"}, "faq_score": kb_gaps.NEAR_FAQ_MIN - 0.01}
    assert kb_gaps.build_groups([_row(1, "a")], "text", search=search)[0]["near_faq"] is None


def test_ai_mode_uses_topics_and_falls_back():
    rows = [_row(1, "駐車場は？"), _row(2, "ペット可？"), _row(3, "営業時間")]
    topics = {kb_gaps.text_key("駐車場は？"): "来店", kb_gaps.text_key("ペット可？"): "来店"}
    groups = kb_gaps.build_groups(rows, "ai", topics=topics)
    assert groups[0]["label"] == "来店" and groups[0]["count"] == 2
    assert groups[1]["label"] is None


def test_parse_ai_topics():
    keys = ["a", "b", "c"]
    out = kb_gaps.parse_ai_topics('説明 {"groups":[{"topic":"T1","ids":[1,3,3,9,true]},{"topic":"","ids":[2]}]} 以上', keys)
    assert out == {"a": "T1", "c": "T1"}
    long = kb_gaps.parse_ai_topics('{"groups":[{"topic":"%s","ids":[2]}]}' % ("長" * 99), keys)
    assert len(long["b"]) == kb_gaps.TOPIC_MAX_LEN
    for bad in ["なし", '{"x":1}', '{"groups":[{"topic":"T","ids":[7]}]}', "{broken"]:
        with pytest.raises(ValueError):
            kb_gaps.parse_ai_topics(bad, keys)


def test_merge_topics_keeps_latest_and_caps(monkeypatch):
    monkeypatch.setattr(kb_gaps, "TOPICS_MAX", 3)
    m = kb_gaps.merge_topics({"a": "1", "b": "1", "c": "1"}, {"a": "2", "d": "2"})
    assert m == {"c": "1", "a": "2", "d": "2"}


def test_unique_keys_orders_by_count():
    rows = [_row(1, "x？"), _row(2, "y"), _row(3, "x?")]
    keys, qs = kb_gaps.unique_keys(rows)
    assert keys == ["x", "y"] and qs[0] in ("x？", "x?")


def test_gap_kinds_matches_definition():
    u = {"meta": {"pending": None}, "intent": "未識別", "sentiment": "中立"}
    assert kb_gaps.gap_kinds({"solved": False, "handover": False}, "rule", u) == ["unanswered"]
    assert kb_gaps.gap_kinds({"solved": False, "handover": True}, "rule", u) == []
    assert kb_gaps.gap_kinds({"solved": False}, "rule", {**u, "meta": '{"pending": {"need": "email"}}'}) == []
    assert kb_gaps.gap_kinds({"solved": False}, "rule", {**u, "intent": "挨拶"}) == []
    assert kb_gaps.gap_kinds({"solved": False}, "llm", {**u, "intent": "FAQ・送料"}) == ["unanswered"]
    assert kb_gaps.gap_kinds({"solved": False}, "rule", {**u, "sentiment": "怒り"}) == []
    assert kb_gaps.gap_kinds({"solved": True, "feedback": 0}, "faq", u) == ["bad"]
