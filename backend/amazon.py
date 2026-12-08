"""Amazon の購入者メッセージを、管理画面「Amazon 問い合わせ」タブで確認・回答する（v18）。

仕組み：
  - Amazon（SP-API）には購入者メッセージを読む・返信する API が無い。そのかわり Amazon は、購入者からの
    メッセージを出品者の登録メールアドレスに転送する（差出人は Amazon の中継アドレス
    …@marketplace.amazon.co.jp）。この中継アドレスに返信すると Amazon 経由で購入者に届き、
    セラーセントラルの「購入者とのメッセージ」にも残る。
  - 本システムは専用のメールボックスを IMAP で読み（読み取り専用。既読にしない・消さない・移さない）、
    写しを DB（amazon_inquiries / amazon_messages）に置く。回答は担当者が画面で書き、SMTP（v13 の設定）で
    中継アドレスに送る（自動では送らない）。
  - メールの形式（件名・本文の区切り・注文番号の位置）は Amazon の公開情報からの想定。実際の出品者アカウントで
    受け取ったメールで確かめ、違えば parse_mail() を直す。
  - IMAP・SMTP が設定されていない開発環境では、デモ用のメール（DemoMailClient、メモリ上）で画面を動かす。

状態（status）：未対応 / 対応中 / 完了 は本システムだけのもの（Amazon 側と同期する手段は無い）。
"""
from __future__ import annotations

import hashlib
import html as html_lib
import imaplib
import json
import logging
import os
import re
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid, parseaddr, parsedate_to_datetime
from typing import Callable, Optional

import notify

log = logging.getLogger("ai-support")

STATUSES = ("未対応", "対応中", "完了")
JST = timezone(timedelta(hours=9))
INQUIRY_NO_RE = re.compile(r"^AMZ-\d{1,10}$")
ORDER_NO_RE = re.compile(r"(?<!\d)\d{3}-\d{7}-\d{7}(?!\d)")       # Amazon の注文番号（例：250-1234567-1234567）
MAX_REPLY_CHARS = 5000
MAX_MESSAGE_CHARS = 20000        # 1 通の本文の保存上限
MAX_FETCH = 200                  # 1 回の取得で読むメールの上限（残りは次回）
IMAP_TIMEOUT = 30
REPLY_DUE_HOURS = 24             # Amazon が求める回答の目安（画面で 20 時間を過ぎたら知らせる）

AMAZON_SCHEMA = """
CREATE TABLE IF NOT EXISTS amazon_inquiries (
    inquiry_no  TEXT PRIMARY KEY,                -- 本システムの番号（AMZ-連番）
    relay_addr  TEXT NOT NULL,                   -- 購入者ごとの Amazon の中継アドレス（返信先）
    buyer_name  TEXT,                            -- メールの差出人名（Amazon が付けた表示名）
    order_no    TEXT,
    subject     TEXT,                            -- 最初のメールの件名
    status      TEXT NOT NULL DEFAULT '未対応',
    reg_at      REAL NOT NULL,                   -- 最初のメッセージの日時
    updated_at  REAL NOT NULL                    -- 最後の動き（新しいメール・回答・状態の変更）
);
CREATE INDEX IF NOT EXISTS idx_amazon_inquiries_relay ON amazon_inquiries(relay_addr, order_no);
CREATE INDEX IF NOT EXISTS idx_amazon_inquiries_status ON amazon_inquiries(status, updated_at);
CREATE TABLE IF NOT EXISTS amazon_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    inquiry_no  TEXT NOT NULL REFERENCES amazon_inquiries(inquiry_no) ON DELETE CASCADE,
    message_id  TEXT NOT NULL UNIQUE,            -- メールの Message-ID（重複取得を防ぐ）
    sender      TEXT NOT NULL,                   -- customer / shop
    subject     TEXT,
    message     TEXT NOT NULL,
    parsed      INTEGER NOT NULL DEFAULT 1,      -- 0 = メッセージ部分を切り出せず、メール本文全体を入れた
    attachments TEXT,                            -- 添付のファイル名（JSON 配列）。中身は保存しない
    reg_at      REAL NOT NULL,
    sent_by     TEXT,                            -- 本システムから送ったときの担当者
    draft_used  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_amazon_messages_inquiry ON amazon_messages(inquiry_no, reg_at);
"""


class AmazonError(Exception):
    """メールの取得・送信に失敗した（メッセージは画面に出してよい内容だけ。パスワードは含めない）。"""


