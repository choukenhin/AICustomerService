"""API の結合テスト（FastAPI TestClient）。improvements #16。

AI キー無しでルールエンジン経路を検証する。独立した一時 DB を使い、本番データに触れない。
重点：
  - 保存型 XSS の入口だった公開書き込み API が存在しないこと（#1/#2）
  - セキュリティヘッダ（CSP）が付くこと（#1）
  - サーバー側ターン処理・本人確認・評価が機能すること（#5/#7）
"""

import json
import re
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
# 開発者の backend/.env に SMTP が設定されていても、テストでは本物のメールを送らない（.env は既存の環境変数を上書きしない）
for _k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "NOTIFY_EMAIL_FROM", "NOTIFY_EMAIL_TO", "PUBLIC_BASE_URL", "LLM_PRICES_JSON",
           "RAKUTEN_SERVICE_SECRET", "RAKUTEN_LICENSE_KEY", "RAKUTEN_SHOP_ID", "RAKUTEN_RMESSE_URL"):
    os.environ[_k] = ""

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


def _submit(client, sid, res, body="担当者に相談したいです", email="", consent=None):
    """v15：turn の応答に出たお問い合わせフォームを送信する。"""
    data = {"message_id": res["message_id"], "body": body, "email": email}
    data["consent"] = bool(email) if consent is None else consent
    return client.post(f"/api/sessions/{sid}/inquiry", json=data)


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


def test_v14_unknown_order_told_and_limit_kept_per_session(client):
    sid = _new_session(client)
    r = _turn(client, sid, "注文照会 999999")
    assert "見つかりませんでした" in r["reply"]       # 存在しない番号はその場で伝える
    for no in ("999998", "999997"):
        r = _turn(client, sid, no)
    assert "お問い合わせフォーム" in r["reply"]       # 3 回目で打ち切り
    with main.db() as conn:
        row = conn.execute("SELECT order_fails, pending FROM sessions WHERE id = ?", (sid,)).fetchone()
    assert json.loads(row["order_fails"]) == {"orderNo": 3} and row["pending"] is None
    # 注文照会をやり直しても回数は戻らない（存在する注文でも照会させない）
    r = _turn(client, sid, "注文照会 100001")
    assert "本人確認ができませんでした" in r["reply"]
    # 別の会話は影響を受けない
    sid2 = _new_session(client)
    assert "メールアドレス" in _turn(client, sid2, "注文照会 100001")["reply"]


def test_v14_email_fails_counted_across_queries(client):
    sid = _new_session(client)
    _turn(client, sid, "注文照会 100001")
    for _ in range(3):
        r = _turn(client, sid, "wrong@example.com")
    assert "本人確認ができませんでした" in r["reply"]
    _turn(client, sid, "注文照会 100001")
    r = _turn(client, sid, "tanaka@example.com")
    assert "PVC手袋" not in r["reply"]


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
    assert r["form"] == {"status": "open", "lang": "ja"}
    client.post("/api/admin/login", json={"username": "admin", "password": "test-admin-pass"})
    assert client.get("/api/admin/tickets").json()["items"] == []      # v15：フォームを送信するまでチケットは無い
    assert _submit(client, sid, r).status_code == 200
    tickets = client.get("/api/admin/tickets").json()["items"]
    assert [t["reason"] for t in tickets] == ["返品・クレーム"]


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


# ---------- 冗長コード整理：/turn と /turn/stream が同じ前後処理（_llm_guard）を通る ----------

