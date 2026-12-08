"""
メール通知（v13：管理者への通知、v15：お客様への回答のお知らせ）

役割：
  - お客様がチャット内のお問い合わせフォームを送信したとき、管理者にメールで知らせる（v15 で、有人対応に
    なった時点から、フォームが送信された時点に変更）。
    メールには個人情報（会話の本文・お客様のメールアドレス）を入れない。理由・受付番号・管理画面へのリンクだけ。
  - v15：担当者が管理画面から回答したとき、フォームにメールアドレスを書いたお客様にだけ「回答が届きました」と
    知らせる。回答の内容は書かず、会話を開くリンク（期限付き）だけ。お客様の操作だけでは送られない
    （フォームを使って他人のアドレスにメールを送らせることはできない）。受付の確認メールも送らない。
  - 送信は「送信待ち（notifications 表）に積む → 裏のスレッドが送る」。お客様への回答を待たせず、
    失敗しても再送し、再起動しても取りこぼさない。

設定：
  - SMTP サーバー・アカウント・パスワードは環境変数だけ（画面には出さない）。Google Workspace の例は
    docs/mail-notification.md。SMTP_HOST が未設定なら通知は一切行わない（これまでと同じ動作）。
  - 宛先は管理画面「通知設定」で変更できる（DB の settings）。未設定なら環境変数 NOTIFY_EMAIL_TO を使う。
"""

from __future__ import annotations

import json
import logging
import os
import re
import smtplib
import socket
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Callable, Optional

log = logging.getLogger("ai-support")

NOTIFY_SCHEMA = """
CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  REAL NOT NULL,
    kind        TEXT NOT NULL,                -- handover（お問い合わせ）/ recipients_changed（宛先の変更）/ reply_notice（v15：お客様へ）
    session_id  TEXT,
    ticket_id   TEXT,
    recipients  TEXT NOT NULL,                -- JSON 配列
    subject     TEXT NOT NULL,
    body        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending / sent / failed
    attempts    INTEGER NOT NULL DEFAULT 0,
    next_try    REAL NOT NULL,
    last_error  TEXT,
    sent_at     REAL
);
CREATE INDEX IF NOT EXISTS idx_notifications_due ON notifications(status, next_try);
CREATE INDEX IF NOT EXISTS idx_notifications_session ON notifications(session_id, kind, created_at);
"""


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


# ---------- 環境変数（load_config で読む。main.py が backend/.env を読んだ後にもう一度呼ぶ） ----------
SMTP_HOST = ""                  # 例：smtp.gmail.com / smtp-relay.gmail.com
SMTP_PORT = 587                 # 587 = STARTTLS / 465 = SSL（阿里雲は 25 番が使えない）
SMTP_USER = ""                  # 空 = 認証なし（Google の SMTP リレーを IP で許可した場合）
SMTP_PASSWORD = ""
NOTIFY_EMAIL_FROM = ""          # 空 = SMTP_USER
NOTIFY_EMAIL_TO = ""            # 宛先の初期値（管理画面で保存したら画面の値を使う）
PUBLIC_BASE_URL = ""            # メールのリンク用（例：https://support.example.com）
NOTIFY_INTERVAL_MINUTES = 30    # 同じ会話からの通知の間隔
NOTIFY_DAILY_LIMIT = 100        # 有人対応の通知の 1 日あたり上限（0 = 無制限）


def load_config() -> None:
    global SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, NOTIFY_EMAIL_FROM, NOTIFY_EMAIL_TO, PUBLIC_BASE_URL
    global NOTIFY_INTERVAL_MINUTES, NOTIFY_DAILY_LIMIT
    SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
    SMTP_PORT = _env_int("SMTP_PORT", 587)
    SMTP_USER = os.environ.get("SMTP_USER", "").strip()
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    NOTIFY_EMAIL_FROM = os.environ.get("NOTIFY_EMAIL_FROM", "").strip() or SMTP_USER
    NOTIFY_EMAIL_TO = os.environ.get("NOTIFY_EMAIL_TO", "")
    PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    NOTIFY_INTERVAL_MINUTES = max(0, _env_int("NOTIFY_INTERVAL_MINUTES", 30))
    NOTIFY_DAILY_LIMIT = max(0, _env_int("NOTIFY_DAILY_LIMIT", 100))


load_config()

MAX_RECIPIENTS = 10
MAX_ATTEMPTS = 3
RETRY_DELAYS = (60, 300)        # 1 回目の失敗後 1 分、2 回目の失敗後 5 分で再送
CLAIM_SECONDS = 600             # 送信中に落ちた場合、10 分後に再送の対象に戻る
KEEP_DAYS = 90
SEND_TIMEOUT = 15

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)+$")