# ---------- 設定（環境変数。main.py が .env を読んだあとに load_config() で読み直す） ----------

IMAP_HOST = ""
IMAP_PORT = 993
IMAP_USER = ""
IMAP_PASSWORD = ""
IMAP_FOLDER = "INBOX"
EMAIL_FROM = ""                  # 回答の差出人（セラーセントラルに登録したアドレス）
RELAY_DOMAINS: tuple[str, ...] = ("marketplace.amazon.co.jp",)
SYNC_MINUTES = 5
SYNC_DAYS = 30
SELLER_CENTRAL_URL = "https://sellercentral.amazon.co.jp/messaging/inbox"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def load_config() -> None:
    global IMAP_HOST, IMAP_PORT, IMAP_USER, IMAP_PASSWORD, IMAP_FOLDER, EMAIL_FROM, RELAY_DOMAINS
    global SYNC_MINUTES, SYNC_DAYS, SELLER_CENTRAL_URL, _client
    IMAP_HOST = os.environ.get("AMAZON_IMAP_HOST", "").strip()
    IMAP_PORT = _env_int("AMAZON_IMAP_PORT", 993)
    IMAP_USER = os.environ.get("AMAZON_IMAP_USER", "").strip()
    IMAP_PASSWORD = os.environ.get("AMAZON_IMAP_PASSWORD", "")
    IMAP_FOLDER = os.environ.get("AMAZON_IMAP_FOLDER", "").strip() or "INBOX"
    EMAIL_FROM = os.environ.get("AMAZON_EMAIL_FROM", "").strip() or (IMAP_USER if "@" in IMAP_USER else "")
    domains = [d.strip().lower().lstrip("@") for d in os.environ.get("AMAZON_RELAY_DOMAINS", "").split(",") if d.strip()]
    RELAY_DOMAINS = tuple(domains) or ("marketplace.amazon.co.jp",)
    SYNC_MINUTES = max(1, _env_int("AMAZON_SYNC_MINUTES", 5))
    SYNC_DAYS = min(max(1, _env_int("AMAZON_SYNC_DAYS", 30)), 365)
    url = os.environ.get("AMAZON_SELLER_CENTRAL_URL", "").strip()
    SELLER_CENTRAL_URL = url if url.startswith("https://") else "https://sellercentral.amazon.co.jp/messaging/inbox"
    _client = None


def missing_config() -> list[str]:
    """メールで動かすのに足りない設定（環境変数名）。"""
    miss = [n for n, v in (("AMAZON_IMAP_HOST", IMAP_HOST), ("AMAZON_IMAP_USER", IMAP_USER),
                           ("AMAZON_IMAP_PASSWORD", IMAP_PASSWORD), ("AMAZON_EMAIL_FROM", EMAIL_FROM)) if not v]
    if not notify.SMTP_HOST:                 # 差出人は EMAIL_FROM を使うので NOTIFY_EMAIL_FROM は要らない
        miss.append("SMTP_HOST")
    return miss


def mail_configured() -> bool:
    return not missing_config()


def is_relay(addr: str) -> bool:
    addr = (addr or "").strip().lower()
    return "@" in addr and addr.rsplit("@", 1)[1] in RELAY_DOMAINS


# ---------- メール → 本システムの形 ----------

_BEGIN_RE = re.compile(r"^\s*-{3,}\s*(?:begin message|メッセージ(?:の開始)?\s*[:：]?)\s*-{3,}\s*$", re.I | re.M)
_END_RE = re.compile(r"^\s*-{3,}\s*(?:end message|メッセージ(?:の)?終了)\s*-{3,}\s*$", re.I | re.M)
_REPLY_CUT_RE = re.compile(r"^\s*(?:On .+wrote:|-{2,}\s*Original Message\s*-{2,}|-{2,}\s*元のメッセージ\s*-{2,}|"
                           r"\d{4}年\d{1,2}月\d{1,2}日.*(?:書きました|wrote)[:：]?|差出人[:：]|From:\s)", re.I | re.M)
