"""対話エンジン（engine.py）の単体テスト。improvements #16。

ルールベースの業務ロジック（注文番号抽出・本人確認・返金確認・感情・言語判定）を検証する。
AI キーは不要（engine 単体で完結する）。
"""

import json
import pathlib
import sys

import pytest

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import engine  # noqa: E402


@pytest.fixture(scope="module")
def _kb():
    data = json.loads((BACKEND / "data" / "knowledge.json").read_text(encoding="utf-8"))
    return engine.Knowledge({**data, "brand": engine._DEFAULT_BRAND})


@pytest.fixture(scope="module")
def eng(_kb):
    return engine.Engine(_kb)


@pytest.fixture(scope="module")
def eng_demo(_kb):
    return engine.Engine(_kb, demo_hints=True)


# ---------- 言語判定（#11） ----------

@pytest.mark.parametrize("text,lang", [
    ("こんにちは", "ja"),
    ("你好", "zh"),
    ("注文照会", "ja"),        # 漢字のみの日本語 → 日本語（中国語と誤判定しない）
    ("品質不良", "ja"),
    ("退款", "zh"),
    ("查订单", "zh"),           # 簡体字「订」があり、かな無し → 中国語
    ("订单を確認", "ja"),       # かな「を」を含めば日本語（混在文は日本語扱い）
    ("送料", "ja"),
    ("100001", "ja"),          # 数字のみ → 既定の日本語
])
def test_detect_lang(text, lang):
    assert engine.detect_lang(text) == lang


# ---------- 注文番号抽出（#8） ----------

def test_order_no_not_extracted_without_context():
    # 文脈の無い 6 桁数字は注文番号として拾わない
    assert engine.extract_order_no("郵便番号は123456です") is None

def test_order_no_extracted_with_context():
    assert engine.extract_order_no("注文番号は100001です") == "100001"

def test_order_no_extracted_when_only_number():
    assert engine.extract_order_no("100002") == "100002"

def test_order_no_force():
    # スロット補完で番号待ちのときは数字だけでも拾う
    assert engine.extract_order_no("番号は 100003 かな", force=True) == "100003"


# ---------- 感情分析（#10） ----------

def test_sentiment_neutral_single_bang():
    # 強調の「！」1つや穏やかな不満は怒りにしない
    assert engine.detect_sentiment("配送が遅いですね").get("label") != "怒り"

def test_sentiment_anger():
    assert engine.detect_sentiment("最悪、詐欺じゃないか！！！")["label"] == "怒り"


# ---------- 本人確認（#5） ----------

def test_order_query_requires_email(eng):
    r1 = eng.handle("注文照会 100001")
    assert r1["pending"]["need"] == "email"       # 本人確認を求める
    assert "100001" not in r1["text"]              # 中身はまだ出さない

def test_order_query_wrong_email_reasks(eng):
    r1 = eng.handle("注文照会 100001")
    r2 = eng.handle("wrong@example.com", r1["pending"])
    assert r2["pending"]["need"] == "email"        # 不一致 → 再度確認

def test_order_query_right_email_reveals(eng):
    r1 = eng.handle("注文照会 100001")
    r2 = eng.handle("tanaka@example.com", r1["pending"])
    assert r2["solved"] is True
    assert "PVC手袋" in r2["text"]

def test_verified_order_skips_email(eng):
    # v3 #3：この会話で本人確認済みの注文は、再度メールを求めない
    r = eng.handle("配送状況 100001", None, {"100001"})
    assert r["pending"] is None
    assert "ヤマト" in r["text"]
    # 確認済みでない注文は従来どおり求める
    assert eng.handle("注文照会 100002", None, {"100001"})["pending"]["need"] == "email"