def smtp_configured() -> bool:
    return bool(SMTP_HOST and NOTIFY_EMAIL_FROM)


def valid_email(addr: str) -> bool:
    """1 件のメールアドレスとして正しい形か（改行などを含むものは不可。v15：お客様のフォーム入力の検証）。"""
    return bool(addr) and len(addr) <= 254 and bool(_EMAIL_RE.match(addr))


def mask_address(addr: str) -> str:
    """お客様のアドレスを管理画面の送信履歴に出すときの伏せ字（例：ta***@example.com）。"""
    local, _, domain = addr.partition("@")
    return (local[:2] + "***@" + domain) if domain else "***"


def parse_recipients(items) -> list[str]:
    """宛先を検証して重複を除く。不正なら ValueError（画面に出す日本語のメッセージ）。"""
    if isinstance(items, str):
        items = re.split(r"[\s,;、]+", items)
    out: list[str] = []
    seen = set()
    for raw in items or []:
        a = str(raw).strip()
        if not a:
            continue
        if len(a) > 254 or not _EMAIL_RE.match(a):
            raise ValueError(f"メールアドレスの形式が正しくありません：{a[:80]}")
        if a.lower() in seen:
            continue
        seen.add(a.lower())
        out.append(a)
    if len(out) > MAX_RECIPIENTS:
        raise ValueError(f"宛先は {MAX_RECIPIENTS} 件までです")
    return out


def env_recipients() -> list[str]:
    try:
        return parse_recipients(NOTIFY_EMAIL_TO)
    except ValueError as e:
        log.warning("環境変数 NOTIFY_EMAIL_TO を読み込めませんでした：%s", e)
        return []


# ---------- 送信 ----------

def send_mail(recipients: list[str], subject: str, body: str, *, sender: str = "",
              headers: Optional[dict] = None) -> str:
    """1 通送る。戻り値は Message-ID。失敗は例外（テストではこの関数を差し替える）。
    sender：差出人（空 = NOTIFY_EMAIL_FROM）。headers：In-Reply-To など追加のヘッダー（v18：Amazon への返信）。"""
    sender = sender or NOTIFY_EMAIL_FROM
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1] or None)
    for k, v in (headers or {}).items():
        if v:
            msg[k] = v
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if SMTP_PORT == 465:
        smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=SEND_TIMEOUT, context=ctx)
    else:
        smtp = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SEND_TIMEOUT)
    with smtp as s:
        if SMTP_PORT != 465:
            s.starttls(context=ctx)          # 平文では送らない
        if SMTP_USER:
            s.login(SMTP_USER, SMTP_PASSWORD)
        s.send_message(msg)
    return msg["Message-ID"]


def describe_error(e: BaseException) -> str:
    """送信エラーを管理者向けの日本語にする（パスワードなどは含めない）。"""
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "SMTP の認証に失敗しました（SMTP_USER とアプリ パスワードを確認してください）"
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "宛先が受け付けられませんでした（アドレス、または社外への送信制限を確認してください）"
    if isinstance(e, smtplib.SMTPSenderRefused):
        return "送信元アドレスが受け付けられませんでした（NOTIFY_EMAIL_FROM を確認してください）"
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "SMTP サーバーへの接続がタイムアウトしました（ホスト名・ポート・ファイアウォールを確認してください）"
    if isinstance(e, (ConnectionError, socket.gaierror, OSError)) and not isinstance(e, smtplib.SMTPException):
        return f"SMTP サーバーに接続できません（{type(e).__name__}）"
    if isinstance(e, smtplib.SMTPResponseException):
        return f"SMTP サーバーがエラーを返しました（{e.smtp_code}）"
    return f"送信に失敗しました（{type(e).__name__}）"


# ---------- 文面 ----------

def _admin_link(session_id: str) -> str:
    return f"{PUBLIC_BASE_URL}/admin?session={session_id}" if PUBLIC_BASE_URL else ""


def handover_mail(tickets: list[dict], session_id: str, now: float) -> tuple[str, str]:
    reasons = "・".join(dict.fromkeys(t["reason"] for t in tickets))
    ids = "、".join(t["id"] for t in tickets)
    link = _admin_link(session_id)
    subject = f"【AIサポート】お問い合わせが届きました（{reasons}）"
    body = (
        "AI チャットのお問い合わせフォームから、お問い合わせが届きました。\n"
        "管理画面で内容を確認し、会話画面の「担当者として回答」から回答してください。\n"
        "回答はお客様のチャット画面に表示されます（急ぎでなくてかまいません）。\n\n"
        f"日時：{time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}\n"
        f"理由：{reasons}\n"
        f"受付番号：{ids}\n"
        + (f"会話の内容（管理画面・要ログイン）：{link}\n" if link
           else "会話の内容：管理画面の「チケット」で受付番号を確認してください\n")
        + "\n"
        "※ このメールには、お問い合わせの本文やお客様のメールアドレスなどの個人情報は含めていません。\n"
        f"※ 同じ会話からの通知は {NOTIFY_INTERVAL_MINUTES} 分に 1 回までです。\n"
        "※ このメールは自動送信です。返信しないでください。\n"
    )
    return subject, body


