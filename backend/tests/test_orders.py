"""注文データ（orders.py）の単体テスト。v6。

DB は一時ファイルの SQLite を使う（main を import しない）。
"""

import pathlib
import sqlite3
import sys
from contextlib import contextmanager

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import orders  # noqa: E402


@pytest.fixture()
def connect(tmp_path):
    path = tmp_path / "orders.db"

    @contextmanager
    def _connect():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    with _connect() as conn:
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.executescript(orders.ORDERS_SCHEMA)
    return _connect


def test_schema_is_idempotent(connect):
    with connect() as conn:
        conn.executescript(orders.ORDERS_SCHEMA)            # 既存 DB に何度実行しても壊れない
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"products", "orders", "order_items", "order_events"} <= tables


def test_seed_demo_once(connect):
    with connect() as conn:
        assert orders.seed_demo(conn) is True
        assert orders.seed_demo(conn) is False
        assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == len(orders.DEMO_ORDERS)


def test_seed_skipped_when_orders_exist(connect):
    with connect() as conn:
        orders.upsert_orders(conn, [{**orders.DEMO_ORDERS[0], "order_no": "555555"}])
        assert orders.seed_demo(conn) is False
        assert [r[0] for r in conn.execute("SELECT order_no FROM orders")] == ["555555"]


def test_sqlite_repo_matches_memory_repo(connect):
    # DB 版とメモリ版で、engine に渡す表示用 dict が同じになる
    with connect() as conn:
        orders.seed_demo(conn)
    db_repo = orders.SqliteOrderRepo(connect)
    mem_repo = orders.MemoryOrderRepo(orders.DEMO_ORDERS)
    for no in orders.DEMO_ORDER_NOS:
        assert db_repo.get(no) == mem_repo.get(no), no


def test_view_shape(connect):
    with connect() as conn:
        orders.seed_demo(conn)
    repo = orders.SqliteOrderRepo(connect)
    o = repo.get("100001")
    assert o["product"] == "PVC手袋 透明 M 1000枚" and o["amount"] == 4180
    assert o["logistics"] == "ヤマト運輸 4567-8901-2345"
    assert o["track"] == ["11/20 ご注文受付", "11/20 江東区倉庫より出荷", "11/21 配送センター到着", "11/22 配達中"]
    assert repo.get("100002")["logistics"] == "-"           # 未発送
    assert repo.get("100004")["product"] == "ニトリル手袋 ブルー M 1000枚 他 1 点"
    assert repo.get("999999") is None
    assert repo.get("abc") is None


def test_unknown_sku_saved_without_link(connect):
    with connect() as conn:
        orders.upsert_orders(conn, [{**orders.DEMO_ORDERS[0],
                                     "items": [{"sku": "NO-SUCH", "name": "x", "unit_price": 1, "qty": 1}]}])
        assert conn.execute("SELECT sku FROM order_items").fetchone()[0] is None


@pytest.mark.parametrize("given,ok", [
    ("tanaka@example.com", True),
    (" Tanaka@Example.COM ", True),
    ("tanaka@example.co", False),
    ("", False),
    (None, False),
])
def test_email_matches(given, ok):
    assert orders.email_matches({"email": "tanaka@example.com"}, given) is ok


def test_email_matches_requires_order():
    assert orders.email_matches(None, "a@b.c") is False
    assert orders.email_matches({"email": ""}, "") is False


def test_mask_email():
    assert orders.mask_email("tanaka@example.com") == "ta****@example.com"
    assert orders.mask_email("broken") == "****"


def test_naive_datetime_is_jst():
    assert orders.to_ts("2026-11-20T00:00:00") == orders.to_ts("2026-11-20T00:00:00+09:00")


@pytest.mark.parametrize("bad", [
    {"order_no": "1234567"},
    {"status": "返金済み"},
    {"items": []},
    {"email": "x"},
    {"items": [{"name": "x", "unit_price": 1, "qty": 0}]},
])
def test_validate_order_rejects(bad):
    with pytest.raises(ValueError):
        orders.validate_order({**orders.DEMO_ORDERS[0], **bad})


def test_duplicate_order_no_in_one_import(connect):
    with connect() as conn, pytest.raises(ValueError):
        orders.upsert_orders(conn, [orders.DEMO_ORDERS[0], orders.DEMO_ORDERS[0]])