def test_stream_llm_failure_refunds_and_falls_back(client, monkeypatch, caplog):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    def _boom(h, s, info=None):
        yield "途中"
        raise RuntimeError("stream down")
    monkeypatch.setattr(main, "_stream_llm", _boom)
    sid = _new_session(client)
    with caplog.at_level("WARNING", logger="ai-support"):
        r = _stream(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "rule"                           # ルール回答に切り替わる
    assert _llm_used_today() == 0                          # 失敗は数えない
    assert "stream down" in caplog.text


def test_stream_busy_and_daily_limit(client, monkeypatch):
    import threading
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_stream_llm", lambda h, s, info=None: iter(["AI"]))
    sid = _new_session(client)
    sem = threading.BoundedSemaphore(1)
    sem.acquire()                                          # 同時呼び出しの空きを 0 にする
    monkeypatch.setattr(main, "_llm_slots", sem)
    r = _stream(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "rule" and "混み合" in r["reply"]
    monkeypatch.setattr(main, "_llm_slots", threading.BoundedSemaphore(1))
    monkeypatch.setattr(main, "LLM_DAILY_LIMIT", 1)
    assert _stream(client, sid, "よくわからない曖昧な質問です")["source"] == "llm"
    r = _stream(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "rule" and "上限" in r["reply"]
    assert _llm_used_today() == 1
    assert main._llm_slots.acquire(blocking=False)         # 枠は毎回返されている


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
    # % _ はワイルドカードではなく文字として検索する
    assert client.get("/api/admin/sessions", params={"q": "%"}).json()["items"] == []
    assert client.get("/api/admin/sessions", params={"q": "_"}).json()["items"] == []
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
    _turn(client, sid2, "注文照会 100001")                 # メールアドレス待ち
    r = _turn(client, sid2, "商品でかぶれた")
    assert r["handover"] is True
    sid3 = _new_session(client)
    r = _turn(client, sid3, "返金したい")                   # v6：返金は即座に有人対応へ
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
    assert "お問い合わせフォーム" in r["reply"]              # 空の本文ではなく定型文で案内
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


# ---------- v6：注文は DB から読む ----------

def _import(client, body):
    return client.post("/api/admin/orders/import", json=body)


_NEW_ORDER = {"order_no": "300001", "email": "Kato@Example.com", "status": "発送済み",
              "carrier": "ヤマト運輸", "tracking_no": "9999-0000-1111", "total": 5000,
              "ordered_at": "2026-11-26T10:00:00",
              "items": [{"sku": "PVC-CL-M-1000", "name": "PVC手袋 透明 M 1000枚", "unit_price": 2500, "qty": 2}],
              "events": [{"at": "2026-11-26T10:00:00", "text": "ご注文受付"},
                         {"at": "2026-11-26T15:00:00", "text": "江東区倉庫より出荷"}]}


def test_demo_orders_seeded_in_development(client):
    with main.db() as conn:
        nos = [r[0] for r in conn.execute("SELECT order_no FROM orders ORDER BY order_no")]
        assert nos == main.orders.DEMO_ORDER_NOS
        assert conn.execute("SELECT COUNT(*) FROM order_items WHERE order_no = '100004'").fetchone()[0] == 2


def test_order_added_to_db_is_visible_without_restart(client):
    sid = _new_session(client)
    _turn(client, sid, "こんにちは")                         # エンジンを作らせておく（キャッシュ済み）
    _login(client)
    assert _import(client, {"orders": [_NEW_ORDER]}).json()["inserted"] == 1
    r = _turn(client, sid, "注文照会 300001")
    assert "メールアドレス" in r["reply"]
    r = _turn(client, sid, "kato@example.com")               # 大文字小文字は区別しない
    assert "PVC手袋 透明 M 1000枚 × 2" in r["reply"] and "¥5,000" in r["reply"]
    r = _turn(client, sid, "配送状況 300001")                 # 本人確認済み → 再確認しない
    assert "9999-0000-1111" in r["reply"] and "11/26 江東区倉庫より出荷" in r["reply"]


def test_verified_after_order_no_correction(client):
    sid = _new_session(client)
    _turn(client, sid, "注文照会 999999")
    _turn(client, sid, "100001")                             # 注文番号を訂正
    assert "PVC手袋" in _turn(client, sid, "tanaka@example.com")["reply"]
    with main.db() as conn:
        v = conn.execute("SELECT verified FROM sessions WHERE id = ?", (sid,)).fetchone()[0]
    assert json.loads(v) == ["100001"]


def test_refund_creates_handover_ticket(client):
    sid = _new_session(client)
    r = _turn(client, sid, "注文100003を返金してほしい")
    assert r["handover"] is True and "担当者" in r["reply"]
    assert _submit(client, sid, r, body="100003 の返金をお願いします").status_code == 200
    _login(client)
    t = [t for t in client.get("/api/admin/tickets").json()["items"] if t["session_id"] == sid]
    assert [x["reason"] for x in t] == ["返金申請"]
    assert "100003" in t[0]["detail"]


def test_admin_order_api_requires_login(client):
    for path in ("/api/admin/orders", "/api/admin/orders/100001", "/api/admin/products"):
        assert client.get(path).status_code == 401, path
    assert _import(client, {"orders": [_NEW_ORDER]}).status_code == 401


def test_admin_order_list_masks_email(client):
    _login(client)
    data = client.get("/api/admin/orders").json()
    assert data["total"] == len(main.orders.DEMO_ORDERS)
    row = next(o for o in data["items"] if o["order_no"] == "100001")
    assert row["email"] == "ta****@example.com"
    assert "tanaka@example.com" not in json.dumps(data)
    multi = next(o for o in data["items"] if o["order_no"] == "100004")
    assert multi["product"].endswith("他 1 点")
    assert [o["order_no"] for o in client.get("/api/admin/orders?q=tanaka").json()["items"]] == ["100001"]
    assert [o["order_no"] for o in client.get("/api/admin/orders?q=ゴミ袋").json()["items"]] == ["100004", "100003"]
    assert client.get("/api/admin/orders?status=不明").status_code == 400
    d = client.get("/api/admin/orders/100001").json()
    assert d["email"] == "tanaka@example.com" and d["items"][0]["qty"] == 1 and len(d["events"]) == 4
    assert client.get("/api/admin/orders/999999").status_code == 404
    assert len(client.get("/api/admin/products").json()["items"]) == len(main.orders.DEMO_PRODUCTS)


def test_import_updates_and_replaces_items(client):
    _login(client)
    upd = {**_NEW_ORDER, "order_no": "100001", "status": "配達完了",
           "items": [{"name": "新商品", "unit_price": 100, "qty": 3}], "events": []}
    r = _import(client, {"products": [{"sku": "NEW-1", "name": "新商品", "price": 100}], "orders": [upd]}).json()
    assert r == {"ok": True, "products": 1, "inserted": 0, "updated": 1}
    d = client.get("/api/admin/orders/100001").json()
    assert d["status"] == "配達完了" and [i["name"] for i in d["items"]] == ["新商品"] and d["events"] == []
    assert d["email"] == "kato@example.com"                  # 小文字で保存


@pytest.mark.parametrize("bad", [
    {"order_no": "12345"},                                   # 6 桁でない
    {"status": "返金済み"},                                   # 不正なステータス
    {"items": []},                                           # 明細なし
    {"email": "no-at-mark"},                                 # メール形式
    {"total": -1},
    {"ordered_at": "昨日"},
])
def test_import_rejects_invalid_and_saves_nothing(client, bad):
    _login(client)
    ok = {**_NEW_ORDER, "order_no": "300002"}
    r = _import(client, {"orders": [ok, {**_NEW_ORDER, **bad}]})
    assert r.status_code == 422
    assert client.get("/api/admin/orders/300002").status_code == 404   # 1 件目も保存しない


def test_import_rejects_too_many(client):
    _login(client)
    many = [{**_NEW_ORDER, "order_no": f"{400000 + i}"} for i in range(main.ORDER_IMPORT_MAX + 1)]
    assert _import(client, {"orders": many}).status_code == 422


def test_init_db_drops_old_refund_pending(client):
    sid = _new_session(client)
    old = {"intent": "refund", "need": "confirm", "slots": {"orderNo": "100003"}, "lang": "ja"}
    with main.db() as conn:
        conn.execute("UPDATE sessions SET pending = ? WHERE id = ?", (json.dumps(old), sid))
    main.init_db()
    with main.db() as conn:
        assert conn.execute("SELECT pending FROM sessions WHERE id = ?", (sid,)).fetchone()[0] is None
    r = _turn(client, sid, "申請する")                       # 旧フローの「申請する」でもエラーにならない
    assert r["handover"] is False and r["reply"]


def test_demo_seed_runs_once(client):
    with main.db() as conn:
        conn.execute("DELETE FROM orders")
    main.init_db()                                          # 管理者が消した注文は再投入しない
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


def test_no_demo_seed_when_disabled(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "prod.db")
    monkeypatch.setattr(main, "SEED_DEMO_ORDERS", False)    # 本番の既定
    main.init_db()
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0


def test_wrong_then_correct_order_no_full_stack(client, monkeypatch):
    # 実際の会話ログの再現：桁数違い → 正しい番号。AI キーがあっても AI に回さない
    calls = []
    _llm_spy(monkeypatch, calls)
    sid = _new_session(client)
    _turn(client, sid, "注文状況を確認したい")
    r = _turn(client, sid, "1000001")
    assert "7 桁" in r["reply"]
    r = _turn(client, sid, "100001")
    assert "メールアドレス" in r["reply"]
    assert "PVC手袋" in _turn(client, sid, "tanaka@example.com")["reply"]
    assert calls == []


# ---------- EC サイトのチャットウィジェット（js/widget.js）・会話の復元（#28/#29） ----------

def test_customer_page_embeddable_only_by_allowed_origins(client, monkeypatch):
    monkeypatch.setattr(main, "EMBED_ALLOWED_ORIGINS", ["https://iimono.co.jp", "https://www.iimono.co.jp"])
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    assert "frame-ancestors 'self' https://iimono.co.jp https://www.iimono.co.jp" in csp
    assert "x-frame-options" not in {k.lower() for k in r.headers}   # 許可リストを書けないので付けない
    assert "script-src 'self'" in csp                                 # 他の制限はそのまま


def test_admin_and_api_never_embeddable(client, monkeypatch):
    monkeypatch.setattr(main, "EMBED_ALLOWED_ORIGINS", ["https://iimono.co.jp"])
    for path in ("/admin/login", "/api/status", "/js/app.js"):
        r = client.get(path)
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"], path
        assert r.headers["x-frame-options"] == "DENY", path


def test_customer_page_embed_default_self_only(client, monkeypatch):
    monkeypatch.setattr(main, "EMBED_ALLOWED_ORIGINS", [])
    assert "frame-ancestors 'self';" in client.get("/").headers["content-security-policy"] + ";"


def test_embed_origins_parsing_rejects_invalid_values():
    got = main._parse_origins("https://iimono.co.jp/, https://*.example.com  http://127.0.0.1:8001 "
                              "javascript:alert(1) https://evil.com;script-src * 'unsafe-inline'")
    assert got == ["https://iimono.co.jp", "https://*.example.com", "http://127.0.0.1:8001"]


def test_widget_script_served(client):
    r = client.get("/js/widget.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert "?embed=1" in r.text


def test_widget_demo_page_in_development(client):
    r = client.get("/widget-demo")
    assert r.status_code == 200
    assert "/js/widget.js?v=" in r.text
    assert "/css/widget-demo.css?v=" in r.text
    assert "style=" not in r.text and "<style" not in r.text      # CSP（style-src 'self'）に反するインライン指定が無い


def test_session_messages_restores_conversation(client):
    sid = _new_session(client)
    assert client.get(f"/api/sessions/{sid}/history").json()["messages"] == []
    res = _turn(client, sid, "送料はいくらですか？<b>x</b>")
    msgs = client.get(f"/api/sessions/{sid}/history").json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "bot"]
    assert msgs[0]["content"] == "送料はいくらですか？<b>x</b>"      # お客様の入力は原文（画面側でエスケープ）
    assert msgs[1]["content"] == res["reply"]
    assert msgs[1]["id"] == res["message_id"]
    assert msgs[1]["solved"] is res["solved"] and msgs[1]["feedback"] is None
    # 分析データ（処理フロー・意図など）は公開 API では返さない
    assert all(set(m) <= {"id", "role", "content", "created_at", "solved", "feedback"} for m in msgs)


def test_session_messages_reflects_feedback(client):
    sid = _new_session(client)
    res = _turn(client, sid, "送料はいくらですか？")
    assert res["solved"]
    client.post(f"/api/sessions/{sid}/feedback", json={"message_id": res["message_id"], "helpful": True})
    bot = client.get(f"/api/sessions/{sid}/history").json()["messages"][-1]
    assert bot["feedback"] == 1


def test_session_messages_unknown_or_expired(client, monkeypatch):
    assert client.get("/api/sessions/no-such-session/history").status_code == 404
    sid = _new_session(client)
    _turn(client, sid, "こんにちは")
    with main.db() as conn:
        conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?",
                     (main.time.time() - (main.SESSION_RESUME_MINUTES * 60 + 5), sid))
    assert client.get(f"/api/sessions/{sid}/history").status_code == 404
    monkeypatch.setattr(main, "SESSION_RESUME_MINUTES", 0)              # 0 = 復元しない
    assert client.get(f"/api/sessions/{_new_session(client)}/history").status_code == 404


def test_session_messages_rate_limited(client):
    sid = _new_session(client)
    codes = [client.get(f"/api/sessions/{sid}/history").status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


# ---------- v9：ナレッジの手動登録（取得分とは別に保存し、読み込み時に合わせる） ----------

SHIP_Q = "送料はいくらですか？"


def _faq_key(q):
    return main.kb_manual.faq_key(q)


def test_kb_manual_requires_admin(client):
    assert client.get("/api/admin/knowledge/manual").status_code == 401
    assert client.post("/api/admin/knowledge/manual", json={"kind": "add", "q": "Q", "a": "A"}).status_code == 401


def test_kb_manual_add_is_used_for_answers(client):
    _login(client)
    r = client.post("/api/admin/knowledge/manual",
                    json={"kind": "add", "q": "定休日はいつですか？", "a": "土日祝日です。<b>x</b>"})
    assert r.status_code == 200, r.text
    kb = client.get("/api/admin/knowledge").json()
    assert kb["faqs"][0]["q"] == "定休日はいつですか？" and kb["faqs"][0]["source"] == "manual"
    assert kb["manual"]["added"] == 1
    prompt = main.kb_system_prompt()                                  # AI の根拠にも入る（優先の節）
    assert prompt.index("## 店舗からの最新情報") < prompt.index("Q: 定休日はいつですか？") < prompt.index("## よくあるご質問")
    res = _turn(client, _new_session(client), "定休日はいつですか？")
    assert "土日祝日です。" in res["reply"]
    assert "<b>x</b>" not in res["reply"] and "&lt;b&gt;" in res["reply"]   # 回答はテキストとしてエスケープ
    assert "店舗登録の FAQ より</div>" in res["reply"]               # カテゴリ未入力なら「 · カテゴリ」を付けない


def test_kb_manual_override_and_restore(client):
    _login(client)
    r = client.post("/api/admin/knowledge/manual",
                    json={"kind": "override", "target_key": _faq_key(SHIP_Q), "a": "全国一律 800 円です。"})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    res = _turn(client, _new_session(client), SHIP_Q)
    assert "全国一律 800 円です。" in res["reply"] and "店舗登録の FAQ より" in res["reply"]
    items = client.get("/api/admin/knowledge/manual").json()["items"]
    assert items[0]["target_q"] == SHIP_Q and "5,000円以上" in items[0]["target_a"] and not items[0]["missing"]
    # 同じ FAQ に 2 つ目の設定は不可
    assert client.post("/api/admin/knowledge/manual",
                       json={"kind": "hide", "target_key": _faq_key(SHIP_Q)}).status_code == 409
    # 無効にすると公式の回答に戻る → 削除しても同じ
    assert client.patch(f"/api/admin/knowledge/manual/{rid}", json={"enabled": False}).status_code == 200
    assert "5,000円以上" in _turn(client, _new_session(client), SHIP_Q)["reply"]
    assert client.delete(f"/api/admin/knowledge/manual/{rid}").status_code == 200
    assert client.get("/api/admin/knowledge/manual").json()["items"] == []


def test_kb_manual_hide(client):
    _login(client)
    assert client.post("/api/admin/knowledge/manual",
                       json={"kind": "hide", "target_key": _faq_key(SHIP_Q)}).status_code == 200
    kb = client.get("/api/admin/knowledge").json()
    assert SHIP_Q not in [f["q"] for f in kb["faqs"]] and kb["manual"]["hidden"] == 1
    assert f"Q[送料について]: {SHIP_Q}" not in main.kb_system_prompt()   # FAQ 欄から消える（店舗情報ページの本文は別）


def test_kb_manual_validation(client):
    _login(client)
    post = lambda body: client.post("/api/admin/knowledge/manual", json=body)
    assert post({"kind": "add", "q": " ", "a": "A"}).status_code == 400
    assert post({"kind": "add", "q": "Q", "a": "x" * 3001}).status_code == 422
    assert post({"kind": "override", "target_key": "0000000000000000", "a": "A"}).status_code == 404
    assert post({"kind": "override", "target_key": _faq_key(SHIP_Q), "a": ""}).status_code == 400
    rid = post({"kind": "add", "q": "Q", "a": "A"}).json()["id"]
    assert client.patch(f"/api/admin/knowledge/manual/{rid}", json={"a": ""}).status_code == 400
    assert client.patch("/api/admin/knowledge/manual/99999", json={"a": "B"}).status_code == 404
    assert client.delete("/api/admin/knowledge/manual/99999").status_code == 404


def test_kb_manual_limit(client, monkeypatch):
    _login(client)
    monkeypatch.setattr(main.kb_manual, "MAX_ROWS", 1)
    assert client.post("/api/admin/knowledge/manual", json={"kind": "add", "q": "Q1", "a": "A"}).status_code == 200
    assert client.post("/api/admin/knowledge/manual", json={"kind": "add", "q": "Q2", "a": "A"}).status_code == 400


def test_kb_manual_survives_recrawl(client, monkeypatch, tmp_path):
    # 再取得（knowledge.json の置き換え）後も手動登録は残り、合わせ直される
    import os
    p = tmp_path / "knowledge.json"
    data = json.loads(main.KB_PATH.read_text(encoding="utf-8"))
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(main, "KB_PATH", p)
    _login(client)
    client.post("/api/admin/knowledge/manual", json={"kind": "add", "q": "定休日はいつですか？", "a": "土日祝日です。"})
    client.post("/api/admin/knowledge/manual",
                json={"kind": "override", "target_key": _faq_key(SHIP_Q), "a": "全国一律 800 円です。"})
    # 公式サイト側で送料の FAQ の質問文が変わった想定で再取得
    for f in data["faqs"]:
        if f["q"] == SHIP_Q:
            f["q"] = "送料について教えてください"
    data["crawled_at"] = "2099-01-01 00:00:00"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.utime(p, (p.stat().st_atime, p.stat().st_mtime + 10))
    kb = client.get("/api/admin/knowledge").json()
    assert kb["crawled_at"] == "2099-01-01 00:00:00"
    assert kb["faqs"][0]["q"] == "定休日はいつですか？"              # 追加分は残る
    items = {r["kind"]: r for r in client.get("/api/admin/knowledge/manual").json()["items"]}
    assert items["override"]["missing"] is True                     # 対象が見つからないことを表示できる
    assert items["override"]["target_q"] == SHIP_Q


# ---------- v10：👎 評価のある会話の絞り込み ----------

def test_sessions_filter_by_bad_feedback(client):
    _login(client)
    s_bad, s_good, s_none = _new_session(client), _new_session(client), _new_session(client)
    r_bad = _turn(client, s_bad, "送料はいくらですか？")
    r_good = _turn(client, s_good, "送料はいくらですか？")
    _turn(client, s_none, "送料はいくらですか？")
    client.post(f"/api/sessions/{s_bad}/feedback", json={"message_id": r_bad["message_id"], "helpful": False})
    client.post(f"/api/sessions/{s_good}/feedback", json={"message_id": r_good["message_id"], "helpful": True})

    items = {s["id"]: s for s in client.get("/api/admin/sessions").json()["items"]}
    assert (items[s_bad]["fb_bad"], items[s_good]["fb_bad"], items[s_none]["fb_bad"]) == (1, 0, 0)
    only_bad = client.get("/api/admin/sessions?feedback=bad").json()["items"]
    assert [s["id"] for s in only_bad] == [s_bad]
    assert client.get("/api/admin/sessions?feedback=xxx").status_code == 422
    st = client.get("/api/admin/stats").json()["stats"]
    assert (st["feedback_bad"], st["feedback_count"], st["satisfaction"]) == (1, 2, 50)
    # 会話詳細のメッセージに評価が入っている（管理画面が 👎 を表示する元データ）
    bot = client.get(f"/api/admin/sessions/{s_bad}").json()["messages"][-1]
    assert bot["role"] == "bot" and bot["meta"]["feedback"] == 0
    assert bot["id"] == r_bad["message_id"]


# ---------- v11：改善候補（TODO #19 の残り。👎・答えられなかった質問） ----------

def _gap_setup(client):
    """未識別 ×3（似た言い回し 2 + 別の質問 1）、👎 の FAQ 回答 ×1、対象外（挨拶・有人対応・入力待ち）を作る。"""
    _login(client)
    s1, s2, s3 = _new_session(client), _new_session(client), _new_session(client)
    a = _turn(client, s1, "駐車場はありますか？")
    b = _turn(client, s2, "駐車場ありますか")
    c = _turn(client, s3, "ペットは連れて行けますか？")
    d = _turn(client, s1, "送料はいくらですか？")
    client.post(f"/api/sessions/{s1}/feedback", json={"message_id": d["message_id"], "helpful": False})
    _turn(client, s2, "こんにちは")                     # 挨拶（solved=false だが候補にしない）
    _turn(client, s2, "担当者と話したい")               # 有人対応
    _turn(client, s3, "注文状況を確認したい")           # 注文番号の入力待ち
    return {"s1": s1, "s2": s2, "s3": s3, "a": a["message_id"], "b": b["message_id"],
            "c": c["message_id"], "d": d["message_id"]}


def test_kb_gaps_requires_admin(client):
    assert client.get("/api/admin/kb-gaps").status_code == 401
    assert client.post("/api/admin/messages/review", json={"ids": [1], "status": "ignored"}).status_code == 401
    assert client.post("/api/admin/kb-gaps/topics", json={}).status_code == 401


def test_kb_gaps_definition_and_grouping(client):
    ids = _gap_setup(client)
    data = client.get("/api/admin/kb-gaps").json()
    assert data["total"] == 4                               # 挨拶・有人対応・入力待ちは入らない
    groups = data["items"]
    top = groups[0]
    assert top["count"] == 2 and top["unanswered"] == 2 and top["bad"] == 0
    assert set(top["message_ids"]) == {ids["a"], ids["b"]}  # 似た言い回しは 1 行にまとまる
    assert top["variant_count"] == 1
    bad = next(g for g in groups if ids["d"] in g["message_ids"])
    assert bad["bad"] == 1 and bad["near_faq"]["q"] == "送料はいくらですか？"
    # 同じ文だけでまとめると別の行
    text_groups = client.get("/api/admin/kb-gaps?group=text").json()["items"]
    assert len(text_groups) == 4
    # 種別の絞り込み
    assert client.get("/api/admin/kb-gaps?kind=bad").json()["total"] == 1
    assert client.get("/api/admin/kb-gaps?kind=unanswered").json()["total"] == 3
    assert client.get("/api/admin/kb-gaps?group=xxx").status_code == 422


def test_kb_gaps_period_filter(client):
    ids = _gap_setup(client)
    with main.db() as conn:                                  # 1 件を 40 日前にする
        conn.execute("UPDATE messages SET created_at = created_at - 40 * 86400 WHERE id = ?", (ids["c"],))
    assert client.get("/api/admin/kb-gaps?days=30").json()["total"] == 3
    assert client.get("/api/admin/kb-gaps?days=0").json()["total"] == 4


def test_review_ignore_and_reopen(client):
    ids = _gap_setup(client)
    r = client.post("/api/admin/messages/review", json={"ids": [ids["c"], 999999], "status": "ignored"})
    assert r.json()["updated"] == 1                          # 存在しない ID は無視
    assert ids["c"] not in sum((g["message_ids"] for g in client.get("/api/admin/kb-gaps").json()["items"]), [])
    all_items = client.get("/api/admin/kb-gaps?status=all").json()["items"]
    g = next(g for g in all_items if ids["c"] in g["message_ids"])
    assert g["status"] == {"open": 0, "resolved": 0, "ignored": 1}
    bot = client.get(f"/api/admin/sessions/{ids['s3']}").json()["messages"]
    m = next(x for x in bot if x["id"] == ids["c"])
    assert m["meta"]["review"]["status"] == "ignored" and m["gap"] == ["unanswered"]
    client.post("/api/admin/messages/review", json={"ids": [ids["c"]], "status": "open"})
    assert client.get("/api/admin/kb-gaps").json()["total"] == 4
    assert client.post("/api/admin/messages/review", json={"ids": [], "status": "open"}).status_code == 422
    assert client.post("/api/admin/messages/review", json={"ids": [1], "status": "done"}).status_code == 422


def test_review_keeps_feedback_and_feedback_keeps_review(client):
    ids = _gap_setup(client)
    client.post("/api/admin/messages/review", json={"ids": [ids["d"]], "status": "ignored"})
    client.post(f"/api/sessions/{ids['s1']}/feedback", json={"message_id": ids["d"], "helpful": False})
    m = next(x for x in client.get(f"/api/admin/sessions/{ids['s1']}").json()["messages"] if x["id"] == ids["d"])
    assert m["meta"]["feedback"] == 0 and m["meta"]["review"]["status"] == "ignored"


def test_faq_from_gap_resolves_messages(client):
    ids = _gap_setup(client)
    r = client.post("/api/admin/knowledge/manual", json={
        "kind": "add", "q": "駐車場はありますか？", "a": "店舗はございません（通販専門です）。",
        "source_message_ids": [ids["a"], ids["b"]]})
    assert r.status_code == 200
    rid = r.json()["id"]
    open_ids = sum((g["message_ids"] for g in client.get("/api/admin/kb-gaps").json()["items"]), [])
    assert ids["a"] not in open_ids and ids["b"] not in open_ids
    m = next(x for x in client.get(f"/api/admin/sessions/{ids['s1']}").json()["messages"] if x["id"] == ids["a"])
    assert m["meta"]["review"] == {**m["meta"]["review"], "status": "resolved", "action": "faq_add", "manual_id": rid}
    # 二期：手動登録の一覧に、もとになった質問が付く
    row = next(x for x in client.get("/api/admin/knowledge/manual").json()["items"] if x["id"] == rid)
    assert row["sources"]["count"] == 2
    assert {i["question"] for i in row["sources"]["items"]} == {"駐車場はありますか？", "駐車場ありますか"}
    # 編集（PATCH）でも対応済みにできる
    r = client.patch(f"/api/admin/knowledge/manual/{rid}", json={"source_message_ids": [ids["c"]]})
    assert r.status_code == 200
    m = next(x for x in client.get(f"/api/admin/sessions/{ids['s3']}").json()["messages"] if x["id"] == ids["c"])
    assert m["meta"]["review"]["action"] == "faq_edit"


def test_override_from_bad_feedback_resolves(client):
    ids = _gap_setup(client)
    r = client.post("/api/admin/knowledge/manual", json={
        "kind": "override", "target_key": _faq_key(SHIP_Q), "a": "全国一律 580 円です。",
        "source_message_ids": [ids["d"]]})
    assert r.status_code == 200
    assert client.get("/api/admin/kb-gaps?kind=bad").json()["total"] == 0
    assert client.get("/api/admin/kb-gaps?kind=bad&status=all").json()["total"] == 1


def test_sessions_gap_filters_and_stats(client):
    ids = _gap_setup(client)
    get = lambda f: {s["id"] for s in client.get(f"/api/admin/sessions?feedback={f}").json()["items"]}
    assert get("gaps_open") == {ids["s1"], ids["s2"], ids["s3"]}
    assert get("bad_open") == {ids["s1"]}
    assert get("unanswered_open") == {ids["s1"], ids["s2"], ids["s3"]}
    items = {s["id"]: s for s in client.get("/api/admin/sessions").json()["items"]}
    assert (items[ids["s1"]]["gaps_open"], items[ids["s2"]]["gaps_open"]) == (2, 1)
    st = client.get("/api/admin/stats").json()["stats"]
    assert (st["gaps_open"], st["feedback_bad_open"]) == (4, 1)
    assert st["unanswered_open"] == 3
    client.post("/api/admin/messages/review", json={"ids": [ids["d"]], "status": "resolved"})
    assert get("bad_open") == set()
    assert get("bad") == {ids["s1"]}                         # 「👎 すべて」は対応済みも含む
    st = client.get("/api/admin/stats").json()["stats"]
    assert (st["gaps_open"], st["feedback_bad_open"]) == (3, 0)


def test_session_detail_marks_gap_kinds(client):
    ids = _gap_setup(client)
    msgs = client.get(f"/api/admin/sessions/{ids['s2']}").json()["messages"]
    bots = [m for m in msgs if m["role"] == "bot"]
    assert [m["gap"] for m in bots] == [["unanswered"], [], []]    # 未識別 / 挨拶 / 有人対応


def test_llm_refusal_counts_as_unanswered(client, monkeypatch):
    _login(client)
    monkeypatch.setattr(main, "current_api_key", lambda: "sk-test")
    monkeypatch.setattr(main, "_run_llm", lambda hist, simple: {
        "text": "お答えできません", "raw": "お答えできません", "trace": [], "model": "m", "refusal": True})
    sid = _new_session(client)
    r = _turn(client, sid, "送料はいくらですか？")
    assert r["source"] == "llm" and r["solved"] is False
    items = client.get("/api/admin/kb-gaps").json()["items"]
    assert items and items[0]["message_ids"] == [r["message_id"]] and items[0]["unanswered"] == 1


def test_kb_gaps_ai_topics(client, monkeypatch):
    ids = _gap_setup(client)
    assert client.post("/api/admin/kb-gaps/topics", json={}).status_code == 400     # AI 未接続
    sent = {}

    def fake_claude(key, base, system, messages, max_tokens=1024, purpose="test"):
        sent["prompt"] = messages[0]["content"]
        # 質問は件数順・同じ文は 1 回だけ。駐車場 2 件とペットを「来店」にまとめる
        lines = sent["prompt"].splitlines()
        nums = [int(l.split(".")[0]) for l in lines if "駐車場" in l or "ペット" in l]
        return '```json\n{"groups":[{"topic":"来店について","ids":%s},{"topic":"x","ids":[99, true]}]}\n```' % nums

    monkeypatch.setattr(main, "current_api_key", lambda: "sk-test")
    monkeypatch.setattr(main, "call_claude", fake_claude)
    r = client.post("/api/admin/kb-gaps/topics", json={"days": 30})
    assert r.status_code == 200 and r.json()["classified"] == 3
    assert len(sent["prompt"].splitlines()) == 4
    groups = client.get("/api/admin/kb-gaps?group=ai").json()["items"]
    top = groups[0]
    assert top["label"] == "来店について" and top["count"] == 3
    # 読み取れない出力は 502、保存済みの分類は変えない
    monkeypatch.setattr(main, "call_claude", lambda *a, **k: "すみません")
    assert client.post("/api/admin/kb-gaps/topics", json={}).status_code == 502
    assert client.get("/api/admin/kb-gaps?group=ai").json()["items"][0]["label"] == "来店について"
    assert client.delete("/api/admin/kb-gaps/topics").json()["ok"]
    assert client.get("/api/admin/kb-gaps?group=ai").json()["items"][0]["label"] is None


def test_kb_gaps_ai_masks_email(client, monkeypatch):
    _login(client)
    sid = _new_session(client)
    _turn(client, sid, "taro@example.com に連絡してもらえますか")
    sent = {}
    monkeypatch.setattr(main, "current_api_key", lambda: "sk-test")
    monkeypatch.setattr(main, "call_claude", lambda k, b, s, m, max_tokens=1024, purpose="test": sent.setdefault("p", m[0]["content"]) and '{"groups":[{"topic":"連絡","ids":[1]}]}')
    client.post("/api/admin/kb-gaps/topics", json={})
    assert "p" in sent and "taro@example.com" not in sent["p"] and main.EMAIL_MASK in sent["p"]


# ---------- bug-list.md B7：接続テストは https のみ ----------

def test_b7_settings_test_rejects_http(client, monkeypatch):
    _login(client)
    called = []
    monkeypatch.setattr(main, "ENV_BASE_URL", "")          # 環境変数で決まっていると画面の URL は使わない
    monkeypatch.setattr(main, "call_claude", lambda *a, **k: called.append(a) or "ok")
    r = client.post("/api/admin/settings/test", json={"api_key": "sk-ant-test", "base_url": "http://evil.example.com"})
    assert r.status_code == 400 and not called
    r = client.post("/api/admin/settings/test", json={"api_key": "sk-ant-test", "base_url": "https://proxy.example.com"})
    assert r.status_code == 200 and called[0][1] == "https://proxy.example.com"


# ---------- B8：お客様の評価と管理画面の対応状況が同時に書いても消し合わない ----------

def test_b8_feedback_and_review_concurrent(client):
    import threading
    _login(client)
    mids = []
    for _ in range(20):
        sid = _new_session(client)
        mids.append((sid, _turn(client, sid, "駐車場はありますか？")["message_id"]))

    def fb(sid, mid):
        client.post(f"/api/sessions/{sid}/feedback", json={"message_id": mid, "helpful": False})

    def rv(mid):
        with main.db() as conn:
            main._set_review(conn, [mid], "ignored")

    ths = []
    for sid, mid in mids:
        ths += [threading.Thread(target=fb, args=(sid, mid)), threading.Thread(target=rv, args=(mid,))]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    with main.db() as conn:
        for _, mid in mids:
            meta = json.loads(conn.execute("SELECT meta FROM messages WHERE id = ?", (mid,)).fetchone()[0])
            assert meta["feedback"] == 0 and meta["review"]["status"] == "ignored"
            assert "solved" in meta                                # 他のキーも残る


def test_b8_feedback_unknown_message_404(client):
    sid = _new_session(client)
    r = client.post(f"/api/sessions/{sid}/feedback", json={"message_id": 999999, "helpful": True})
    assert r.status_code == 404


# ---------- B9：1 日の AI 上限を同時アクセスで超えない ----------

def test_b9_daily_quota_is_atomic(client, monkeypatch):
    import threading
    monkeypatch.setattr(main, "LLM_DAILY_LIMIT", 5)
    ok, ng = [], []

    def hit():
        try:
            main.consume_daily_llm_quota()
            ok.append(1)
        except main.HTTPException:
            ng.append(1)

    ths = [threading.Thread(target=hit) for _ in range(30)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert len(ok) == 5 and len(ng) == 25
    assert _llm_used_today() == 5


# ---------- B10：AI のストリーミング回答中に切断されたら、途中までを AI 回答として保存する ----------

def test_b10_stream_disconnect_saves_partial_llm(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_stream_llm", lambda h, s, info=None: iter(["駐車場は", "ございません", "。以上"]))
    sid = _new_session(client)
    pending, verified, history = main._load_turn_state(sid)
    req = type("R", (), {"client": None})()
    sse = lambda o: o
    gen = main._stream_turn(sid, "駐車場はありますか？", req, pending, verified, history, sse)
    assert next(gen)["type"] == "delta"
    assert next(gen)["type"] == "delta"
    gen.close()                                               # お客様が画面を閉じた
    bot = client.get(f"/api/admin/sessions/{sid}", cookies=None)
    _login(client)
    bot = client.get(f"/api/admin/sessions/{sid}").json()["messages"][-1]
    assert bot["source"] == "llm" and bot["content"] == "駐車場はございません"
    assert bot["meta"]["raw"] == "駐車場はございません" and bot["meta"]["solved"] is False
    assert _llm_used_today() == 1                              # 費用は発生しているので戻さない


def test_b10_stream_disconnect_before_ai_text_keeps_rule(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_stream_llm", lambda h, s, info=None: iter(["x"]))
    sid = _new_session(client)
    pending, verified, history = main._load_turn_state(sid)
    gen = main._stream_turn(sid, "駐車場はありますか？", type("R", (), {"client": None})(),
                            pending, verified, history, lambda o: o)
    gen.close()                                               # 何も受け取る前に切断（生成前）
    _login(client)
    msgs = client.get(f"/api/admin/sessions/{sid}").json()["messages"]
    assert msgs == [] or msgs[-1]["source"] in ("rule", "faq")


# ---------- B11：受付番号が重なってもチケットを捨てない ----------

def test_b11_duplicate_ticket_id_is_renumbered(client, monkeypatch):
    ids = iter(["TFIXED", "TFIXED", "TOTHER"])
    monkeypatch.setattr(main.engine, "new_ticket_id", lambda: next(ids))
    s1, s2 = _new_session(client), _new_session(client)
    assert _submit(client, s1, _turn(client, s1, "担当者と話したい")).status_code == 200
    assert _submit(client, s2, _turn(client, s2, "担当者と話したい")).status_code == 200
    _login(client)
    items = client.get("/api/admin/tickets").json()["items"]
    assert len(items) == 2 and len({t["id"] for t in items}) == 2
    assert {t["session_id"] for t in items} == {s1, s2}


# ---------- v12：トークン使用量・推定費用 ----------

import llm_usage  # noqa: E402

_U = {"input_tokens": 1000, "output_tokens": 200, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 9000}


def _usage_rows():
    with main.db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM llm_usage ORDER BY id")]


def test_v12_usage_dict_and_cost():
    u = llm_usage.usage_dict(_U)
    assert u == {"input_tokens": 1000, "output_tokens": 200, "cache_write": 0, "cache_read": 9000}
    obj = type("U", (), {"input_tokens": 5, "output_tokens": 7, "cache_creation_input_tokens": None})()
    assert llm_usage.usage_dict(obj) == {"input_tokens": 5, "output_tokens": 7, "cache_write": 0, "cache_read": 0}
    assert llm_usage.usage_dict(None) is None and llm_usage.usage_dict({}) is None
    # Haiku 5.5：入力 1000×0.10 + 出力 200×0.50 + キャッシュ読込 9000×0.01（/100 万）
    assert llm_usage.cost_usd("claude-haiku-5-5", u) == pytest.approx((100 + 100 + 90) / 1e6)
    assert llm_usage.cost_usd("unknown-model", u) is None
    # プロンプトが 10 万トークンを超えると長文の単価になる
    big = {"input_tokens": 100_001, "output_tokens": 0, "cache_write": 0, "cache_read": 0}
    assert llm_usage.cost_usd("claude-haiku-5-5", big) == pytest.approx(100_001 * 0.50 / 1e6)
    w = {"input_tokens": 0, "output_tokens": 0, "cache_write": 1_000_000, "cache_read": 0}
    assert llm_usage.cost_usd("claude-sonnet-5-5", w) == pytest.approx(2.50)


def test_v12_price_override_env(monkeypatch):
    saved = dict(llm_usage.PRICES)
    try:
        monkeypatch.setenv("LLM_PRICES_JSON", '{"my-proxy-model": {"input": 1, "output": 2, "cache_write": 0, "cache_read": 0}}')
        llm_usage._load_price_overrides()
        assert llm_usage.cost_usd("my-proxy-model", {"input_tokens": 1_000_000, "output_tokens": 1_000_000,
                                                      "cache_write": 0, "cache_read": 0}) == pytest.approx(3)
        monkeypatch.setenv("LLM_PRICES_JSON", '{"bad": {"input": 1}}')   # 不正な値は無視（既定のまま）
        llm_usage._load_price_overrides()
        assert "bad" not in llm_usage.PRICES
        monkeypatch.setenv("LLM_PRICES_JSON", "not json")
        llm_usage._load_price_overrides()
    finally:
        llm_usage.PRICES.clear()
        llm_usage.PRICES.update(saved)


def test_v12_turn_records_usage_and_truncated_not_solved(client, monkeypatch):
    _llm_spy(monkeypatch, [], {"text": "途中", "raw": "途中", "trace": [], "model": "claude-haiku-5-5",
                               "usage": llm_usage.usage_dict(_U), "truncated": True})
    sid = _new_session(client)
    r = _turn(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "llm" and r["solved"] is False        # 文字数の上限で切れた回答は解決に数えない
    rows = _usage_rows()
    assert len(rows) == 1
    assert rows[0]["purpose"] == "answer" and rows[0]["session_id"] == sid and rows[0]["estimated"] == 0
    assert rows[0]["cache_read"] == 9000 and rows[0]["cost_usd"] == pytest.approx(290 / 1e6)


def test_v12_turn_without_usage_records_nothing(client, monkeypatch):
    _llm_spy(monkeypatch, [])
    _turn(client, _new_session(client), "よくわからない曖昧な質問です")
    assert _usage_rows() == []


def test_v12_stream_records_usage_and_truncated(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    def _fake(h, s, info=None):
        info["usage"] = llm_usage.usage_dict(_U)
        info["truncated"] = True
        return iter(["途中まで"])
    monkeypatch.setattr(main, "_stream_llm", _fake)
    sid = _new_session(client)
    r = _stream(client, sid, "よくわからない曖昧な質問です")
    assert r["source"] == "llm" and r["solved"] is False
    rows = _usage_rows()
    assert len(rows) == 1 and rows[0]["output_tokens"] == 200
    assert rows[0]["model"] in (main.agent.model_for(False), main.agent.model_for(True))


def test_v12_stream_disconnect_records_estimate(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_stream_llm", lambda h, s, info=None: iter(["駐車場は", "ございません", "。以上"]))
    sid = _new_session(client)
    model = main.agent.model_for(False)
    with main.db() as conn:          # 入力側は同じモデルの直近の記録から推定する
        llm_usage.record(conn, "answer", main.agent.model_for(True), llm_usage.usage_dict(_U))
        llm_usage.record(conn, "answer", model, llm_usage.usage_dict(_U))
    pending, verified, history = main._load_turn_state(sid)
    gen = main._stream_turn(sid, "駐車場はありますか？", type("R", (), {"client": None})(),
                            pending, verified, history, lambda o: o)
    next(gen); next(gen)
    gen.close()
    est = [r for r in _usage_rows() if r["estimated"]]
    assert len(est) == 1
    assert est[0]["output_tokens"] == len("駐車場はございません") and est[0]["input_tokens"] == 1000
    assert est[0]["cache_read"] == 9000 and est[0]["session_id"] == sid


def test_v12_call_claude_records_purpose(client, monkeypatch):
    class _Msgs:
        def create(self, **kw):
            return type("R", (), {"stop_reason": "end_turn", "usage": _U,
                                  "content": [type("B", (), {"type": "text", "text": "OK"})()]})()
    monkeypatch.setattr(main.anthropic, "Anthropic", lambda **kw: type("C", (), {"messages": _Msgs()})())
    assert main.call_claude("k", "", None, [{"role": "user", "content": "hi"}], purpose="classify") == "OK"
    rows = _usage_rows()
    assert len(rows) == 1 and rows[0]["purpose"] == "classify" and rows[0]["model"] == main.MODEL


def test_v12_admin_usage_summary_and_purge(client):
    import time as _t
    now = _t.time()
    with main.db() as conn:
        llm_usage.record(conn, "answer", "claude-haiku-5-5", llm_usage.usage_dict(_U), session_id="s1")
        llm_usage.record(conn, "test", "claude-haiku-5-5", llm_usage.usage_dict(_U))
        llm_usage.record(conn, "answer", "other-model", llm_usage.usage_dict(_U))
        conn.execute("INSERT INTO llm_usage(created_at, day, purpose, model) VALUES(?, '2000-01-01', 'answer', 'm')",
                     (now - (llm_usage.KEEP_DAYS + 1) * 86400,))
    assert client.get("/api/admin/llm-usage").status_code == 401       # 管理者のみ
    _login(client)
    d = client.get("/api/admin/llm-usage?days=7").json()
    assert d["today"]["calls"] == 3 and d["today"]["answers"] == 2 and d["today"]["unpriced"] == 1
    assert d["today"]["cost_usd"] == pytest.approx(2 * 290 / 1e6)
    assert d["today"]["cost_per_answer_usd"] == pytest.approx(290 / 1e6 / 2)
    assert d["today"]["cache_hit_rate"] == pytest.approx(0.9)
    assert len(d["daily"]) == 7 and d["daily"][-1]["calls"] == 3 and d["daily"][0]["calls"] == 0
    assert {m["model"] for m in d["by_model"]} == {"claude-haiku-5-5", "other-model"}
    assert {p["purpose"] for p in d["by_purpose"]} == {"answer", "test"}
    assert d["current_model"] == main.MODEL and "jpy_rate" not in d
    assert len(client.get("/api/admin/llm-usage?days=9999").json()["daily"]) == 90
    with main.db() as conn:
        llm_usage.purge(conn, now)     # 起動時の保存期限処理（別スレッド）が先に消すこともあるので件数ではなく残りを見る
        assert conn.execute("SELECT COUNT(*) FROM llm_usage WHERE day = '2000-01-01'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 3


# ---------- v13：有人対応の管理者メール通知 ----------

import notify  # noqa: E402


@pytest.fixture()
def mail(client, monkeypatch):
    """SMTP を設定済みにして、実際には送らず送信内容を記録する。"""
    sent = []
    monkeypatch.setattr(notify, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(notify, "NOTIFY_EMAIL_FROM", "notify@example.com")
    monkeypatch.setattr(notify, "PUBLIC_BASE_URL", "https://support.example.com")
    monkeypatch.setattr(notify, "NOTIFY_EMAIL_TO", "boss@example.com")
    monkeypatch.setattr(notify, "send_mail", lambda to, subject, body: sent.append((to, subject, body)))
    monkeypatch.setattr(notify, "wake", lambda: None)     # 裏のスレッドではなくテストから送る
    return sent


def _send_due():
    return notify.process_due(main.db, now=main.time.time() + 1)


def _notifications():
    with main.db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM notifications ORDER BY id")]


def _inquire(client, text="担当者と話したい", sid=None, **kw):
    """v15：フォームを出す質問をして、そのフォームを送信する。(sid, 送信の応答) を返す。"""
    sid = sid or _new_session(client)
    r = _turn(client, sid, text)
    assert r["form"], text
    return sid, _submit(client, sid, r, **kw)


def test_v13_no_smtp_keeps_original_behavior(client):
    # SMTP 未設定（既定）：チケットは作られ、通知は積まれない
    sid, r = _inquire(client, "届いた商品が不良品でした")
    assert r.status_code == 200
    _login(client)
    assert client.get("/api/admin/tickets").json()["items"]
    assert _notifications() == []


def test_v13_handover_mail_queued_and_sent(client, mail):
    sid = _new_session(client)
    r = _turn(client, sid, "届いた商品が不良品でした my mail is tanaka@example.com")
    assert r["handover"] is True and "お問い合わせフォーム" in r["reply"]
    assert _notifications() == []                                            # v15：有人対応になっただけでは送らない
    assert _submit(client, sid, r, body="不良品の交換をお願いします", email="tanaka@example.com").status_code == 200
    assert len(_notifications()) == 1 and mail == []                        # 送信時は積むだけ
    assert _send_due() == 1
    to, subject, body = mail[0]
    assert to == ["boss@example.com"] and "返品・クレーム" in subject
    assert f"https://support.example.com/admin?session={sid}" in body
    assert "tanaka@example.com" not in body and "不良品" not in body          # 個人情報・本文は入れない
    assert _notifications()[0]["status"] == "sent"
    assert _send_due() == 0                                                  # 二重送信しない


def test_v13_no_mail_for_normal_answer(client, mail):
    _turn(client, _new_session(client), "送料はいくらですか")
    _turn(client, _new_session(client), "担当者と話したい")                 # フォームを送信していない
    assert _notifications() == []


def test_v13_stream_handover_also_notifies(client, mail):
    sid = _new_session(client)
    ev = _stream(client, sid, "担当者と話したい")
    assert ev["handover"] is True and ev["form"]
    assert _submit(client, sid, ev).status_code == 200
    assert [n["kind"] for n in _notifications()] == ["handover"]


def test_v13_throttle_same_session_and_daily_limit(client, mail, monkeypatch):
    sid, _ = _inquire(client, "担当者と話したい")
    _inquire(client, "届いた商品が不良品でした", sid=sid)
    assert len(_notifications()) == 1                    # 同じ会話は 30 分に 1 通
    monkeypatch.setattr(notify, "NOTIFY_DAILY_LIMIT", 2)
    _inquire(client)
    _inquire(client)
    assert len(_notifications()) == 2                    # 1 日の上限


def test_v13_disabled_or_no_recipients(client, mail):
    _login(client)
    assert client.put("/api/admin/notify", json={"enabled": False, "recipients": ["boss@example.com"]}).status_code == 200
    _inquire(client)
    assert [n["kind"] for n in _notifications()] == []
    client.put("/api/admin/notify", json={"enabled": True, "recipients": []})
    _inquire(client)
    assert [n["kind"] for n in _notifications() if n["kind"] == "handover"] == []


def test_v13_send_failure_retries_then_fails_without_breaking_turn(client, mail, monkeypatch):
    import smtplib
    def _boom(to, subject, body):
        raise smtplib.SMTPAuthenticationError(535, b"bad")
    monkeypatch.setattr(notify, "send_mail", _boom)
    _, r = _inquire(client)
    assert r.status_code == 200
    now = main.time.time()
    for i in range(notify.MAX_ATTEMPTS):
        notify.process_due(main.db, now=now + 1 + i * 1000)
    n = _notifications()[0]
    assert n["status"] == "failed" and n["attempts"] == notify.MAX_ATTEMPTS and "認証" in n["last_error"]


def test_v13_queue_error_does_not_break_turn(client, mail, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(notify, "queue_handover", _boom)
    _, r = _inquire(client)
    assert r.status_code == 200 and "受け付けました" in r.json()["reply"]


def test_v13_admin_notify_settings(client, mail):
    assert client.get("/api/admin/notify").status_code == 401
    _login(client)
    v = client.get("/api/admin/notify").json()
    assert v["smtp_configured"] and v["recipients"] == ["boss@example.com"] and v["recipients_source"] == "env"
    assert "password" not in json.dumps(v).lower()
    # 不正なアドレス・多すぎる宛先は拒否
    assert client.put("/api/admin/notify", json={"recipients": ["not-an-email"]}).status_code == 400
    assert client.put("/api/admin/notify", json={"recipients": ["a@x.jp\r\nBcc: evil@x.jp"]}).status_code == 400
    assert client.put("/api/admin/notify",
                      json={"recipients": [f"u{i}@example.com" for i in range(11)]}).status_code == 400
    v = client.put("/api/admin/notify", json={"enabled": True,
                                              "recipients": ["a@example.com", "A@example.com", "b@example.com"]}).json()
    assert v["recipients"] == ["a@example.com", "b@example.com"] and v["recipients_source"] == "db"
    # 宛先を変えたら変更前の宛先に知らせる
    changed = [n for n in _notifications() if n["kind"] == "recipients_changed"]
    assert len(changed) == 1 and json.loads(changed[0]["recipients"]) == ["boss@example.com"]
    _send_due()
    assert mail[-1][0] == ["boss@example.com"] and "a@example.com" in mail[-1][2]
    # 同じ宛先で保存し直しても知らせない
    client.put("/api/admin/notify", json={"enabled": False, "recipients": ["a@example.com", "b@example.com"]})
    assert len([n for n in _notifications() if n["kind"] == "recipients_changed"]) == 1
    assert client.get("/api/admin/notify").json()["recent"][0]["status"] == "sent"


def test_v13_test_mail(client, mail, monkeypatch):
    _login(client)
    r = client.post("/api/admin/notify/test", json={"recipients": ["t@example.com"]})
    assert r.status_code == 200 and mail[-1][0] == ["t@example.com"]
    assert client.post("/api/admin/notify/test", json={"recipients": ["bad"]}).status_code == 400
    import smtplib
    def _boom(to, subject, body):
        raise smtplib.SMTPAuthenticationError(535, b"bad")
    monkeypatch.setattr(notify, "send_mail", _boom)
    r = client.post("/api/admin/notify/test", json={})
    assert r.status_code == 502 and "認証" in r.json()["detail"]
    monkeypatch.setattr(notify, "SMTP_HOST", "")
    assert client.post("/api/admin/notify/test", json={}).status_code == 400


def test_v13_parse_recipients_and_purge(client):
    assert notify.parse_recipients("a@example.com, b@example.com\nc@example.co.jp") == \
        ["a@example.com", "b@example.com", "c@example.co.jp"]
    for bad in ("a@", "@x.jp", "a@x", "a b@x.jp", "a@-x.jp"):
        with pytest.raises(ValueError):
            notify.parse_recipients([bad])
    with main.db() as conn:
        notify.enqueue(conn, "handover", ["a@example.com"], "s", "b", now=1.0)
        notify.purge(conn)
        assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == 0


def test_v13_admin_session_link_survives_login(client):
    r = client.get("/admin?session=20261204-1-abc", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login?session=20261204-1-abc"
    r = client.get("/admin?session=<script>", follow_redirects=False)
    assert r.headers["location"] == "/admin/login"                       # 不正な値は引き継がない
    _login(client)
    r = client.get("/admin/login?session=20261204-1-abc", follow_redirects=False)
    assert r.headers["location"] == "/admin?session=20261204-1-abc"


# ---------- v15：チャット内のお問い合わせフォーム・担当者の回答（docs/improvements-v15.md） ----------

def _tickets(client):
    _login(client)
    return client.get("/api/admin/tickets").json()["items"]


def test_v15_unknown_question_form_creates_ticket_on_submit(client):
    sid = _new_session(client)
    r = _turn(client, sid, "今日の天気はどうですか")
    assert r["form"] == {"status": "open", "lang": "ja"} and r["solved"] is False
    assert "<a " not in r["reply"] and "iimono.co.jp/contact" not in r["reply"]     # 外部フォームは案内しない
    s = _submit(client, sid, r, body="雨の日も配達されますか？")
    assert s.status_code == 200
    ack = s.json()
    assert "受け付けました" in ack["reply"] and ack["inquiry_active"] is True and ack["poll_sec"] == main.INQUIRY_POLL_SEC
    t = _tickets(client)
    assert len(t) == 1 and t[0]["reason"] == "AI 回答不可" and t[0]["status"] == "未対応"
    assert t[0]["body"] == "雨の日も配達されますか？" and t[0]["detail"] == "今日の天気はどうですか"
    assert t[0]["has_email"] == 0 and "email" not in t[0]          # 管理画面にアドレスは出さない
    msgs = client.get(f"/api/sessions/{sid}/history").json()["messages"]
    assert msgs[1]["form"] == {"status": "sent", "lang": "ja"}      # 再読み込みしても「送信済み」
    assert msgs[-1]["role"] == "bot" and "受け付けました" in msgs[-1]["content"]
    with main.db() as conn:
        status = conn.execute("SELECT status FROM sessions WHERE id = ?", (sid,)).fetchone()[0]
    assert status == main.SESSION_HANDOVER


def test_v15_chinese_form_and_ack(client):
    sid = _new_session(client)
    r = _turn(client, sid, "我要退款")
    assert r["form"] == {"status": "open", "lang": "zh"} and "下方的咨询表单" in r["reply"]
    assert "已收到" in _submit(client, sid, r, body="订单100003退款").json()["reply"]
    assert _tickets(client)[0]["lang"] == "zh"


def test_v15_inquiry_validation(client):
    sid = _new_session(client)
    r = _turn(client, sid, "担当者と話したい")
    assert _submit(client, sid, r, body="   ").status_code == 400
    assert _submit(client, sid, r, email="not-an-address").status_code == 400
    assert _submit(client, sid, r, email="a@example.com\nBcc: x@example.com").status_code == 400
    assert _submit(client, sid, r, email="a@example.com", consent=False).status_code == 400   # 同意が必要
    assert _submit(client, sid, r, body="x" * (main.INQUIRY_BODY_MAX + 1)).status_code == 422
    assert _tickets(client) == []
    main.limiter = main.RateLimiter()                                # 失敗した送信もレート制限に数える
    assert _submit(client, sid, r).status_code == 200
    assert _submit(client, sid, r).status_code == 409                # 同じフォームは 1 回だけ


def test_v15_inquiry_only_for_shown_forms(client):
    sid = _new_session(client)
    normal = _turn(client, sid, "送料はいくらですか？")
    assert normal["form"] is None
    assert _submit(client, sid, normal).status_code == 404           # フォームを出していない回答
    r = _turn(client, sid, "担当者と話したい")
    assert _submit(client, sid, {"message_id": r["message_id"] - 1}).status_code == 404   # お客様のメッセージ
    other = _new_session(client)
    assert _submit(client, other, r).status_code == 404              # 別の会話のフォーム
    assert client.post("/api/sessions/nope/inquiry", json={"message_id": 1, "body": "x"}).status_code == 404


def test_v15_inquiry_limit_per_session(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_INQUIRIES_PER_SESSION", 2)
    sid = _new_session(client)
    for _ in range(2):
        assert _submit(client, sid, _turn(client, sid, "担当者と話したい")).status_code == 200
    assert _submit(client, sid, _turn(client, sid, "担当者と話したい")).status_code == 429


def test_v15_inquiry_rate_limited(client):
    codes = []
    for _ in range(6):
        sid = _new_session(client)
        codes.append(_submit(client, sid, _turn(client, sid, "担当者と話したい")).status_code)
    assert codes[:5] == [200] * 5 and codes[5] == 429


def _age_session(sid, seconds):
    with main.db() as conn:
        conn.execute("UPDATE sessions SET updated_at = updated_at - ? WHERE id = ?", (seconds, sid))


def test_v15_history_kept_for_inquiry_sessions(client):
    plain = _new_session(client)
    _turn(client, plain, "送料はいくらですか？")
    sid, _ = _inquire(client)
    for s in (plain, sid):
        _age_session(s, 2 * 3600)
    assert client.get(f"/api/sessions/{plain}/history").status_code == 404      # 通常は 30 分
    h = client.get(f"/api/sessions/{sid}/history").json()
    assert h["inquiry_active"] is True and h["resume_days"] == main.INQUIRY_RESUME_DAYS
    _age_session(sid, main.INQUIRY_RESUME_DAYS * 86400)
    assert client.get(f"/api/sessions/{sid}/history").status_code == 404        # 14 日を過ぎたら復元しない


def test_v15_agent_reply_shown_in_chat(client):
    sid, _ = _inquire(client)
    assert client.get(f"/api/sessions/{sid}/updates").json()["messages"] == []
    assert client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "x"}).status_code == 401   # 要ログイン
    _login(client)
    r = client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "お待たせしました。\n<b>雨天</b>も配達します"})
    assert r.status_code == 200 and r.json()["mail"] == "no_email"
    up = client.get(f"/api/sessions/{sid}/updates").json()
    assert len(up["messages"]) == 1 and up["inquiry_active"] is True
    m = up["messages"][0]
    assert m["role"] == "agent" and m["content"] == "お待たせしました。<br>&lt;b&gt;雨天&lt;/b&gt;も配達します"
    assert client.get(f"/api/sessions/{sid}/updates?after={m['id']}").json()["messages"] == []
    assert client.get(f"/api/sessions/{sid}/history").json()["messages"][-1]["role"] == "agent"
    t = client.get("/api/admin/tickets").json()["items"][0]
    assert t["status"] == "対応中" and t["replies"] == 1 and t["last_reply_at"]   # 完了は手動
    detail = client.get(f"/api/admin/sessions/{sid}").json()
    assert detail["messages"][-1]["role"] == "agent" and "email" not in detail["tickets"][0]


def test_ticket_replies_not_double_counted(client):
    """1 つの会話に 2 件のチケット：担当者の回答はその時点で最新のチケットにだけ数える。"""
    sid, _ = _inquire(client)
    _login(client)
    client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "1 件目への回答"})
    with main.db() as conn:
        conn.execute("UPDATE tickets SET created_at = 1000")
        conn.execute("UPDATE messages SET created_at = 1001 WHERE role = 'agent'")
        conn.execute("INSERT INTO tickets (id, session_id, reason, detail, status, created_at, updated_at) "
                     "VALUES ('T-2', ?, '有人対応', '', '未対応', 1002, 1002)", (sid,))
    client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "2 件目への回答"})       # 2 件目の作成後
    items = {t["id"]: t["replies"] for t in client.get("/api/admin/tickets").json()["items"]}
    assert items["T-2"] == 1 and sorted(items.values()) == [1, 1]       # 以前は 1 件目が 2 になっていた


def test_v15_agent_reply_requires_inquiry(client):
    sid = _new_session(client)
    _turn(client, sid, "担当者と話したい")                       # フォームは出たが送信していない
    _login(client)
    assert client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "回答"}).status_code == 400
    assert client.post("/api/admin/sessions/nope/reply", json={"text": "回答"}).status_code == 404
    assert client.post(f"/api/admin/sessions/{sid}/reply", json={"text": " "}).status_code == 400


def test_v15_agent_reply_in_llm_history(client):
    sid, _ = _inquire(client)
    _login(client)
    client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "明日発送します"})
    with main.db() as conn:
        hist = main._load_history(conn, sid)
    roles = [m["role"] for m in hist]
    assert all(a != b for a, b in zip(roles, roles[1:]))                # user / assistant が交互
    assert "【担当者からの回答】\n明日発送します" in hist[-1]["content"]
    assert "受け付けました" in hist[-1]["content"]                      # 受付のお知らせとまとめる
    assert "担当者に相談したいです" not in str(hist)                    # フォームの内容は AI に送らない


def test_v15_reply_notice_mail_and_resume_link(client, mail):
    sid, s = _inquire(client, email="tanaka@example.com")
    assert s.status_code == 200 and "メールアドレスにお知らせ" in s.json()["reply"]
    _send_due()
    mail.clear()                                                    # 管理者への通知（v13）
    _login(client)
    r = client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "交換品を発送しました"})
    assert r.json()["mail"] == "queued"
    assert _send_due() == 1
    to, subject, body = mail[0]
    assert to == ["tanaka@example.com"] and "回答が届きました" in subject
    assert "交換品" not in body and "担当者に相談" not in body          # 回答・相談の内容は書かない
    token = re.search(r"/\?resume=([\w-]+)", body).group(1)
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM resume_tokens WHERE token_hash = ?", (token,)).fetchone()[0] == 0
    assert client.post("/api/resume", json={"token": token}).json() == {"id": sid}
    assert client.post("/api/resume", json={"token": token}).json() == {"id": sid}       # 期限内は何度でも
    assert client.post("/api/resume", json={"token": "x" * 20}).status_code == 404
    # 続けて回答しても、お知らせは一定時間に 1 通
    assert client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "追伸"}).json()["mail"] == "throttled"
    # 送信履歴ではお客様のアドレスを伏せる
    recips = [n["recipients"] for n in client.get("/api/admin/notify").json()["recent"] if n["kind"] == "reply_notice"]
    assert recips == [["ta***@example.com"]]
    # 「この会話を終了」でリンクは使えなくなる
    assert client.post(f"/api/sessions/{sid}/end").status_code == 200
    assert client.post("/api/resume", json={"token": token}).status_code == 404