def reply_notice_mail(shop: str, link: str, lang: str, days: int) -> tuple[str, str]:
    """v15：お客様への「担当者から回答が届きました」。回答の内容・お問い合わせの内容は書かない。"""
    if lang == "zh":
        subject = f"【{shop}】您的咨询已有回复"
        body = (
            "感谢您的咨询。\n"
            "工作人员已在聊天窗口中回复了您的问题，请点击下面的链接查看。\n\n"
            f"{link}\n\n"
            f"※ 链接有效期为 {days} 天。\n"
            "※ 为保护您的信息，本邮件不包含回复内容。\n"
            "※ 本邮件为系统自动发送，请勿直接回复。\n"
            "※ 如果您没有进行过咨询，请忽略本邮件。\n"
        )
    else:
        subject = f"【{shop}】お問い合わせへの回答が届きました"
        body = (
            "お問い合わせいただき、ありがとうございます。\n"
            "担当者からの回答をチャットに掲載しました。下のリンクからご確認ください。\n\n"
            f"{link}\n\n"
            f"※ リンクの有効期限は {days} 日です。\n"
            "※ お客様の情報を守るため、このメールには回答の内容を記載していません。\n"
            "※ このメールは送信専用です。ご返信いただいてもお答えできません。\n"
            "※ お心当たりがない場合は、このメールを破棄してください。\n"
        )
    return subject, body


def recipients_changed_mail(old: list[str], new: list[str], ip: str, now: float) -> tuple[str, str]:
    subject = "【AIサポート】有人対応の通知先が変更されました"
    body = (
        "管理画面で、有人対応のメール通知の宛先が変更されました。\n"
        "今後、このアドレスには通知が届かない場合があります。\n\n"
        f"日時：{time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}\n"
        f"変更前：{', '.join(old) or '（なし）'}\n"
        f"変更後：{', '.join(new) or '（なし）'}\n"
        f"操作元 IP：{ip}\n\n"
        "心当たりがない場合は、管理画面のパスワードを変更し、通知先を元に戻してください。\n"
        "※ このメールは自動送信です。返信しないでください。\n"
    )
    return subject, body


# ---------- 送信待ち ----------

def enqueue(conn, kind: str, recipients: list[str], subject: str, body: str, *,
            session_id: Optional[str] = None, ticket_id: Optional[str] = None, now: Optional[float] = None) -> int:
    now = now or time.time()
    cur = conn.execute(
        "INSERT INTO notifications(created_at, kind, session_id, ticket_id, recipients, subject, body, next_try) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (now, kind, session_id, ticket_id, json.dumps(recipients, ensure_ascii=False), subject, body, now),
    )
    return cur.lastrowid


def queue_handover(conn, session_id: str, tickets: list[dict], recipients: list[str],
                   now: Optional[float] = None) -> str:
    """有人対応の通知を積む。戻り値：queued / throttled / daily_limit / no_recipients / not_configured。"""
    if not smtp_configured():
        return "not_configured"
    if not recipients:
        return "no_recipients"
    now = now or time.time()
    if conn.execute("SELECT 1 FROM notifications WHERE kind = 'handover' AND session_id = ? AND created_at > ? LIMIT 1",
                    (session_id, now - NOTIFY_INTERVAL_MINUTES * 60)).fetchone():
        return "throttled"            # 同じ会話から続けて有人対応になっても、一定時間は 1 通だけ
    if NOTIFY_DAILY_LIMIT > 0:
        lt = time.localtime(now)
        midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        n = conn.execute("SELECT COUNT(*) FROM notifications WHERE kind = 'handover' AND created_at >= ?",
                         (midnight,)).fetchone()[0]
        if n >= NOTIFY_DAILY_LIMIT:
            log.warning("有人対応の通知が 1 日の上限（%d 通）に達したため送りません（session=%s）", NOTIFY_DAILY_LIMIT, session_id)
            return "daily_limit"
    subject, body = handover_mail(tickets, session_id, now)
    enqueue(conn, "handover", recipients, subject, body, session_id=session_id,
            ticket_id=",".join(t["id"] for t in tickets), now=now)
    return "queued"


