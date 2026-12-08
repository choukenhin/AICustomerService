"""
注文・商品データ（SQLite）

役割：
  - 注文照会・配送状況で使う注文データを DB（data/app.db）に置く。以前は engine.py の
    DEMO_ORDERS（コード内のダミー）だった。
  - テーブル定義（ORDERS_SCHEMA）、デモ用データの投入（seed_demo）、取り込み（upsert_orders）、
    管理画面向けの一覧・詳細を提供する。
  - engine.py には「注文番号 → 表示用 dict」を返す get() を持つオブジェクト（OrderRepo）だけを渡す。
    engine は DB を直接触らないので、テストでは MemoryOrderRepo を使える。
    外部の注文システム（EC-CUBE の API 等）と連携する場合も、get() を持つクラスを 1 つ書けばよい。

表示用 dict（OrderRepo.get の戻り値）：
  order_no, email, status, amount（合計・円）, product（商品名の要約）,
  items [{name, qty, unit_price}], logistics（「配送会社 追跡番号」／未発送は "-"）,
  track（["11/20 ご注文受付", ...] 古い順）, ordered_at（注文日時・UNIX 秒、無ければ None）, ordered（"11/20"）
"""

from __future__ import annotations

import hmac
import re
import sqlite3
import time
from contextlib import AbstractContextManager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional, Protocol

JST = timezone(timedelta(hours=9))

# 注文ステータス（engine の配送状況の分岐が、この値をそのまま使う）
STATUS_RECEIVED, STATUS_PREPARING, STATUS_SHIPPED, STATUS_DELIVERED, STATUS_CANCELLED = (
    "注文受付", "発送準備中", "発送済み", "配達完了", "キャンセル")
ORDER_STATUSES = (STATUS_RECEIVED, STATUS_PREPARING, STATUS_SHIPPED, STATUS_DELIVERED, STATUS_CANCELLED)