def test_email_tries_limited(eng):
    # v3 #3：不一致が上限回数続いたら打ち切り、有人対応を案内する（総当たり防止）
    r = eng.handle("注文照会 100001")
    for _ in range(engine.MAX_EMAIL_TRIES - 1):
        r = eng.handle("wrong@example.com", r["pending"])
        assert r["pending"]["need"] == "email"
    r = eng.handle("wrong@example.com", r["pending"])
    assert r["pending"] is None
    assert "有人対応" in (r["quick"] or [])

def test_demo_email_hint(eng_demo):
    # v2 #2：デモモードでは本人確認のメールをヒント表示する
    r = eng_demo.handle("注文照会 100001")
    assert "tanaka@example.com" in r["text"]

def test_no_demo_hint_by_default(eng):
    # 既定（本番相当）ではメールをヒント表示しない
    r = eng.handle("注文照会 100001")
    assert "tanaka@example.com" not in r["text"]


# ---------- 返金フロー（#9：確認付き） ----------

def test_refund_requires_confirmation_before_ticket(eng):
    r = eng.handle("返金したい")
    r = eng.handle("100003", r["pending"])
    r = eng.handle("suzuki@example.com", r["pending"])
    r = eng.handle("品質不良", r["pending"])
    assert r["pending"]["need"] == "confirm"        # まず確認を求める
    assert r["tickets"] == []                        # この時点ではチケットを作らない

def test_refund_creates_ticket_after_confirm(eng):
    r = eng.handle("返金したい")
    r = eng.handle("100003", r["pending"])
    r = eng.handle("suzuki@example.com", r["pending"])
    r = eng.handle("品質不良", r["pending"])
    r = eng.handle("申請する", r["pending"])
    assert r["solved"] is True
    assert len(r["tickets"]) == 1
    assert r["tickets"][0]["reason"] == "返金申請"

def test_refund_cancel_makes_no_ticket(eng):
    r = eng.handle("返金したい")
    r = eng.handle("100003", r["pending"])
    r = eng.handle("suzuki@example.com", r["pending"])
    r = eng.handle("品質不良", r["pending"])
    r = eng.handle("やめる", r["pending"])
    assert r["tickets"] == []
    assert r["pending"] is None


# ---------- 言語の一貫性（#11） ----------

def test_language_carried_through_slots(eng):
    # 最初が日本語なら、以降の漢字のみ入力でも日本語を保つ
    r = eng.handle("返金したい")                      # かな有り → ja
    r = eng.handle("100003", r["pending"])
    r = eng.handle("suzuki@example.com", r["pending"])
    r = eng.handle("品質不良", r["pending"])           # 漢字のみだが ja を維持
    assert r["lang"] == "ja"
    assert "確認" in r["text"] or "よろしい" in r["text"]


# ---------- ③ 要件：返品・不良・クレーム／健康は必ず有人対応へ ----------

@pytest.mark.parametrize("text", [
    "届いた手袋が不良品でした",
    "返品したいのですが",
    "対応がひどい、クレームです",
    "破損していました",
])
def test_complaint_forced_to_human(eng, text):
    r = eng.handle(text)
    assert r["handover"] is True          # 有人対応へ引き継ぐ
    assert r["need_llm"] is False          # AI には答えさせない
    assert len(r["tickets"]) == 1          # チケットは 1 件だけ（二重作成しない）
    assert r["category"] == "返品・不良"

@pytest.mark.parametrize("text", [
    "手袋で肌荒れしました",
    "つけたら皮膚がかゆくなった",
    "アレルギーが心配です",
])
def test_health_forced_to_human(eng, text):
    r = eng.handle(text)
    assert r["handover"] is True
    assert r["need_llm"] is False
    assert len(r["tickets"]) == 1

def test_refund_reason_not_hijacked_by_forced(eng):
    # 返金フローの理由として「品質不良」を入力しても、強制転送に奪われない（会話の文脈を優先）
    r = eng.handle("返金したい")
    r = eng.handle("100003", r["pending"])
    r = eng.handle("suzuki@example.com", r["pending"])
    r = eng.handle("品質不良", r["pending"])
    assert r["pending"]["need"] == "confirm"   # 返金フローが続く
    assert r["handover"] is False


