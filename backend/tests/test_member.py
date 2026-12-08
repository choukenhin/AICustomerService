"""v19：会員 / 非会員の区別（ecshop.py・会員トークン・会員の注文照会・ようこそメッセージ用の呼び名）のテスト。

EC-CUBE には繋がない：トークンはテストで発行し、会員の注文はデモの EC クライアント（DemoEcClient）か替え玉で読む。
"""

import os
import pathlib
import sys
import time

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

os.environ.setdefault("ADMIN_PASSWORD", "test-admin-pass")
os.environ.setdefault("SECRET_KEY", "test-secret-key-0123456789")
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["APP_ENV"] = "development"
for _k in ("SMTP_HOST", "NOTIFY_EMAIL_TO", "RAKUTEN_SERVICE_SECRET", "AMAZON_IMAP_HOST",
           "MEMBER_TOKEN_SECRET", "MEMBER_SESSION_MINUTES", "MEMBER_RECENT_ORDERS"):
    os.environ[_k] = ""

import ecshop  # noqa: E402
import main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

TANAKA, LI, MARU = ecshop.DEMO_MEMBERS


@pytest.fixture()
def client(tmp_path):
    main.DB_PATH = tmp_path / "test.db"
    main.limiter = main.RateLimiter()
    ecshop.set_client(ecshop.DemoEcClient())
    with TestClient(main.app) as c:
        yield c
    ecshop.set_client(None)


def key():
    return ecshop.secret(False)


def token(member=TANAKA, **kw):
    return ecshop.issue_token(member, key(), **kw)


def new_session(client, tok=None):
    return client.post("/api/sessions", json={"member_token": tok} if tok else None).json()


def turn(client, sid, text):
    return client.post(f"/api/sessions/{sid}/turn", json={"text": text}).json()


# ---------- トークン ----------

def test_token_roundtrip_and_label():
    c = ecshop.verify_token(token(), key())
    assert c["cid"] == "M0001" and c["nick"] == "たなか" and c["name"] == "田中"
    assert ecshop.member_label(c) == "たなかさん"
    assert ecshop.member_label(ecshop.verify_token(token(LI), key())) == "李様"        # ニックネームなし → 姓＋様
    assert ecshop.member_label({"cid": "x"}) == "会員様"


@pytest.mark.parametrize("make, reason", [
    (lambda: token()[:-2] + ("AA" if not token().endswith("AA") else "BB"), "署名"),
    (lambda: ecshop.issue_token(TANAKA, "other-key-" * 4), "署名"),
    (lambda: token(now=time.time() - 3600), "期限切れ"),
    (lambda: ecshop.sign_token({"v": 1, "aud": "other", "cid": "M0001", "iat": time.time(),
                                "exp": time.time() + 60, "jti": "abcdefgh12"}, key()), "用途"),
    (lambda: ecshop.sign_token({"v": 1, "aud": "ais", "cid": "M0001", "iat": time.time(),
                                "exp": time.time() + 86400, "jti": "abcdefgh12"}, key()), "日時"),
    (lambda: ecshop.sign_token({"v": 1, "aud": "ais", "cid": "../x", "iat": time.time(),
                                "exp": time.time() + 60, "jti": "abcdefgh12"}, key()), "会員 ID"),
    (lambda: "abc", "形式"),
    (lambda: "a." + "b" * 3000, "形式"),
])
def test_token_rejected(make, reason):
    with pytest.raises(ecshop.MemberTokenError) as e:
        ecshop.verify_token(make(), key())
    assert reason in str(e.value)


def test_token_label_is_cleaned():
    tok = ecshop.issue_token({"id": "M9", "nickname": "た\x00な\nか" + "あ" * 50}, key())
    c = ecshop.verify_token(tok, key())
    assert c["nick"].startswith("たなか") and len(c["nick"]) == ecshop.MAX_LABEL_CHARS


# ---------- 会話と会員 ----------

def test_session_with_member_token(client):
    s = new_session(client, token())
    assert s["member"] == {"label": "たなかさん"}
    assert new_session(client)["member"] is None                         # トークンなし → ゲスト
    assert new_session(client, "bad.token")["member"] is None            # 不正 → ゲスト（エラーにしない）


