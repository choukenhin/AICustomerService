"""
ナレッジベースの手動登録（店舗登録の FAQ）

役割：
  - 管理画面から追加・変更した FAQ を、クローラーの出力（data/knowledge.json）とは分けて
    SQLite（data/app.db の kb_manual）に保存する。再取得で knowledge.json が書き換わっても消えない。
  - 読み込み時に merge() で knowledge.json と合わせ、engine（ルール検索）と AI のシステムプロンプトには
    合わせた結果だけを渡す（engine・build_system_prompt は手動か取得かを意識しない）。

1 行の種類（kind）：
  add      … FAQ を新しく追加する（q・a・category）
  override … 取得した FAQ の回答を差し替える（target_key で対象を指定。a、必要なら category）
  hide     … 取得した FAQ を使わない（target_key で対象を指定）

取得した FAQ には ID が無いので、質問文を正規化したハッシュ（faq_key）で指定する。公式サイト側で
質問文が変わると対象が見つからなくなる → 管理画面で「元の FAQ が見つかりません」と表示する。

合わせた FAQ には source（"manual" / "crawl"）を付ける。手動の追加分を先頭に置くので、
ルール検索で同点なら手動が優先され、プロンプトの件数上限（KB_PROMPT_MAX_FAQS）でも先に入る。
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
import unicodedata
from typing import Any, Optional

KB_MANUAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS kb_manual (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL CHECK (kind IN ('add', 'override', 'hide')),
    target_key  TEXT,                       -- override / hide：取得 FAQ の faq_key
    target_q    TEXT NOT NULL DEFAULT '',   -- 登録時点の元の質問文（対象が消えたときの表示用）
    category    TEXT NOT NULL DEFAULT '',
    q           TEXT NOT NULL DEFAULT '',
    a           TEXT NOT NULL DEFAULT '',
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    CHECK ((kind = 'add') = (target_key IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_kb_manual_target ON kb_manual(target_key) WHERE target_key IS NOT NULL;
"""

KINDS = ("add", "override", "hide")
MAX_ROWS = 500                 # 手動登録の上限（プロンプト肥大化・誤操作の防止）
VERSION_KEY = "kb_version"     # settings：手動登録を変更するたびに +1（load_kb の再読み込みの合図）

_SPACE = re.compile(r"\s+")


def faq_key(q: str) -> str:
    """取得 FAQ を指定するためのキー。全角半角・大文字小文字・空白・末尾の「？」の違いは同じとみなす。"""
    s = unicodedata.normalize("NFKC", q or "").lower()
    s = _SPACE.sub("", s).rstrip("?")
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def merge(crawled: dict, rows: list[dict]) -> dict:
    """knowledge.json の内容に手動登録を合わせる（元の dict は変更しない）。

    戻り値の faqs の各要素には source（manual / crawl）と、取得分には key（faq_key）が付く。
    差し替えた取得 FAQ は source=manual・overridden=True。
    manual には件数の要約（added / overridden / hidden）を入れる。
    """
    active = [r for r in rows if r.get("enabled")]
    hide = {r["target_key"] for r in active if r["kind"] == "hide"}
    over = {r["target_key"]: r for r in active if r["kind"] == "override"}
    adds = [r for r in active if r["kind"] == "add"]

    faqs: list[dict] = [
        {"category": r["category"], "q": r["q"], "a": r["a"],      # カテゴリは任意（空なら表示しない）
         "source": "manual", "manual_id": r["id"]}
        for r in adds
    ]
    n_over = n_hide = 0
    for f in crawled.get("faqs") or []:
        k = faq_key(f.get("q", ""))
        if k in hide:
            n_hide += 1
            continue
        if k in over:
            r = over[k]
            faqs.append({**f, "category": r["category"] or f.get("category", ""), "a": r["a"],
                         "key": k, "source": "manual", "overridden": True, "manual_id": r["id"]})
            n_over += 1
        else:
            faqs.append({**f, "key": k, "source": "crawl"})
    return {**crawled, "faqs": faqs,
            "manual": {"added": len(adds), "overridden": n_over, "hidden": n_hide}}


# ------------------------------------------------------------
# DB 操作（conn は main.db() の接続。commit は呼び出し側）
# ------------------------------------------------------------

def get_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (VERSION_KEY,)).fetchone()
    try:
        return int(row[0]) if row else 0
    except (TypeError, ValueError):
        return 0


def bump_version(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO settings(key, value) VALUES(?, '1') "
                 "ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)",
                 (VERSION_KEY,))


def list_rows(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, kind, target_key, target_q, category, q, a, enabled, created_at, updated_at "
        "FROM kb_manual ORDER BY kind = 'add' DESC, updated_at DESC").fetchall()]


def get_row(conn: sqlite3.Connection, rid: int) -> Optional[dict]:
    r = conn.execute("SELECT * FROM kb_manual WHERE id = ?", (rid,)).fetchone()
    return dict(r) if r else None


def count_rows(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM kb_manual").fetchone()[0]


def insert_row(conn: sqlite3.Connection, *, kind: str, target_key: Optional[str] = None, target_q: str = "",
               category: str = "", q: str = "", a: str = "", enabled: bool = True) -> int:
    now = time.time()
    cur = conn.execute(
        "INSERT INTO kb_manual(kind, target_key, target_q, category, q, a, enabled, created_at, updated_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, target_key, target_q, category, q, a, int(enabled), now, now))
    bump_version(conn)
    return int(cur.lastrowid)


def update_row(conn: sqlite3.Connection, rid: int, fields: dict[str, Any]) -> bool:
    allowed = {k: v for k, v in fields.items() if k in ("category", "q", "a", "enabled")}
    if "enabled" in allowed:
        allowed["enabled"] = int(bool(allowed["enabled"]))
    if not allowed:
        return get_row(conn, rid) is not None
    sets = ", ".join(f"{k} = ?" for k in allowed)
    cur = conn.execute(f"UPDATE kb_manual SET {sets}, updated_at = ? WHERE id = ?",
                       (*allowed.values(), time.time(), rid))
    if cur.rowcount:
        bump_version(conn)
    return cur.rowcount > 0


def delete_row(conn: sqlite3.Connection, rid: int) -> bool:
    cur = conn.execute("DELETE FROM kb_manual WHERE id = ?", (rid,))
    if cur.rowcount:
        bump_version(conn)
    return cur.rowcount > 0
