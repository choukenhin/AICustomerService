"""
AI 回答（Claude）

役割：
  AI キーが設定されているとき、ナレッジ一致・未識別の質問に Claude が回答する。
  Claude の役割は「ナレッジベースを根拠に、お客様の言語で回答する」テキスト生成に限定する。

設計上の注意（v2 #3：LLM 経路を一本化）：
  - ツール（関数呼び出し）は使わない。注文照会・配送・返金などの業務操作は engine.py が
    確定的に処理し（本人確認・実行前確認つき）、FAQ・商品・店舗情報は system プロンプトに
    まるごと含めてある。したがって Claude が検索ツールや注文取得ツールを呼ぶ必要はない。
    以前は非ストリーミング経路だけツールを使い、ストリーミング経路は使わない、という不一致が
    あったが、両経路ともツール無しに統一した（挙動が一致し、保守も単純になる）。
  - 返品・不良・クレーム、健康・お肌の相談、値引き交渉は、そもそも engine.py 側で LLM に
    渡さず有人対応へ引き継ぐ（要件③）。system プロンプトでも念のため抑止する。
  - 会話履歴はサーバー側（DB）で保持する。ブラウザから履歴を受け取らない（improvements #3）。
  - Claude が生成するテキストは管理画面でそのまま HTML 表示されるため、LLM 出力は
    Markdown 風の限定的な変換のみを行い、生の HTML は無効化する（improvements #1：XSS 対策）。
"""

from __future__ import annotations

import html
import re
from typing import Optional

import anthropic

import llm_usage

# 既定は Haiku 5.5。複雑な質問だけ上位モデルに回したい場合は MODEL を "claude-opus-5-5" に。
MODEL = "claude-haiku-5-5"
MODEL_SIMPLE = "claude-haiku-5-5"


def model_for(simple: bool) -> str:
    """FAQ に一致した質問（simple）は MODEL_SIMPLE、それ以外は MODEL（#14。分けるかどうかは TODO #51）。"""
    return MODEL_SIMPLE if simple else MODEL

REFUSAL_REPLY = ("申し訳ございません。このご質問にはお答えできません。"
                 "お手数ですが、下のお問い合わせフォームからご連絡ください。")

# v15：AI が答えられない（ナレッジに根拠が無い）ときに回答の先頭に書かせる印。
# 表示前に取り除き、回答の下にお問い合わせフォームを出す（build_system_prompt の回答ルール）。
NO_ANSWER_MARK = "[[NO_ANSWER]]"


def split_no_answer(raw: str) -> tuple[str, bool]:
    """回答から NO_ANSWER_MARK を取り除く。(本文, 答えられなかったか) を返す。

    指示は「先頭に書く」だが、モデルが末尾や途中に書くことがあるため、どこにあっても取り除いて印として扱う。"""
    if NO_ANSWER_MARK not in raw:
        return raw, False
    return raw.replace(NO_ANSWER_MARK, "").strip(), True


def _mark_prefix_len(s: str) -> int:
    """s の末尾が NO_ANSWER_MARK の書き出し（途中まで）になっている長さ。"""
    for k in range(min(len(s), len(NO_ANSWER_MARK) - 1), 0, -1):
        if s.endswith(NO_ANSWER_MARK[:k]):
            return k
    return 0


def strip_no_answer_stream(chunks, info: Optional[dict] = None):
    """ストリーミングの回答から NO_ANSWER_MARK を取り除いて流す（印がお客様の画面に一瞬でも出ないように）。

    印は先頭・末尾・途中のどこにあっても取り除く。印の書き出しに見える末尾は、印かどうか決まるまで溜めておく。
    info["no_answer"] に結果を設定する。"""
    buf = ""
    started = False                        # 本文を流し始めたか（先頭の空白・改行は流さない）
    found = False
    for chunk in chunks:
        buf += chunk
        if NO_ANSWER_MARK in buf:
            found = True
            buf = buf.replace(NO_ANSWER_MARK, "")
        if not started:
            buf = buf.lstrip()
        k = _mark_prefix_len(buf)
        out, buf = (buf[:-k], buf[-k:]) if k else (buf, "")
        if out:
            started = True
            yield out
    if info is not None:
        info["no_answer"] = found
    if buf:
        yield buf                          # 印の途中に見える短い末尾（「[」だけ等）はそのまま流す


# ============================================================
# LLM 出力の無害化（improvements #1）
# ============================================================

# bug B3：URL は ASCII の文字だけ（日本語の文が続いても、そこで終わる）。「(」「)」「[」「]」は含めない。
_URL_CHARS = r"[A-Za-z0-9\-._~:/?#@!$&'*+,;=%]"
# bug B4：Markdown のリンク [文字](https://...) と、むき出しの URL。escape 後の文字列に適用する
_LINK = re.compile(rf"\[([^\]\n]{{1,200}})\]\((https?://{_URL_CHARS}+)\)|(https?://{_URL_CHARS}+)")
_URL_TRAIL = ".,;:!?'"          # 文末の句読点は URL に含めない