def test_v15_reply_notice_chinese(client, mail):
    sid = _new_session(client)
    r = _turn(client, sid, "我要退款")
    assert _submit(client, sid, r, email="li@example.com").status_code == 200
    _login(client)
    client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "您好"})
    _send_due()
    assert any("您的咨询已有回复" in subj for _, subj, _ in mail)


def test_v15_reply_notice_needs_smtp_and_base_url(client, mail, monkeypatch):
    monkeypatch.setattr(notify, "PUBLIC_BASE_URL", "")
    sid, _ = _inquire(client, email="tanaka@example.com")
    _login(client)
    assert client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "回答"}).json()["mail"] == "not_configured"


def test_v15_resume_token_expires(client, mail):
    sid, _ = _inquire(client, email="tanaka@example.com")
    _login(client)
    client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "回答"})
    _send_due()
    token = re.search(r"/\?resume=([\w-]+)", mail[-1][2]).group(1)
    with main.db() as conn:
        conn.execute("UPDATE resume_tokens SET expires_at = ?", (main.time.time() - 1,))
    assert client.post("/api/resume", json={"token": token}).status_code == 404


def test_v15_purge_clears_email_of_closed_tickets(client):
    sid, _ = _inquire(client, email="tanaka@example.com")
    _login(client)
    tid = client.get("/api/admin/tickets").json()["items"][0]["id"]
    client.patch(f"/api/admin/tickets/{tid}", json={"status": "完了"})
    old = main.time.time() - (main.INQUIRY_RESUME_DAYS + 1) * 86400
    with main.db() as conn:
        conn.execute("UPDATE tickets SET updated_at = ?", (old,))
        conn.execute("INSERT INTO resume_tokens VALUES('h', ?, ?, ?)", (sid, old, old))
    main.purge_old_sessions()
    with main.db() as conn:
        assert conn.execute("SELECT email FROM tickets").fetchone()[0] is None
        assert conn.execute("SELECT COUNT(*) FROM resume_tokens").fetchone()[0] == 0