_NAME_SUFFIX_RE = re.compile(r"\s*[-－–]\s*(?:Amazon\s*Marketplace|Amazon\s*マーケットプレイス|Marketplace)\s*$", re.I)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", s)
    s = re.sub(r"(?i)<br\s*/?>|</(?:p|div|tr|li|h\d)>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    return html_lib.unescape(s)


def _clean(s: str) -> str:
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t　]+\n", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def extract_message(body: str) -> tuple[str, bool]:
    """メール本文から購入者のメッセージ部分を取り出す。(本文, 切り出せたか)。
    Amazon の区切り線（Begin message / End message 等）があればその間。無ければ引用（> の行）と
    返信の引用見出し以降を除いた本文。どちらでもなければ本文全体（切り出せなかった扱い）。"""
    body = _clean(body)
    b = _BEGIN_RE.search(body)
    if b:
        e = _END_RE.search(body, b.end())
        part = _clean(body[b.end(): e.start() if e else len(body)])
        if part:
            return part, True
    cut = _REPLY_CUT_RE.search(body)
    cut_at = cut.start() if cut and cut.start() > 0 else None
    head = body[:cut_at] if cut_at is not None else body
    all_lines = head.split("\n")
    kept = [ln for ln in all_lines if not ln.lstrip().startswith(">")]
    text = _clean("\n".join(kept))
    if text and (cut_at is not None or len(kept) != len(all_lines)):
        return text, True
    return body, False


def _mail_date(msg) -> Optional[float]:
    try:
        dt = parsedate_to_datetime(str(msg.get("Date") or ""))
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=JST)
    return dt.timestamp()


def _body_text(msg) -> str:
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError):
        payload = part.get_payload(decode=True) or b""
        text = payload.decode("utf-8", "replace")
    if part.get_content_subtype() == "html":
        text = _html_to_text(text)
    return text


def parse_mail(raw: bytes, own_addrs: tuple[str, ...] = ()) -> Optional[dict]:
    """1 通のメールを DB に入れる形に。Amazon の購入者メッセージ（中継アドレスから）と、
    自分たちのアドレスから中継アドレスへ送ったメール（メールソフトで直接返信した分）だけを扱い、それ以外は None。"""
    try:
        msg = message_from_bytes(raw, policy=policy.default)
    except Exception:  # noqa: BLE001
        return None
    name, frm = parseaddr(str(msg.get("From") or ""))
    frm = frm.strip().lower()
    to_addrs = [a.strip().lower() for _, a in getaddresses([str(x) for x in msg.get_all("To", [])])]
    own = {a.lower() for a in own_addrs if a}
    if is_relay(frm):
        sender, relay = "customer", frm
    elif frm in own and any(is_relay(a) for a in to_addrs):
        sender, relay = "shop", next(a for a in to_addrs if is_relay(a))
        name = ""
    else:
        return None
    subject = re.sub(r"\s+", " ", str(msg.get("Subject") or "")).strip()[:300]
    text, parsed = extract_message(_body_text(msg))
    order = ORDER_NO_RE.search(subject) or ORDER_NO_RE.search(text)
    mid = str(msg.get("Message-ID") or "").strip()
    if not mid:
        mid = "<sha256-" + hashlib.sha256(raw).hexdigest()[:40] + "@local>"
    atts = [str(p.get_filename() or "")[:200] for p in msg.iter_attachments()]
    atts = [a for a in atts if a]
    return {
        "message_id": mid[:500],
        "sender": sender,
        "relay_addr": relay,
        "buyer_name": (_NAME_SUFFIX_RE.sub("", name or "").strip()[:100] or None) if sender == "customer" else None,
        "order_no": order.group(0) if order else None,
        "subject": subject or None,
        "message": text[:MAX_MESSAGE_CHARS],
        "parsed": 1 if parsed else 0,
        "attachments": json.dumps(atts, ensure_ascii=False) if atts else None,
        "reg_at": _mail_date(msg),
    }


def _imap_date(ts: float) -> str:
    d = datetime.fromtimestamp(ts, timezone.utc)
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"       # strftime の %b はロケールで変わるので使わない


# ---------- クライアント（本物 / デモ）：同じメソッドを持つ ----------