def queue_reply_notice(conn, session_id: str, ticket_id: str, email: str, lang: str, shop: str,
                       make_link: Callable[[], str], days: int, now: Optional[float] = None) -> str:
    """v15：担当者の回答をお客様に知らせるメールを積む。
    戻り値：queued / throttled / no_email / not_configured。make_link はリンク（トークン入り）を作る関数で、
    実際に積むときだけ呼ぶ。同じチケットへのお知らせは NOTIFY_INTERVAL_MINUTES 分に 1 通まで
    （担当者が続けて何通か回答しても、お客様に届くのは 1 通）。"""
    if not email or not valid_email(email):
        return "no_email"
    if not (smtp_configured() and PUBLIC_BASE_URL):
        return "not_configured"
    now = now or time.time()
    if conn.execute("SELECT 1 FROM notifications WHERE kind = 'reply_notice' AND ticket_id = ? AND created_at > ? LIMIT 1",
                    (ticket_id, now - NOTIFY_INTERVAL_MINUTES * 60)).fetchone():
        return "throttled"
    subject, body = reply_notice_mail(shop, make_link(), lang, days)
    enqueue(conn, "reply_notice", [email], subject, body, session_id=session_id, ticket_id=ticket_id, now=now)
    return "queued"


def resume_url(token: str) -> str:
    return f"{PUBLIC_BASE_URL}/?resume={token}"


_process_lock = threading.Lock()


def process_due(db_factory: Callable, now: Optional[float] = None, limit: int = 20) -> int:
    """送信時刻になった通知を送る。送った件数を返す。SMTP の通信中は DB をつかまない。"""
    if not smtp_configured():
        return 0
    sent = 0
    with _process_lock:
        now = now or time.time()
        with db_factory() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT id, recipients, subject, body, attempts FROM notifications "
                "WHERE status = 'pending' AND next_try <= ? ORDER BY id LIMIT ?", (now, limit))]
        for r in rows:
            with db_factory() as conn:   # 取り合い防止（複数プロセスでも 1 通だけ送る）
                claimed = conn.execute(
                    "UPDATE notifications SET attempts = attempts + 1, next_try = ? "
                    "WHERE id = ? AND status = 'pending' AND next_try <= ?",
                    (now + CLAIM_SECONDS, r["id"], now)).rowcount
            if not claimed:
                continue
            attempts = r["attempts"] + 1
            try:
                send_mail(json.loads(r["recipients"]), r["subject"], r["body"])
            except Exception as e:  # noqa: BLE001
                err = describe_error(e)
                done = attempts >= MAX_ATTEMPTS
                log.warning("通知メールの送信に失敗しました（id=%s、%d 回目）：%s", r["id"], attempts, err)
                with db_factory() as conn:
                    conn.execute("UPDATE notifications SET status = ?, next_try = ?, last_error = ? WHERE id = ?",
                                 ("failed" if done else "pending",
                                  now + RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)], err, r["id"]))
                continue
            with db_factory() as conn:
                conn.execute("UPDATE notifications SET status = 'sent', sent_at = ?, last_error = NULL WHERE id = ?",
                             (time.time(), r["id"]))
            sent += 1
    return sent


def purge(conn, now: Optional[float] = None, reply_keep_days: int = KEEP_DAYS) -> int:
    """古い記録を消す。v15：お客様へのお知らせ（アドレスとリンクを含む）は reply_keep_days 日で消す。"""
    now = now or time.time()
    n = conn.execute("DELETE FROM notifications WHERE kind = 'reply_notice' AND created_at < ?",
                     (now - reply_keep_days * 86400,)).rowcount
    return n + conn.execute("DELETE FROM notifications WHERE created_at < ?", (now - KEEP_DAYS * 86400,)).rowcount


def recent(conn, limit: int = 10) -> list[dict]:
    """送信履歴（管理画面）。v15：お客様のアドレスは伏せ字にする。"""
    out = []
    for r in conn.execute(
            "SELECT id, created_at, kind, recipients, subject, status, attempts, last_error, sent_at "
            "FROM notifications ORDER BY id DESC LIMIT ?", (limit,)):
        rcpt = json.loads(r["recipients"])
        if r["kind"] == "reply_notice":
            rcpt = [mask_address(a) for a in rcpt]
        out.append({**dict(r), "recipients": rcpt})
    return out


# ---------- 裏のスレッド ----------

_wake = threading.Event()
_worker_started = False
_worker_lock = threading.Lock()


def wake() -> None:
    _wake.set()


def start_worker(db_factory: Callable, interval: float = 60) -> None:
    """送信用のスレッドを 1 本だけ起動する（積まれたら wake() ですぐ起きる。それ以外は interval 秒ごと）。"""
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True

    def _loop():
        while True:
            _wake.wait(interval)
            _wake.clear()
            try:
                process_due(db_factory)
            except Exception:  # noqa: BLE001
                log.exception("通知メールの送信処理でエラー")

    threading.Thread(target=_loop, name="notify-worker", daemon=True).start()