def test_v15_llm_no_answer_shows_form(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_run_llm", lambda h, s: {
        "text": "申し訳ございません", "raw": "申し訳ございません", "trace": [], "model": "m", "no_answer": True})
    sid = _new_session(client)
    r = _turn(client, sid, "送料はいくらですか？")             # FAQ に一致しても、AI が答えられなければフォーム
    assert r["source"] == "llm" and r["solved"] is False and r["form"] == {"status": "open", "lang": "ja"}
    assert _submit(client, sid, r).status_code == 200
    assert _tickets(client)[0]["reason"] == "AI 回答不可"


def test_turn_llm_empty_answer(client, monkeypatch):
    """bug B17：/turn（非ストリーミング）で AI の回答が空・印だけのとき、空の返信を保存しない。"""
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_run_llm", lambda h, s: {
        "text": "", "raw": "", "trace": [], "model": "m", "no_answer": True})
    r = _turn(client, _new_session(client), "送料はいくらですか？")
    assert r["source"] == "llm" and r["reply"].strip() and r["form"] is not None
    monkeypatch.setattr(main, "_run_llm", lambda h, s: {"text": "", "raw": "", "trace": [], "model": "m"})
    r = _turn(client, _new_session(client), "送料はいくらですか？")
    assert r["source"] == "faq" and r["reply"].strip()          # ルールの兜底回答（公式 FAQ）