def test_token_is_single_use(client):
    tok = token()
    assert new_session(client, tok)["member"]
    assert new_session(client, tok)["member"] is None


def test_member_check_on_restore(client):
    sid = new_session(client, token())["id"]
    assert client.post(f"/api/sessions/{sid}/member", json={"member_token": token()}).json() == \
        {"member": {"label": "たなかさん"}}
    # 別の会員・ログアウト → 409（新しい会話にさせる）
    other = token(LI)
    assert client.post(f"/api/sessions/{sid}/member", json={"member_token": other}).status_code == 409
    assert client.post(f"/api/sessions/{sid}/member", json={"member_token": None}).status_code == 409
    # 不一致のときはトークンを使わないので、そのトークンで新しい会話を作れる
    assert new_session(client, other)["member"] == {"label": "李様"}
    # ゲストの会話：ゲストのままなら OK、ログインしたら 409
    gid = new_session(client)["id"]
    assert client.post(f"/api/sessions/{gid}/member", json={}).json() == {"member": None}
    assert client.post(f"/api/sessions/{gid}/member", json={"member_token": token()}).status_code == 409
    assert client.post("/api/sessions/nope/member", json={}).status_code == 404


def test_history_has_member_label(client):
    sid = new_session(client, token())["id"]
    turn(client, sid, "こんにちは")
    assert client.get(f"/api/sessions/{sid}/history").json()["member"] == {"label": "たなかさん"}
    gid = new_session(client)["id"]
    turn(client, gid, "こんにちは")
    assert client.get(f"/api/sessions/{gid}/history").json()["member"] is None


# ---------- 会員の注文照会 ----------

def test_member_order_list_and_pick(client):
    sid = new_session(client, token())["id"]
    r = turn(client, sid, "注文状況を確認したい")
    assert "最近のご注文" in r["reply"] and "メールアドレス" not in r["reply"]
    assert r["quick"][:3] == ["注文 100004", "注文 100001", "注文 100003"]      # 新しい順
    r = turn(client, sid, "注文 100001")
    assert "ご注文 100001" in r["reply"] and "PVC手袋" in r["reply"]
    assert "メールアドレス" not in r["reply"]


def test_member_quick_button_from_welcome(client):
    sid = new_session(client, token())["id"]
    r = turn(client, sid, "最近のご注文を確認")
    assert "最近のご注文" in r["reply"]


def test_member_logistics_and_direct_number(client):
    sid = new_session(client, token())["id"]
    r = turn(client, sid, "配送状況を教えて")
    assert "最近のご注文" in r["reply"]
    r = turn(client, sid, "注文 100004")
    assert "配送状況" in r["reply"] and "日本郵便" in r["reply"]
    # 番号つきで聞いても、会員の注文ならメール確認なし
    r = turn(client, sid, "注文 100003 の配送状況は？")
    assert "佐川急便" in r["reply"]


def test_member_other_order_needs_email(client):
    sid = new_session(client, token())["id"]
    r = turn(client, sid, "注文番号 100002 の注文状況を確認したい")
    assert "会員さまのご注文には見つかりませんでした" in r["reply"] and "メールアドレス" in r["reply"]
    r = turn(client, sid, "li@example.com")
    assert "ご注文 100002" in r["reply"]


def test_member_without_orders(client):
    sid = new_session(client, token(MARU))["id"]
    r = turn(client, sid, "注文状況を確認したい")
    assert "ご注文履歴が見つかりませんでした" in r["reply"]
    r = turn(client, sid, "100001")
    assert "メールアドレス" in r["reply"]                                  # 会員の注文ではない → メール確認


def test_guest_flow_unchanged(client):
    sid = new_session(client)["id"]
    r = turn(client, sid, "注文状況を確認したい")
    assert "6 桁のご注文番号" in r["reply"] and "最近のご注文" not in r["reply"]
    r = turn(client, sid, "100001")
    assert "メールアドレス" in r["reply"]


