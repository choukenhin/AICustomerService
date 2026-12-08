"""
AI 呼び出しのトークン使用量と推定費用（v12）

役割：
  - AI を呼び出すたびに、API の応答に含まれる usage（トークン数）を llm_usage 表に 1 行記録する。
  - 記録時点の単価で費用（米ドル）を計算して一緒に保存する（単価を後で変えても過去の記録は変わらない）。
  - 管理画面「AI モデル設定」の「利用状況・費用（推定）」用に、今日・今月・日別・モデル別に集計する。

注意：
  - あくまで推定。実際の請求額は Anthropic Console で確認する（価格改定・切断時の推定・中継サーバーの
    独自料金などで差が出る）。正確な請求額を取る Usage and Cost Analytics API は Admin キーが必要なので使わない。
  - 単価は PRICES（下記）。環境変数 LLM_PRICES_JSON で上書き・追加できる（docs/configuration.md）。
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, Optional

log = logging.getLogger("ai-support")

LLM_USAGE_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_usage (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     REAL NOT NULL,
    day            TEXT NOT NULL,              -- YYYY-MM-DD（サーバーのローカル時刻。日別集計用）
    purpose        TEXT NOT NULL,              -- answer（お客様への回答）/ test（接続テスト）/ classify（改善候補の AI 分類）/ draft（v16：担当者の回答の下書き）/ rakuten_draft（v17：楽天の問い合わせの下書き）/ amazon_draft（v18）
    model          TEXT NOT NULL,
    input_tokens   INTEGER NOT NULL DEFAULT 0, -- キャッシュを使わなかった入力
    output_tokens  INTEGER NOT NULL DEFAULT 0, -- 出力（思考を含む）
    cache_write    INTEGER NOT NULL DEFAULT 0, -- cache_creation_input_tokens
    cache_read     INTEGER NOT NULL DEFAULT 0, -- cache_read_input_tokens
    cost_usd       REAL,                       -- 推定費用。単価が分からないモデルは NULL
    estimated      INTEGER NOT NULL DEFAULT 0, -- 1 = usage が取れず推定した（回答中のお客様の切断など）
    session_id     TEXT
);
CREATE INDEX IF NOT EXISTS idx_llm_usage_day ON llm_usage(day);
"""

# 記録の保存期間（日）。費用の推移を前年と比べられるよう、会話ログ（RETENTION_DAYS）とは別に長めに残す。
# 会話の中身は含まない（会話 ID のみ）。
KEEP_DAYS = 400

# 単価（米ドル / 100 万トークン）。2026-12 時点の公式価格をもとにしている。改定されたら公式の価格ページ
# （https://platform.claude.com/docs/en/about-claude/pricing）に合わせて直すか、LLM_PRICES_JSON で上書きする。
#   cache_write：5 分キャッシュの書き込み / cache_read：キャッシュの読み込み
#   long：プロンプト（input + cache_write + cache_read）が long_over トークンを超えたときの単価
PRICES: dict[str, dict[str, Any]] = {
    "claude-haiku-5-5": {
        "input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01,
        "long_over": 100_000,
        "long": {"input": 0.50, "output": 2.50, "cache_write": 0.625, "cache_read": 0.05},
    },
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
    "claude-fable-5-2": {"input": 8.00, "output": 40.00, "cache_write": 10.00, "cache_read": 0.20},
}

_PRICE_KEYS = ("input", "output", "cache_write", "cache_read")


def _load_price_overrides() -> None:
    """環境変数 LLM_PRICES_JSON（例：{"claude-haiku-5-5": {"input": 0.1, ...}}）で単価を上書き・追加する。"""
    raw = os.environ.get("LLM_PRICES_JSON", "").strip()
    if not raw:
        return
    try:
        data = json.loads(raw)
        for model, p in data.items():
            if not isinstance(p, dict) or not all(isinstance(p.get(k), (int, float)) for k in _PRICE_KEYS):
                raise ValueError(f"{model}: input / output / cache_write / cache_read の数値が必要です")
            PRICES[str(model)] = p
    except (ValueError, AttributeError) as e:
        log.warning("LLM_PRICES_JSON を読み込めませんでした（既定の単価を使います）：%s", e)


_load_price_overrides()


def usage_dict(usage: Any) -> Optional[dict]:
    """SDK の usage オブジェクト（または dict）から 4 種類のトークン数を取り出す。無ければ None。"""
    if usage is None:
        return None
    get = (lambda k: usage.get(k)) if isinstance(usage, dict) else (lambda k: getattr(usage, k, None))
    out = {
        "input_tokens": get("input_tokens"),
        "output_tokens": get("output_tokens"),
        "cache_write": get("cache_creation_input_tokens"),
        "cache_read": get("cache_read_input_tokens"),
    }
    if out["input_tokens"] is None and out["output_tokens"] is None:
        return None
    return {k: int(v or 0) for k, v in out.items()}


def cost_usd(model: str, u: dict) -> Optional[float]:
    """推定費用（米ドル）。単価が分からないモデルは None。"""
    p = PRICES.get(model)
    if not p:
        return None
    prompt = u["input_tokens"] + u["cache_write"] + u["cache_read"]
    if p.get("long") and prompt > p.get("long_over", 0):
        p = p["long"]
    return (u["input_tokens"] * p["input"] + u["output_tokens"] * p["output"]
            + u["cache_write"] * p["cache_write"] + u["cache_read"] * p["cache_read"]) / 1_000_000


