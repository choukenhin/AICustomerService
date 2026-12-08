"""agent.py の LLM 出力サニタイズのテスト。improvements #16 / #1。

Claude の出力に生の HTML が含まれても実行されないこと（escape されること）を確認する。
API キーや通信は不要（render_llm_text は純粋関数）。
"""

import pathlib
import sys

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import agent  # noqa: E402


def test_script_tag_escaped():
    out = agent.render_llm_text("見て <script>alert(1)</script>")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_img_onerror_escaped():
    out = agent.render_llm_text('<img src=x onerror="alert(1)">')
    assert "onerror" not in out or "<img" not in out
    assert "&lt;img" in out


def test_bold_and_link_allowed():
    out = agent.render_llm_text("**太字** と https://iimono.co.jp")
    assert "<b>太字</b>" in out
    assert '<a href="https://iimono.co.jp"' in out


def test_newlines_to_br():
    out = agent.render_llm_text("1行目\n2行目")
    assert "<br>" in out


# ---------- Agent（LLM 経路）を偽クライアントで検証（v2 #9） ----------
# 本物の API キー・通信は不要。anthropic クライアントの最小限の形だけ再現する。

class _Block:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _Resp:
    def __init__(self, text, stop_reason="end_turn"):
        self.content = [_Block(text)]
        self.stop_reason = stop_reason


class _Stream:
    def __init__(self, chunks):
        self.text_stream = chunks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Msgs:
    def __init__(self, resp=None, chunks=None):
        self._resp = resp
        self._chunks = chunks or []

    def create(self, **kw):
        return self._resp

    def stream(self, **kw):
        return _Stream(self._chunks)


class _Client:
    def __init__(self, resp=None, chunks=None):
        self.messages = _Msgs(resp, chunks)


def test_agent_reply_renders_and_sanitizes():
    c = _Client(resp=_Resp("**送料**は無料です\n<img src=x onerror=alert(1)>"))
    out = agent.Agent(c, "sys", simple=True).reply([{"role": "user", "content": "送料?"}])
    assert "<b>送料</b>" in out["text"]          # 装飾は許可
    assert "&lt;img" in out["text"]               # 生 HTML は無害化
    assert out["model"] == agent.MODEL_SIMPLE     # FAQ は軽量モデル


def test_agent_reply_refusal():
    c = _Client(resp=_Resp("", stop_reason="refusal"))
    out = agent.Agent(c, "sys").reply([{"role": "user", "content": "x"}])
    assert "お問い合わせフォーム" in out["raw"]   # 拒否時はお問い合わせフォームを案内