def _a(url: str, label: str) -> str:
    return f'<a href="{url}" target="_blank" rel="noopener">{label}</a>'


def _link(m: re.Match) -> str:
    if m.group(2):
        return _a(m.group(2), m.group(1))
    url = m.group(3)
    tail = ""
    while url and url[-1] in _URL_TRAIL:
        url, tail = url[:-1], url[-1] + tail
    return _a(url, url) + tail


def response_text(resp) -> tuple[str, bool]:
    """Messages API の応答から (本文, 回答拒否か) を取り出す。拒否なら定型文（v5 #6）。
    非ストリーミングの回答（Agent.reply）と管理画面の AI 呼び出し（main.call_claude）で共用する。"""
    if getattr(resp, "stop_reason", None) == "refusal":
        return REFUSAL_REPLY, True
    return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip(), False


def render_llm_text(text: str) -> str:
    """Claude の出力（プレーンテキスト／Markdown 風）を安全な HTML に変換する。

    まず全体を escape し、その後に限定的な装飾（リンク・太字・見出し・改行）だけを許可する。
    これにより、モデルが生の HTML を出しても実行されない。リンクは http/https だけ。
    """
    s = html.escape(text, quote=True)
    s = _LINK.sub(_link, s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"^#{1,4}\s*(.+)$", r"<b>\1</b>", s, flags=re.M)
    s = s.replace("\n", "<br>")
    return s


HISTORY_MAX_MESSAGES = 10


def trim_history(history: list[dict], limit: int = HISTORY_MAX_MESSAGES) -> list[dict]:
    """直近 limit 件に絞り、先頭が user になるようにする（v3 #4）。

    DB の履歴は user/assistant の交互なので、単純に末尾 10 件を取ると
    11 ターン目以降は先頭が assistant になる。Messages API は会話が user から
    始まることを前提にしているため、先頭の assistant を落とす。
    """
    msgs = history[-limit:]
    while msgs and msgs[0].get("role") != "user":
        msgs = msgs[1:]
    return msgs


# ============================================================
# エージェント（ツール無し・ナレッジは system に同梱）
# ============================================================

class Agent:
    def __init__(self, client: anthropic.Anthropic, system_prompt: str, *, simple: bool = False):
        self.client = client
        self.system_prompt = system_prompt
        self.model = model_for(simple)

    def _params(self, history: list[dict]) -> dict:
        """reply と stream_reply で共通の呼び出しパラメータ。"""
        return {
            "model": self.model,
            "max_tokens": 1024,
            # ナレッジベースを system に入れ、プロンプトキャッシュを有効化する
            "system": [{"type": "text", "text": self.system_prompt, "cache_control": {"type": "ephemeral"}}],
            "messages": trim_history(history),
            "output_config": {"effort": "low"},
        }

    def reply(self, history: list[dict]) -> dict:
        """非ストリーミングで 1 ターン回答する。

        Returns: {text(HTML), raw, trace, model, refusal, truncated, usage}
        v5 #6：refusal（回答拒否）を返し、呼び出し側が「解決」に数えないようにする。
        v12：truncated（max_tokens で途中で切れた）も「解決」に数えない。usage はトークン数（llm_usage.usage_dict）。
        """
        resp = self.client.messages.create(**self._params(history))
        raw, refusal = response_text(resp)
        raw, no_answer = split_no_answer(raw)          # v15
        truncated = getattr(resp, "stop_reason", None) == "max_tokens"
        trace = [{"step": "AI モデル", "detail": f"{self.model} が回答（ナレッジ付き）"
                  + ("・回答拒否" if refusal else "") + ("・ナレッジに無く回答できず" if no_answer else "")
                  + ("・文字数の上限で途中まで" if truncated else "")}]
        return {"text": render_llm_text(raw), "raw": raw, "trace": trace, "model": self.model, "refusal": refusal,
                "no_answer": no_answer, "truncated": truncated,
                "usage": llm_usage.usage_dict(getattr(resp, "usage", None))}

    def stream_reply(self, history: list[dict], info: Optional[dict] = None):
        """回答をトークン単位で yield する（improvements #13）。

        v5 #6：info を渡すと、終了後に info["refusal"]（回答拒否だったか）を設定する。
        v12：info["truncated"]（max_tokens で切れたか）と info["usage"]（トークン数）も設定する。
        """
        with self.client.messages.stream(**self._params(history)) as stream:
            for text in stream.text_stream:
                if text:
                    yield text
            if info is not None:
                final = getattr(stream, "get_final_message", None)
                msg = final() if final else None
                info["refusal"] = getattr(msg, "stop_reason", None) == "refusal"
                info["truncated"] = getattr(msg, "stop_reason", None) == "max_tokens"
                info["usage"] = llm_usage.usage_dict(getattr(msg, "usage", None))