class MailClient:
    """IMAP で受信し、SMTP（notify の設定）で返信する。"""
    mode = "mail"

    def __init__(self, imap_factory: Optional[Callable] = None):
        self._imap_factory = imap_factory or (lambda: imaplib.IMAP4_SSL(
            IMAP_HOST, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=IMAP_TIMEOUT))

    def fetch(self, since_ts: float, state: Optional[dict]) -> tuple[list[bytes], dict]:
        """since_ts 以降の中継アドレスからのメールのうち、前回（state）より新しいものを返す。"""
        try:
            m = self._imap_factory()
        except (OSError, imaplib.IMAP4.error, socket.timeout) as e:
            raise AmazonError(f"メールサーバー（IMAP）に接続できません（{type(e).__name__}）") from None
        try:
            try:
                m.login(IMAP_USER, IMAP_PASSWORD)
            except imaplib.IMAP4.error:
                raise AmazonError("メールサーバー（IMAP）にログインできません（AMAZON_IMAP_USER とアプリ パスワードを確認してください）") from None
            typ, _ = m.select('"' + IMAP_FOLDER.replace('"', "") + '"', readonly=True)
            if typ != "OK":
                raise AmazonError(f"メールのフォルダ「{IMAP_FOLDER}」を開けません")
            validity = ((m.response("UIDVALIDITY")[1] or [b""])[0] or b"")
            validity = validity.decode() if isinstance(validity, bytes) else str(validity)
            last = int(state.get("uid") or 0) if state and state.get("validity") == validity else 0
            uids: set[int] = set()
            for dom in RELAY_DOMAINS:
                typ, data = m.uid("SEARCH", None, "SINCE", _imap_date(since_ts), "FROM", f'"@{dom}"')
                if typ != "OK":
                    raise AmazonError("メールを検索できませんでした")
                uids.update(int(x) for x in (data[0] or b"").split())
            if EMAIL_FROM:                      # メールソフトから直接返信した分（フォルダに入っていれば）
                typ, data = m.uid("SEARCH", None, "SINCE", _imap_date(since_ts), "FROM", f'"{EMAIL_FROM}"')
                if typ == "OK":
                    uids.update(int(x) for x in (data[0] or b"").split())
            todo = sorted(u for u in uids if u > last)[:MAX_FETCH]
            out = []
            for u in todo:
                typ, data = m.uid("FETCH", str(u), "(BODY.PEEK[])")       # PEEK：既読にしない
                if typ == "OK":
                    out.extend(x[1] for x in data if isinstance(x, tuple) and len(x) > 1)
            new_state = {"validity": validity, "uid": max(todo) if todo else last}
            return out, new_state
        except AmazonError:
            raise
        except (OSError, imaplib.IMAP4.error, socket.timeout) as e:
            raise AmazonError(f"メールの取得中にエラーが発生しました（{type(e).__name__}）") from None
        finally:
            try:
                m.logout()
            except Exception:  # noqa: BLE001
                pass

    def send(self, to: str, subject: str, body: str, in_reply_to: Optional[str], references: Optional[str]) -> str:
        try:
            return notify.send_mail([to], subject, body, sender=EMAIL_FROM,
                                    headers={"In-Reply-To": in_reply_to, "References": references})
        except Exception as e:  # noqa: BLE001
            raise AmazonError("回答のメールを送信できませんでした：" + notify.describe_error(e)) from None


def _demo_mail(relay: str, name: str, subject: str, text: str, at: float, mid: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = f"{name} - Amazon Marketplace <{relay}>"
    msg["To"] = "shop@example.invalid"
    msg["Subject"] = subject
    msg["Date"] = format_datetime(datetime.fromtimestamp(at, JST))
    msg["Message-ID"] = mid
    msg.set_content("------------- メッセージ: -------------\n\n" + text +
                    "\n\n------------- メッセージ終了 -------------\n\n"
                    "このメッセージに返信するには、このメールに返信してください。\n（デモのメールです）\n")
    return msg.as_bytes()


class DemoMailClient:
    """開発環境のデモ用。Amazon の購入者メッセージの形のメールをメモリ上に持つ（送信はどこにも送らない）。"""
    mode = "demo"

    def __init__(self, now: Optional[float] = None):
        now = now or time.time()
        h = 3600
        r1, r2, r3 = ("demo-buyer1@marketplace.amazon.co.jp", "demo-buyer2@marketplace.amazon.co.jp",
                      "demo-buyer3@marketplace.amazon.co.jp")
        self._mails = [
            _demo_mail(r1, "デモ 一郎", "配送について 注文番号 250-0000000-0000001",
                       "1 週間前に注文したニトリル手袋がまだ届きません。配送状況を教えてください。",
                       now - 22 * h, "<demo-amz-1@example.invalid>"),
            _demo_mail(r2, "デモ 二郎", "商品の詳細について",
                       "ポリ袋 45L の厚みは何ミリですか？ゴミ袋として使いたいです。",
                       now - 3 * h, "<demo-amz-2@example.invalid>"),
            _demo_mail(r3, "デモ 三子", "返品について 注文番号 250-0000000-0000003",
                       "届いた手袋のサイズを間違えて注文してしまいました。未開封ですが返品できますか？",
                       now - 30 * h, "<demo-amz-3@example.invalid>"),
            _demo_mail(r3, "デモ 三子", "Re: 返品について 注文番号 250-0000000-0000003",
                       "返品の手続きはどこからすればよいですか？",
                       now - 1 * h, "<demo-amz-4@example.invalid>"),
        ]

    def fetch(self, since_ts: float, state: Optional[dict]) -> tuple[list[bytes], dict]:
        return list(self._mails), {}

    def send(self, to: str, subject: str, body: str, in_reply_to: Optional[str], references: Optional[str]) -> str:
        return make_msgid(domain="demo.invalid")


_client = None
_client_lock = threading.Lock()


def get_client(is_prod: bool):
    """メールが設定されていれば本物、開発環境ならデモ、本番で未設定なら None。"""
    global _client
    with _client_lock:
        if _client is None:
            if mail_configured():
                _client = MailClient()
            elif not is_prod:
                _client = DemoMailClient()
        return _client


def set_client(client) -> None:
    """テスト用：クライアントを差し替える（None で設定から作り直す）。"""
    global _client
    with _client_lock:
        _client = client


# ---------- 取得（同期） ----------

_sync_lock = threading.Lock()
LAST_SYNC_KEY = "amazon_last_sync"
LAST_ERROR_KEY = "amazon_last_error"
IMAP_STATE_KEY = "amazon_imap_state"
SEQ_KEY = "amazon_seq"


def _get_setting(conn, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _set_setting(conn, key: str, value: Optional[str]) -> None:
    if value is None:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
    else:
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, value))


