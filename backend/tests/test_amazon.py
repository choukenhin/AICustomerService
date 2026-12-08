"""v18：Amazon の購入者メッセージ（amazon.py と /api/admin/amazon/...）のテスト。

本物のメールサーバーには繋がない：画面・API はデモか替え玉のクライアント、IMAP は替え玉のオブジェクト、
送信は notify.send_mail の替え玉で確かめる。
"""

import os
import pathlib
import sys
from email.message import EmailMessage

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

os.environ.setdefault("ADMIN_PASSWORD", "test-admin-pass")
os.environ.setdefault("SECRET_KEY", "test-secret-key-0123456789")
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["APP_ENV"] = "development"
for _k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "NOTIFY_EMAIL_FROM", "NOTIFY_EMAIL_TO", "PUBLIC_BASE_URL",
           "LLM_PRICES_JSON", "RAKUTEN_SERVICE_SECRET", "RAKUTEN_LICENSE_KEY", "RAKUTEN_SHOP_ID",
           "AMAZON_IMAP_HOST", "AMAZON_IMAP_USER", "AMAZON_IMAP_PASSWORD", "AMAZON_EMAIL_FROM",
           "AMAZON_RELAY_DOMAINS", "AMAZON_SELLER_CENTRAL_URL"):
    os.environ[_k] = ""

import amazon  # noqa: E402
import main  # noqa: E402
import notify  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

SHOP = "shop@example.com"


def mail(frm, subject, body, *, mid, to=SHOP, date="Tue, 01 Dec 2026 10:00:00 +0900", html=False, attach=None):
    m = EmailMessage()
    m["From"] = frm
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = date
    if mid:
        m["Message-ID"] = mid
    if html:
        m.set_content(body, subtype="html")
    else:
        m.set_content(body)
    if attach:
        m.add_attachment(b"x", maintype="image", subtype="jpeg", filename=attach)
    return m.as_bytes()


def buyer(text, *, mid, relay="b1@marketplace.amazon.co.jp", name="山田 太郎 - Amazon Marketplace",
          subject="商品について 注文番号 250-1111111-2222222", date="Tue, 01 Dec 2026 10:00:00 +0900"):
    body = f"------------- メッセージ: -------------\n\n{text}\n\n------------- メッセージ終了 -------------\n\nフッター"
    return mail(f"{name} <{relay}>", subject, body, mid=mid, date=date)


class FakeClient:
    mode = "mail"

    def __init__(self, mails=None):
        self.mails = list(mails or [])
        self.sent = []
        self.fail = None

    def fetch(self, since_ts, state):
        if self.fail:
            raise amazon.AmazonError(self.fail)
        return list(self.mails), {"validity": "1", "uid": len(self.mails)}

    def send(self, to, subject, body, in_reply_to, references):
        if self.fail:
            raise amazon.AmazonError(self.fail)
        self.sent.append({"to": to, "subject": subject, "body": body, "in_reply_to": in_reply_to, "references": references})
        return f"<sent-{len(self.sent)}@example.com>"


@pytest.fixture()
def client(tmp_path):
    main.DB_PATH = tmp_path / "test.db"
    main.limiter = main.RateLimiter()
    amazon.load_config()
    amazon.set_client(amazon.DemoMailClient())
    with TestClient(main.app) as c:
        c.post("/api/admin/login", json={"username": "admin", "password": "test-admin-pass"})
        yield c
    amazon.set_client(None)