def test_v15_llm_answer_removes_rule_form(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_run_llm", lambda h, s: {"text": "晴れです", "raw": "晴れです", "trace": [], "model": "m"})
    r = _turn(client, _new_session(client), "よくわからない曖昧な質問です")
    assert r["source"] == "llm" and r["form"] is None and r["solved"] is True


def test_v15_stream_strips_no_answer_mark(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    monkeypatch.setattr(main, "_stream_llm", lambda h, s, info=None: iter(["[[NO_", "ANSWER]]申し訳", "ございません"]))
    sid = _new_session(client)
    raw = client.post(f"/api/sessions/{sid}/turn/stream", json={"text": "駐車場はありますか？"}).text
    assert "NO_ANSWER" not in raw                                # 増分にも最終 HTML にも印は出ない
    done = _stream(client, _new_session(client), "駐車場はありますか？")
    assert done["form"] and done["solved"] is False and done["reply"] == "申し訳ございません"
    with main.db() as conn:
        meta = json.loads(conn.execute("SELECT meta FROM messages WHERE role = 'bot' ORDER BY id DESC").fetchone()[0])
    assert meta["raw"] == "申し訳ございません" and meta["form"]["status"] == "open"


def test_v15_ack_and_agent_messages_not_counted_as_questions(client):
    sid, _ = _inquire(client)
    _login(client)
    client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "回答"})
    st = client.get("/api/admin/stats").json()["stats"]
    assert st["questions"] == 1 and st["open_tickets"] == 1
    gaps = [m.get("gap") for m in client.get(f"/api/admin/sessions/{sid}").json()["messages"] if m["role"] == "bot"]
    assert gaps[-1] == []                                        # 受付のお知らせは改善候補にしない


