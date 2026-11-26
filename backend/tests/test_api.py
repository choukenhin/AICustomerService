"""API の結合テスト（FastAPI TestClient）。improvements #16。

AI キー無しでルールエンジン経路を検証する。独立した一時 DB を使い、本番データに触れない。
重点：
  - 保存型 XSS の入口だった公開書き込み API が存在しないこと（#1/#2）
  - セキュリティヘッダ（CSP）が付くこと（#1）
  - サーバー側ターン処理・本人確認・評価が機能すること（#5/#7）
"""

import json
import os
import pathlib
import sys
import tempfile

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

# main を import する前に、シークレットのファイル書き込みを避けるため環境変数で固定する
os.environ.setdefault("ADMIN_PASSWORD", "test-admin-pass")
os.environ.setdefault("SECRET_KEY", "test-secret-key-0123456789")
os.environ["ANTHROPIC_API_KEY"] = ""          # AI は無効 → ルール経路のみ
os.environ["APP_ENV"] = "development"

import main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture()
def client(tmp_path):
    # DB を一時ファイルに差し替える（本番 app.db を汚さない）
    main.DB_PATH = tmp_path / "test.db"
    main.limiter = main.RateLimiter()      # テスト間でレート制限のカウントを持ち越さない
    with TestClient(main.app) as c:
        yield c


def _new_session(client) -> str:
    return client.post("/api/sessions").json()["id"]


def _turn(client, sid, text):
    return client.post(f"/api/sessions/{sid}/turn", json={"text": text}).json()


# ---------- セキュリティ（#1） ----------

def test_csp_header_present(client):
    r = client.get("/api/status")
    assert "content-security-policy" in {k.lower() for k in r.headers}
    assert "script-src 'self'" in r.headers["content-security-policy"]


def test_static_assets_revalidated(client):
    # 古い JS がキャッシュから使われ、新しい HTML と食い違わないようにする
    assert client.get("/js/admin.js").headers["cache-control"] == "no-cache"
    assert client.get("/css/admin.css").headers["cache-control"] == "no-cache"


def test_pages_version_assets(client):
    # HTML が参照する JS/CSS に更新時刻のバージョンが付き、HTML 自体はキャッシュされない
    import re as _re
    _login(client)
    for path, asset in (("/", "js/app.js"), ("/admin", "js/admin.js"), ("/admin", "css/admin.css")):
        r = client.get(path)
        assert r.headers["cache-control"] == "no-store"
        assert _re.search(_re.escape(asset) + r"\?v=\d+", r.text), (path, asset)


def test_old_bot_write_endpoint_gone(client):
    # 以前は誰でも bot の HTML を書き込めた（保存型 XSS の入口）。今は存在しない。
    sid = _new_session(client)
    r = client.post(f"/api/sessions/{sid}/messages",
                    json={"messages": [{"role": "bot", "content": "<img src=x onerror=alert(1)>"}]})
    assert r.status_code == 404


def test_chat_endpoint_gone(client):
    # クライアントの会話履歴を信頼していた /api/chat も廃止（#3）
    r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 404


# ---------- ターン処理（#1/#2：bot 内容はサーバー生成） ----------

def test_turn_rule_answer(client):
    sid = _new_session(client)
    r = _turn(client, sid, "送料はいくらですか")
    assert r["source"] in ("faq", "rule")
    assert r["reply"]
    assert "message_id" in r


def test_turn_user_input_escaped(client):
    sid = _new_session(client)
    r = _turn(client, sid, "<script>alert(1)</script> 送料")
    assert "<script>" not in r["reply"]


# ---------- 本人確認（#5） ----------

def test_order_verification_flow(client):
    sid = _new_session(client)
    r = _turn(client, sid, "注文照会 100001")
    assert "メールアドレス" in r["reply"]           # 本人確認を求める
    r = _turn(client, sid, "wrong@example.com")
    assert "メールアドレス" in r["reply"]           # 不一致 → 再確認
    r = _turn(client, sid, "tanaka@example.com")
    assert "PVC手袋" in r["reply"]                   # 一致 → 開示


# ---------- 評価（#7） ----------