# ---------- 分類（docs/classification-requirements.md：10 分類＋対話） ----------

# T-1：各分類に日本語・中国語の例文
@pytest.mark.parametrize("text,cat", [
    ("Mサイズはありますか", "商品"),
    ("食品に使える手袋は？", "商品"),
    ("PVC手袋とニトリル手袋の違い", "商品"),
    ("手套有什么尺寸", "商品"),
    ("大口でまとめて買いたい", "価格・大口"),
    ("値引きできますか", "価格・大口"),
    ("批发价是多少", "価格・大口"),
    ("支払い方法は？", "注文・支払い"),
    ("クーポンが使えない", "注文・支払い"),
    ("怎么下单", "注文・支払い"),
    ("注文をキャンセルしたい", "変更・キャンセル"),
    ("届け先を変更したい", "変更・キャンセル"),
    ("我想取消订单", "変更・キャンセル"),
    ("送料はいくら？", "配送"),
    ("いつ発送されますか", "配送"),
    ("注文照会したい", "配送"),
    ("什么时候发送？", "配送"),
    ("返品したい", "返品・不良"),
    ("返金したい", "返品・不良"),
    ("我要退货", "返品・不良"),
    ("領収書はもらえますか", "書類"),
    ("见积书可以开发票吗", "書類"),
    ("ログインできない", "アカウント"),
    ("パスワードを変更したい", "アカウント"),
    ("忘记密码了", "アカウント"),
    ("手袋で肌荒れしました", "健康・安全"),
    ("戴手套后皮肤过敏", "健康・安全"),
    ("今日の天気は？", "その他"),
    ("こんにちは", "対話"),
    ("ありがとう", "対話"),
    ("有人対応", "対話"),
])
def test_categorize(eng, text, cat):
    assert eng.handle(text)["category"] == cat


# T-2：字面ではなく目的で分類（優先度）
@pytest.mark.parametrize("text,cat", [
    ("不良品なので交換したい", "返品・不良"),
    ("請求書払いできますか", "注文・支払い"),
])
def test_categorize_priority(eng, text, cat):
    assert eng.handle(text)["category"] == cat


def test_categorize_follows_flow(eng):
    # T-3：返金フロー中の「100003」「メール」「品質不良」「申請する」はすべて 返品・不良
    r = eng.handle("返金したい")
    for text in ("100003", "suzuki@example.com", "品質不良", "申請する"):
        r = eng.handle(text, r["pending"])
        assert r["category"] == "返品・不良", text


def test_handling(eng):
    assert eng.handle("注文照会 100001")["handling"] == "本人確認"
    assert eng.handle("届いた商品が不良品でした")["handling"] == "有人対応"
    assert eng.handle("送料はいくら？")["handling"] == "自動回答"


def test_merge_session_category():
    m = engine.merge_session_category
    assert m(None, "対話") == "その他"                 # 対話だけの会話は その他
    assert m("その他", "配送") == "配送"               # 最初の実質的な分類＝来訪理由
    assert m("配送", "商品") == "配送"                 # 後の話題では変わらない
    assert m("配送", "返品・不良") == "返品・不良"      # 高リスクは優先
    assert m("健康・安全", "返品・不良") == "健康・安全"


# ---------- エスケープ（#1：ユーザー入力は必ず escape） ----------

def test_user_input_escaped_in_reply(eng):
    r = eng.handle("注文照会 <script>alert(1)</script>")
    assert "<script>" not in r["text"]


# ---------- v5 #1：スロット補完中も、返品・健康の相談は有人対応へ（要件③） ----------

def _pending(eng, *texts):
    p = None
    for t in texts:
        p = eng.handle(t, p)["pending"]
    return p


