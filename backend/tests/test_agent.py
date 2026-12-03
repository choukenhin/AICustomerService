"""agent.py の LLM 出力サニタイズのテスト。improvements #16 / #1。

Claude の出力に生の HTML が含まれても実行されないこと（escape されること）を確認する。
API キーや通信は不要（render_llm_text は純粋関数）。
"""

import pathlib
import sys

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
    out = agent.Agent(c, "sys", None, simple=True).reply([{"role": "user", "content": "送料?"}])
    assert "<b>送料</b>" in out["text"]          # 装飾は許可
    assert "&lt;img" in out["text"]               # 生 HTML は無害化
    assert out["model"] == agent.MODEL_SIMPLE     # FAQ は軽量モデル


def test_agent_reply_refusal():
    c = _Client(resp=_Resp("", stop_reason="refusal"))
    out = agent.Agent(c, "sys", None).reply([{"role": "user", "content": "x"}])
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
    agent.Agent(c, "sys", None).reply(hist)
    assert sent["messages"][0]["role"] == "user"


def test_agent_stream_yields_tokens():
    c = _Client(chunks=["こん", "にち", "は"])
    got = "".join(agent.Agent(c, "sys", None).stream_reply([{"role": "user", "content": "x"}]))
    assert got == "こんにちは"


# ---------- v5 #6：回答拒否を呼び出し側に伝える ----------

def test_agent_reply_reports_refusal():
    c = _Client(resp=_Resp("", stop_reason="refusal"))
    assert agent.Agent(c, "sys", None).reply([{"role": "user", "content": "x"}])["refusal"] is True
    c = _Client(resp=_Resp("ok"))
    assert agent.Agent(c, "sys", None).reply([{"role": "user", "content": "x"}])["refusal"] is False


def test_agent_stream_reports_refusal():
    class _FinalStream(_Stream):
        def get_final_message(self):
            return _Resp("", stop_reason="refusal")

    c = _Client()
    c.messages.stream = lambda **kw: _FinalStream([])
    info = {}
    assert list(agent.Agent(c, "sys", None).stream_reply([{"role": "user", "content": "x"}], info)) == []
    assert info["refusal"] is True