def test_feedback_updates_satisfaction(client):
    sid = _new_session(client)
    r = _turn(client, sid, "送料はいくらですか")
    mid = r["message_id"]
    fr = client.post(f"/api/sessions/{sid}/feedback", json={"message_id": mid, "helpful": True})
    assert fr.status_code == 200

    # 管理 API にログインして満足度を確認
    login = client.post("/api/admin/login", json={"username": "admin", "password": "test-admin-pass"})
    assert login.status_code == 200
    stats = client.get("/api/admin/stats").json()["stats"]     # v5 #9：集計は別 API
    assert stats["feedback_count"] >= 1
    assert stats["satisfaction"] == 100


def test_feedback_bad_message_id(client):
    sid = _new_session(client)
    r = client.post(f"/api/sessions/{sid}/feedback", json={"message_id": 999999, "helpful": True})
    assert r.status_code == 404


# ---------- ③ 要件：返品・不良・クレームは有人対応へ（全スタック） ----------

def test_complaint_escalates_and_creates_ticket(client):
    sid = _new_session(client)
    r = _turn(client, sid, "届いた商品が不良品でした")
    assert r["handover"] is True
    assert "担当者" in r["reply"]
    # 管理 API でチケットが 1 件できていることを確認
    client.post("/api/admin/login", json={"username": "admin", "password": "test-admin-pass"})
    tickets = client.get("/api/admin/tickets").json()["items"]
    assert any(t["reason"] == "返品・クレーム" for t in tickets)


# ---------- LLM 経路（v2 #9：キー・通信なしで分岐を検証） ----------