def _next_no(conn) -> str:
    n = int(_get_setting(conn, SEQ_KEY) or 0) + 1
    _set_setting(conn, SEQ_KEY, str(n))
    return f"AMZ-{n:06d}"


def _find_inquiry(conn, relay: str, order_no: Optional[str]):
    """同じ購入者（中継アドレス）・同じ注文の問い合わせ。注文番号が無いメールは、その購入者の最新の問い合わせへ。"""
    if order_no:
        row = conn.execute("SELECT * FROM amazon_inquiries WHERE relay_addr = ? AND order_no = ? "
                           "ORDER BY updated_at DESC LIMIT 1", (relay, order_no)).fetchone()
        if row:
            return row
        row = conn.execute("SELECT * FROM amazon_inquiries WHERE relay_addr = ? AND order_no IS NULL "
                           "ORDER BY updated_at DESC LIMIT 1", (relay,)).fetchone()
        if row:
            conn.execute("UPDATE amazon_inquiries SET order_no = ? WHERE inquiry_no = ?", (order_no, row["inquiry_no"]))
        return row
    return conn.execute("SELECT * FROM amazon_inquiries WHERE relay_addr = ? ORDER BY updated_at DESC LIMIT 1",
                        (relay,)).fetchone()


def save_mail(conn, m: dict, now: float) -> str:
    """1 通を DB に反映する。戻り値：new（新しい問い合わせ）/ updated（既存に追加）/ same（取得済み）。"""
    if conn.execute("SELECT 1 FROM amazon_messages WHERE message_id = ?", (m["message_id"],)).fetchone():
        return "same"
    at = m["reg_at"] or now
    row = _find_inquiry(conn, m["relay_addr"], m["order_no"])
    if row is None:
        no = _next_no(conn)
        conn.execute("INSERT INTO amazon_inquiries(inquiry_no, relay_addr, buyer_name, order_no, subject, status, "
                     "reg_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                     (no, m["relay_addr"], m["buyer_name"], m["order_no"], m["subject"],
                      "未対応" if m["sender"] == "customer" else "対応中", at, now))
        result = "new"
    else:
        no = row["inquiry_no"]
        status = row["status"]
        if m["sender"] == "customer" and status == "完了":
            status = "対応中"                     # 完了後にお客様から追加の連絡
        elif m["sender"] == "shop" and status == "未対応":
            status = "対応中"
        conn.execute("UPDATE amazon_inquiries SET status = ?, buyer_name = COALESCE(buyer_name, ?), "
                     "reg_at = MIN(reg_at, ?), updated_at = ? WHERE inquiry_no = ?",
                     (status, m["buyer_name"], at, now, no))
        result = "updated"
    conn.execute("INSERT INTO amazon_messages(inquiry_no, message_id, sender, subject, message, parsed, attachments, reg_at) "
                 "VALUES(?,?,?,?,?,?,?,?)", (no, m["message_id"], m["sender"], m["subject"], m["message"], m["parsed"],
                                             m["attachments"], at))
    return result