# ---------- v16：担当者の回答を AI で下書きする（docs/improvements-v16.md） ----------

@pytest.fixture()
def drafting(client, monkeypatch):
    """AI を接続済みにし、call_claude の呼び出しを記録して決まった下書きを返す。"""
    calls = []
    monkeypatch.setattr(main, "current_api_key", lambda: "k")

    def _fake(key, base_url, system, messages, max_tokens=1024, purpose="test", session_id=None):
        calls.append({"system": system, "messages": messages, "purpose": purpose, "session_id": session_id})
        return calls[0].get("reply", "お問い合わせありがとうございます。【要確認：配達日】にお届けします。")
    monkeypatch.setattr(main, "call_claude", _fake)
    return calls


def _llm_count():
    with main.db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?",
                           ("llm_count:" + main.time.strftime("%Y-%m-%d"),)).fetchone()
    return int(row[0]) if row else 0


def test_v16_draft_requires_login_and_inquiry(client, drafting):
    sid = _new_session(client)
    _turn(client, sid, "担当者と話したい")
    assert client.post(f"/api/admin/sessions/{sid}/draft").status_code == 401
    _login(client)
    assert client.post(f"/api/admin/sessions/{sid}/draft").status_code == 400     # フォーム未送信
    assert client.post("/api/admin/sessions/nope/draft").status_code == 404
    assert drafting == []