def test_member_expires(client):
    sid = new_session(client, token())["id"]
    with main.db() as conn:
        conn.execute("UPDATE sessions SET member_at = ? WHERE id = ?",
                     (time.time() - ecshop.SESSION_MINUTES * 60 - 5, sid))
    r = turn(client, sid, "注文状況を確認したい")
    assert "6 桁のご注文番号" in r["reply"]                                 # 期限切れ → ゲストと同じ
    assert client.get(f"/api/sessions/{sid}/history").json()["member"] is None


def test_member_turn_extends_validity(client):
    sid = new_session(client, token())["id"]
    old = time.time() - ecshop.SESSION_MINUTES * 60 + 30
    with main.db() as conn:
        conn.execute("UPDATE sessions SET member_at = ? WHERE id = ?", (old, sid))
    turn(client, sid, "こんにちは")
    with main.db() as conn:
        assert conn.execute("SELECT member_at FROM sessions WHERE id = ?", (sid,)).fetchone()[0] > old + 60


def test_ec_error_is_not_not_found(client):
    class Broken(ecshop.DemoEcClient):
        def member_orders(self, member_id, limit):
            raise OSError("down")

        def get_member_order(self, member_id, order_no):
            raise OSError("down")

    sid = new_session(client, token())["id"]
    ecshop.set_client(Broken())
    r = turn(client, sid, "注文状況を確認したい")
    assert "確認できません" in r["reply"]
    r = turn(client, sid, "注文番号 100001 の注文状況を確認したい")
    assert "確認できません" in r["reply"]


def test_disabled_in_production(client, monkeypatch):
    monkeypatch.setattr(main, "IS_PROD", True)
    ecshop.set_client(None)
    assert not ecshop.enabled(True)
    s = new_session(client, ecshop.issue_token(TANAKA, ecshop._dev_secret))
    assert s["member"] is None


def test_member_trace_and_admin(client):
    sid = new_session(client, token())["id"]
    turn(client, sid, "注文状況を確認したい")
    client.post("/api/admin/login", json={"username": "admin", "password": "test-admin-pass"})
    d = client.get(f"/api/admin/sessions/{sid}").json()
    assert d["session"]["member_id"] == "M0001" and d["session"]["member_label"] == "たなかさん"
    steps = [x["step"] for x in d["messages"][0]["meta"]["trace"]]
    assert "会員" in steps
    items = client.get("/api/admin/sessions").json()["items"]
    assert any(i["id"] == sid and i["member_id"] == "M0001" for i in items)


def test_used_tokens_are_purged(client):
    new_session(client, token())
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM member_tokens_used").fetchone()[0] == 1
        assert ecshop.purge(conn, time.time() + 3600) == 1


# ---------- 開発用の偽の EC サイト（/widget-demo） ----------

def test_demo_ec_login_and_token(client):
    assert client.post("/widget-demo/token").status_code == 400            # X-Requested-With が必要
    h = {"X-Requested-With": "XMLHttpRequest"}
    assert client.post("/widget-demo/token", headers=h).json() == {"member": False}
    page = client.get("/widget-demo").text
    assert "デモ用 EC ログイン" in page and 'data-member-token-url="/widget-demo/token"' in page
    client.get("/widget-demo/login?m=M0001", follow_redirects=False)
    r = client.post("/widget-demo/token", headers=h)
    assert r.headers["cache-control"] == "no-store"
    tok = r.json()["token"]
    assert new_session(client, tok)["member"] == {"label": "たなかさん"}
    assert 'class="on"' in client.get("/widget-demo").text and "たなか さん" in client.get("/widget-demo").text
    client.get("/widget-demo/login?m=nobody", follow_redirects=False)       # 知らない ID → ログアウト
    assert client.post("/widget-demo/token", headers=h).json() == {"member": False}


def test_order_view_has_date():
    v = ecshop.DemoEcClient().get_member_order("M0001", "100001")
    assert v["ordered"] == "11/20" and v["ordered_at"] > 0
    assert ecshop.DemoEcClient().get_member_order("M0001", "100002") is None