def test_turn_uses_llm_when_key_present(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_run_llm", lambda history, simple: {
        "text": "<b>AIの回答</b>", "raw": "AIの回答",
        "trace": [{"step": "AI モデル", "detail": "test"}], "model": "m"})
    sid = _new_session(client)
    r = _turn(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "llm"
    assert "AIの回答" in r["reply"]


def test_turn_llm_failure_falls_back_to_rule(client, monkeypatch):
    # LLM が落ちても、ルールの兜底で応答し、全体は 200 で返る（配額は差し戻す）
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    def _boom(history, simple):
        raise RuntimeError("boom")
    monkeypatch.setattr(main, "_run_llm", _boom)
    sid = _new_session(client)
    r = _turn(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "rule"
    assert r["reply"]


def test_complaint_never_calls_llm_even_with_key(client, monkeypatch):
    # ③ 要件：返品・クレームはキーがあっても AI を呼ばず有人対応へ
    called = {"n": 0}
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    def _spy(history, simple):
        called["n"] += 1
        return {"text": "x", "raw": "x", "trace": [], "model": "m"}
    monkeypatch.setattr(main, "_run_llm", _spy)
    sid = _new_session(client)
    r = _turn(client, sid, "届いた商品が不良品でした")
    assert r["handover"] is True
    assert called["n"] == 0


# ---------- v2 #3：同時 AI 呼び出し上限 ----------

def test_llm_busy_when_no_slots(client, monkeypatch):
    import threading
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_run_llm", lambda h, s: {"text": "x", "raw": "x", "trace": [], "model": "m"})
    sem = threading.BoundedSemaphore(1)
    sem.acquire()                                  # 空きを 0 にする
    monkeypatch.setattr(main, "_llm_slots", sem)
    sid = _new_session(client)
    r = _turn(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "rule"                   # AI は呼ばれない
    assert "混み合" in r["reply"]                   # 混雑メッセージ


# ---------- v2 #4：system プロンプトの上限 ----------

def test_system_prompt_caps_products(monkeypatch):
    monkeypatch.setattr(main, "KB_PROMPT_MAX_PRODUCTS", 2)
    kb = {"shop": {}, "faqs": [], "pages": [],
          "products": [{"name": f"P{i}", "price": "1", "url": "u", "categories": [], "options": {}, "description": ""}
                       for i in range(5)]}
    sp = main.build_system_prompt(kb)
    assert sp.count("### P") == 2                   # 2 商品だけ入る
    assert "ほか 3 商品" in sp                        # 残りは件数だけ示す


# ---------- v2 #6：会話一覧のページング ----------

def test_sessions_pagination(client):
    client.post("/api/admin/login", json={"username": "admin", "password": "test-admin-pass"})
    for _ in range(3):
        sid = _new_session(client)
        _turn(client, sid, "送料はいくらですか")
    r = client.get("/api/admin/sessions?limit=2&offset=0").json()
    assert len(r["items"]) == 2
    assert r["has_more"] is True
    r2 = client.get("/api/admin/sessions?limit=2&offset=2").json()
    assert r2["has_more"] is False


# ---------- v3 #1：1 日の AI 上限が「戻し」で突破されない ----------

def _llm_ok(monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_run_llm", lambda h, s: {"text": "AI", "raw": "AI", "trace": [], "model": "m"})


def _llm_used_today():
    return int(main.get_setting("llm_count:" + main.time.strftime("%Y-%m-%d"), "0"))


def test_daily_limit_not_bypassed_by_refund(client, monkeypatch):
    _llm_ok(monkeypatch)
    monkeypatch.setattr(main, "LLM_DAILY_LIMIT", 1)
    sid = _new_session(client)
    assert _turn(client, sid, "よくわからない曖昧な質問です")["source"] == "llm"
    assert _llm_used_today() == 1
    # 上限到達後：何度送っても AI は呼ばれず、カウントも減らない（以前は 1 回おきに通っていた）
    for _ in range(3):
        r = _turn(client, sid, "よくわからない曖昧な質問です")
        assert r["source"] == "rule"
        assert "上限" in r["reply"]
        assert _llm_used_today() == 1


def test_llm_rate_limit_does_not_refund_quota(client, monkeypatch):
    _llm_ok(monkeypatch)
    monkeypatch.setattr(main, "CHAT_RATE_PER_MIN", 1)
    sid = _new_session(client)
    assert _turn(client, sid, "よくわからない曖昧な質問です")["source"] == "llm"
    r = _turn(client, sid, "よくわからない曖昧な質問です")   # 1 分 1 回を超過
    assert r["source"] == "rule"
    assert _llm_used_today() == 1                          # 消費していないので戻さない


def test_llm_failure_refunds_and_logs(client, monkeypatch, caplog):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    def _boom(h, s):
        raise RuntimeError("upstream down")
    monkeypatch.setattr(main, "_run_llm", _boom)
    sid = _new_session(client)
    with caplog.at_level("WARNING", logger="ai-support"):
        assert _turn(client, sid, "よくわからない曖昧な質問です")["source"] == "rule"
    assert _llm_used_today() == 0                          # 失敗は数えない
    assert "upstream down" in caplog.text                  # v3 #4：失敗がログに残る


# ---------- v3 #2/#3：ストリーミング経路と本人確認済み注文 ----------

def _stream(client, sid, text):
    import json as _json
    r = client.post(f"/api/sessions/{sid}/turn/stream", json={"text": text})
    assert r.status_code == 200
    events = [_json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    return [e for e in events if e["type"] == "done"][0]


def test_stream_unknown_session_404(client):
    r = client.post("/api/sessions/nope/turn/stream", json={"text": "こんにちは"})
    assert r.status_code == 404


def test_verified_order_not_asked_again_stream(client):
    sid = _new_session(client)
    assert "メールアドレス" in _stream(client, sid, "注文照会 100001")["reply"]
    assert "PVC手袋" in _stream(client, sid, "tanaka@example.com")["reply"]
    # 同じ会話で同じ注文の配送状況 → もうメールは聞かない
    r = _stream(client, sid, "配送状況 100001")
    assert "メールアドレス" not in r["reply"]
    assert "ヤマト" in r["reply"]
    # 別の注文は引き続き本人確認が必要
    assert "メールアドレス" in _stream(client, sid, "注文照会 100002")["reply"]


def test_session_locks_cleaned_up(client):
    sid = _new_session(client)
    _turn(client, sid, "こんにちは")
    _stream(client, sid, "こんにちは")
    assert sid not in main._session_locks                  # v3 #7：使い終わったロックは残らない


# ---------- 分類の絞り込み（docs/classification-requirements.md） ----------

def _login(client):
    client.post("/api/admin/login", json={"username": "admin", "password": "test-admin-pass"})


def test_categories_endpoint(client):
    _login(client)
    names = [c["name"] for c in client.get("/api/admin/categories").json()["items"]]
    assert names[:3] == ["商品", "価格・大口", "注文・支払い"]
    assert "対話" in names and len(names) == 11


def test_sessions_filter_by_category(client):
    # T-4：?category=配送 は配送のメッセージを含む会話だけ
    _login(client)
    s_ship = _new_session(client)
    _turn(client, s_ship, "こんにちは")
    _turn(client, s_ship, "送料はいくら？")
    s_doc = _new_session(client)
    _turn(client, s_doc, "領収書はもらえますか")

    r = client.get("/api/admin/sessions?category=配送").json()
    ids = [s["id"] for s in r["items"]]
    assert s_ship in ids and s_doc not in ids
    item = next(s for s in r["items"] if s["id"] == s_ship)
    assert item["category"] == "配送"                    # 会話の主分類（対話は除く）
    assert [c["name"] for c in r["categories"]][0] == "商品"   # 選択肢も一覧の応答に含まれる
    counts = client.get("/api/admin/stats").json()["category_counts"]   # v5 #9：集計は別 API
    assert counts["配送"] == 1
    assert counts["書類"] == 1
    assert counts["対話"] == 1

    # 検索語との併用
    assert client.get("/api/admin/sessions?category=書類&q=送料").json()["items"] == []
    # 不明な分類は 400
    assert client.get("/api/admin/sessions?category=xxx").status_code == 400


def test_message_meta_has_category_and_handling(client):
    _login(client)
    sid = _new_session(client)
    _turn(client, sid, "注文照会 100001")
    msgs = client.get(f"/api/admin/sessions/{sid}").json()["messages"]
    user = [m for m in msgs if m["role"] == "user"][0]
    assert user["meta"]["category"] == "配送"
    assert user["meta"]["handling"] == "本人確認"


def test_reclassify_legacy_data(client):
    # T-5：旧 6 分類のデータは起動時に新ルールで付け直される
    import json as _json
    sid = _new_session(client)
    _turn(client, sid, "什么时候发送？")
    with main.db() as conn:
        conn.execute("UPDATE messages SET meta = json_set(meta, '$.category', '発送') WHERE role = 'user'")
        conn.execute("UPDATE sessions SET category = NULL")
        conn.execute("DELETE FROM settings WHERE key = 'category_version'")
    main.init_db()
    main.init_db()                     # 2 回目の起動（既存 DB）でも生成列・索引の作成が失敗しないこと
    with main.db() as conn:
        idx = {r["name"] for r in conn.execute("PRAGMA index_list(messages)")}
        assert {"idx_messages_category", "idx_messages_solved"} <= idx
        meta = _json.loads(conn.execute("SELECT meta FROM messages WHERE role = 'user'").fetchone()["meta"])
        cat = conn.execute("SELECT category FROM sessions WHERE id = ?", (sid,)).fetchone()["category"]
    assert meta["category"] == "配送"
    assert cat == "配送"


# ---------- 管理 API は認証必須 ----------

def test_admin_requires_login(client):
    assert client.get("/api/admin/sessions").status_code == 401
    assert client.get("/api/admin/stats").status_code == 401
    assert client.get("/api/admin/knowledge").status_code == 401


# ============================================================
# v5（docs/improvements-v5.md）
# ============================================================

def _llm_spy(monkeypatch, calls, reply=None):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    def _spy(history, simple):
        calls.append(history)
        return reply or {"text": "AI", "raw": "AI", "trace": [], "model": "m"}
    monkeypatch.setattr(main, "_run_llm", _spy)


# ---------- #1：補完中の健康・返品相談も AI を呼ばず有人対応へ ----------

def test_health_mid_flow_never_calls_llm(client, monkeypatch):
    calls = []
    _llm_spy(monkeypatch, calls)
    sid = _new_session(client)
    _turn(client, sid, "注文状況を確認したい")             # 注文番号待ち
    r = _turn(client, sid, "手袋で肌荒れしました")
    assert r["handover"] is True
    sid2 = _new_session(client)
    for t in ("返金したい", "100003", "suzuki@example.com", "品質不良"):
        r = _turn(client, sid2, t)
    assert r["handover"] is False and "よろしいですか" in r["reply"]   # 返金理由の「品質不良」は引き継がない
    r = _turn(client, sid2, "商品でかぶれた")              # 確認待ち
    assert r["handover"] is True
    assert calls == []


# ---------- #3：ナレッジベース全体は公開しない ----------

def test_knowledge_not_public(client):
    assert client.get("/api/knowledge").status_code == 404
    assert client.get("/api/status").json()["shop_name"]          # 店名は /api/status から
    _login(client)
    kb = client.get("/api/admin/knowledge").json()
    assert "faqs" in kb and "products" in kb


# ---------- #4：非 ASCII のログイン入力でも 500 にならない ----------

def test_login_non_ascii_returns_401(client):
    r = client.post("/api/admin/login", json={"username": "管理者", "password": "パスワード"})
    assert r.status_code == 401


# ---------- #5：AI へ送る履歴にメールアドレスを含めない ----------

def test_llm_history_masks_email(client, monkeypatch):
    calls = []
    _llm_spy(monkeypatch, calls)
    sid = _new_session(client)
    _turn(client, sid, "注文照会 100001")                   # デモ用ヒントにもメールが出る
    _turn(client, sid, "tanaka@example.com")
    _turn(client, sid, "よくわからない曖昧な質問です")
    assert len(calls) == 1
    sent = json.dumps(calls[0], ensure_ascii=False)
    assert "tanaka@example.com" not in sent
    assert main.EMAIL_MASK in sent


def test_stream_history_masks_email_and_refusal_not_solved(client, monkeypatch):
    sent = {}
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    def _fake_stream(history, simple, info=None):
        sent["h"] = history
        info["refusal"] = True                              # 本文なしで拒否
        return iter(())
    monkeypatch.setattr(main, "_stream_llm", _fake_stream)
    sid = _new_session(client)
    r = _stream(client, sid, "my mail is someone@example.com よくわからない質問")
    assert "someone@example.com" not in json.dumps(sent["h"], ensure_ascii=False)
    assert r["source"] == "llm"
    assert "担当スタッフ" in r["reply"]                     # 空の本文ではなく定型文で案内
    assert r["solved"] is False                             # #6：拒否は解決に数えない


# ---------- #6：回答拒否は解決に数えない ----------

def test_llm_refusal_not_counted_as_solved(client, monkeypatch):
    _llm_spy(monkeypatch, [], {"text": "x", "raw": "x", "trace": [], "model": "m", "refusal": True})
    sid = _new_session(client)
    r = _turn(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "llm"
    assert r["solved"] is False


# ---------- #7：AI がレート制限でも、兜底回答（公式 FAQ）は表示する ----------

def test_llm_rate_limited_keeps_faq_fallback(client, monkeypatch):
    calls = []
    _llm_spy(monkeypatch, calls)
    monkeypatch.setattr(main, "CHAT_RATE_PER_MIN", 0)
    sid = _new_session(client)
    r = _turn(client, sid, "送料はいくらですか")
    assert calls == []
    assert r["source"] == "faq"
    assert "kb-q" in r["reply"] or "card" in r["reply"]   # FAQ 原文・商品カードが残る
    assert "リクエストが多すぎます" in r["reply"]           # 理由は注記
    assert "有人対応" in r["quick"]


# ---------- #2：壊れた knowledge.json でも直前の版で動き続ける ----------

def test_load_kb_survives_corrupt_file(monkeypatch, tmp_path):
    import os
    p = tmp_path / "knowledge.json"
    p.write_text(json.dumps({"shop": {"name": "店A"}, "faqs": [], "products": [], "pages": []}), encoding="utf-8")
    monkeypatch.setattr(main, "KB_PATH", p)
    monkeypatch.setattr(main, "_kb_cache", {"mtime": None, "data": None, "prompt": "", "engine": None})
    assert main.load_kb()["shop"]["name"] == "店A"
    p.write_text('{"shop": {"name": "途中', encoding="utf-8")          # 書き込み途中の状態
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 10))
    assert main.load_kb()["shop"]["name"] == "店A"                     # 直前の版を使う
    assert main.get_engine() is not None
    p.unlink()
    assert main.load_kb()["faqs"] == []                                # ファイルが無くても動く
    assert main.get_engine() is not None


# ---------- #10：空の会話は 1 日で削除 ----------

def test_empty_sessions_purged(client):
    old = main.time.time() - main.EMPTY_SESSION_TTL - 10
    empty = _new_session(client)
    used = _new_session(client)
    _turn(client, used, "こんにちは")
    with main.db() as conn:
        conn.execute("UPDATE sessions SET created_at = ?", (old,))
    main.purge_old_sessions()
    with main.db() as conn:
        ids = {r["id"] for r in conn.execute("SELECT id FROM sessions")}
    assert empty not in ids
    assert used in ids                                      # メッセージのある会話は保存期間まで残る


# ---------- #11：AI クライアントを再利用する ----------

def test_llm_client_reused(monkeypatch):
    key = {"v": "k1"}
    monkeypatch.setattr(main, "current_api_key", lambda: key["v"])
    monkeypatch.setattr(main, "current_base_url", lambda: "")
    monkeypatch.setattr(main, "_llm_clients", {})
    a = main._llm_client()
    assert main._llm_client() is a
    key["v"] = "k2"                                         # キーを変えたら作り直す
    assert main._llm_client() is not a
    assert len(main._llm_clients) == 1