def test_v16_draft_needs_ai(client, monkeypatch):
    sid, _ = _inquire(client)
    _login(client)
    r = client.post(f"/api/admin/sessions/{sid}/draft")
    assert r.status_code == 400 and "未接続" in r.json()["detail"]
    assert client.get(f"/api/admin/sessions/{sid}").json()["llm_enabled"] is False


def test_v16_draft_material_and_result(client, drafting):
    sid = _new_session(client)
    _turn(client, sid, "注文照会 100001")
    _turn(client, sid, "tanaka@example.com")
    r = _turn(client, sid, "今日の天気はどうですか")
    _submit(client, sid, r, body="雨の日も配達されますか？", email="secret@example.com")
    _login(client)
    before = _llm_count()
    d = client.post(f"/api/admin/sessions/{sid}/draft").json()
    assert d["draft"].startswith("お問い合わせありがとうございます") and d["needs_check"] is True
    assert d["forced"] is False
    assert _llm_count() == before + 1                              # 1 日の AI 上限に数える
    call = drafting[0]
    assert call["purpose"] == "draft" and call["session_id"] == sid
    material = call["messages"][0]["content"]
    assert "雨の日も配達されますか？" in material and "今日の天気はどうですか" in material
    assert "tanaka@example.com" not in material and "secret@example.com" not in material   # アドレスは送らない
    assert main.EMAIL_MASK in material
    assert 'reason="AI 回答不可"' in material and 'lang="ja"' in material
    rules, kb = call["system"]
    assert "下書き" in rules["text"] and "結果を約束しない" in rules["text"]
    assert kb["text"].startswith("# ナレッジベース") and kb["cache_control"] == {"type": "ephemeral"}
    # 下書きは保存も送信もしない
    msgs = client.get(f"/api/admin/sessions/{sid}").json()["messages"]
    assert not any(m["role"] == "agent" for m in msgs)


