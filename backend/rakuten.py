"""楽天の問い合わせ（R-Messe）を、管理画面「楽天問い合わせ」タブで確認・回答する（v17）。

仕組み：
  - 楽天 RMS の「問い合わせ管理 API」（inquirymng-api）から問い合わせを取得し、DB（rakuten_inquiries /
    rakuten_replies）に写しを置く。回答は担当者が画面で書き、API で楽天に送る（自動では送らない）。
  - API の呼び出し方は第三方の実装（docs/rakuten-inquiry-requirements.md 第 10 節）から整理したもの。
    正式な仕様は RMS にログインしないと見られないため、項目名などは正式な仕様で確認してから本番で使う。
  - 認証情報（RAKUTEN_SERVICE_SECRET / RAKUTEN_LICENSE_KEY / RAKUTEN_SHOP_ID）が無い開発環境では、
    デモ用の問い合わせ（DemoInquiryClient、メモリ上）で画面を動かす。本番では認証情報が無ければ使えない。

状態（status）：未対応 / 対応中 は本システムだけのもの。完了 は楽天の「完了」と同期する。
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

log = logging.getLogger("ai-support")

RMS_BASE = "https://api.rms.rakuten.co.jp/es/1.0/inquirymng-api"
STATUSES = ("未対応", "対応中", "完了")
JST = timezone(timedelta(hours=9))
INQUIRY_NO_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_REPLY_CHARS = 5000           # 回答の最大文字数（楽天側の上限は正式な仕様で確認する）
PAGE_LIMIT = 100                 # 一覧の 1 ページの件数
MAX_PAGES = 50                   # 1 回の取得で読むページの上限（暴走防止）
HTTP_TIMEOUT = 20

RAKUTEN_SCHEMA = """
CREATE TABLE IF NOT EXISTS rakuten_inquiries (
    inquiry_no      TEXT PRIMARY KEY,            -- 楽天の問い合わせ番号
    user_name       TEXT,
    user_mask_email TEXT,                        -- 楽天がマスクしたアドレス（本物のアドレスではない）
    order_no        TEXT,
    item_name       TEXT,
    item_url        TEXT,
    category        TEXT,
    inquiry_type    TEXT,
    message         TEXT NOT NULL,
    attachments     TEXT,                        -- 添付のファイル名（JSON 配列）。中身は取得しない
    reg_at          REAL NOT NULL,               -- お客様が問い合わせた日時
    remote_completed INTEGER NOT NULL DEFAULT 0, -- 楽天側で完了か
    read_by_merchant INTEGER NOT NULL DEFAULT 0, -- 楽天側で店舗が既読か
    status          TEXT NOT NULL DEFAULT '未対応',
    synced_at       REAL NOT NULL,
    updated_at      REAL NOT NULL                -- 最後の動き（取得した新しいやり取り・回答・状態の変更）
);
CREATE INDEX IF NOT EXISTS idx_rakuten_inquiries_status ON rakuten_inquiries(status, reg_at);
CREATE TABLE IF NOT EXISTS rakuten_replies (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    inquiry_no  TEXT NOT NULL REFERENCES rakuten_inquiries(inquiry_no) ON DELETE CASCADE,
    remote_id   TEXT,                            -- 楽天の返信 ID（本システムから送った直後は NULL。次の取得で埋める）
    sender      TEXT NOT NULL,                   -- customer / shop
    message     TEXT NOT NULL,
    attachments TEXT,
    reg_at      REAL NOT NULL,
    sent_by     TEXT,                            -- 本システムから送ったときの担当者
    draft_used  INTEGER NOT NULL DEFAULT 0,      -- AI の下書きを使ったか（本システムから送ったときだけ）
    UNIQUE(inquiry_no, remote_id)
);
CREATE INDEX IF NOT EXISTS idx_rakuten_replies_inquiry ON rakuten_replies(inquiry_no, reg_at);
"""


class RakutenError(Exception):
    """楽天 API の呼び出しに失敗した（メッセージは画面に出してよい内容だけ。認証情報は含めない）。"""


# ---------- 設定（環境変数。main.py が .env を読んだあとに load_config() で読み直す） ----------

SERVICE_SECRET = ""
LICENSE_KEY = ""
SHOP_ID = ""
SYNC_MINUTES = 5
SYNC_DAYS = 30
RMESSE_URL = ""


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def load_config() -> None:
    global SERVICE_SECRET, LICENSE_KEY, SHOP_ID, SYNC_MINUTES, SYNC_DAYS, RMESSE_URL, _client
    SERVICE_SECRET = os.environ.get("RAKUTEN_SERVICE_SECRET", "").strip()
    LICENSE_KEY = os.environ.get("RAKUTEN_LICENSE_KEY", "").strip()
    SHOP_ID = os.environ.get("RAKUTEN_SHOP_ID", "").strip()
    SYNC_MINUTES = max(1, _env_int("RAKUTEN_SYNC_MINUTES", 5))
    SYNC_DAYS = min(max(1, _env_int("RAKUTEN_SYNC_DAYS", 30)), 365)
    url = os.environ.get("RAKUTEN_RMESSE_URL", "").strip()
    RMESSE_URL = url if url.startswith("https://") else ""
    _client = None


def api_configured() -> bool:
    return bool(SERVICE_SECRET and LICENSE_KEY and SHOP_ID)


# ---------- 楽天の項目 → 本システムの形 ----------

def parse_dt(value) -> Optional[float]:
    """楽天の日時（ISO 8601。タイムゾーンが無ければ日本時間）を UNIX 秒に。読めなければ None。"""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace(" ", "T")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=JST)
    return dt.timestamp()


def _labels(atts) -> Optional[str]:
    names = [str(a.get("label") or "")[:200] for a in (atts or []) if isinstance(a, dict)]
    names = [n for n in names if n]
    return json.dumps(names, ensure_ascii=False) if names else None


def _reply_sender(r: dict) -> str:
    """返信の送り手。replyFrom が無い・不明なら店舗の返信とみなす（正式な仕様で確認する）。"""
    frm = str(r.get("replyFrom") or "").strip().lower()
    return "customer" if frm in ("user", "customer", "buyer", "お客様", "購入者") else "shop"


def normalize_inquiry(raw: dict) -> Optional[dict]:
    """API の問い合わせ 1 件を、DB に入れる形に。問い合わせ番号・本文・日時が無いものは捨てる。"""
    no = str(raw.get("inquiryNumber") or "").strip()
    reg_at = parse_dt(raw.get("regDate"))
    if not INQUIRY_NO_RE.match(no) or reg_at is None:
        return None
    replies = []
    for r in raw.get("replies") or []:
        if not isinstance(r, dict) or r.get("isMessageDeleted"):
            continue
        rid = r.get("id")
        at = parse_dt(r.get("regDate"))
        if rid is None or at is None:
            continue
        replies.append({"remote_id": str(rid), "sender": _reply_sender(r), "message": str(r.get("message") or ""),
                        "attachments": _labels(r.get("attachments")), "reg_at": at})
    return {
        "inquiry_no": no,
        "user_name": str(raw.get("userName") or "")[:100] or None,
        "user_mask_email": str(raw.get("userMaskEmail") or "")[:200] or None,
        "order_no": str(raw.get("orderNumber") or "")[:64] or None,
        "item_name": str(raw.get("itemName") or "")[:300] or None,
        "item_url": str(raw.get("itemUrl") or "") if str(raw.get("itemUrl") or "").startswith("https://") else None,
        "category": str(raw.get("category") or "")[:100] or None,
        "inquiry_type": str(raw.get("type") or "")[:100] or None,
        "message": "" if raw.get("isMessageDeleted") else str(raw.get("message") or ""),
        "attachments": _labels(raw.get("attachments")),
        "reg_at": reg_at,
        "remote_completed": 1 if raw.get("isCompleted") else 0,
        "read_by_merchant": 1 if raw.get("readByMerchant") else 0,
        "replies": replies,
    }


# ---------- クライアント（本物 / デモ）：同じメソッドを持つ ----------

class RmsInquiryClient:
    """楽天 RMS の問い合わせ管理 API。"""
    mode = "api"

    def __init__(self, service_secret: str, license_key: str, shop_id: str, base: str = RMS_BASE,
                 opener: Optional[Callable] = None):
        token = base64.b64encode(f"{service_secret}:{license_key}".encode()).decode()
        self._auth = "ESA " + token
        self.shop_id = shop_id
        self.base = base.rstrip("/")
        self._open = opener or urllib.request.urlopen

    def _request(self, method: str, path: str, query: Optional[dict] = None, body: Optional[dict] = None) -> dict:
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": self._auth, "Content-Type": "application/json; charset=utf-8"})
        try:
            with self._open(req, timeout=HTTP_TIMEOUT) as res:
                text = res.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                err = json.loads(e.read().decode("utf-8", "replace")).get("error") or {}
                detail = f"：{err.get('code', '')} {err.get('message', '')}".rstrip()
            except Exception:  # noqa: BLE001
                pass
            hint = "（ライセンスキーの期限切れ・権限を確認してください）" if e.code in (401, 403) else ""
            raise RakutenError(f"楽天 API がエラーを返しました（HTTP {e.code}{detail[:200]}）{hint}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RakutenError(f"楽天 API に接続できません（{type(e).__name__}）") from None
        try:
            return json.loads(text) if text.strip() else {}
        except ValueError:
            raise RakutenError("楽天 API の応答を読めませんでした") from None

    @staticmethod
    def _date(ts: float) -> str:
        return datetime.fromtimestamp(ts, JST).strftime("%Y-%m-%dT%H:%M:%S")

    def list_inquiries(self, from_ts: float, to_ts: float) -> list[dict]:
        out = []
        for page in range(1, MAX_PAGES + 1):
            data = self._request("GET", "/inquiries", {"fromDate": self._date(from_ts), "toDate": self._date(to_ts),
                                                       "limit": PAGE_LIMIT, "page": page})
            out.extend(x for x in data.get("list") or [] if isinstance(x, dict))
            if page >= int(data.get("totalPageCount") or 1):
                break
        return out

    def reply(self, inquiry_no: str, message: str) -> dict:
        data = self._request("POST", "/inquiry/reply",
                             body={"inquiryNumber": inquiry_no, "shopId": self.shop_id, "message": message})
        return data.get("result") or {}

    def _mark(self, what: str, nos: list[str]) -> None:
        data = self._request("PATCH", f"/inquiries/{what}", body={"inquiryNumbers": nos})
        errors = (data.get("result") or {}).get("error") or []
        if errors:
            raise RakutenError("楽天側で更新できませんでした：" + "、".join(
                f"{e.get('inquiryNumber', '')} {e.get('errorMessage', '')}".strip() for e in errors)[:300])

    def mark_read(self, nos: list[str]) -> None:
        self._mark("read", nos)

    def mark_complete(self, nos: list[str]) -> None:
        self._mark("complete", nos)

    def mark_incomplete(self, nos: list[str]) -> None:
        self._mark("incomplete", nos)


def _jst(ts: float) -> str:
    return datetime.fromtimestamp(ts, JST).isoformat()


class DemoInquiryClient:
    """開発環境のデモ用。楽天 API と同じ形の問い合わせをメモリ上に持ち、回答・完了も受け付ける。"""
    mode = "demo"

    def __init__(self, now: Optional[float] = None):
        self._lock = threading.Lock()
        self._seq = 9000
        now = now or time.time()
        h = 3600

        def inq(no, hours_ago, name, msg, *, order=None, item=None, category=None, replies=(), completed=False):
            return {"inquiryNumber": no, "userName": name, "userMaskEmail": f"demo-{no[-4:]}@example.invalid",
                    "message": msg, "regDate": _jst(now - hours_ago * h), "orderNumber": order, "itemName": item,
                    "category": category, "type": "商品・注文について", "isCompleted": completed,
                    "readByMerchant": bool(replies), "attachments": [],
                    "replies": [{"id": rid, "message": m, "regDate": _jst(now - ago * h), "replyFrom": frm}
                                for rid, frm, m, ago in replies]}

        self._items = {x["inquiryNumber"]: x for x in [
            inq("DEMO-0001", 2, "デモ 太郎", "3 日前に注文したニトリル手袋がまだ届きません。いつ頃届きますか？",
                order="000000-20261205-0000000001", item="ニトリル手袋 100 枚入り Mサイズ", category="配送について"),
            inq("DEMO-0002", 5, "デモ 花子", "届いた商品の箱が破損していて、中の手袋も一部破れていました。交換していただけますか？",
                order="000000-20261203-0000000002", item="ニトリル手袋 100 枚入り Sサイズ", category="返品・交換について"),
            inq("DEMO-0003", 20, "デモ 商事 経理部", "領収書の宛名を会社名（デモ商事株式会社）にして発行していただけますか。",
                order="000000-20261201-0000000003", category="領収書について"),
            inq("DEMO-0004", 30, "デモ 次郎", "このポリ袋は食品（野菜）に直接触れても大丈夫ですか？",
                item="ポリ袋 半透明 45L 50 枚", category="商品について",
                replies=[(8001, "shop", "お問い合わせありがとうございます。こちらの商品は食品衛生法の規格に適合しております。", 26),
                         (8002, "user", "ありがとうございます。冷凍保存にも使えますか？", 3)]),
            inq("DEMO-0005", 72, "デモ 三郎", "まとめ買い（10 ケース）の割引はありますか？", category="商品について",
                replies=[(8003, "shop", "10 ケース以上のご注文は法人大口のお見積りでご案内しております。", 70)],
                completed=True),
        ]}

    def list_inquiries(self, from_ts: float, to_ts: float) -> list[dict]:
        with self._lock:
            return [json.loads(json.dumps(x)) for x in self._items.values()
                    if from_ts <= (parse_dt(x["regDate"]) or 0) <= to_ts]

    def reply(self, inquiry_no: str, message: str) -> dict:
        with self._lock:
            item = self._items.get(inquiry_no)
            if not item:
                raise RakutenError("楽天側にこの問い合わせが見つかりません")
            self._seq += 1
            at = _jst(time.time())
            item["replies"].append({"id": self._seq, "message": message, "regDate": at, "replyFrom": "shop"})
            item["readByMerchant"] = True
            return {"inquiryNumber": inquiry_no, "message": message, "regDate": at, "replyFrom": "shop"}

    def _set(self, nos: list[str], key: str, value: bool) -> None:
        with self._lock:
            for no in nos:
                if no not in self._items:
                    raise RakutenError(f"楽天側で更新できませんでした：{no} が見つかりません")
                self._items[no][key] = value

    def mark_read(self, nos: list[str]) -> None:
        self._set(nos, "readByMerchant", True)

    def mark_complete(self, nos: list[str]) -> None:
        self._set(nos, "isCompleted", True)

    def mark_incomplete(self, nos: list[str]) -> None:
        self._set(nos, "isCompleted", False)


_client = None
_client_lock = threading.Lock()


def get_client(is_prod: bool):
    """認証情報があれば本物、開発環境ならデモ、本番で未設定なら None。"""
    global _client
    with _client_lock:
        if _client is None:
            if api_configured():
                _client = RmsInquiryClient(SERVICE_SECRET, LICENSE_KEY, SHOP_ID)
            elif not is_prod:
                _client = DemoInquiryClient()
        return _client


def set_client(client) -> None:
    """テスト用：クライアントを差し替える（None で設定から作り直す）。"""
    global _client
    with _client_lock:
        _client = client


# ---------- 取得（同期） ----------

_sync_lock = threading.Lock()
LAST_SYNC_KEY = "rakuten_last_sync"
LAST_ERROR_KEY = "rakuten_last_error"


def _set_setting(conn, key: str, value: Optional[str]) -> None:
    if value is None:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
    else:
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, value))


def save_inquiry(conn, inq: dict, now: float) -> str:
    """1 件を DB に反映する。戻り値：new / updated / same。"""
    row = conn.execute("SELECT status, remote_completed FROM rakuten_inquiries WHERE inquiry_no = ?",
                       (inq["inquiry_no"],)).fetchone()
    changed = row is None
    if row is None:
        status = "完了" if inq["remote_completed"] else "未対応"
        conn.execute(
            "INSERT INTO rakuten_inquiries(inquiry_no, user_name, user_mask_email, order_no, item_name, item_url, category, "
            "inquiry_type, message, attachments, reg_at, remote_completed, read_by_merchant, status, synced_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (inq["inquiry_no"], inq["user_name"], inq["user_mask_email"], inq["order_no"], inq["item_name"],
             inq["item_url"], inq["category"], inq["inquiry_type"], inq["message"], inq["attachments"], inq["reg_at"],
             inq["remote_completed"], inq["read_by_merchant"], status, now, now))
    else:
        status = row["status"]
        if inq["remote_completed"]:
            status = "完了"                       # 楽天で完了にした
        elif status == "完了":
            status = "対応中"                     # 楽天で未完了に戻した（お客様から追加の連絡など）
        changed = status != row["status"] or bool(row["remote_completed"]) != bool(inq["remote_completed"])
        conn.execute(
            "UPDATE rakuten_inquiries SET user_name = ?, user_mask_email = ?, order_no = ?, item_name = ?, item_url = ?, "
            "category = ?, inquiry_type = ?, message = ?, attachments = ?, remote_completed = ?, read_by_merchant = ?, "
            "status = ?, synced_at = ? WHERE inquiry_no = ?",
            (inq["user_name"], inq["user_mask_email"], inq["order_no"], inq["item_name"], inq["item_url"],
             inq["category"], inq["inquiry_type"], inq["message"], inq["attachments"], inq["remote_completed"],
             inq["read_by_merchant"], status, now, inq["inquiry_no"]))
    for r in inq["replies"]:
        if conn.execute("SELECT 1 FROM rakuten_replies WHERE inquiry_no = ? AND remote_id = ?",
                        (inq["inquiry_no"], r["remote_id"])).fetchone():
            continue
        # 本システムから送った回答（remote_id がまだ無い）なら、楽天の ID を埋めるだけ
        mine = conn.execute(
            "SELECT id FROM rakuten_replies WHERE inquiry_no = ? AND remote_id IS NULL AND sender = 'shop' AND message = ? "
            "ORDER BY id LIMIT 1", (inq["inquiry_no"], r["message"])).fetchone()
        if mine:
            conn.execute("UPDATE rakuten_replies SET remote_id = ? WHERE id = ?", (r["remote_id"], mine["id"]))
            continue
        conn.execute("INSERT INTO rakuten_replies(inquiry_no, remote_id, sender, message, attachments, reg_at) "
                     "VALUES(?,?,?,?,?,?)", (inq["inquiry_no"], r["remote_id"], r["sender"], r["message"],
                                             r["attachments"], r["reg_at"]))
        changed = True
    if changed and row is not None:
        conn.execute("UPDATE rakuten_inquiries SET status = ?, updated_at = ? WHERE inquiry_no = ?",
                     (status, now, inq["inquiry_no"]))
    return "new" if row is None else ("updated" if changed else "same")


def sync(db_factory: Callable, client, now: Optional[float] = None) -> dict:
    """直近 SYNC_DAYS 日の問い合わせを取得して DB に反映する。同時には 1 つだけ走らせる。"""
    if not _sync_lock.acquire(blocking=False):
        return {"ok": True, "skipped": True}
    try:
        now = now or time.time()
        try:
            raws = client.list_inquiries(now - SYNC_DAYS * 86400, now)
        except RakutenError as e:
            with db_factory() as conn:
                _set_setting(conn, LAST_ERROR_KEY, json.dumps({"at": now, "message": str(e)}, ensure_ascii=False))
            raise
        counts = {"new": 0, "updated": 0, "same": 0, "skipped_items": 0}
        with db_factory() as conn:
            for raw in raws:
                inq = normalize_inquiry(raw)
                if not inq:
                    counts["skipped_items"] += 1
                    continue
                counts[save_inquiry(conn, inq, now)] += 1
            _set_setting(conn, LAST_SYNC_KEY, str(now))
            _set_setting(conn, LAST_ERROR_KEY, None)
        if counts["skipped_items"]:
            log.warning("楽天の問い合わせ %d 件を読めませんでした（項目が足りない）", counts["skipped_items"])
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


def purge(conn, before: float) -> int:
    """保存期間を過ぎた写しを消す（楽天側の原本はそのまま）。"""
    return conn.execute("DELETE FROM rakuten_inquiries WHERE updated_at < ?", (before,)).rowcount


# ---------- 裏のスレッド（本物の API が設定されているときだけ、SYNC_MINUTES 分ごとに取得） ----------

_worker_started = False


def start_worker(db_factory: Callable) -> None:
    global _worker_started
    if _worker_started or not api_configured():
        return
    _worker_started = True

    def _loop():
        while True:
            try:
                client = get_client(True)
                if client is not None:
                    sync(db_factory, client)
            except RakutenError as e:
                log.warning("楽天の問い合わせを取得できませんでした：%s", e)
            except Exception:  # noqa: BLE001
                log.exception("楽天の問い合わせの取得でエラー")
            time.sleep(SYNC_MINUTES * 60)

    threading.Thread(target=_loop, name="rakuten-sync", daemon=True).start()


load_config()