# 注文番号は 6 桁の数字（engine.extract_order_no が認識する形式と揃える）
ORDER_NO_RE = re.compile(r"^\d{6}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

ORDERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    sku         TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    price       INTEGER NOT NULL CHECK (price >= 0),          -- 税込・円
    url         TEXT NOT NULL DEFAULT '',
    active      INTEGER NOT NULL DEFAULT 1,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    order_no    TEXT PRIMARY KEY CHECK (order_no GLOB '[0-9][0-9][0-9][0-9][0-9][0-9]'),
    email       TEXT NOT NULL,                                -- 本人確認用（小文字で保存）
    status      TEXT NOT NULL CHECK (status IN ('注文受付', '発送準備中', '発送済み', '配達完了', 'キャンセル')),
    carrier     TEXT NOT NULL DEFAULT '',                     -- 配送会社
    tracking_no TEXT NOT NULL DEFAULT '',                     -- 追跡番号
    total       INTEGER NOT NULL CHECK (total >= 0),          -- 注文合計（税込・円）
    ordered_at  REAL NOT NULL,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS order_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no    TEXT NOT NULL REFERENCES orders(order_no) ON DELETE CASCADE,
    sku         TEXT REFERENCES products(sku) ON DELETE SET NULL,
    name        TEXT NOT NULL,                                -- 注文時点の商品名
    unit_price  INTEGER NOT NULL CHECK (unit_price >= 0),     -- 注文時点の単価
    qty         INTEGER NOT NULL CHECK (qty > 0)
);
CREATE TABLE IF NOT EXISTS order_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no    TEXT NOT NULL REFERENCES orders(order_no) ON DELETE CASCADE,
    at          REAL NOT NULL,
    text        TEXT NOT NULL                                 -- 配送状況の履歴（「江東区倉庫より出荷」等）
);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_no);
CREATE INDEX IF NOT EXISTS idx_order_events_order ON order_events(order_no, at);
CREATE INDEX IF NOT EXISTS idx_orders_ordered ON orders(ordered_at);
"""


# ============================================================
# デモ用データ（開発環境で、注文が 1 件も無いときだけ投入する）
#   注文番号・メールアドレス・金額は以前の DEMO_ORDERS と同じ（テスト・デモ手順が依存する）
# ============================================================

DEMO_PRODUCTS = [
    {"sku": "PVC-CL-M-1000", "name": "PVC手袋 透明 M 1000枚", "price": 4180},
    {"sku": "NBR-BL-L-1000", "name": "ニトリル手袋 ブルー L 1000枚", "price": 8140},
    {"sku": "NBR-BL-M-1000", "name": "ニトリル手袋 ブルー M 1000枚", "price": 8140},
    {"sku": "BAG-45L-800", "name": "平口ゴミ袋 45L 800枚", "price": 4620},
]

DEMO_ORDERS = [
    {"order_no": "100001", "email": "tanaka@example.com", "status": STATUS_SHIPPED,
     "carrier": "ヤマト運輸", "tracking_no": "4567-8901-2345", "total": 4180,
     "ordered_at": "2026-11-20T09:30:00+09:00",
     "items": [{"sku": "PVC-CL-M-1000", "name": "PVC手袋 透明 M 1000枚", "unit_price": 4180, "qty": 1}],
     "events": [{"at": "2026-11-20T09:30:00+09:00", "text": "ご注文受付"},
                {"at": "2026-11-20T15:00:00+09:00", "text": "江東区倉庫より出荷"},
                {"at": "2026-11-21T08:00:00+09:00", "text": "配送センター到着"},
                {"at": "2026-11-22T09:00:00+09:00", "text": "配達中"}]},
    {"order_no": "100002", "email": "li@example.com", "status": STATUS_PREPARING,
     "carrier": "", "tracking_no": "", "total": 8140,
     "ordered_at": "2026-11-22T10:15:00+09:00",
     "items": [{"sku": "NBR-BL-L-1000", "name": "ニトリル手袋 ブルー L 1000枚", "unit_price": 8140, "qty": 1}],
     "events": [{"at": "2026-11-22T10:15:00+09:00", "text": "ご注文受付"},
                {"at": "2026-11-22T13:00:00+09:00", "text": "倉庫にて準備中"}]},
    {"order_no": "100003", "email": "suzuki@example.com", "status": STATUS_DELIVERED,
     "carrier": "佐川急便", "tracking_no": "3344-5566-7788", "total": 4620,
     "ordered_at": "2026-11-15T11:00:00+09:00",
     "items": [{"sku": "BAG-45L-800", "name": "平口ゴミ袋 45L 800枚", "unit_price": 4620, "qty": 1}],
     "events": [{"at": "2026-11-15T11:00:00+09:00", "text": "ご注文受付"},
                {"at": "2026-11-16T14:00:00+09:00", "text": "発送"},
                {"at": "2026-11-18T12:00:00+09:00", "text": "配達完了"}]},
    # 複数商品の注文（注文カードに明細が並ぶことを確認できる）
    {"order_no": "100004", "email": "sato@example.com", "status": STATUS_SHIPPED,
     "carrier": "日本郵便", "tracking_no": "1122-3344-5566", "total": 20900,
     "ordered_at": "2026-11-24T16:40:00+09:00",
     "items": [{"sku": "NBR-BL-M-1000", "name": "ニトリル手袋 ブルー M 1000枚", "unit_price": 8140, "qty": 2},
               {"sku": "BAG-45L-800", "name": "平口ゴミ袋 45L 800枚", "unit_price": 4620, "qty": 1}],
     "events": [{"at": "2026-11-24T16:40:00+09:00", "text": "ご注文受付"},
                {"at": "2026-11-25T15:00:00+09:00", "text": "江東区倉庫より出荷"},
                {"at": "2026-11-26T09:00:00+09:00", "text": "配達中"}]},
]
DEMO_ORDER_NOS = [o["order_no"] for o in DEMO_ORDERS]


# ============================================================
# 共通処理
# ============================================================

def normalize_email(s: Any) -> str:
    return str(s or "").strip().lower()


def email_matches(order: Optional[dict], given: Any) -> bool:
    """本人確認：入力されたメールアドレスが注文時のものと一致するか（大文字小文字・前後の空白は無視）。"""
    if not order or not order.get("email"):
        return False
    a, b = normalize_email(order["email"]), normalize_email(given)
    return bool(b) and hmac.compare_digest(a.encode(), b.encode())


def mask_email(s: str) -> str:
    """管理画面の一覧表示用：ta****@example.com"""
    local, _, domain = str(s).partition("@")
    return (local[:2] + "****@" + domain) if domain else "****"


def to_ts(v: Any) -> float:
    """UNIX 秒・ISO 8601 文字列・datetime を UNIX 秒にする。タイムゾーンの無い日時は日本時間とみなす。"""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    d = v if isinstance(v, datetime) else datetime.fromisoformat(str(v))
    if d.tzinfo is None:
        d = d.replace(tzinfo=JST)
    return d.timestamp()


def _md(ts: float) -> str:
    d = datetime.fromtimestamp(ts, JST)
    return f"{d.month}/{d.day}"


def build_view(order: dict, items: Iterable[dict], events: Iterable[dict]) -> dict:
    """DB の行（または取り込み形式の dict）から、engine が使う表示用 dict を組み立てる。"""
    items = [{"name": i["name"], "qty": int(i["qty"]), "unit_price": int(i["unit_price"])} for i in items]
    events = sorted(({"at": to_ts(e["at"]), "text": e["text"]} for e in events), key=lambda e: e["at"])
    if not items:
        product = "-"
    elif len(items) == 1:
        product = items[0]["name"]
    else:
        product = f"{items[0]['name']} 他 {len(items) - 1} 点"
    logistics = " ".join(x for x in (order.get("carrier") or "", order.get("tracking_no") or "") if x) or "-"
    ordered_at = to_ts(order["ordered_at"]) if order.get("ordered_at") not in (None, "") else None
    return {
        "order_no": order["order_no"],
        "email": normalize_email(order["email"]),
        "status": order["status"],
        "amount": int(order["total"]),
        "product": product,
        "items": items,
        "logistics": logistics,
        "track": [f"{_md(e['at'])} {e['text']}" for e in events],
        # v19：会員の「最近のご注文」一覧で使う
        "ordered_at": ordered_at,
        "ordered": _md(ordered_at) if ordered_at else "",
    }


def validate_order(o: dict) -> dict:
    """取り込み形式の注文を検証・正規化する。不正なら ValueError（メッセージは管理画面に表示する）。"""
    no = str(o.get("order_no", "")).strip()
    if not ORDER_NO_RE.match(no):
        raise ValueError(f"注文番号は 6 桁の数字にしてください：{no!r}")
    email = normalize_email(o.get("email"))
    if not _EMAIL_RE.match(email):
        raise ValueError(f"注文 {no}：メールアドレスの形式が正しくありません")
    if o.get("status") not in ORDER_STATUSES:
        raise ValueError(f"注文 {no}：ステータスは {' / '.join(ORDER_STATUSES)} のいずれかにしてください")
    items = list(o.get("items") or [])
    if not items:
        raise ValueError(f"注文 {no}：商品明細（items）が 1 件以上必要です")
    try:
        total = int(o["total"])
        norm_items = [{"sku": (str(i["sku"]).strip() or None) if i.get("sku") else None,
                       "name": str(i["name"]).strip(), "unit_price": int(i["unit_price"]), "qty": int(i["qty"])}
                      for i in items]
        events = [{"at": to_ts(e["at"]), "text": str(e["text"]).strip()} for e in (o.get("events") or [])]
        ordered_at = to_ts(o["ordered_at"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"注文 {no}：項目が不足しているか形式が正しくありません（{e}）") from None
    if total < 0 or any(i["unit_price"] < 0 or i["qty"] <= 0 or not i["name"] for i in norm_items):
        raise ValueError(f"注文 {no}：金額・数量・商品名が正しくありません")
    return {"order_no": no, "email": email, "status": o["status"],
            "carrier": str(o.get("carrier") or "").strip(), "tracking_no": str(o.get("tracking_no") or "").strip(),
            "total": total, "ordered_at": ordered_at, "items": norm_items,
            "events": [e for e in events if e["text"]]}


# ============================================================
# engine に渡すデータアクセス（OrderRepo）
# ============================================================

class OrderRepo(Protocol):
    def get(self, order_no: str) -> Optional[dict]:
        """表示用 dict を返す。存在しなければ None。読み取りに失敗したら例外を送出する。"""
        ...


class MemoryOrderRepo:
    """メモリ上の注文（取り込み形式の list）。テストと、DB を使わない engine の既定値。"""

    def __init__(self, orders: Iterable[dict]):
        self._orders = {o["order_no"]: build_view(o, o["items"], o.get("events") or []) for o in orders}

    def get(self, order_no: str) -> Optional[dict]:
        o = self._orders.get(order_no)
        return dict(o) if o else None


class SqliteOrderRepo:
    """DB（orders / order_items / order_events）から注文を読む。

    connect は呼ぶたびに接続を返すコンテキストマネージャ（main.db）。毎回 DB を読むので、
    管理画面からの取り込みや DB の直接更新がすぐに反映される（engine はキャッシュされるため）。
    """

    def __init__(self, connect: Callable[[], AbstractContextManager[sqlite3.Connection]]):
        self._connect = connect

    def get(self, order_no: str) -> Optional[dict]:
        if not order_no or not ORDER_NO_RE.match(order_no):
            return None
        with self._connect() as conn:
            o = conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
            if not o:
                return None
            items = conn.execute("SELECT name, qty, unit_price FROM order_items WHERE order_no = ? ORDER BY id",
                                 (order_no,)).fetchall()
            events = conn.execute("SELECT at, text FROM order_events WHERE order_no = ? ORDER BY at, id",
                                  (order_no,)).fetchall()
        return build_view(dict(o), [dict(r) for r in items], [dict(r) for r in events])


# ============================================================
# 書き込み（デモ投入・管理画面からの取り込み）
# ============================================================

def upsert_products(conn: sqlite3.Connection, products: Iterable[dict]) -> int:
    now = time.time()
    n = 0
    for p in products:
        sku, name = str(p["sku"]).strip(), str(p["name"]).strip()
        price = int(p["price"])
        if not sku or not name or price < 0:
            raise ValueError(f"商品 {sku!r}：SKU・商品名・価格が正しくありません")
        conn.execute(
            "INSERT INTO products(sku, name, price, url, active, updated_at) VALUES(?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(sku) DO UPDATE SET name = excluded.name, price = excluded.price, url = excluded.url, "
            "active = excluded.active, updated_at = excluded.updated_at",
            (sku, name, price, str(p.get("url") or ""), 1 if p.get("active", True) else 0, now))
        n += 1
    return n


def upsert_orders(conn: sqlite3.Connection, orders: Iterable[dict]) -> tuple[int, int]:
    """注文を追加・更新する（同じ注文番号は明細・配送履歴ごと置き換える）。(追加数, 更新数) を返す。

    呼び出し側のトランザクション内で実行する。途中で ValueError が出たら、呼び出し側でまとめて取り消す。
    明細の SKU が商品マスタに無い場合は、SKU なし（商品名・単価のみ）で保存する。
    """
    now = time.time()
    known_skus = {r[0] for r in conn.execute("SELECT sku FROM products")}
    inserted = updated = 0
    seen: set[str] = set()
    for raw in orders:
        o = validate_order(raw)
        if o["order_no"] in seen:
            raise ValueError(f"注文 {o['order_no']} が重複しています")
        seen.add(o["order_no"])
        exists = conn.execute("SELECT 1 FROM orders WHERE order_no = ?", (o["order_no"],)).fetchone()
        conn.execute(
            "INSERT INTO orders(order_no, email, status, carrier, tracking_no, total, ordered_at, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(order_no) DO UPDATE SET email = excluded.email, "
            "status = excluded.status, carrier = excluded.carrier, tracking_no = excluded.tracking_no, "
            "total = excluded.total, ordered_at = excluded.ordered_at, updated_at = excluded.updated_at",
            (o["order_no"], o["email"], o["status"], o["carrier"], o["tracking_no"], o["total"],
             o["ordered_at"], now, now))
        conn.execute("DELETE FROM order_items WHERE order_no = ?", (o["order_no"],))
        conn.execute("DELETE FROM order_events WHERE order_no = ?", (o["order_no"],))
        conn.executemany(
            "INSERT INTO order_items(order_no, sku, name, unit_price, qty) VALUES(?, ?, ?, ?, ?)",
            [(o["order_no"], i["sku"] if i["sku"] in known_skus else None, i["name"], i["unit_price"], i["qty"])
             for i in o["items"]])
        conn.executemany("INSERT INTO order_events(order_no, at, text) VALUES(?, ?, ?)",
                         [(o["order_no"], e["at"], e["text"]) for e in o["events"]])
        if exists:
            updated += 1
        else:
            inserted += 1
    return inserted, updated


SEED_FLAG = "demo_orders_seeded"


def seed_demo(conn: sqlite3.Connection) -> bool:
    """デモ用の商品・注文を投入する。注文が 1 件も無く、まだ投入したことが無いときだけ。

    投入済みの印を settings に残すので、管理者が注文を全部消しても再投入しない。
    """
    if conn.execute("SELECT 1 FROM settings WHERE key = ?", (SEED_FLAG,)).fetchone():
        return False
    seeded = False
    if not conn.execute("SELECT 1 FROM orders LIMIT 1").fetchone():
        upsert_products(conn, DEMO_PRODUCTS)
        upsert_orders(conn, DEMO_ORDERS)
        seeded = True
    conn.execute("INSERT INTO settings(key, value) VALUES(?, '1') ON CONFLICT(key) DO NOTHING", (SEED_FLAG,))
    return seeded


# ============================================================
# 管理画面向けの読み取り
# ============================================================

def list_orders(conn: sqlite3.Connection, q: str = "", status: str = "", limit: int = 100, offset: int = 0) -> dict:
    """注文一覧（新しい順）。q は注文番号・メールアドレス・商品名の部分一致。メールアドレスは伏せ字にする。"""
    where, params = [], []
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(o.order_no LIKE ? ESCAPE '\\' OR o.email LIKE ? ESCAPE '\\' OR EXISTS "
                     "(SELECT 1 FROM order_items i WHERE i.order_no = o.order_no AND i.name LIKE ? ESCAPE '\\'))")
        params += [like, like.lower(), like]
    if status:
        where.append("o.status = ?")
        params.append(status)
    w = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT COUNT(*) FROM orders o{w}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT o.order_no, o.email, o.status, o.total, o.ordered_at, o.carrier, o.tracking_no, "
        f"(SELECT name FROM order_items i WHERE i.order_no = o.order_no ORDER BY id LIMIT 1) AS first_item, "
        f"(SELECT COUNT(*) FROM order_items i WHERE i.order_no = o.order_no) AS item_count "
        f"FROM orders o{w} ORDER BY o.ordered_at DESC, o.order_no DESC LIMIT ? OFFSET ?",
        params + [limit, offset]).fetchall()
    items = []
    for r in rows:
        d = dict(r)
        d["email"] = mask_email(d["email"])
        n = d.pop("item_count")
        first = d.pop("first_item") or "-"
        d["product"] = first if n <= 1 else f"{first} 他 {n - 1} 点"
        items.append(d)
    return {"items": items, "total": total}


def get_order_detail(conn: sqlite3.Connection, order_no: str) -> Optional[dict]:
    o = conn.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
    if not o:
        return None
    items = conn.execute("SELECT sku, name, unit_price, qty FROM order_items WHERE order_no = ? ORDER BY id",
                         (order_no,)).fetchall()
    events = conn.execute("SELECT at, text FROM order_events WHERE order_no = ? ORDER BY at, id",
                          (order_no,)).fetchall()
    return {**dict(o), "items": [dict(r) for r in items], "events": [dict(r) for r in events]}


def list_products(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM products ORDER BY active DESC, sku")]