def _get(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text
    return r.json()


# ---------- メールの読み取り ----------

def test_parse_buyer_mail():
    m = amazon.parse_mail(buyer("いつ届きますか？", mid="<a1@x>"))
    assert m["sender"] == "customer" and m["relay_addr"] == "b1@marketplace.amazon.co.jp"
    assert m["buyer_name"] == "山田 太郎"                       # 「- Amazon Marketplace」を外す
    assert m["order_no"] == "250-1111111-2222222" and m["message"] == "いつ届きますか？" and m["parsed"] == 1
    assert m["message_id"] == "<a1@x>" and m["reg_at"] == amazon.datetime(2026, 12, 1, 1, 0, tzinfo=amazon.timezone.utc).timestamp()


def test_parse_ignores_other_mail_and_handles_formats():
    assert amazon.parse_mail(mail("Amazon <seller-notification@amazon.co.jp>", "注文が確定しました", "通知", mid="<n@x>")) is None
    assert amazon.parse_mail(mail("someone@example.net", "営業", "宣伝", mid="<s@x>")) is None
    # 区切り線が無い：引用を外す
    m = amazon.parse_mail(mail("b2@marketplace.amazon.co.jp", "Re: 質問", "ありがとうございます\n\n> 前の回答\n> です",
                               mid="<q@x>"))
    assert m["message"] == "ありがとうございます" and m["parsed"] == 1 and m["order_no"] is None
    # HTML だけのメール・添付
    m = amazon.parse_mail(mail("b2@marketplace.amazon.co.jp", "写真", "<p>箱が<b>つぶれて</b>いました</p><script>x</script>",
                               mid="<h@x>", html=True))
    assert m["message"] == "箱がつぶれていました"
    m = amazon.parse_mail(mail("b2@marketplace.amazon.co.jp", "写真", "添付します", mid="<p@x>", attach="photo.jpg"))
    assert m["attachments"] == '["photo.jpg"]' and m["parsed"] == 0          # 切り出せず本文全体
    # Message-ID が無ければ内容から作る（同じメールなら同じ ID）
    raw = mail("b2@marketplace.amazon.co.jp", "x", "y", mid=None)
    assert amazon.parse_mail(raw)["message_id"] == amazon.parse_mail(raw)["message_id"]


def test_parse_own_reply_sent_from_mail_app():
    raw = mail(SHOP, "Re: 商品について", "ご連絡ありがとうございます", mid="<own@x>", to="b1@marketplace.amazon.co.jp")
    m = amazon.parse_mail(raw, (SHOP,))
    assert m["sender"] == "shop" and m["relay_addr"] == "b1@marketplace.amazon.co.jp"
    assert amazon.parse_mail(raw, ()) is None                      # 自分のアドレスでなければ扱わない
    assert amazon.parse_mail(mail(SHOP, "社内", "x", mid="<i@x>", to="boss@example.com"), (SHOP,)) is None


# ---------- IMAP ----------

class FakeIMAP:
    def __init__(self, store, fail_login=False):
        self.store, self.fail_login, self.calls, self.closed = store, fail_login, [], False

    def login(self, user, pw):
        if self.fail_login:
            raise amazon.imaplib.IMAP4.error("AUTHENTICATIONFAILED secret-pass")

    def select(self, folder, readonly=False):
        self.calls.append(("select", folder, readonly))
        return "OK", [b"3"]

    def response(self, name):
        return name, [b"77"]

    def uid(self, cmd, *args):
        self.calls.append((cmd,) + args)
        if cmd == "SEARCH":
            return "OK", [b" ".join(str(u).encode() for u in self.store)]
        u = int(args[0])
        return "OK", [(f"{u} (BODY[] {{1}}".encode(), self.store[u]), b")"]

    def logout(self):
        self.closed = True


def test_mail_client_fetch_is_read_only_and_incremental(monkeypatch):
    monkeypatch.setattr(amazon, "IMAP_USER", "u")
    monkeypatch.setattr(amazon, "EMAIL_FROM", "")
    imap = FakeIMAP({5: b"m5", 9: b"m9"})
    c = amazon.MailClient(imap_factory=lambda: imap)
    raws, st = c.fetch(0, None)
    assert raws == [b"m5", b"m9"] and st == {"validity": "77", "uid": 9} and imap.closed
    assert ("select", '"INBOX"', True) in imap.calls                       # 読み取り専用
    assert all(x[2] == "(BODY.PEEK[])" for x in imap.calls if x[0] == "FETCH")   # 既読にしない
    assert any(x[0] == "SEARCH" and '"@marketplace.amazon.co.jp"' in x for x in imap.calls)
    raws, st = c.fetch(0, {"validity": "77", "uid": 5})                    # 前回より新しいものだけ
    assert raws == [b"m9"]
    raws, _ = c.fetch(0, {"validity": "OLD", "uid": 9})                    # UIDVALIDITY が変わったら読み直す
    assert len(raws) == 2


def test_mail_client_errors_hide_password(monkeypatch):
    monkeypatch.setattr(amazon, "IMAP_PASSWORD", "secret-pass")
    c = amazon.MailClient(imap_factory=lambda: FakeIMAP({}, fail_login=True))
    with pytest.raises(amazon.AmazonError) as e:
        c.fetch(0, None)
    assert "ログインできません" in str(e.value) and "secret-pass" not in str(e.value)

    def _refuse():
        raise ConnectionRefusedError("no")
    with pytest.raises(amazon.AmazonError, match="接続できません"):
        amazon.MailClient(imap_factory=_refuse).fetch(0, None)


def test_mail_client_send_uses_reply_headers(monkeypatch):
    sent = []
    monkeypatch.setattr(amazon, "EMAIL_FROM", SHOP)
    monkeypatch.setattr(notify, "send_mail", lambda to, subject, body, sender="", headers=None:
                        sent.append((to, subject, body, sender, headers)) or "<id@x>")
    assert amazon.MailClient().send("b1@marketplace.amazon.co.jp", "Re: x", "本文", "<a@x>", "<a@x>") == "<id@x>"
    assert sent == [(["b1@marketplace.amazon.co.jp"], "Re: x", "本文", SHOP, {"In-Reply-To": "<a@x>", "References": "<a@x>"})]

    def _boom(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(notify, "send_mail", _boom)
    with pytest.raises(amazon.AmazonError, match="送信できませんでした"):
        amazon.MailClient().send("b1@marketplace.amazon.co.jp", "x", "y", None, None)


def test_mode_needs_imap_and_smtp(monkeypatch):
    assert set(amazon.missing_config()) >= {"AMAZON_IMAP_HOST", "SMTP_HOST"}
    for k, v in (("IMAP_HOST", "imap.example.com"), ("IMAP_USER", SHOP), ("IMAP_PASSWORD", "p"), ("EMAIL_FROM", SHOP)):
        monkeypatch.setattr(amazon, k, v)
    assert amazon.missing_config() == ["SMTP_HOST"]
    monkeypatch.setattr(notify, "SMTP_HOST", "smtp.example.com")
    assert amazon.mail_configured()


# ---------- 画面・API ----------

def test_requires_login(client):
    client.post("/api/admin/logout")
    assert client.get("/api/admin/amazon/status").status_code == 401
    assert client.get("/api/admin/amazon/inquiries").status_code == 401


def test_sync_threads_and_list(client):
    s = _get(client, "/api/admin/amazon/status")
    assert s["mode"] == "demo" and s["counts"]["未対応"] == 0
    r = client.post("/api/admin/amazon/sync").json()
    assert r["result"]["new"] == 3 and r["result"]["updated"] == 1 and r["counts"]["未対応"] == 3
    assert client.post("/api/admin/amazon/sync").json()["result"]["same"] == 4        # 2 回目は重複しない
    items = _get(client, "/api/admin/amazon/inquiries")["items"]
    assert len(items) == 3
    three = next(i for i in items if i["buyer_name"] == "デモ 三子")
    assert three["message_count"] == 2 and three["preview"].startswith("返品の手続き")       # 同じ購入者・注文は 1 件に
    assert three["awaiting"] and three["awaiting_since"]
    assert [i["inquiry_no"] for i in _get(client, "/api/admin/amazon/inquiries?q=250-0000000-0000001")["items"]] \
        == [next(i["inquiry_no"] for i in items if i["buyer_name"] == "デモ 一郎")]
    assert _get(client, "/api/admin/amazon/inquiries?q=%25")["items"] == []
    d = _get(client, f"/api/admin/amazon/inquiries/{three['inquiry_no']}")
    assert [m["message"][:4] for m in d["messages"]] == ["届いた手", "返品の手"]
    assert client.get("/api/admin/amazon/inquiries/AMZ-999999").status_code == 404
    assert client.get("/api/admin/amazon/inquiries/x'or").status_code == 400


def test_threading_rules(client):
    fake = FakeClient([
        buyer("最初", mid="<1@x>", date="Tue, 01 Dec 2026 09:00:00 +0900"),
        buyer("注文番号なしの追加", mid="<2@x>", subject="Re: 商品について", date="Tue, 01 Dec 2026 10:00:00 +0900"),
        buyer("別の注文", mid="<3@x>", subject="注文番号 250-9999999-9999999", date="Tue, 01 Dec 2026 11:00:00 +0900"),
        buyer("別の人", mid="<4@x>", relay="b2@marketplace.amazon.co.jp", date="Tue, 01 Dec 2026 12:00:00 +0900"),
    ])
    amazon.set_client(fake)
    client.post("/api/admin/amazon/sync")
    with main.db() as conn:
        rows = conn.execute("SELECT i.relay_addr, i.order_no, COUNT(m.id) FROM amazon_inquiries i "
                            "JOIN amazon_messages m USING(inquiry_no) GROUP BY i.inquiry_no ORDER BY i.inquiry_no").fetchall()
    assert [tuple(r) for r in rows] == [("b1@marketplace.amazon.co.jp", "250-1111111-2222222", 2),
                                        ("b1@marketplace.amazon.co.jp", "250-9999999-9999999", 1),
                                        ("b2@marketplace.amazon.co.jp", "250-1111111-2222222", 1)]


def test_reply_sends_mail_to_relay(client, monkeypatch):
    monkeypatch.setattr(amazon, "EMAIL_FROM", SHOP)
    fake = FakeClient([buyer("いつ届きますか", mid="<1@x>"),
                       buyer("まだですか", mid="<2@x>", subject="Re: 商品について 注文番号 250-1111111-2222222",
                             date="Tue, 01 Dec 2026 11:00:00 +0900")])
    amazon.set_client(fake)
    client.post("/api/admin/amazon/sync")
    d = client.post("/api/admin/amazon/inquiries/AMZ-000001/reply", json={"text": " 本日発送します ", "draft_used": True}).json()
    assert fake.sent == [{"to": "b1@marketplace.amazon.co.jp", "subject": "Re: 商品について 注文番号 250-1111111-2222222",
                          "body": "本日発送します", "in_reply_to": "<2@x>", "references": "<1@x> <2@x>"}]
    last = d["messages"][-1]
    assert last["sender"] == "shop" and last["sent_by"] == "admin" and last["draft_used"] == 1
    assert d["inquiry"]["status"] == "対応中"
    it = _get(client, "/api/admin/amazon/inquiries")["items"][0]
    assert it["awaiting"] is False and it["awaiting_since"] is None
    # 送ったメールが次の取得で入ってきても重複しない（Message-ID が同じ）
    fake.mails.append(mail(SHOP, "Re: x", "本日発送します", mid="<sent-1@example.com>", to="b1@marketplace.amazon.co.jp"))
    assert client.post("/api/admin/amazon/sync").json()["result"]["same"] == 3
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM amazon_messages WHERE sender = 'shop'").fetchone()[0] == 1


def test_reply_failure_keeps_nothing(client):
    fake = FakeClient([buyer("質問", mid="<1@x>")])
    amazon.set_client(fake)
    client.post("/api/admin/amazon/sync")
    fake.fail = "回答のメールを送信できませんでした：SMTP の認証に失敗しました"
    r = client.post("/api/admin/amazon/inquiries/AMZ-000001/reply", json={"text": "回答"})
    assert r.status_code == 502 and "認証" in r.json()["detail"]
    d = _get(client, "/api/admin/amazon/inquiries/AMZ-000001")
    assert len(d["messages"]) == 1 and d["inquiry"]["status"] == "未対応"
    assert client.post("/api/admin/amazon/inquiries/AMZ-000001/reply", json={"text": "  "}).status_code == 400


def test_reply_only_to_relay_address(client):
    amazon.set_client(FakeClient([buyer("質問", mid="<1@x>")]))
    client.post("/api/admin/amazon/sync")
    with main.db() as conn:
        conn.execute("UPDATE amazon_inquiries SET relay_addr = 'attacker@example.com'")
    r = client.post("/api/admin/amazon/inquiries/AMZ-000001/reply", json={"text": "回答"})
    assert r.status_code == 400 and "中継アドレス" in r.json()["detail"]


def test_status_is_local_and_reopens_on_new_mail(client):
    fake = FakeClient([buyer("質問", mid="<1@x>")])
    amazon.set_client(fake)
    client.post("/api/admin/amazon/sync")
    d = client.post("/api/admin/amazon/inquiries/AMZ-000001/status", json={"status": "完了"}).json()
    assert d["inquiry"]["status"] == "完了"
    assert client.post("/api/admin/amazon/inquiries/AMZ-000001/status", json={"status": "済み"}).status_code == 422
    fake.mails.append(buyer("追加の質問", mid="<2@x>", date="Tue, 01 Dec 2026 12:00:00 +0900"))
    client.post("/api/admin/amazon/sync")
    assert _get(client, "/api/admin/amazon/inquiries/AMZ-000001")["inquiry"]["status"] == "対応中"


def test_sync_error_is_shown(client):
    fake = FakeClient()
    fake.fail = "メールサーバー（IMAP）にログインできません"
    amazon.set_client(fake)
    r = client.post("/api/admin/amazon/sync")
    assert r.status_code == 502 and "ログイン" in r.json()["detail"]
    assert "ログイン" in _get(client, "/api/admin/amazon/status")["last_error"]["message"]


def test_off_in_production_without_settings(client, monkeypatch):
    amazon.set_client(None)
    monkeypatch.setattr(main, "IS_PROD", True)
    s = _get(client, "/api/admin/amazon/status")
    assert s["mode"] == "off" and "AMAZON_IMAP_HOST" in s["missing"]
    r = client.post("/api/admin/amazon/sync")
    assert r.status_code == 400 and "AMAZON_IMAP_HOST" in r.json()["detail"]


def test_retention_purges_copies(client):
    client.post("/api/admin/amazon/sync")
    with main.db() as conn:
        conn.execute("UPDATE amazon_inquiries SET updated_at = 0 WHERE inquiry_no = 'AMZ-000001'")
    main.purge_old_sessions()
    with main.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM amazon_inquiries").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM amazon_messages WHERE inquiry_no = 'AMZ-000001'").fetchone()[0] == 0
    client.post("/api/admin/amazon/sync")                    # 消した後に同じメールを取得しても番号は重ならない
    with main.db() as conn:
        nos = [r[0] for r in conn.execute("SELECT inquiry_no FROM amazon_inquiries ORDER BY inquiry_no")]
    assert len(nos) == len(set(nos))


# ---------- AI の下書き ----------

@pytest.fixture()
def drafting(client, monkeypatch):
    calls = []
    monkeypatch.setattr(main, "current_api_key", lambda: "k")

    def _fake(key, base_url, system, messages, max_tokens=1024, purpose="test", session_id=None):
        calls.append({"system": system, "messages": messages, "purpose": purpose})
        return "〇〇様\nお問い合わせありがとうございます。【要確認：セラーセントラルで注文状況を確認】\nいいもの本舗"
    monkeypatch.setattr(main, "call_claude", _fake)
    return calls


def test_draft_needs_ai(client):
    client.post("/api/admin/amazon/sync")
    assert _get(client, "/api/admin/amazon/inquiries/AMZ-000001")["llm_enabled"] is False
    r = client.post("/api/admin/amazon/inquiries/AMZ-000001/draft")
    assert r.status_code == 400 and "未接続" in r.json()["detail"]


def test_draft_hides_personal_info(client, drafting):
    amazon.set_client(FakeClient([buyer("届きません。注文 250-1111111-2222222、連絡先 090-1234-5678、"
                                        "taro@example.com 山田 太郎（山田）より", mid="<1@x>")]))
    client.post("/api/admin/amazon/sync")
    d = client.post("/api/admin/amazon/inquiries/AMZ-000001/draft").json()
    assert d["draft"].startswith("山田 太郎 様\n") and d["needs_check"] is True and d["forced"] is False
    call = drafting[0]
    assert call["purpose"] == "amazon_draft"
    material = call["messages"][0]["content"]
    assert "届きません" in material and "Amazon" in material
    for secret in ("250-1111111-2222222", "090-1234-5678", "taro@example.com", "山田", "太郎", "AMZ-000001",
                   "marketplace.amazon.co.jp"):
        assert secret not in material
    assert main.AMAZON_ORDER_MASK in material and main.PHONE_MASK in material
    rules = call["system"][0]["text"]
    assert "レビュー" in rules and "URL" in rules and main.RAKUTEN_NAME_SLOT in rules


def test_draft_forced_note(client, drafting):
    amazon.set_client(FakeClient([buyer("商品が破損していました。返金してください", mid="<1@x>")]))
    client.post("/api/admin/amazon/sync")
    d = client.post("/api/admin/amazon/inquiries/AMZ-000001/draft").json()
    assert d["forced"] is True and d["draft"].startswith(main.DRAFT_FORCED_NOTE)