def test_trim_history_starts_with_user():
    # v3 #4：20 件の交互履歴＋今回の質問 = 21 件。末尾 10 件だと先頭が assistant になる
    hist = []
    for i in range(10):
        hist += [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": f"a{i}"}]
    hist.append({"role": "user", "content": "now"})
    out = agent.trim_history(hist)
    assert out[0]["role"] == "user"
    assert out[-1]["content"] == "now"
    assert len(out) <= agent.HISTORY_MAX_MESSAGES


def test_agent_sends_trimmed_history():
    sent = {}

    class _Spy(_Msgs):
        def create(self, **kw):
            sent.update(kw)
            return _Resp("ok")

    c = _Client()
    c.messages = _Spy()
    hist = [{"role": "assistant", "content": "a"}, {"role": "user", "content": "q"}]
    agent.Agent(c, "sys").reply(hist)
    assert sent["messages"][0]["role"] == "user"


def test_agent_stream_yields_tokens():
    c = _Client(chunks=["こん", "にち", "は"])
    got = "".join(agent.Agent(c, "sys").stream_reply([{"role": "user", "content": "x"}]))
    assert got == "こんにちは"


# ---------- v5 #6：回答拒否を呼び出し側に伝える ----------

def test_agent_reply_reports_refusal():
    c = _Client(resp=_Resp("", stop_reason="refusal"))
    assert agent.Agent(c, "sys").reply([{"role": "user", "content": "x"}])["refusal"] is True
    c = _Client(resp=_Resp("ok"))
    assert agent.Agent(c, "sys").reply([{"role": "user", "content": "x"}])["refusal"] is False


def test_agent_stream_reports_refusal():
    class _FinalStream(_Stream):
        def get_final_message(self):
            return _Resp("", stop_reason="refusal")

    c = _Client()
    c.messages.stream = lambda **kw: _FinalStream([])
    info = {}
    assert list(agent.Agent(c, "sys").stream_reply([{"role": "user", "content": "x"}], info)) == []
    assert info["refusal"] is True


# ---------- bug-list.md B3 / B4：リンクの範囲・Markdown のリンク ----------

def test_b3_url_stops_at_japanese():
    out = agent.render_llm_text("詳しくは https://iimono.co.jp/contactからお問い合わせください。")
    assert 'href="https://iimono.co.jp/contact"' in out
    assert "</a>からお問い合わせください。" in out


def test_b3_trailing_punctuation_and_brackets_not_in_url():
    out = agent.render_llm_text("see https://x.jp/a. （https://iimono.co.jp/contact） (https://e.com/p)")
    assert 'href="https://x.jp/a"' in out and "</a>." in out
    assert 'href="https://iimono.co.jp/contact"' in out
    assert 'href="https://e.com/p"' in out


def test_b3_query_string_kept():
    out = agent.render_llm_text("https://iimono.co.jp/a?x=1&y=2 です")
    assert 'href="https://iimono.co.jp/a?x=1&amp;y=2"' in out


def test_b4_markdown_link():
    out = agent.render_llm_text("[お問い合わせフォーム](https://iimono.co.jp/contact)をご利用ください")
    assert out == ('<a href="https://iimono.co.jp/contact" target="_blank" rel="noopener">お問い合わせフォーム</a>'
                   "をご利用ください")


def test_b4_markdown_link_is_safe():
    assert "<a" not in agent.render_llm_text("[x](javascript:alert(1))")         # http/https 以外はリンクにしない
    out = agent.render_llm_text('[<img src=x onerror=1>"](https://e.com)')
    assert "<img" not in out and 'href="https://e.com"' in out
    out = agent.render_llm_text('https://e.com/"onmouseover="alert(1)')
    assert 'onmouseover="' not in out


# ---------- v15：AI が答えられないときの印（NO_ANSWER） ----------

def test_v15_split_no_answer():
    assert agent.split_no_answer("[[NO_ANSWER]]申し訳ございません") == ("申し訳ございません", True)
    assert agent.split_no_answer("  [[NO_ANSWER]]\n申し訳") == ("申し訳", True)
    assert agent.split_no_answer("送料は 500 円です") == ("送料は 500 円です", False)
    # モデルが印を末尾に書いても取り除いて印として扱う（画面に [[NO_ANSWER]] が出ていた不具合）
    assert agent.split_no_answer("ご連絡ください。\n\n[[NO_ANSWER]]") == ("ご連絡ください。", True)


@pytest.mark.parametrize("chunks,text,no_answer", [
    (["[[NO_", "ANSWER]]", "申し訳", "ございません"], "申し訳ございません", True),
    (["[[NO_ANSWER]]申し訳"], "申し訳", True),
    (["送料は", "500円"], "送料は500円", False),
    (["[", "注意]", "です"], "[注意]です", False),               # 印に似た書き出しでも印でなければそのまま
    (["["], "[", False),                                          # 印の途中で終わった短い回答
    (["[[NO_ANSWER]]"], "", True),
    (["ご連絡ください。", "\n\n[[NO", "_ANSWER]]"], "ご連絡ください。\n\n", True),   # 末尾の印
    (["ご連絡", "ください。[", "[NO_ANSWER]]"], "ご連絡ください。", True),
])
def test_v15_strip_no_answer_stream(chunks, text, no_answer):
    info = {}
    out = list(agent.strip_no_answer_stream(iter(chunks), info))
    assert "".join(out) == text
    assert info["no_answer"] is no_answer
    assert all("NO_ANSWER" not in c for c in out)                 # 印は一度もお客様に流れない


def test_v15_agent_reply_reports_no_answer():
    out = agent.Agent(_Client(resp=_Resp("[[NO_ANSWER]]お答えできません")), "sys").reply([{"role": "user", "content": "x"}])
    assert out["no_answer"] is True and out["raw"] == "お答えできません" and "NO_ANSWER" not in out["text"]
    out = agent.Agent(_Client(resp=_Resp("送料は無料です")), "sys").reply([{"role": "user", "content": "x"}])
    assert out["no_answer"] is False
