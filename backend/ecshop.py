"""EC サイト（EC-CUBE）の会員との連携（v19・第 1 期）。

仕組み（docs/member-requirements.md 第 0 節）：
  - EC サイトにログイン中の会員は、EC サイトのサーバーが発行する署名トークン（HMAC-SHA256）で本人と分かる。
    チャット画面は EC サイトと別ドメインの iframe なので、EC サイトのログイン Cookie は読めない。
  - トークンは widget.js が EC サイトから受け取り、postMessage でチャット画面に渡す。サーバーが署名・有効期限・
    用途（aud）を確かめ、1 つのトークンは 1 回だけ会話に結び付ける（jti を member_tokens_used に記録）。
  - 会員の注文は「EC クライアント」から読む。第 1 期は EC-CUBE と未接続のため、開発環境だけ DemoEcClient
    （デモ会員とデモ注文の対応）を使う。本番では EC クライアントが無いので、全員を非会員として扱う。
  - 会員と非会員で違うのは「注文照会・配送状況」と「ようこそメッセージ」だけ。

トークンの形式：base64url(JSON のペイロード) + "." + base64url(HMAC-SHA256(ペイロード部分, 共有の鍵))
  ペイロード：v=1, aud="ais", cid（会員 ID）, nick（ニックネーム・任意）, name（姓・任意）, iat, exp, jti
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any, Optional

import orders as order_store

log = logging.getLogger("ai-support")

TOKEN_AUD = "ais"
TOKEN_VERSION = 1
MAX_TOKEN_CHARS = 2048
MAX_TOKEN_LIFETIME = 600      # 発行から有効期限までの上限（秒）。長すぎるトークンは受け付けない
CLOCK_SKEW = 60               # EC サイトとの時計のずれの許容（秒）
MAX_LABEL_CHARS = 20          # ニックネーム・姓の表示の上限
MEMBER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
JTI_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

MEMBER_SCHEMA = """
CREATE TABLE IF NOT EXISTS member_tokens_used (
    jti   TEXT PRIMARY KEY,            -- 使用済みトークンの ID（トークン自体は保存しない）
    exp   REAL NOT NULL                -- 有効期限。過ぎたら削除してよい
);
"""

# ---- 設定（main.py が .env を読んだ後に load_config() で読み直す） ----
TOKEN_SECRET = ""
SESSION_MINUTES = 30
RECENT_ORDERS = 5
_dev_secret = secrets.token_urlsafe(32)   # 開発環境で鍵が未設定のときに使う（起動ごとに変わる）


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.environ.get(name, default))))
    except ValueError:
        return default


def load_config() -> None:
    global TOKEN_SECRET, SESSION_MINUTES, RECENT_ORDERS
    TOKEN_SECRET = os.environ.get("MEMBER_TOKEN_SECRET", "").strip()
    if TOKEN_SECRET and len(TOKEN_SECRET) < 32:
        log.warning("MEMBER_TOKEN_SECRET が短すぎるため使いません（32 文字以上にしてください）")
        TOKEN_SECRET = ""
    SESSION_MINUTES = _int_env("MEMBER_SESSION_MINUTES", 30, 1, 24 * 60)
    RECENT_ORDERS = _int_env("MEMBER_RECENT_ORDERS", 5, 1, 20)


load_config()


def secret(is_prod: bool) -> str:
    """署名の鍵。開発環境で未設定なら、起動ごとのランダムな鍵（デモ用の EC ページと共用）。"""
    return TOKEN_SECRET or ("" if is_prod else _dev_secret)


# ============================================================
# トークン
# ============================================================

class MemberTokenError(ValueError):
    """トークンが不正・期限切れ。メッセージは処理フロー・ログ用（トークンの中身は含めない）。"""


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign_token(claims: dict, key: str) -> str:
    payload = _b64e(json.dumps(claims, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    sig = _b64e(hmac.new(key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest())
    return payload + "." + sig


def issue_token(member: dict, key: str, now: Optional[float] = None, ttl: int = 300) -> str:
    """トークンを発行する（開発用のデモ EC ページと、テストが使う。本番では EC-CUBE が発行する）。"""
    now = time.time() if now is None else now
    claims = {"v": TOKEN_VERSION, "aud": TOKEN_AUD, "cid": member["id"],
              "iat": int(now), "exp": int(now) + ttl, "jti": secrets.token_urlsafe(16)}
    if member.get("nickname"):
        claims["nick"] = member["nickname"]
    if member.get("last_name"):
        claims["name"] = member["last_name"]
    return sign_token(claims, key)


def _clean_label(v: Any) -> str:
    s = _CTRL.sub("", str(v or "")).strip()
    return s[:MAX_LABEL_CHARS]


def verify_token(token: Any, key: str, now: Optional[float] = None) -> dict:
    """署名・形式・用途・有効期限を確かめ、{cid, nick, name, exp, jti} を返す。だめなら MemberTokenError。

    使用済みかどうか（jti）は DB を見る必要があるので、呼び出し側（main.py）で確かめる。
    """
    if not key:
        raise MemberTokenError("鍵が未設定")
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS or token.count(".") != 1:
        raise MemberTokenError("形式が不正")
    payload, sig = token.split(".")
    try:
        want = hmac.new(key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
        given = _b64d(sig)
    except (UnicodeEncodeError, ValueError):
        raise MemberTokenError("形式が不正") from None
    if not hmac.compare_digest(want, given):
        raise MemberTokenError("署名が不正")
    try:
        c = json.loads(_b64d(payload).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise MemberTokenError("形式が不正") from None
    if not isinstance(c, dict) or c.get("v") != TOKEN_VERSION or c.get("aud") != TOKEN_AUD:
        raise MemberTokenError("用途・版が違う")
    cid, jti = c.get("cid"), c.get("jti")
    if not isinstance(cid, str) or not MEMBER_ID_RE.match(cid) or not isinstance(jti, str) or not JTI_RE.match(jti):
        raise MemberTokenError("会員 ID・トークン ID が不正")
    iat, exp = c.get("iat"), c.get("exp")
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (iat, exp)):
        raise MemberTokenError("日時が不正")
    now = time.time() if now is None else now
    if exp - iat > MAX_TOKEN_LIFETIME or iat > now + CLOCK_SKEW:
        raise MemberTokenError("日時が不正")
    if now > exp + CLOCK_SKEW:
        raise MemberTokenError("期限切れ")
    return {"cid": cid, "nick": _clean_label(c.get("nick")), "name": _clean_label(c.get("name")),
            "exp": float(exp), "jti": jti}


def member_label(claims: dict) -> str:
    """ようこそメッセージでの呼び方：ニックネーム → 「〇〇さん」、無ければ姓 → 「〇〇様」、どちらも無ければ「会員様」。"""
    if claims.get("nick"):
        return claims["nick"] + "さん"
    if claims.get("name"):
        return claims["name"] + "様"
    return "会員様"


# ============================================================
# EC クライアント（会員の注文を読む）
# ============================================================

DEMO_MEMBERS = [
    {"id": "M0001", "nickname": "たなか", "last_name": "田中", "orders": ["100001", "100003", "100004"]},
    {"id": "M0002", "nickname": "", "last_name": "李", "orders": ["100002"]},
    {"id": "M0003", "nickname": "まる", "last_name": "丸山", "orders": []},
]


class DemoEcClient:
    """開発用の偽の EC-CUBE：デモ会員と、デモ注文（orders.DEMO_ORDERS）の対応をメモリに持つ。

    本物（第 2 期の EccubeClient）も同じメソッドを持つ：
      member_orders(member_id, limit) → 新しい順の表示用 dict の list
      get_member_order(member_id, order_no) → その会員の注文なら表示用 dict、そうでなければ None
    読み取りに失敗したら例外を送出する（engine が「確認できません」と答える）。
    """

    mode = "demo"

    def __init__(self, members=None, orders=None):
        self.members = {m["id"]: m for m in (members if members is not None else DEMO_MEMBERS)}
        self._repo = order_store.MemoryOrderRepo(orders if orders is not None else order_store.DEMO_ORDERS)

    def member(self, member_id: str) -> Optional[dict]:
        return self.members.get(member_id)

    def member_orders(self, member_id: str, limit: int) -> list[dict]:
        m = self.members.get(member_id)
        views = [v for v in (self._repo.get(no) for no in (m["orders"] if m else [])) if v]
        views.sort(key=lambda v: (v.get("ordered_at") or 0, v["order_no"]), reverse=True)
        return views[:limit]

    def get_member_order(self, member_id: str, order_no: str) -> Optional[dict]:
        m = self.members.get(member_id)
        if not m or order_no not in m["orders"]:
            return None
        return self._repo.get(order_no)


_client = None
_client_set = False
_client_lock = threading.Lock()


def get_client(is_prod: bool):
    """EC クライアント。第 1 期：開発環境はデモ、本番は None（会員機能なし）。テストは set_client で差し替える。"""
    global _client
    with _client_lock:
        if _client_set:
            return _client
        if _client is None and not is_prod:
            _client = DemoEcClient()
        return None if is_prod else _client


def set_client(client) -> None:
    global _client, _client_set
    with _client_lock:
        _client, _client_set = client, client is not None


def enabled(is_prod: bool) -> bool:
    """会員機能が使えるか（鍵と EC クライアントの両方がある）。"""
    return bool(secret(is_prod)) and get_client(is_prod) is not None


class MemberContext:
    """engine に渡す会員の情報。注文は必要になったときだけ EC クライアントから読む。"""

    def __init__(self, member_id: str, label: str, client, recent: int):
        self.id, self.label, self._client, self._recent = member_id, label, client, recent

    def recent_orders(self) -> list[dict]:
        return self._client.member_orders(self.id, self._recent)

    def get_order(self, order_no: str) -> Optional[dict]:
        return self._client.get_member_order(self.id, order_no)


# ============================================================
# 使用済みトークン（DB）
# ============================================================

def consume_jti(conn, claims: dict) -> bool:
    """トークンを使用済みにする。既に使われていれば False（同じトークンで 2 つの会話に結び付けない）。"""
    cur = conn.execute("INSERT INTO member_tokens_used(jti, exp) VALUES(?, ?) ON CONFLICT(jti) DO NOTHING",
                       (claims["jti"], claims["exp"] + CLOCK_SKEW))
    return cur.rowcount == 1


def jti_used(conn, claims: dict) -> bool:
    return conn.execute("SELECT 1 FROM member_tokens_used WHERE jti = ?", (claims["jti"],)).fetchone() is not None


def purge(conn, now: float) -> int:
    return conn.execute("DELETE FROM member_tokens_used WHERE exp < ?", (now,)).rowcount