def record(conn, purpose: str, model: str, u: dict, *, session_id: Optional[str] = None,
           estimated: bool = False) -> None:
    now = time.time()
    conn.execute(
        "INSERT INTO llm_usage(created_at, day, purpose, model, input_tokens, output_tokens, cache_write, "
        "cache_read, cost_usd, estimated, session_id) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (now, time.strftime("%Y-%m-%d", time.localtime(now)), purpose, model, u["input_tokens"],
         u["output_tokens"], u["cache_write"], u["cache_read"], cost_usd(model, u), int(estimated), session_id),
    )


def estimate_partial(conn, model: str, partial_text: str) -> dict:
    """回答の途中でお客様が切断したとき（usage が返ってこない）の推定。

    入力側は、同じモデルの直近の記録（ほぼ同じ system プロンプト）を使う。出力は受け取った文字数で近似する
    （日本語はおおむね 1 文字 ≒ 1 トークン）。
    """
    row = conn.execute(
        "SELECT input_tokens, cache_write, cache_read FROM llm_usage "
        "WHERE model = ? AND estimated = 0 AND purpose = 'answer' ORDER BY id DESC LIMIT 1", (model,)
    ).fetchone()
    base = dict(row) if row else {"input_tokens": 0, "cache_write": 0, "cache_read": 0}
    return {"input_tokens": int(base["input_tokens"]), "output_tokens": len(partial_text),
            "cache_write": int(base["cache_write"]), "cache_read": int(base["cache_read"])}


def purge(conn, now: Optional[float] = None) -> int:
    now = now or time.time()
    return conn.execute("DELETE FROM llm_usage WHERE created_at < ?", (now - KEEP_DAYS * 86400,)).rowcount


_SUMS = ("COUNT(*) AS calls, COALESCE(SUM(input_tokens), 0) AS input_tokens, "
         "COALESCE(SUM(output_tokens), 0) AS output_tokens, COALESCE(SUM(cache_write), 0) AS cache_write, "
         "COALESCE(SUM(cache_read), 0) AS cache_read, COALESCE(SUM(cost_usd), 0) AS cost_usd, "
         "SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) AS unpriced, "
         "SUM(estimated) AS estimated, SUM(CASE WHEN purpose = 'answer' THEN 1 ELSE 0 END) AS answers")


def _totals(row) -> dict:
    d = {k: (row[k] or 0) for k in ("calls", "input_tokens", "output_tokens", "cache_write", "cache_read",
                                    "unpriced", "estimated", "answers")}
    d["cost_usd"] = round(float(row["cost_usd"] or 0), 6)
    prompt = d["input_tokens"] + d["cache_write"] + d["cache_read"]
    d["cache_hit_rate"] = round(d["cache_read"] / prompt, 4) if prompt else None
    return d


def summary(conn, days: int = 30, now: Optional[float] = None) -> dict:
    """今日・今月の合計、直近 days 日の日別、モデル別・用途別（直近 days 日）。"""
    now = now or time.time()
    lt = time.localtime(now)
    today = time.strftime("%Y-%m-%d", lt)
    month_start = time.strftime("%Y-%m-01", lt)
    since = time.strftime("%Y-%m-%d", time.localtime(now - (days - 1) * 86400))
    t = _totals(conn.execute(f"SELECT {_SUMS} FROM llm_usage WHERE day = ?", (today,)).fetchone())
    m = _totals(conn.execute(f"SELECT {_SUMS} FROM llm_usage WHERE day >= ?", (month_start,)).fetchone())
    for d in (t, m):
        d["cost_per_answer_usd"] = None   # 回答 1 件あたり（お客様への回答だけで割る）
    ans_today = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage WHERE day = ? AND purpose = 'answer'",
                             (today,)).fetchone()[0]
    ans_month = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage WHERE day >= ? AND purpose = 'answer'",
                             (month_start,)).fetchone()[0]
    if t["answers"]:
        t["cost_per_answer_usd"] = round(ans_today / t["answers"], 6)
    if m["answers"]:
        m["cost_per_answer_usd"] = round(ans_month / m["answers"], 6)
    by_day = {r["day"]: {"day": r["day"], "calls": r["calls"], "cost_usd": round(float(r["cost_usd"] or 0), 6)}
              for r in conn.execute("SELECT day, COUNT(*) AS calls, SUM(cost_usd) AS cost_usd FROM llm_usage "
                                    "WHERE day >= ? GROUP BY day", (since,))}
    daily = []
    for i in range(days - 1, -1, -1):           # 記録の無い日も 0 で埋める
        d = time.strftime("%Y-%m-%d", time.localtime(now - i * 86400))
        daily.append(by_day.get(d, {"day": d, "calls": 0, "cost_usd": 0.0}))
    by_model = [{"model": r["model"], **_totals(r)} for r in conn.execute(
        f"SELECT model, {_SUMS} FROM llm_usage WHERE day >= ? GROUP BY model ORDER BY cost_usd DESC", (since,))]
    by_purpose = [{"purpose": r["purpose"], **_totals(r)} for r in conn.execute(
        f"SELECT purpose, {_SUMS} FROM llm_usage WHERE day >= ? GROUP BY purpose ORDER BY cost_usd DESC", (since,))]
    return {"today": t, "month": m, "daily": daily, "by_model": by_model, "by_purpose": by_purpose,
            "days": days, "priced_models": sorted(PRICES)}