@pytest.mark.parametrize("text,kind", [
    ("手袋で肌荒れしました", "健康相談"),
    ("届いた手袋が破損していました", "返品・クレーム"),
])
def test_forced_route_while_waiting_order_no(eng, text, kind):
    p = _pending(eng, "注文状況を確認したい")
    assert p["need"] == "orderNo"
    r = eng.handle(text, p)
    assert r["handover"] is True
    assert r["need_llm"] is False
    assert r["pending"] is None                         # 補完中の流れは終了
    assert [t["reason"] for t in r["tickets"]] == [kind]


def test_forced_route_while_confirming_refund(eng):
    p = _pending(eng, "返金したい", "100003", "suzuki@example.com", "品質不良")
    assert p["need"] == "confirm"
    r = eng.handle("商品でかぶれた", p)
    assert r["handover"] is True
    assert r["need_llm"] is False                       # 以前は AI に回答させていた


def test_refund_reason_quality_defect_not_escalated(eng):
    # 返金理由の「品質不良」はクレーム語に一致するが、理由の入力待ちでは引き継がない
    p = _pending(eng, "返金したい", "100003", "suzuki@example.com")
    assert p["need"] == "reason"
    r = eng.handle("品質不良", p)
    assert r["handover"] is False
    assert r["pending"]["need"] == "confirm"


# ---------- v5 #8：メールアドレス待ちで別の質問をしても回数に数えない ----------

def test_question_while_waiting_email_leaves_flow(eng):
    p = _pending(eng, "注文照会 100001")
    assert p["need"] == "email"
    r = eng.handle("送料はいくらですか", p)
    assert r["pending"] is None                         # 本人確認を抜けて通常どおり回答
    assert r["intent"]["id"] != "order_query"


def test_unrecognized_input_while_waiting_email_not_counted(eng):
    p = _pending(eng, "注文照会 100001")
    for _ in range(engine.MAX_EMAIL_TRIES + 1):
        r = eng.handle("えーと", p)
        p = r["pending"]
        assert p["need"] == "email"                     # もう一度メールアドレスを求める
        assert p["slots"].get("emailTries", 0) == 0     # 回数には数えない
    assert "PVC手袋" in eng.handle("tanaka@example.com", p)["text"]   # 打ち切られていない


def test_wrong_emails_still_limited(eng):
    p = _pending(eng, "注文照会 100001")
    for _ in range(engine.MAX_EMAIL_TRIES):
        r = eng.handle("wrong@example.com", p)
        p = r["pending"]
    assert "本人確認ができませんでした" in r["text"]


# ---------- 「注文照会」ボタン：注文番号 → 存在すればメール → 一致すれば注文状況 ----------

def test_order_query_button_flow(eng):
    r = eng.handle("注文照会")                              # ボタン（番号なし）
    assert r["pending"]["need"] == "orderNo"                # まず注文番号を求める
    r = eng.handle("999999", r["pending"])                  # 存在しない番号
    assert "見つかりませんでした" in r["text"]
    assert r["pending"]["need"] == "orderNo"                # 番号を再入力してもらう
    r = eng.handle("100001", r["pending"])                  # 存在する番号
    assert r["pending"]["need"] == "email"                  # → メールアドレスを求める
    assert "PVC手袋" not in r["text"]                       # この時点では注文内容を見せない
    r = eng.handle("wrong@example.com", r["pending"])       # 不一致
    assert "PVC手袋" not in r["text"] and r["pending"]["need"] == "email"
    r = eng.handle("tanaka@example.com", r["pending"])      # 一致 → 注文状況を表示
    assert "PVC手袋" in r["text"] and "発送済み" in r["text"]
    assert r["pending"] is None


def test_order_no_demo_hint_only_in_demo(eng, eng_demo):
    assert "100001" not in eng.handle("注文照会")["text"]          # 本番：デモ用番号を出さない
    assert "100001" in eng_demo.handle("注文照会")["text"]         # デモ・開発：表示する
