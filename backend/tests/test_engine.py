"""対話エンジン（engine.py）の単体テスト。improvements #16。

ルールベースの業務ロジック（注文番号抽出・本人確認・返金の有人対応・感情・言語判定）を検証する。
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
    assert r["form"] == engine.FORM_ORDER          # v15：チャット内のフォームを出す

def test_demo_email_hint(eng_demo):
    # v2 #2：デモモードでは本人確認のメールをヒント表示する
    r = eng_demo.handle("注文照会 100001")
    assert "tanaka@example.com" in r["text"]

def test_no_demo_hint_by_default(eng):
    # 既定（本番相当）ではメールをヒント表示しない
    r = eng.handle("注文照会 100001")
    assert "tanaka@example.com" not in r["text"]


# ---------- 返金（v6：チャットでは手続きせず、必ず有人対応へ） ----------

@pytest.mark.parametrize("text,lang", [
    ("返金したい", "ja"),
    ("注文100003を返金してほしい", "ja"),
    ("我要退款", "zh"),
])
def test_refund_forced_to_human(eng, text, lang):
    r = eng.handle(text)
    assert r["handover"] is True                     # 注文番号・本人確認・理由を聞かずに引き継ぐ
    assert r["need_llm"] is False                    # AI には答えさせない
    assert r["pending"] is None
    assert r["form"] == "返金申請"                    # v15：フォームを出す（チケットは送信時に作る）
    assert r["category"] == "返品・不良"
    assert r["handling"] == "有人対応"
    assert r["lang"] == lang
    assert ("お問い合わせフォーム" if lang == "ja" else "咨询表单") in r["text"]


def test_defect_refund_is_complaint(eng):
    # 不良品の返金は 返品・クレーム として引き継ぐ（チケットは 1 件）
    r = eng.handle("不良品なので返金してください")
    assert r["form"] == "返品・クレーム"


def test_old_refund_pending_is_dropped(eng):
    # 旧バージョンの返金フロー（確認待ち）の途中で更新しても、エラーにならず通常の処理に戻る
    old = {"intent": "refund", "need": "confirm", "lang": "ja",
           "slots": {"orderNo": "100003", "email": "suzuki@example.com", "reason": "品質不良"}}
    r = eng.handle("申請する", old)
    assert r["pending"] is None
    assert r["handover"] is False


# ---------- 言語の一貫性（#11） ----------

def test_language_carried_through_slots(eng):
    # 最初が中国語なら、以降の数字だけの入力（既定では日本語と判定）でも中国語を保つ
    r = eng.handle("查一下订单")
    r = eng.handle("100001", r["pending"])
    assert r["lang"] == "zh"
    assert "邮箱" in r["text"]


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
    assert r["form"] == "返品・クレーム"    # v15：フォームを出す（チケットは送信時に作る）
    assert "tickets" not in r
    assert r["category"] == "返品・不良"

# v8：返品・返金の「規定の確認」は公式 FAQ の原文で答える（有人対応へ回さない・AI も使わない）
@pytest.mark.parametrize("text,lang", [
    ("返品できますか？", "ja"),
    ("返品の条件を教えてください", "ja"),
    ("開封済みでも返品できますか", "ja"),
    ("可以退货吗？", "zh"),
])
def test_return_policy_question_answered_by_faq(eng, text, lang):
    r = eng.handle(text)
    assert r["handover"] is False
    assert r["form"] is None                      # v15：規定を聞いただけなのでフォームはすぐには出さない
    assert r["quick"] == ["有人対応"]
    assert r["need_llm"] is False                 # 返品の話題は AI に渡さない（FAQ 原文のみ）
    assert r["intent"]["type"] == "faq"
    assert "開封済み商品の返品・交換は原則としてお受けできません" in r["text"]
    assert ("お問い合わせフォーム" if lang == "ja" else "咨询表单") in r["text"]
    assert r["category"] == "返品・不良"           # 分類は従来どおり（集計は変えない）
    assert r["handling"] == "自動回答"
    assert any("規定の確認" in s["detail"] for s in r["trace"])


@pytest.mark.parametrize("text", [
    "届いた商品が破損していたら返品できますか？",   # 実際の出来事
    "注文100003は返品できますか？",               # 注文番号 → 個別の相談
    "返品をお願いできますか？",                   # 申し出
    "クレームの返品はできますか？",               # クレーム語を含む
    "壊れた場合は返品できますか？",               # 対象外の語（壊れ）
    "返品できますか？ふざけるな",                 # ネガティブ・怒り
    "退货吗我想退",                              # 中国語の申し出
])
def test_return_request_still_forced_to_human(eng, text):
    r = eng.handle(text)
    assert r["handover"] is True
    assert r["need_llm"] is False
    assert r["form"]


def test_policy_question_without_matching_faq_goes_to_human(eng):
    # 返金の規定は公式 FAQ に無い → 推測で答えず、従来どおり有人対応
    r = eng.handle("返金の規定を教えてください")
    assert r["handover"] is True
    assert r["form"] == "返金申請"


def test_policy_question_during_order_flow(eng):
    # 注文番号の入力待ちでも、規定の確認には FAQ で答え、流れは終える
    r = eng.handle("注文照会")
    r = eng.handle("返品できますか？", r["pending"])
    assert r["handover"] is False
    assert r["pending"] is None
    assert r["intent"]["type"] == "faq"


@pytest.mark.parametrize("text", [
    "ラテックスアレルギーでも使える手袋はありますか？",   # 健康の語は規定の確認でも常に有人対応（安全のため）
    "手袋で肌荒れしました",
    "つけたら皮膚がかゆくなった",
    "アレルギーが心配です",
])
def test_health_forced_to_human(eng, text):
    r = eng.handle(text)
    assert r["handover"] is True
    assert r["need_llm"] is False
    assert r["form"] == "健康相談"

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
    # T-3：注文照会フロー中の「100001」「メールアドレス」はすべて 配送
    r = eng.handle("注文照会したい")
    for text in ("100001", "tanaka@example.com"):
        r = eng.handle(text, r["pending"])
        assert r["category"] == "配送", text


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
    assert r["form"] == kind


@pytest.mark.parametrize("text,kind", [
    ("商品でかぶれた", "健康相談"),
    ("やっぱり返金したい", "返金申請"),
])
def test_forced_route_while_waiting_email(eng, text, kind):
    p = _pending(eng, "注文照会 100001")
    assert p["need"] == "email"
    r = eng.handle(text, p)
    assert r["handover"] is True
    assert r["need_llm"] is False
    assert r["pending"] is None
    assert r["form"] == kind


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


# ---------- 「注文照会」ボタン：注文番号 → メール → 一致すれば注文状況 ----------
# v14：存在しない注文番号はその場で伝えて再入力を求める（v6 ではメールを求め、存在するかどうかを伏せていた）。

def test_order_query_button_flow(eng):
    r = eng.handle("注文照会")                              # ボタン（番号なし）
    assert r["pending"]["need"] == "orderNo"                # まず注文番号を求める
    r = eng.handle("999999", r["pending"])                  # 存在しない番号
    assert "「999999」が見つかりませんでした" in r["text"]   # その場で伝える
    assert r["pending"]["need"] == "orderNo"                # メールは求めず、番号の再入力を求める
    assert "orderNo" not in r["pending"]["slots"]
    r = eng.handle("100001", r["pending"])                  # 正しい番号
    assert r["pending"]["need"] == "email"
    assert "PVC手袋" not in r["text"]                       # この時点では注文内容を見せない
    r = eng.handle("wrong@example.com", r["pending"])       # 不一致
    assert "メールアドレスがご注文時のものと一致しませんでした" in r["text"]
    assert "PVC手袋" not in r["text"] and r["pending"]["need"] == "email"
    r = eng.handle("tanaka@example.com", r["pending"])      # 一致 → 注文状況を表示
    assert "PVC手袋" in r["text"] and "発送済み" in r["text"]
    assert r["pending"] is None


def test_unknown_order_zh(eng):
    r = eng.handle("999999", eng.handle("查询订单")["pending"])
    assert "未找到订单号「999999」" in r["text"] and r["pending"]["need"] == "orderNo"


def test_unknown_order_corrected_while_waiting_email(eng):
    # メール入力待ちの間に存在しない番号へ訂正した場合も、その場で伝える
    p = _pending(eng, "注文照会 100001")
    r = eng.handle("999999", p)
    assert "見つかりませんでした" in r["text"] and r["pending"]["need"] == "orderNo"
    assert "email" not in r["pending"]["slots"]


def test_unknown_order_tries_limited(eng):
    r = eng.handle("注文照会")
    for i in range(engine.MAX_ORDER_NO_TRIES - 1):
        r = eng.handle(f"99999{i}", r["pending"])
        assert r["pending"]["need"] == "orderNo"
    r = eng.handle("999998", r["pending"])
    assert "見つかりませんでした" in r["text"] and "お問い合わせフォーム" in r["text"]
    assert r["pending"] is None and r["form"] == engine.FORM_ORDER
    assert r["fails"] == {"orderNo": engine.MAX_ORDER_NO_TRIES}


def test_wrong_digits_not_counted_as_unknown(eng):
    # 桁数違いは従来どおり「6 桁です」と伝えるだけで、回数に数えない
    p = eng.handle("注文照会")["pending"]
    for _ in range(engine.MAX_ORDER_NO_TRIES + 1):
        r = eng.handle("12345", p)
        p = r["pending"]
        assert p["need"] == "orderNo" and "5 桁" in r["text"]
    assert r["fails"] == {}


def test_fails_survive_restarting_the_query(eng):
    # v14（S1 の一部）：上限に達した後に注文照会をやり直しても、回数は 0 に戻らない
    fails = {}
    r = eng.handle("注文照会 100001", None, None, fails)
    for _ in range(engine.MAX_EMAIL_TRIES):
        r = eng.handle("wrong@example.com", r["pending"], None, fails)
        fails = r["fails"]
    assert fails == {"email": engine.MAX_EMAIL_TRIES}
    r = eng.handle("100001 の配送状況を教えて", None, None, fails)
    assert "本人確認ができませんでした" in r["text"] and r["pending"] is None
    r = eng.handle("tanaka@example.com", r["pending"], None, fails)   # 正しいメールでも開示しない
    assert "PVC手袋" not in r["text"]

    fails = {"orderNo": engine.MAX_ORDER_NO_TRIES}
    r = eng.handle("注文照会 100002", None, None, fails)
    assert "本人確認ができませんでした" in r["text"] and r["pending"] is None


def test_fails_unchanged_by_other_turns(eng):
    assert eng.handle("送料はいくらですか", None, None, {"email": 2})["fails"] == {"email": 2}
    assert eng.handle("こんにちは")["fails"] == {}


def test_order_no_demo_hint_only_in_demo(eng, eng_demo):
    assert "100001" not in eng.handle("注文照会")["text"]          # 本番：デモ用番号を出さない
    assert "100001" in eng_demo.handle("注文照会")["text"]         # デモ・開発：表示する


# ---------- v6：注文データ（OrderRepo）経由の表示 ----------

def _order(no="200001", **kw):
    o = {"order_no": no, "email": "user@example.com", "status": "発送済み", "carrier": "ヤマト運輸",
         "tracking_no": "1111-2222-3333", "total": 1000, "ordered_at": "2026-11-20T10:00:00",
         "items": [{"name": "テスト手袋", "unit_price": 1000, "qty": 1}],
         "events": [{"at": "2026-11-20T10:00:00", "text": "ご注文受付"}]}
    o.update(kw)
    return o


def _eng_with(_kb, *orders_):
    return engine.Engine(_kb, engine.order_store.MemoryOrderRepo(orders_))


def test_multi_item_order_card(eng):
    # デモ用 100004 は 2 商品。明細と合計がすべて表示される
    r = eng.handle("sato@example.com", _pending(eng, "注文照会 100004"))
    assert "ニトリル手袋 ブルー M 1000枚 × 2" in r["text"]
    assert "平口ゴミ袋 45L 800枚 × 1" in r["text"]
    assert "¥16,280" in r["text"] and "¥20,900" in r["text"]


def test_order_card_escapes_item_names(_kb):
    e = _eng_with(_kb, _order(items=[{"name": "<img src=x onerror=alert(1)>", "unit_price": 1, "qty": 1}]))
    r = e.handle("user@example.com", _pending(e, "注文照会 200001"))
    assert "<img" not in r["text"] and "&lt;img" in r["text"]


def test_email_match_ignores_case_and_spaces(_kb):
    e = _eng_with(_kb, _order(email="User@Example.com"))
    r = e.handle("  USER@example.COM ", _pending(e, "注文照会 200001"))
    assert r["solved"] is True and "テスト手袋" in r["text"]


@pytest.mark.parametrize("status,expect", [
    ("キャンセル", "キャンセル済み"),
    ("注文受付", "発送準備中"),
    ("発送準備中", "発送準備中"),
    ("配達完了", "1111-2222-3333"),
])
def test_logistics_by_status(_kb, status, expect):
    e = _eng_with(_kb, _order(status=status))
    r = e.handle("配送状況 200001", None, {"200001"})
    assert expect in r["text"]


class _BrokenRepo:
    def get(self, order_no):
        raise RuntimeError("database is locked")


def test_repo_error_is_not_reported_as_mismatch(_kb):
    e = engine.Engine(_kb, _BrokenRepo(), demo_hints=True)
    r = e.handle("注文照会 100001")
    assert "確認できません" in r["text"]
    assert r["pending"] is None
    assert r["form"] == engine.FORM_ORDER


# ---------- v7：有人対応はお問い合わせフォームだけを案内する（v15：チャット内のフォーム） ----------

@pytest.mark.parametrize("text", [
    "有人対応",                       # お客様が担当者を希望
    "返金したい",                     # 返金
    "届いた手袋が不良品でした",        # 返品・クレーム
    "手袋で肌荒れしました",            # 健康
    "我要退款",
    "转人工",
])
def test_handover_guides_to_form_only(eng, text):
    r = eng.handle(text)
    assert r["handover"] is True
    assert "<a " not in r["text"]                                # v15：外部のフォームへのリンクは出さない
    assert "下のお問い合わせフォーム" in r["text"] or "下方的咨询表单" in r["text"]
    assert r["form"]                                             # チャット内のフォームを出す
    assert "tickets" not in r                                    # チケットはフォームの送信時に作る
    for ng in ("受付番号", "受理号", "おつなぎ", "转接", "@"):     # オンライン応対・メールの案内をしない
        assert ng not in r["text"], ng


@pytest.mark.parametrize("text,form", [
    ("有人対応", engine.FORM_HUMAN),
    ("今日の天気は？", engine.FORM_NO_ANSWER),              # ルールで識別できない
    ("対応が遅すぎる！！！最悪", engine.FORM_HUMAN),         # 怒り → お詫び＋フォーム
])
def test_v15_form_reasons(eng, text, form):
    r = eng.handle(text)
    assert r["form"] == form
    assert "<a " not in r["text"]


def test_v15_no_form_for_normal_answer(eng):
    assert eng.handle("送料はいくら？")["form"] is None
    assert eng.handle("こんにちは")["form"] is None


# ---------- 注文番号の入力ミス → 訂正（実際の会話ログで発生した不具合） ----------
# 以前は「1000001」のような桁数違いの番号がナレッジ検索で商品（「1000枚」等）に一致し、
# 注文照会の流れを外れて AI に回されていた。その後に正しい「100001」を入力しても、
# 流れが無いため同じく AI に回され、注文番号として認識されなかった。

@pytest.mark.parametrize("wrong", ["1000001", "1000000000000001", "10001", "1000001です"])
def test_wrong_length_number_stays_in_flow(eng, wrong):
    r = eng.handle(wrong, _pending(eng, "注文状況を確認したい"))
    assert r["need_llm"] is False
    assert r["pending"]["need"] == "orderNo"                     # 流れを外れない
    assert "6 桁" in r["text"] and f"{len(engine.number_attempt(wrong))} 桁" in r["text"]
    r = eng.handle("100001", r["pending"])                       # 正しい番号で訂正できる
    assert r["pending"]["need"] == "email" and r["pending"]["slots"]["orderNo"] == "100001"
    assert "PVC手袋" in eng.handle("tanaka@example.com", r["pending"])["text"]


def test_number_only_without_flow_is_order_query(eng):
    # 流れの外で番号だけ入力しても、AI に回さず注文照会として扱う
    for text in ("100001", "100001です", "１００００１"):
        r = eng.handle(text)
        assert r["intent"]["id"] == "order_query" and r["need_llm"] is False, text
        assert r["pending"]["need"] == "email" and r["pending"]["slots"]["orderNo"] == "100001", text
    r = eng.handle("1000001")
    assert r["need_llm"] is False and r["pending"]["need"] == "orderNo" and "7 桁" in r["text"]


def test_number_after_completed_lookup_uses_verified(eng):
    # 照会済みの会話で別の注文番号だけを入力 → その注文の本人確認へ（以前は AI が「確認できない」と回答）
    r = eng.handle("100002", None, {"100001"})
    assert r["pending"]["need"] == "email" and r["pending"]["slots"]["orderNo"] == "100002"
    assert "PVC手袋" in eng.handle("100001", None, {"100001"})["text"]   # 確認済みの番号はそのまま表示


def test_wrong_length_number_while_waiting_email(eng):
    p = _pending(eng, "注文照会 100001")
    r = eng.handle("1000001", p)
    assert r["pending"]["need"] == "orderNo" and "7 桁" in r["text"]
    r = eng.handle("100003", r["pending"])
    assert r["pending"]["slots"]["orderNo"] == "100003" and r["pending"]["need"] == "email"


@pytest.mark.parametrize("text,no", [
    ("１００００１", "100001"),                 # 全角数字（DB と一致させるため半角にする）
    ("100-001", "100001"),                       # 区切り入り
    ("注文番号は１００００３です", "100003"),
])
def test_order_no_normalized(eng, text, no):
    r = eng.handle(text, _pending(eng, "注文照会"))
    assert r["pending"]["slots"]["orderNo"] == no


def test_non_order_numbers_not_hijacked(eng):
    # 文中の番号や短い数字は注文照会にしない
    assert engine.number_attempt("郵便番号は1234567です") is None
    assert engine.number_attempt("500") is None
    assert eng.handle("送料はいくらですか")["intent"]["id"] != "order_query"


# ---------- bug-list.md B1：英語の hi が単語の一部で挨拶と判定されていた ----------

@pytest.mark.parametrize("text", ["white の手袋はありますか", "shipping は何日？", "PVC手袋 thin タイプはありますか",
                                  "nitrile と chiyoda の違い"])
def test_b1_hi_inside_word_is_not_greeting(eng, text):
    assert eng.handle(text)["intent"]["name"] != "挨拶"


@pytest.mark.parametrize("text", ["hi", "Hi!", "hello", "hi、送料を教えて", "こんにちは"])
def test_b1_real_greeting_still_detected(eng, text):
    assert eng._classify(text)["id"] == "greeting"


def test_b1_keyword_in():
    assert engine.keyword_in("hi", "hi there") and engine.keyword_in("hi", "はい hi")
    assert not engine.keyword_in("hi", "white") and not engine.keyword_in("hi", "hi5")
    assert engine.keyword_in("注文番号", "注文番号は")          # 日本語は従来どおり部分一致


# ---------- B2：文中のメールアドレスで本人確認できなかった ----------

@pytest.mark.parametrize("text", ["メールは tanaka@example.com です", "tanaka@example.comです",
                                  "ＴＡＮＡＫＡ＠ｅｘａｍｐｌｅ．ｃｏｍ", "  Tanaka@Example.com  "])
def test_b2_email_inside_sentence_verifies(eng, text):
    p = eng.handle("注文状況を確認したい")["pending"]
    p = eng.handle("100001", p)["pending"]
    r = eng.handle(text, p)
    assert r["solved"] and "100001" in r["text"]


def test_b2_wrong_email_in_sentence_still_fails(eng):
    p = eng.handle("注文状況を確認したい")["pending"]
    p = eng.handle("100001", p)["pending"]
    r = eng.handle("メールは other@example.com です", p)
    assert not r["solved"] and r["pending"]["slots"]["emailTries"] == 1


def test_b2_extract_email():
    assert engine.extract_email("宛先：a.b+c@mail.example.co.jp。よろしく") == "a.b+c@mail.example.co.jp"
    assert engine.extract_email("@だけ") is None


# ---------- B11：チケットの受付番号が重なりえた ----------

def test_b11_ticket_ids_unique():
    ids = {engine.new_ticket_id() for _ in range(20000)}
    assert len(ids) == 20000
    assert all(i.startswith("T") for i in ids)


# ---------- v15.1：内容が読み取れない入力は、フォームを出さずに再入力をお願いする ----------

@pytest.mark.parametrize("text", ["hh", "asdf", "a", "？？？", "ああああ", "hhhhhhh", "😀", "..."])
def test_v151_unclear_input_asks_again(eng, text):
    r = eng.handle(text)
    assert r["text"] == ("「いいもの本舗」カスタマーサポートです。お問い合わせ内容を確認できませんでしたので、"
                         "恐れ入りますが、ご用件をもう一度ご入力ください。")
    assert r["form"] is None and r["need_llm"] is False and r["handover"] is False
    assert r["intent"]["id"] == "unclear" and r["category"] == "対話"


@pytest.mark.parametrize("text", ["hi", "今日の天気は？", "PVC", "送料"])
def test_v151_meaningful_input_not_unclear(eng, text):
    assert eng.handle(text)["intent"]["id"] != "unclear"


def test_v151_unclear_while_waiting_order_no(eng):
    r = eng.handle("注文照会")
    r = eng.handle("hh", r["pending"])                # 注文番号の入力待ちでは、これまでどおり番号を求める
    assert r["intent"]["id"] == "order_query" and r["pending"]["need"] == "orderNo"