def sync(db_factory: Callable, client, now: Optional[float] = None) -> dict:
    """直近 SYNC_DAYS 日のメールを取得して DB に反映する。同時には 1 つだけ走らせる。"""
    if not _sync_lock.acquire(blocking=False):
        return {"ok": True, "skipped": True}
    try:
        now = now or time.time()
        with db_factory() as conn:
            try:
                state = json.loads(_get_setting(conn, IMAP_STATE_KEY) or "null")
            except ValueError:
                state = None
        try:
            raws, new_state = client.fetch(now - SYNC_DAYS * 86400, state)
        except AmazonError as e:
            with db_factory() as conn:
                _set_setting(conn, LAST_ERROR_KEY, json.dumps({"at": now, "message": str(e)}, ensure_ascii=False))
            raise
        mails = [x for x in (parse_mail(r, (EMAIL_FROM, IMAP_USER)) for r in raws) if x]
        mails.sort(key=lambda x: x["reg_at"] or now)          # 古い順に（最初のメールで問い合わせを作る）
        counts = {"new": 0, "updated": 0, "same": 0, "ignored": len(raws) - len(mails)}
        with db_factory() as conn:
            for m in mails:
                counts[save_mail(conn, m, now)] += 1
            if new_state:
                _set_setting(conn, IMAP_STATE_KEY, json.dumps(new_state))
            _set_setting(conn, LAST_SYNC_KEY, str(now))
            _set_setting(conn, LAST_ERROR_KEY, None)
        return {"ok": True, "fetched": len(raws), **counts}
    finally:
        _sync_lock.release()


def sync_state(conn) -> dict:
    vals = {r["key"]: r["value"] for r in conn.execute(
        "SELECT key, value FROM settings WHERE key IN (?, ?)", (LAST_SYNC_KEY, LAST_ERROR_KEY))}
    try:
        err = json.loads(vals[LAST_ERROR_KEY]) if vals.get(LAST_ERROR_KEY) else None
    except ValueError:
        err = None
    last = vals.get(LAST_SYNC_KEY)
    return {"last_sync": float(last) if last else None, "last_error": err}


def reply_headers(conn, no: str) -> dict:
    """回答メールの宛先・件名・In-Reply-To / References（お客様の最後のメールへの返信にする）。"""
    inq = conn.execute("SELECT relay_addr, subject FROM amazon_inquiries WHERE inquiry_no = ?", (no,)).fetchone()
    last = conn.execute("SELECT message_id, subject FROM amazon_messages WHERE inquiry_no = ? AND sender = 'customer' "
                        "ORDER BY reg_at DESC, id DESC LIMIT 1", (no,)).fetchone()
    refs = [r[0] for r in conn.execute("SELECT message_id FROM amazon_messages WHERE inquiry_no = ? "
                                       "AND message_id NOT LIKE '<sha256-%' ORDER BY reg_at, id", (no,))][-10:]
    subject = (last["subject"] if last and last["subject"] else inq["subject"]) or "お問い合わせ"
    if not re.match(r"(?i)^re\s*[:：]", subject):
        subject = "Re: " + subject
    return {"to": inq["relay_addr"], "subject": subject[:300],
            "in_reply_to": last["message_id"] if last and not last["message_id"].startswith("<sha256-") else None,
            "references": " ".join(refs) or None}


def purge(conn, before: float) -> int:
    """保存期間を過ぎた写しを消す（メールボックスとセラーセントラルの原本はそのまま）。"""
    return conn.execute("DELETE FROM amazon_inquiries WHERE updated_at < ?", (before,)).rowcount


# ---------- 裏のスレッド（メールが設定されているときだけ、SYNC_MINUTES 分ごとに取得） ----------

_worker_started = False


def start_worker(db_factory: Callable) -> None:
    global _worker_started
    if _worker_started or not mail_configured():
        return
    _worker_started = True

    def _loop():
        while True:
            try:
                client = get_client(True)
                if client is not None:
                    sync(db_factory, client)
            except AmazonError as e:
                log.warning("Amazon のメッセージを取得できませんでした：%s", e)
            except Exception:  # noqa: BLE001
                log.exception("Amazon のメッセージの取得でエラー")
            time.sleep(SYNC_MINUTES * 60)

    threading.Thread(target=_loop, name="amazon-sync", daemon=True).start()


load_config()