def test_v16_draft_marks_forced_topics(client, drafting):
    sid, _ = _inquire(client, "届いた商品が不良品でした")
    _login(client)
    d = client.post(f"/api/admin/sessions/{sid}/draft").json()
    assert d["forced"] is True and d["draft"].startswith(main.DRAFT_FORCED_NOTE)


def test_v16_draft_chinese_inquiry(client, drafting):
    sid = _new_session(client)
    r = _turn(client, sid, "我要退款")
    _submit(client, sid, r, body="订单100003退款")
    _login(client)
    client.post(f"/api/admin/sessions/{sid}/draft")
    assert 'lang="zh"' in drafting[0]["messages"][0]["content"]


def test_v16_draft_failure_refunds_quota(client, monkeypatch):
    monkeypatch.setattr(main, "current_api_key", lambda: "k")
    def _boom(*a, **k):
        raise main.HTTPException(502, "AI モデルのサービスがエラーを返しました")
    monkeypatch.setattr(main, "call_claude", _boom)
    sid, _ = _inquire(client)
    _login(client)
    before = _llm_count()
    assert client.post(f"/api/admin/sessions/{sid}/draft").status_code == 502
    assert _llm_count() == before


def test_v16_draft_rate_limited(client, drafting):
    sid, _ = _inquire(client)
    _login(client)
    codes = [client.post(f"/api/admin/sessions/{sid}/draft").status_code for _ in range(main.DRAFT_RATE_PER_MIN + 1)]
    assert codes[-1] == 429 and set(codes[:-1]) == {200}


def test_v16_reply_records_draft_use(client):
    sid, _ = _inquire(client)
    _login(client)
    client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "回答です", "draft_used": True})
    client.post(f"/api/admin/sessions/{sid}/reply", json={"text": "追記です"})
    agents = [m for m in client.get(f"/api/admin/sessions/{sid}").json()["messages"] if m["role"] == "agent"]
    assert [m["meta"]["draft"] for m in agents] == [True, False]
    up = client.get(f"/api/sessions/{sid}/updates").json()["messages"]
    assert all("draft" not in m and "meta" not in m for m in up)       # お客様には見せない


def test_v16_customer_prompt_unchanged_by_split(client):
    kb = main.load_kb()
    prompt = main.build_system_prompt(kb)
    assert prompt.endswith(main.kb_reference_text().split("# ナレッジベース", 1)[1])
    assert "# 回答ルール" in prompt and "# 回答ルール" not in main.kb_reference_text()
