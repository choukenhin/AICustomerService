"""
対話エンジン（サーバー側）

役割：
  お客様のメッセージを受け取り、感情分析 → 意図認識 → マルチターン（スロット補完）→
  業務処理を行い、返信 HTML と分析データ（trace）を返す。

設計方針：
  - 以前はブラウザ（js/engine.js）で動いていた処理をサーバーへ移した。
    これにより、ログやチケットをブラウザから偽造できる問題（improvements #2）と、
    管理画面の保存型 XSS（improvements #1：bot の HTML が信頼できない入力だった）を根本から解消する。
  - AI キーが未設定でも、このルールエンジンだけで最低限のサポートができる（兜底）。
    AI キーがあるときは agent.py が本エンジンを土台に Claude を呼び出す。
  - 返信 HTML はすべてこのサーバー側コードが生成する。ユーザー入力は escape() を通してのみ埋め込む。

出力（handle の戻り値 dict）：
  text        : 返信 HTML（サーバー生成。安全）
  quick       : クイック返信ボタン（任意）
  intent      : {id, name, confidence, hit, type}
  sentiment   : {label, score, hits}
  trace       : 処理フロー（管理画面の「処理フロー」に表示）
  source      : rule / faq / llm
  solved      : 解決したか
  handover    : 有人対応へ転送したか
  form        : お問い合わせフォームを出す場合の理由（チケットの種別。v15：提出時にチケットを作る）。出さなければ None
  pending     : マルチターンの継続状態（次ターンへ引き継ぐ。JSON 化可能）
  need_llm    : True の場合、agent.py が Claude で回答すべき（ナレッジ一致・未識別）
"""

from __future__ import annotations

import html
import re
import secrets
import time
import unicodedata
from typing import Any, Optional

import orders as order_store


# ============================================================
# 言語判定（improvements #11：ルール回答も日中両対応にする）
# ============================================================

_KANA = re.compile(r"[぀-ヿ]")
# 簡体字専用の文字（日本語では別字形を使う）と中国語に特有の語。
# 中日は漢字を共有するため、かなが無い＝中国語とは判定できない（「注文照会」「品質不良」は日本語）。
# これらの強いシグナルがあるときだけ中国語とみなし、それ以外（漢字のみ含む）は日本語を既定とする。
_CN_SIGNAL_CHARS = set("你订单费发这吗您给过问题买卖块钱运够还请边吧呢么认务达运关闭")
_CN_SIGNAL_WORDS = ["退款", "多少", "什么", "怎么", "可以", "没有", "快递", "发货", "咨询", "没收到"]


def detect_lang(text: str) -> str:
    """'zh'（中国語）/ 'ja'（日本語）を返す。

    かなを含めば日本語。簡体字専用文字または中国語特有の語を含み、かつかなを含まなければ中国語。
    どちらの手掛かりも無い（漢字のみ・英数のみ等）場合は、日本語のショップなので日本語を既定とする。
    """
    if _KANA.search(text):
        return "ja"
    if any(c in _CN_SIGNAL_CHARS for c in text) or any(w in text for w in _CN_SIGNAL_WORDS):
        return "zh"
    return "ja"


def t(lang: str, ja: str, zh: str) -> str:
    return zh if lang == "zh" else ja


# ============================================================
# 感情分析（improvements #10：閾値を調整し、誤判定を減らす）
# ============================================================

NEGATIVE_WORDS = [
    "最悪", "ひどい", "遅すぎ", "詐欺", "ふざけ", "ムカつく", "腹が立", "激怒",
    "クレーム", "いい加減", "ちゃんとしろ", "ありえない",
    "垃圾", "气死", "太慢", "骗子", "差评", "投诉", "生气", "愤怒", "退钱",
]
# 強い怒りを示す語（1 つでネガティブ、複数や「!!」付きで怒り）
STRONG_WORDS = ["最悪", "詐欺", "激怒", "ムカつく", "ありえない", "骗子", "气死", "愤怒"]


def detect_sentiment(text: str) -> dict:
    hits = [w for w in NEGATIVE_WORDS if w in text]
    strong = [w for w in hits if w in STRONG_WORDS]
    many_bangs = bool(re.search(r"[!！]{3,}", text))  # #10: 2→3 に引き上げ、通常の強調では怒り判定しない
    # 怒り：強語が 2 つ以上、または強語 1 つ＋強い感嘆、または否定語 3 つ以上
    if len(strong) >= 2 or (strong and many_bangs) or len(hits) >= 3:
        return {"label": "怒り", "score": -0.8, "hits": hits}
    if hits:
        return {"label": "ネガティブ", "score": -0.4, "hits": hits}
    return {"label": "中立", "score": 0.0, "hits": []}


# ============================================================
# エンティティ抽出（improvements #8：注文番号の誤抽出を防ぐ）
# ============================================================

# 「番号」単体は汎用的すぎる（郵便番号・電話番号などを誤検出する）ので入れない。
ORDER_CONTEXT = ["注文", "订单", "order", "単号", "查单", "配送", "物流", "返金", "退款", "届"]
# 半角数字だけを対象にする（\d は全角数字にも一致し、「１００００１」が DB と一致しなくなるため）。
# 入力は先に NFKC で全角→半角に正規化する。
_SIX_DIGITS = re.compile(r"(?:^|[^0-9])([0-9]{6})(?![0-9])")
ORDER_NO_LEN = 6


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def extract_order_no(text: str, *, force: bool = False) -> Optional[str]:
    """6 桁の注文番号を抽出する（全角数字は半角にして返す）。

    #8 対策：どんな 6 桁数字でも拾うのをやめ、以下のいずれかのときだけ抽出する。
      - force=True（スロット補完で注文番号を待っている）
      - 文中に注文関連の語がある
      - 文字列全体がほぼ番号だけ（例：「100001」）
    """
    text = _nfkc(text)
    m = _SIX_DIGITS.search(text)
    if not m:
        return None
    if force:
        return m.group(1)
    if any(k in text.lower() for k in ORDER_CONTEXT):
        return m.group(1)
    # 文字列全体がほぼ番号だけ（「100001」「100003です」等）。
    # 数字・空白を除いた残りが 2 文字以内のときだけ番号とみなす
    # （「郵便番号は123456です」のような長い文は拾わない）。
    rest = re.sub(r"[0-9\s]", "", text)
    if len(rest) <= 2:
        return m.group(1)
    return None


def number_attempt(text: str) -> Optional[str]:
    """入力がほぼ番号だけ（「1000001」「100-001」「100001です」等）なら、その数字列を返す。

    桁数が違う・ハイフン入りなど、注文番号として正しくない入力も「番号を入力しようとした」と判断するために使う。
    以前はこうした入力がナレッジ検索で商品（「1000枚」等）に一致し、注文照会の流れを外れて AI に回されていた。
    """
    s = _nfkc(text).strip()
    digits = re.sub(r"[^0-9]", "", s)
    rest = re.sub(r"[0-9\s\-#]", "", s)
    if 5 <= len(digits) <= 20 and len(rest) <= 2:
        return digits
    return None


# 文中のメールアドレス。本人確認（extract_email）と、AI に送る前の伏せ字（main._mask_for_llm）で共用する
EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")


def extract_email(text: str) -> Optional[str]:
    """文中のメールアドレス（最初の 1 つ）を返す。全角は半角にしてから探す（bug B2）。"""
    m = EMAIL_IN_TEXT.search(_nfkc(text))
    return m.group(0) if m else None


def mask_emails(text: str, mask: str) -> str:
    """文中のメールアドレスを mask に置き換える。"""
    return EMAIL_IN_TEXT.sub(mask, text)


def order_no_from_attempt(text: str, *, force: bool = False) -> tuple[Optional[str], Optional[str]]:
    """(注文番号, 不正な番号) を返す。正しい 6 桁なら前者、番号らしいが 6 桁でなければ後者。"""
    no = extract_order_no(text, force=force)
    attempt = number_attempt(text)
    if not no and attempt and len(attempt) == ORDER_NO_LEN:
        no = attempt                         # 「100-001」のような区切り入り
    if no:
        return no, None
    return None, attempt


# ============================================================
# 意図定義（ルールベース。agent.py 接続時は補助的に使う）
# ============================================================

INTENTS = [
    {"id": "greeting",    "name": "挨拶",       "keywords": ["こんにちは", "こんばんは", "おはよう", "はじめまして", "hello", "hi", "你好", "您好", "在吗"]},
    {"id": "order_query", "name": "注文照会",   "keywords": ["注文状況", "注文照会", "注文番号", "注文を確認", "注文の確認", "注文内容", "订单", "查单"]},
    {"id": "logistics",   "name": "配送状況",   "keywords": ["配送状況", "荷物はどこ", "届いていない", "届かない", "まだ届", "どこまで", "物流", "到哪"]},
    {"id": "human",       "name": "有人対応",   "keywords": ["有人", "オペレーター", "担当者", "スタッフと", "人と話", "人工", "真人"]},
    {"id": "thanks",      "name": "お礼・終了", "keywords": ["ありがとう", "助かりました", "以上です", "さようなら", "谢谢", "感谢", "再见"]},
]

_ASCII_WORD = re.compile(r"[a-z0-9]+")


def is_unclear(text: str) -> bool:
    """内容が読み取れない入力か（v15.1：「hh」「asdf」「ああああ」「？？？」など）。

    意図を識別できなかったときだけ使う。こうした入力はフォームを出さず（AI も呼ばず）、もう一度入力してもらう。
      - 文字・数字が無い（記号・絵文字だけ）、または 1 文字だけ
      - 同じ文字の繰り返し（「hhhh」「ああああ」）
      - 4 文字以下の英字だけで、すべて大文字ではない（「PVC」「NBR」のような略語は除く）
    """
    core = "".join(c for c in _nfkc(text) if unicodedata.category(c)[0] in "LN")
    if len(core) <= 1:
        return True
    if len(set(core.lower())) == 1:
        return True
    return core.isascii() and core.isalpha() and len(core) <= 4 and not core.isupper()


def keyword_in(keyword: str, lower_text: str) -> bool:
    """意図のキーワードが文中にあるか。英字だけのキーワード（hi・hello 等）は単語として一致したときだけ
    （bug B1：「white」「shipping」の中の hi で挨拶と判定されていた）。日本語・中国語は部分一致。"""
    k = keyword.lower()
    if _ASCII_WORD.fullmatch(k):
        return re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", lower_text) is not None
    return k in lower_text


# ③ 要件（AI一次回答）の「人が確認するところ」：
#   返品・不良品・クレーム、および肌荒れ等の健康・安全に関わる相談は、
#   AI に自動回答させず、必ず担当者へ引き継ぐ。
# v6：返金のご相談もチャットでは手続きせず、必ず担当者へ引き継ぐ（REFUND_WORDS）。
COMPLAINT_WORDS = [
    "返品", "不良品", "不良", "欠陥", "不具合", "破損", "壊れ", "こわれ", "傷んで", "傷がつ",
    "クレーム", "苦情",
    "退货", "次品", "破损", "损坏", "投诉", "瑕疵", "坏了",
]
# v6：返金（払い戻し）の相談。チャットでは手続きせず、注文番号・本人確認も求めずに有人対応へ引き継ぐ。
REFUND_WORDS = ["返金", "払い戻し", "払戻", "退款", "退钱"]

# v8：返品・返金の「規定の確認」（「返品できますか？」等）は、公式 FAQ に一致すれば原文で答える（AI は使わない）。
#   以前はこれらの語を含むだけで有人対応へ回され、FAQ「返品できますか？」の答えが表示されなかった。
#   ・対象にしてよい語：POLICY_TOPIC_WORDS だけ（クレーム・苦情・壊れ・不具合 等が 1 語でもあれば従来どおり有人対応）
#   ・疑問の形（POLICY_QUESTION_MARKS）で、申し出・実際の出来事の表現（INCIDENT_MARKS）や注文番号を含まないこと
#   ・健康・お肌の相談（HEALTH_WORDS）は対象外。常に有人対応（安全のため）
POLICY_TOPIC_WORDS = ["払い戻し", "不良品", "返品", "返金", "交換", "破損", "払戻", "退货", "退款", "换货", "次品", "破损"]
POLICY_QUESTION_MARKS = ["？", "?", "ますか", "ですか", "でしょうか", "可能", "条件", "規定", "ルール", "場合",
                         "どうなり", "どうすれば", "方法", "吗", "嗎", "可以", "能不能", "能否", "怎么", "如何", "政策", "规定"]
INCIDENT_MARKS = [
    # 申し出・依頼
    "したい", "させて", "してください", "して下さい", "してほしい", "して欲しい", "お願い", "希望します", "申請",
    # 実際に起きた出来事（過去・進行）
    "ました", "ている", "ていた", "てる", "でした", "なった", "届い", "購入した", "買った", "注文した", "頼んだ",
    "開けたら", "使ったら", "使用したら", "されて",
    # 中国語
    "我想", "我要", "想要", "要退", "帮我", "请帮", "给我", "收到", "买的", "买了", "已经", "申请", "到了",
]


def is_policy_question(text: str) -> bool:
    """返品・返金について、自分の注文の申し出ではなく「規定の確認」をしている質問か（v8）。

    迷う場合は False（＝従来どおり有人対応）に倒す。"""
    rest = text
    for w in POLICY_TOPIC_WORDS:
        rest = rest.replace(w, "")
    if any(w in rest for w in COMPLAINT_WORDS + REFUND_WORDS):
        return False                       # クレーム・苦情・壊れ 等が含まれる
    if any(w in text for w in INCIDENT_MARKS) or re.search(r"\d{4,}", text):
        return False                       # 申し出・実際の出来事・注文番号らしい数字
    return any(w in text for w in POLICY_QUESTION_MARKS)

HEALTH_WORDS = [
    "肌荒れ", "かぶれ", "アレルギー", "発疹", "湿疹", "かゆみ", "かゆく", "皮膚", "やけど", "炎症",
    "健康被害", "体調", "アナフィラキシー",
    "过敏", "皮肤", "起疹", "红肿", "瘙痒",
]

# ============================================================
# 問い合わせ分類（docs/classification-requirements.md）
#   主分類 10 類＋「対話」。判定は優先度順（リスクの高いものから）で、最初に一致したものを採用する。
#   キーワードはここ 1 か所で管理する（日本語・簡体字中国語の両方）。
# ============================================================

CAT_PRODUCT, CAT_PRICE, CAT_ORDER, CAT_CHANGE, CAT_SHIP = "商品", "価格・大口", "注文・支払い", "変更・キャンセル", "配送"
CAT_RETURN, CAT_DOC, CAT_ACCOUNT, CAT_HEALTH, CAT_OTHER = "返品・不良", "書類", "アカウント", "健康・安全", "その他"
CAT_DIALOG = "対話"

# 画面表示順・説明（管理画面の絞り込み選択肢）
CATEGORIES = [
    {"name": CAT_PRODUCT, "desc": "規格・サイズ・素材・用途・在庫・比較"},
    {"name": CAT_PRICE,   "desc": "大口・ケース買い・法人・値引き"},
    {"name": CAT_ORDER,   "desc": "注文方法・支払い方法・クーポン・ポイント"},
    {"name": CAT_CHANGE,  "desc": "届け先・数量の変更、注文のキャンセル"},
    {"name": CAT_SHIP,    "desc": "発送日・送料・到着日・配送状況"},
    {"name": CAT_RETURN,  "desc": "返品・交換・不良品・破損・誤配送・返金"},
    {"name": CAT_DOC,     "desc": "領収書・請求書・インボイス・見積書"},
    {"name": CAT_ACCOUNT, "desc": "ログイン・パスワード・会員情報・メルマガ"},
    {"name": CAT_HEALTH,  "desc": "肌荒れ・アレルギー等の健康・安全"},
    {"name": CAT_OTHER,   "desc": "上記以外・判別不能"},
    {"name": CAT_DIALOG,  "desc": "挨拶・お礼・有人対応の依頼（集計対象外）"},
]
CATEGORY_NAMES = [c["name"] for c in CATEGORIES]

_HIGH_RISK = (CAT_HEALTH, CAT_RETURN)

# キーワード規則（この並び順が判定の優先度。健康・返品は categorize() 側で先に判定する）
CATEGORY_RULES: list[tuple[str, list[str]]] = [
    # アカウントを先に：「パスワードを変更したい」は変更・キャンセルではなくアカウント
    (CAT_ACCOUNT, ["ログイン", "パスワード", "アカウント", "会員登録", "会員情報", "マイページ", "退会", "メルマガ",
                   "登録情報", "メールアドレスを変更", "账号", "账户", "密码", "登录", "登陆", "会员", "注册", "注销"]),
    (CAT_CHANGE, ["キャンセル", "取り消し", "取消し", "注文を取消", "変更したい", "変更できますか", "届け先", "お届け先",
                  "住所変更", "住所を変更", "数量変更", "数量を変更", "取消订单", "取消订", "修改地址", "改地址", "修改订单",
                  "改数量", "修改数量"]),
    (CAT_ORDER, ["支払", "お支払い", "決済", "クレジット", "カード払い", "代引", "代金引換", "後払い", "銀行振込", "振込",
                 "請求書払い", "コンビニ払い", "クーポン", "ポイント", "注文方法", "注文の仕方", "注文できない", "カート",
                 "付款", "支付", "下单", "怎么买", "购买方式", "优惠券", "积分", "信用卡", "货到付款", "转账"]),
    (CAT_DOC, ["領収書", "領収証", "請求書", "見積", "インボイス", "適格請求書", "納品書", "書類",
               "発票", "发票", "收据", "报价", "开票"]),
    (CAT_PRICE, ["大口", "まとめ買い", "まとめて", "業務用", "ケース", "箱単位", "ロット", "大量", "法人", "値引", "割引",
                 "安くな", "価格交渉", "単価", "大批", "批发", "批發", "起订", "整箱", "便宜", "打折", "优惠", "折扣",
                 "团购", "企业采购"]),
    (CAT_SHIP, ["発送", "配送", "届", "納期", "出荷", "追跡", "送料", "何日で", "着日", "日時指定",
                "快递", "发货", "发送", "多久", "到货", "运费", "邮费", "物流", "什么时候到", "什么时候发", "几天"]),
    (CAT_PRODUCT, ["サイズ", "大きさ", "寸法", "何センチ", "cm", "素材", "材質", "厚さ", "ニトリル", "PVC", "ポリ袋",
                   "ラテックス", "食品", "在庫", "違い", "おすすめ", "手袋", "ゴミ袋", "マスク", "商品",
                   "尺寸", "大小", "多大", "码", "材质", "库存", "区别", "推荐", "手套", "垃圾袋", "口罩"]),
]

# 意図 → 分類（キーワードに一致しないときの補助）
_INTENT_CATEGORY = {"order_query": CAT_SHIP, "logistics": CAT_SHIP, "product": CAT_PRODUCT}
_DIALOG_INTENTS = ("greeting", "thanks", "human", "unclear")

HANDLING_HUMAN, HANDLING_VERIFY, HANDLING_AUTO = "有人対応", "本人確認", "自動回答"


def categorize(text: str, intent_id: Optional[str] = None, forced: Optional[str] = None,
               pending_intent: Optional[str] = None) -> str:
    """メッセージを主分類に振り分ける（docs/classification-requirements.md 3.1 の優先度）。

    text          : お客様のメッセージ
    intent_id     : 意図認識の結果（greeting / order_query / refund / faq / product / unknown 等）
    forced        : 有人対応への強制判定（'health' / 'complaint' / 'refund' / None）
    pending_intent: 会話の途中（スロット補完中）なら、その流れの意図
    """
    low = text.lower()
    if forced == "health" or any(w in text for w in HEALTH_WORDS):
        return CAT_HEALTH
    if forced in ("complaint", "refund") or any(w in text for w in COMPLAINT_WORDS + REFUND_WORDS):
        return CAT_RETURN
    if pending_intent in _INTENT_CATEGORY:              # 注文照会フロー中の「100001」・メールアドレス等
        return _INTENT_CATEGORY[pending_intent]
    for cat, words in CATEGORY_RULES:
        if any(w.lower() in low for w in words):
            return cat
    if intent_id in _INTENT_CATEGORY:
        return _INTENT_CATEGORY[intent_id]
    if intent_id in _DIALOG_INTENTS:
        return CAT_DIALOG
    return CAT_OTHER


def merge_session_category(current: Optional[str], cat: str) -> str:
    """会話の主分類を更新する（要件定義 3.3）。

    最初の「対話」「その他」以外の分類＝来訪理由。ただし後から 返品・不良 / 健康・安全 が出たらそちらを優先。
    会話の主分類が「対話」になることはない（対話のみの会話は「その他」）。
    """
    if current in _HIGH_RISK:
        return current
    if cat in _HIGH_RISK:
        return cat
    if current and current != CAT_OTHER:
        return current
    if cat == CAT_DIALOG:
        return current or CAT_OTHER
    return cat


# 旧データの再分類用：保存済みの意図名 → 意図 ID
def intent_id_from_name(name: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """(intent_id, forced) を返す。"""
    if not name:
        return None, None
    if name == "返品・クレーム":
        return "human", "complaint"
    if name == "健康相談":
        return "human", "health"
    if name == "返金申請":                  # v6：返金は有人対応へ（旧データの返金フローも同じ扱い）
        return "human", "refund"
    if name.startswith("FAQ・"):
        return "faq", None
    if name == "商品の問い合わせ":
        return "product", None
    for it in INTENTS:
        if it["name"] == name:
            return it["id"], None
    return "unknown", None


# 有人対応へ強制的に引き継ぐ相談の種別 → 意図名・チケット種別 / 処理フローの説明
_FORCED_NAME = {"complaint": "返品・クレーム", "health": "健康相談", "refund": "返金申請"}

# v15：お問い合わせフォームを出すときの理由（送信されたらチケットの種別になる）。強制の引き継ぎは _FORCED_NAME の名前
FORM_HUMAN = "有人対応"
FORM_ORDER = "注文照会"
FORM_NO_ANSWER = "AI 回答不可"
_FORCED_DETAIL = {"complaint": "返品・不良・クレーム", "health": "健康・お肌の相談", "refund": "返金の相談"}


def handling_of(handover: bool, new_pending: Optional[dict]) -> str:
    """対応方式（有人対応 / 本人確認 / 自動回答）。"""
    if handover:
        return HANDLING_HUMAN
    if new_pending and new_pending.get("need") == "email":
        return HANDLING_VERIFY
    return HANDLING_AUTO


def new_ticket_id() -> str:
    """チケットの受付番号。bug B11：以前は「ミリ秒＋時刻から作った小さな数」で、同じ瞬間に作ると重なりえた。
    ミリ秒の時刻（並べ替え用）＋ 48 ビットの乱数にする（お客様には見せないので長さは問わない）。"""
    return "T" + format(int(time.time() * 1000), "X") + secrets.token_hex(6).upper()


def escape(s: Any) -> str:
    return html.escape(str(s), quote=True)


# ============================================================
# ナレッジベース検索（日本語・中国語共通の軽量アルゴリズム）
#   js/engine.js の実装を移植。2-gram の重なりで FAQ と商品をスコアリングする。
# ============================================================

_RUN = re.compile(r"[㐀-鿿゠-ヿA-Za-z0-9ー々]+")


def _feats(s: str) -> set[str]:
    out: set[str] = set()
    for r in _RUN.findall(s.lower()):
        for i in range(len(r) - 1):
            out.add(r[i:i + 2])
    return out


def _overlap(a: set[str], b: set[str]) -> int:
    return sum(1 for x in a if x in b)


class Knowledge:
    """knowledge.json を読み込み、検索インデックスを保持する。"""

    def __init__(self, kb: dict):
        self.kb = kb or {}
        self.synonyms: dict[str, str] = self.kb.get("synonyms", {}) or _DEFAULT_SYNONYMS
        self.faqs = self.kb.get("faqs", []) or []
        self.products = self.kb.get("products", []) or []
        self.brand = self.kb.get("brand", _DEFAULT_BRAND)
        self._faq_idx = [(f, _feats(f["q"]), _feats(f["a"])) for f in self.faqs]
        self._prod_idx = [(p, _feats(p["name"] + " " + " ".join(p.get("categories", [])))) for p in self.products]

    def _expand(self, text: str) -> str:
        extra = [to for frm, to in self.synonyms.items() if frm in text]
        return text + " " + " ".join(extra)

    def search(self, text: str) -> dict:
        if not self.faqs:
            return {"faq": None, "faq_score": 0.0, "products": [], "product_score": 0.0}
        q = _feats(self._expand(text))
        faq, faq_score = None, 0.0
        for f, qf, af in self._faq_idx:
            only_a = {x for x in af if x not in qf}
            s = (_overlap(q, qf) + 0.25 * _overlap(q, only_a)) / (1 + len(qf) ** 0.5)
            if s > faq_score:
                faq_score, faq = s, f
        scored = sorted(
            ({"p": p, "s": _overlap(q, pf) / (1 + (len(q) or 1) ** 0.5)} for p, pf in self._prod_idx),
            key=lambda x: x["s"], reverse=True,
        )
        product_score = scored[0]["s"] if scored else 0.0
        products = [x["p"] for x in scored if x["s"] >= 0.5 and x["s"] >= product_score * 0.9][:3]
        return {"faq": faq, "faq_score": faq_score, "products": products, "product_score": product_score}


FAQ_MIN, PRODUCT_MIN, KB_STRONG = 0.45, 0.5, 0.9


# ============================================================
# 業務データ（improvements #5：注文データをサーバー側に置く）
#   v6：注文は DB（orders.py の SqliteOrderRepo）から読む。engine は get() を持つ
#   OrderRepo を受け取るだけで、DB には直接触れない。既定はデモ用データのメモリ版。
#   email は本人確認（#5）用。注文番号だけでは他人の注文を見られないようにする。
# ============================================================

# v3 #3：注文を扱う意図（本人確認済みの注文番号を受け取るハンドラ）と、メール確認の試行上限
# v6：返金は有人対応へ引き継ぐため含めない
ORDER_INTENTS = ("order_query", "logistics")
MAX_EMAIL_TRIES = 3
# v14：存在しない注文番号の上限。v14 からは、メールの不一致と合わせて会話全体で数える
# （以前は注文照会をやり直すと 0 に戻った。bug-list S1）。
MAX_ORDER_NO_TRIES = 3
# 会話全体で数える失敗回数（スロット名 → engine が返す fails のキー）
_FAIL_SLOTS = {"emailTries": "email", "orderNoTries": "orderNo"}


def yen(n: Any) -> str:
    return "¥" + format(int(n), ",")


def _with_fails(slots: dict, fails: dict) -> dict:
    """会話全体の失敗回数をスロットに入れる（v14：注文照会をやり直しても回数が戻らないように）。"""
    for slot, key in _FAIL_SLOTS.items():
        n = max(int(slots.get(slot, 0)), fails.get(key, 0))
        if n:
            slots[slot] = n
    return slots


def _fails_of(slots: Optional[dict], fails: dict) -> dict:
    """このターンの後の失敗回数。スロットを使わなかったターンは前の値のまま。"""
    out = dict(fails)
    for slot, key in _FAIL_SLOTS.items():
        n = int((slots or {}).get(slot, 0))
        if n > out.get(key, 0):
            out[key] = n
    return {k: v for k, v in out.items() if v}


# ============================================================
# エンジン本体
# ============================================================

class Engine:
    """1 会話分の状態を持ち、1 ターンずつ処理する。状態はサーバー側（DB）に保存して復元する。"""

    def __init__(self, kb: Knowledge, orders: Optional["order_store.OrderRepo"] = None, *, demo_hints: bool = False):
        self.kb = kb
        self.orders = orders if orders is not None else order_store.MemoryOrderRepo(order_store.DEMO_ORDERS)
        # v2 #2：デモ・開発環境では本人確認のメールアドレスをヒント表示する（本番では False）。
        self.demo_hints = demo_hints

    def _verify_blocked(self, lang: str) -> dict:
        """失敗が上限に達した後の応答（本人確認・注文番号の確認とも同じ文言）。"""
        return {"text": t(lang,
                          f"ご本人確認ができませんでした。お手数ですが、{self._form_ref(lang)}からご連絡ください。",
                          f"未能确认本人身份。请通过{self._form_ref(lang)}与我们联系。"),
                "form": FORM_ORDER, "solved": False}

    def _order_not_found(self, lang: str, slots: dict) -> dict:
        """v14：存在しない注文番号はその場で伝え、再入力を求める（上限 MAX_ORDER_NO_TRIES 回）。"""
        no = slots.pop("orderNo")
        slots.pop("email", None)
        slots["orderNoTries"] = slots.get("orderNoTries", 0) + 1
        if slots["orderNoTries"] >= MAX_ORDER_NO_TRIES:
            return {"text": t(lang,
                              f"ご注文番号「{escape(no)}」が見つかりませんでした。お手数ですが、"
                              f"{self._form_ref(lang)}からご連絡ください。",
                              f"未找到订单号「{escape(no)}」。请通过{self._form_ref(lang)}与我们联系。"),
                    "form": FORM_ORDER, "solved": False}
        return self._ask_order_no(lang, slots,
                                  f"ご注文番号「{escape(no)}」が見つかりませんでした。ご注文確認メールなどで番号をご確認のうえ、"
                                  "もう一度ご入力ください。",
                                  f"未找到订单号「{escape(no)}」。请通过订单确认邮件等核对订单号后重新输入。")

    def _ask_email(self, lang: str, order_no: str, slots: Optional[dict] = None) -> dict:
        """本人確認のためメールアドレスを求める。デモ時は対象のメールをヒント表示する。

        v3 #3：不一致が MAX_EMAIL_TRIES 回続いたら打ち切り、有人対応を案内する
        （他人の注文のメールアドレスを無制限に試せないようにする）。
        """
        if slots is not None and slots.get("emailTries", 0) >= MAX_EMAIL_TRIES:
            return self._verify_blocked(lang)
        hint = ""
        if self.demo_hints:
            try:
                o = self.orders.get(order_no) or {}
            except Exception:  # noqa: BLE001  ヒント表示のためだけなので、読めなくても続ける
                o = {}
            if o.get("email"):
                hint = t(lang,
                         f'<br><span class="muted">（デモ用：{escape(o["email"])}）</span>',
                         f'<br><span class="muted">（演示用：{escape(o["email"])}）</span>')
        if slots is not None and slots.get("email"):
            # v14：注文番号は存在する（存在しない番号はメールを求める前に伝える）ので、メールアドレスの不一致として伝える
            text = t(lang,
                     "メールアドレスがご注文時のものと一致しませんでした。ご注文時のメールアドレスを再度ご入力ください。",
                     "邮箱地址与下单时使用的不一致。请重新输入下单时使用的邮箱地址。")
        else:
            text = t(lang,
                     "ご本人確認のため、ご注文時のメールアドレスをご入力ください。",
                     "为确认本人身份，请输入下单时使用的邮箱地址。")
        return {"ask": "email", "text": text + hint}

    # ---- 返信部品 ----
    def _product_cards(self, products: list) -> str:
        cards = []
        for p in products:
            opts = "　".join(
                f"{escape(k)}：{' / '.join(escape(x) for x in v)}"
                for k, v in (p.get("options") or {}).items()
            )
            cards.append(
                f'<div class="card"><div class="card-title">{escape(p["name"])}</div>'
                f'<div><b class="price">{escape(p["price"])}</b> '
                f'<span class="muted">{escape(p.get("tax", ""))}</span></div>'
                f'{f'<div class="muted">{opts}</div>' if opts else ""}'
                f'<a href="{escape(p["url"])}" target="_blank" rel="noopener">商品詳細を見る ↗</a></div>'
            )
        return "".join(cards)

    def _order_card(self, no: str, o: dict) -> str:
        items = o.get("items") or [{"name": o["product"], "qty": 1, "unit_price": o["amount"]}]
        lines = "".join(
            f'<div>{escape(i["name"])} × {int(i["qty"])}　<span class="muted">{yen(i["unit_price"] * i["qty"])}</span></div>'
            for i in items)
        return (f'<div class="card"><div class="card-title">ご注文 {escape(no)}</div>'
                f'<div>商品：</div>{lines}<div>合計：{yen(o["amount"])}</div>'
                f'<div>状況：<span class="tag">{escape(o["status"])}</span></div></div>')

    def _track_card(self, no: str, o: dict) -> str:
        items = "".join(
            f'<li class="{"now" if i == 0 else ""}">{escape(x)}</li>'
            for i, x in enumerate(reversed(o["track"]))
        )
        return (f'<div class="card"><div class="card-title">配送状況 · {escape(o["logistics"])}</div>'
                f'<ul class="track">{items}</ul></div>')

    def _order_error(self, lang: str) -> dict:
        """注文データを読めなかった（DB の障害等）。「見つからない」とは言わずに有人対応を案内する。"""
        return {"text": t(lang,
                          "申し訳ございません。ただいま注文情報を確認できません。しばらくしてから再度お試しいただくか、"
                          f"{self._form_ref(lang)}からご連絡ください。",
                          f"抱歉，暂时无法查询订单信息。请稍后再试，或通过{self._form_ref(lang)}与我们联系。"),
                "form": FORM_ORDER, "solved": False}

    # ---- 本人確認（#5） ----
    def _lookup_order(self, no: str, slots: dict, verified=frozenset(),
                      member=None) -> tuple[Optional[dict], Optional[str]]:
        """注文を返す。本人確認が未完了なら (None, 'verify')、存在しなければ (None, 'notfound')、
        読み取り失敗なら (None, 'error')。

        v19：会員（member）は、その会員の注文ならメールアドレスを聞かずに返す。会員の注文でなければ
        （別のアドレスで非会員として購入した等）、非会員と同じくメールアドレスで確かめる。

        v14：存在しない注文番号はその場でお客様に伝える（v6 では存在する番号と同じくメールを求めていたが、
        番号の打ち間違いに気づけなかった）。番号の有無は分かるようになるが、注文の中身は本人確認なしでは見せない。
        存在しない番号は会話全体で MAX_ORDER_NO_TRIES 回、メールの不一致は MAX_EMAIL_TRIES 回まで。
        """
        if member is not None:
            try:
                mo = member.get_order(no)
            except Exception:  # noqa: BLE001  EC サイトの障害等
                return None, "error"
            if mo:
                return mo, None
        try:
            o = self.orders.get(no)
        except Exception:  # noqa: BLE001  DB の障害等。「見つからない」とは区別する
            return None, "error"
        if not o:
            return None, "notfound"
        # 本人確認を必須にする（#5）。v3 #3：この会話で既に本人確認できた注文は、再度求めない。
        if no not in verified and not order_store.email_matches(o, slots.get("email")):
            return None, "verify"
        return o, None

    # ---- メイン ----
    def handle(self, text: str, pending: Optional[dict] = None, verified=None,
               fails: Optional[dict] = None, member=None) -> dict:
        """1 ターン処理する。verified：この会話で本人確認済みの注文番号（v3 #3）。
        fails：この会話での注文照会の失敗回数 {"email": n, "orderNo": n}（v14）。更新後の値を戻り値の fails で返す。
        member：EC サイトにログイン中の会員（ecshop.MemberContext、v19）。非会員は None。
        会員と非会員で違うのは注文照会・配送状況だけ。
        """
        verified = frozenset(verified or ())
        fails = {k: int(v) for k, v in (fails or {}).items() if k in _FAIL_SLOTS.values()}
        # 会話の言語はマルチターンで一貫させる（短い漢字のみの返信で揺れないように、
        # 継続中は最初に判定した言語を引き継ぐ）。
        lang = (pending or {}).get("lang") or detect_lang(text)
        trace: list[dict] = []
        t0 = time.perf_counter()

        senti = detect_sentiment(text)
        trace.append({"step": "感情分析",
                      "detail": senti["label"] + (f"（{'、'.join(senti['hits'])}）" if senti["hits"] else "")})

        result = None
        intent_info = None

        # v6：返金・注文照会以外の流れ（旧バージョンの返金フロー等）の継続状態は破棄する
        if pending and pending.get("intent") not in ORDER_INTENTS:
            pending = None

        # ③ 要件：返品・不良・クレーム と 健康・お肌に関わる相談、v6 で返金の相談も、
        # AI に答えさせず必ず有人対応へ引き継ぐ。
        # v5 #1：スロット補完中も判定する（注文番号・メールアドレスの入力待ちでも引き継ぐ）。
        forced = self._forced_route(text)
        # v8：返品・返金の「規定の確認」で公式 FAQ に一致すれば、FAQ の原文で答える（AI には渡さない）
        policy_faq = (self._policy_faq(text)
                      if forced in ("complaint", "refund") and senti["label"] not in ("怒り", "ネガティブ") else None)
        if policy_faq:
            intent_info = {"id": "faq", "type": "faq", "name": "FAQ・" + policy_faq["q"], "faq": policy_faq,
                           "confidence": 0.9, "hit": [policy_faq["category"]]}
            trace.append({"step": "対応方針",
                          "detail": _FORCED_DETAIL[forced] + "の規定の確認（申し出ではない）→ "
                                    + ("店舗登録" if policy_faq.get("source") == "manual" else "公式")
                                    + " FAQ の原文で回答"
                                    "（AI は使わない・有人対応へは回さない）"})
            result = self._kb_fallback(intent_info, lang)
            result["text"] += t(lang,
                                '<div class="muted">ご購入済みの商品の返品・返金・不良品のご相談は、「有人対応」から'
                                "お問い合わせフォームにご注文番号とご状況をお送りください。</div>",
                                '<div class="muted">已购商品的退货、退款或不良品咨询，请点击「有人対応」，'
                                "通过咨询表单提交订单号和具体情况。</div>")
            result["quick"] = ["有人対応"]   # v15：規定を聞いただけの方もいるので、フォームはすぐには出さない
            pending = None
        elif forced:
            intent_info = {"id": "human", "type": "intent", "name": _FORCED_NAME[forced],
                           "confidence": 1.0, "hit": [forced]}
            trace.append({"step": "対応方針",
                          "detail": _FORCED_DETAIL[forced] + " → AI では回答せず有人対応へ引き継ぎ（要件③）"})
            result = self._h_escalate(text, lang, forced)

        # ---- マルチターン：前ターンで情報待ち ----
        if result is None and pending:
            need = pending.get("need")
            slots = _with_fails(dict(pending.get("slots") or {}), fails)
            cls = self._classify(text)
            if cls["id"] == "human":
                pending = None  # いつでも有人対応へ
            elif need == "orderNo":
                no, bad = order_no_from_attempt(text, force=True)
                if no:
                    slots["orderNo"] = no
                elif bad:
                    slots["badOrderNo"] = bad   # 桁数違い等 → 流れを外れずに再入力を求める
                elif cls["id"] != "unknown":
                    pending = None  # 話題が変わった
            elif need == "email":
                # v5 #8：「@」を含む入力だけをメールアドレスとして扱い、試行回数に数える。
                # 別の質問（「送料はいくら？」等）は本人確認を抜けて通常どおり回答する。
                # 識別できない入力は、回数に数えずにもう一度メールアドレスを求める。
                # v6：番号だけの入力は注文番号の訂正として扱う（試行回数は引き継ぐ）。
                has_at = "@" in _nfkc(text)            # 全角の「＠」も（bug B2）
                new_no, bad = (None, None) if has_at else order_no_from_attempt(text)
                if has_at:
                    # bug B2：「メールは xx@example.com です」のように文中にあっても、アドレスの部分だけで照合する
                    slots["email"] = extract_email(text) or text.strip()
                    slots["emailTries"] = slots.get("emailTries", 0) + 1   # v3 #3：試行回数
                elif new_no:
                    slots["orderNo"] = new_no
                    slots.pop("email", None)
                elif bad:
                    # 注文番号を訂正しようとしたが 6 桁でない → 注文番号の再入力を求める
                    slots.pop("orderNo", None)
                    slots.pop("email", None)
                    slots["badOrderNo"] = bad
                elif cls["id"] != "unknown":
                    pending = None  # 話題が変わった
            if pending and result is None:
                intent_info = {"id": pending["intent"], "type": "intent",
                               "name": next(i["name"] for i in INTENTS if i["id"] == pending["intent"]),
                               "confidence": 1.0, "hit": ["会話の文脈"]}
                trace.append({"step": "スロット補完", "detail": f"{intent_info['name']} · {slots}"})
                result = self._dispatch(pending["intent"], text, slots, lang, trace, verified, member)
                result.setdefault("_slots", slots)

        # ---- 意図認識 ----
        if result is None:
            # 番号だけの入力（「100001」「1000001」等）は注文照会として扱う。
            # 以前はナレッジ検索で商品（「1000枚」等）に一致し、AI に回されていた。
            attempt_no, attempt_bad = order_no_from_attempt(text) if number_attempt(text) else (None, None)
            if attempt_no or attempt_bad:
                intent_info = {"id": "order_query", "type": "intent", "name": "注文照会",
                               "confidence": 0.9, "hit": ["番号のみの入力"]}
            else:
                intent_info = self._classify(text)
            trace.append({"step": "意図認識",
                          "detail": f"{intent_info['name']}（信頼度 {round(intent_info['confidence'] * 100)}%）"
                                    + (f" 一致：{'、'.join(intent_info['hit'])}" if intent_info.get("hit") else "")})

            if senti["label"] == "怒り" and intent_info["id"] != "human":
                trace.append({"step": "対応方針", "detail": "強いネガティブ感情 → お詫び＋お問い合わせフォームを案内"})
                result = {"text": t(lang,
                                    "ご不便をおかけし、誠に申し訳ございません 🙏 内容を記録いたしました。"
                                    f"担当者へのご連絡は{self._form_ref(lang)}から承ります。",
                                    f"给您带来不便，非常抱歉 🙏 已记录您的问题。如需联系工作人员，请通过{self._form_ref(lang)}提交。"),
                          "form": FORM_HUMAN, "quick": ["AI に引き続き質問する"]}
            elif intent_info["type"] in ("faq", "product"):
                what = (f"FAQ「{intent_info['faq']['q']}」" if intent_info["type"] == "faq"
                        else f"商品 {len(intent_info['products'])} 件")
                trace.append({"step": "ナレッジ検索", "detail": f"{what} に一致"})
                # AI 接続時は agent.py が回答。ここでは need_llm を立て、兜底 HTML も用意する。
                result = self._kb_fallback(intent_info, lang)
                result["need_llm"] = True
            elif intent_info["id"] in ("greeting", "thanks", "order_query", "logistics", "human"):
                slots = _with_fails({}, fails)
                no = extract_order_no(text) or attempt_no
                if no:
                    slots["orderNo"] = no
                    trace.append({"step": "エンティティ抽出", "detail": f"注文番号 = {no}"})
                elif attempt_bad:
                    slots["badOrderNo"] = attempt_bad
                    trace.append({"step": "エンティティ抽出", "detail": f"注文番号の形式が不正 = {attempt_bad}"})
                result = self._dispatch(intent_info["id"], text, slots, lang, trace, verified, member)
            elif intent_info["id"] == "unknown" and is_unclear(text):
                # v15.1：内容が読み取れない入力（「hh」等）は、フォームを出さず AI も呼ばずに再入力をお願いする
                intent_info = {"id": "unclear", "type": "intent", "name": "内容不明", "confidence": 0.9,
                               "hit": ["読み取れない入力"]}
                trace.append({"step": "対応方針", "detail": "内容が読み取れない → もう一度入力をお願いする（フォーム・AI なし）"})
                shop = escape(self.kb.brand.get("name") or "いいもの本舗")
                result = {"text": t(lang,
                                    f"「{shop}」カスタマーサポートです。お問い合わせ内容を確認できませんでしたので、"
                                    "恐れ入りますが、ご用件をもう一度ご入力ください。",
                                    f"这里是「{shop}」客服。未能确认您的咨询内容，麻烦您再输入一次您的需求。")}
            else:
                trace.append({"step": "フォールバック", "detail": "ルールで識別できず → AI または定型文"})
                result = {"text": t(lang,
                                    f"申し訳ございません。そのご質問にはまだお答えできません 🤔 別の言い方でお試しいただくか、{self._form_ref(lang)}からお問い合わせください。",
                                    f"抱歉，暂时无法回答这个问题 🤔 您可以换一种说法，或通过{self._form_ref(lang)}咨询。"),
                          "quick": ["送料はいくら？", "いつ発送されますか？", "食品に使える手袋は？"],
                          "form": FORM_NO_ANSWER,
                          "need_llm": True}

        # ---- 継続状態（pending）の更新 ----
        new_pending = None
        if result.get("ask"):
            slots = result.get("_slots", {})
            intent_id = (pending or {}).get("intent") or (intent_info or {}).get("id")
            new_pending = {"intent": intent_id, "slots": slots, "need": result["ask"], "lang": lang}

        # ---- お問い合わせフォーム（v15） ----
        # チケットはここでは作らない。お客様がフォームを送信したときに main.py が作る。
        form = result.get("form")
        if result.get("handover") and not form:
            form = FORM_HUMAN

        # 会話の途中（スロット補完で処理された）なら、その流れの分類を引き継ぐ
        ctx_intent = (intent_info or {}).get("id") if "会話の文脈" in (intent_info or {}).get("hit", []) else None
        category = categorize(text, (intent_info or {}).get("id"), forced, ctx_intent)
        handling = handling_of(bool(result.get("handover")), new_pending)
        trace.append({"step": "完了", "detail": f"分類：{category} · 対応方式：{handling} · 処理時間 {round((time.perf_counter() - t0) * 1000)} ms"})

        return {
            "text": result["text"],
            "quick": result.get("quick"),
            "intent": {"id": (intent_info or {}).get("id"), "name": (intent_info or {}).get("name"),
                       "type": (intent_info or {}).get("type"), "confidence": (intent_info or {}).get("confidence"),
                       "hit": (intent_info or {}).get("hit", [])},
            "category": category,
            "handling": handling,
            "sentiment": senti,
            "trace": trace,
            "solved": bool(result.get("solved")),
            "handover": bool(result.get("handover")),
            "need_llm": bool(result.get("need_llm")),
            "form": form,
            "pending": new_pending,
            "lang": lang,
            "fails": _fails_of(result.get("_slots"), fails),
        }

    # ---- 意図分類 ----
    def _classify(self, text: str) -> dict:
        lower = text.lower()
        scored = []
        for it in INTENTS:
            hit = [k for k in it["keywords"] if keyword_in(k, lower)]
            if hit:
                scored.append({"type": "intent", "id": it["id"], "name": it["name"], "score": len(hit), "hit": hit})
        scored.sort(key=lambda x: x["score"], reverse=True)

        kb = self.kb.search(text)
        kb_hit = None
        if kb["product_score"] > kb["faq_score"] and kb["product_score"] >= PRODUCT_MIN:
            kb_hit = {"type": "product", "id": "product", "name": "商品の問い合わせ",
                      "products": kb["products"], "score": kb["product_score"],
                      "hit": [p["name"][:16] + "…" for p in kb["products"]]}
        elif kb["faq_score"] >= FAQ_MIN:
            kb_hit = {"type": "faq", "id": "faq", "name": "FAQ・" + kb["faq"]["q"],
                      "faq": kb["faq"], "score": kb["faq_score"], "hit": [kb["faq"]["category"]]}

        top = None
        if kb_hit and kb_hit["score"] >= KB_STRONG:
            top = kb_hit
        elif scored:
            top = scored[0]
        elif kb_hit:
            top = kb_hit
        if not top:
            return {"id": "unknown", "type": "unknown", "name": "未識別", "confidence": 0.2, "hit": []}

        if top["type"] == "intent":
            conf = min(0.98, 0.6 + top["score"] * 0.15)
        else:
            conf = min(0.97, 0.45 + top["score"] * 0.35)
        top["confidence"] = conf
        return top

    # ---- 業務処理の振り分け ----
    def _dispatch(self, intent_id: str, text: str, slots: dict, lang: str, trace: list,
                  verified=frozenset(), member=None) -> dict:
        fn = getattr(self, f"_h_{intent_id}", None)
        if not fn:
            return {"text": t(lang, "承知しました。", "好的。"), "solved": False, "_slots": slots}
        if intent_id in ORDER_INTENTS:
            if member is not None:
                trace.append({"step": "会員", "detail": f"ログイン中の会員（{member.id}）→ 会員の注文はメール確認なし"})
            out = fn(text, slots, lang, verified, member)
        else:
            out = fn(text, slots, lang)
        out["_slots"] = slots
        return out

    # ---- 各業務ハンドラ ----
    def _h_greeting(self, text, slots, lang):
        b = self.kb.brand
        return {"text": t(lang,
                          f"こんにちは！{b.get('name','いいもの本舗')}の{b.get('botName','AIサポート')}です。ご用件をお聞かせください。",
                          f"您好！我是{b.get('name','いいもの本舗')}的在线客服，请问有什么可以帮您？"),
                "solved": False}

    def _h_thanks(self, text, slots, lang):
        return {"text": t(lang,
                          "ご利用ありがとうございました。またいつでもお気軽にお問い合わせください！😊",
                          "感谢您的咨询，随时欢迎再来！😊"),
                "solved": True}

    def _ask_order_no(self, lang: str, slots: dict, ja: str, zh: str) -> dict:
        """注文番号を求める。直前の入力が番号らしいが 6 桁でなければ、そのことを伝えて再入力を求める。"""
        bad = slots.pop("badOrderNo", None)
        if bad:
            shown = escape(bad[:20])
            text = t(lang,
                     f"ご入力の番号「{shown}」は {len(bad)} 桁です。ご注文番号は 6 桁の数字です。"
                     "ご確認のうえ、もう一度ご入力ください。",
                     f"您输入的号码「{shown}」是 {len(bad)} 位。订单号为 6 位数字，请确认后重新输入。")
        else:
            text = t(lang, ja, zh)
        # デモ用の注文番号は、メールアドレスのヒントと同じく demo_hints（開発・デモ環境）のときだけ表示する
        nos = " / ".join(order_store.DEMO_ORDER_NOS)
        hint = t(lang, f'<br><span class="muted">（デモ用：{nos}）</span>',
                 f'<br><span class="muted">（演示用：{nos}）</span>') if self.demo_hints else ""
        return {"ask": "orderNo", "text": text + hint}

    def _member_orders(self, lang: str, member) -> dict:
        """v19：会員の「最近のご注文」を並べ、ボタン（「注文 100001」）で選んでもらう。"""
        try:
            recent = member.recent_orders()
        except Exception:  # noqa: BLE001  EC サイトの障害等
            return self._order_error(lang)
        if not recent:
            return {"ask": "orderNo",
                    "text": t(lang,
                              "会員さまのご注文履歴が見つかりませんでした。ゲストとしてご購入の場合は、6 桁のご注文番号をご入力ください。",
                              "未找到您的会员订单记录。如果是以游客身份购买的，请输入 6 位订单号。")}
        rows = "".join(
            f'<div class="order-row"><b>{escape(o["order_no"])}</b>　<span class="muted">{escape(o.get("ordered") or "")}</span>　'
            f'<span class="tag">{escape(o["status"])}</span><br><span class="muted">{escape(o["product"])}</span></div>'
            for o in recent)
        card = (f'<div class="card"><div class="card-title">{t(lang, "最近のご注文", "最近的订单")}</div>{rows}</div>')
        return {"ask": "orderNo",
                "text": t(lang, "どのご注文をお調べしますか？ 下のボタンから選ぶか、ご注文番号をご入力ください。",
                          "要查询哪个订单？请点击下方按钮，或输入订单号。") + card,
                "quick": [f"注文 {o['order_no']}" for o in recent]}

    def _not_member_order(self, lang: str, slots: dict, member) -> dict:
        """本人確認が必要（メールアドレス）。v19：会員なら、会員の注文には無かったことを先に伝える。"""
        out = self._ask_email(lang, slots["orderNo"], slots)
        if member is not None and out.get("ask") == "email" and not slots.get("email"):
            out["text"] = t(lang,
                            f"ご注文 {escape(slots['orderNo'])} は、ログイン中の会員さまのご注文には見つかりませんでした。"
                            "ゲストとしてご購入の場合は、",
                            f"订单 {escape(slots['orderNo'])} 不在您当前登录的会员订单中。如果是以游客身份购买的，") + out["text"]
        return out

    def _h_order_query(self, text, slots, lang, verified=frozenset(), member=None):
        if not slots.get("orderNo") and member is not None and not slots.get("badOrderNo"):
            return self._member_orders(lang, member)
        if not slots.get("orderNo"):
            return self._ask_order_no(lang, slots, "かしこまりました。6 桁のご注文番号をご入力ください。",
                                      "好的，请输入 6 位订单号。")
        if slots.get("orderNoTries", 0) >= MAX_ORDER_NO_TRIES:
            return self._verify_blocked(lang)
        o, err = self._lookup_order(slots["orderNo"], slots, verified, member)
        if err == "error":
            return self._order_error(lang)
        if err == "notfound":
            return self._order_not_found(lang, slots)
        if err == "verify":
            return self._not_member_order(lang, slots, member)
        return {"text": t(lang, "ご注文内容は以下のとおりです。", "您的订单信息如下。") + self._order_card(slots["orderNo"], o),
                "solved": True}

    def _h_logistics(self, text, slots, lang, verified=frozenset(), member=None):
        if not slots.get("orderNo") and member is not None and not slots.get("badOrderNo"):
            return self._member_orders(lang, member)
        if not slots.get("orderNo"):
            return self._ask_order_no(lang, slots, "配送状況をお調べします。6 桁のご注文番号をご入力ください。",
                                      "我来帮您查询配送状况，请输入 6 位订单号。")
        if slots.get("orderNoTries", 0) >= MAX_ORDER_NO_TRIES:
            return self._verify_blocked(lang)
        o, err = self._lookup_order(slots["orderNo"], slots, verified, member)
        if err == "error":
            return self._order_error(lang)
        if err == "notfound":
            return self._order_not_found(lang, slots)
        if err == "verify":
            return self._not_member_order(lang, slots, member)
        if o["status"] == order_store.STATUS_CANCELLED:
            return {"text": t(lang,
                              f"ご注文 {escape(slots['orderNo'])} はキャンセル済みのため、発送はございません。",
                              f"订单 {escape(slots['orderNo'])} 已取消，不会发货。"),
                    "solved": True}
        if o["status"] in (order_store.STATUS_RECEIVED, order_store.STATUS_PREPARING):
            return {"text": t(lang,
                              f"ご注文 {escape(slots['orderNo'])} は現在、倉庫にて発送準備中です。在庫品は平日 11 時までのご注文で当日発送し、発送後に追跡番号をお知らせします。",
                              f"订单 {escape(slots['orderNo'])} 正在仓库备货中。库存商品在工作日 11 点前下单当天发货，发货后会通知追踪号。"),
                    "solved": True}
        return {"text": t(lang, "最新の配送状況は以下のとおりです。", "最新配送状况如下。") + self._track_card(slots["orderNo"], o),
                "solved": True}

    @staticmethod
    def _form_ref(lang: str) -> str:
        """回答の下に表示するお問い合わせフォームを指す語（v15：外部のフォームへのリンクはやめ、チャット内のフォームにした）。"""
        return t(lang, "下のお問い合わせフォーム", "下方的咨询表单")

    def _h_human(self, text, slots, lang):
        # v7：チャットでの有人対応（オンライン応対）・受付番号の表示は行わない。
        # v15：チャット内のフォームを出す。チケットはお客様がフォームを送信したときに作る。
        return {"text": t(lang,
                          f"担当者へのご相談は、{self._form_ref(lang)}で承っております。"
                          "ご用件をお送りいただければ、担当者が内容を確認のうえ、このチャットでご回答いたします。",
                          f"人工咨询通过{self._form_ref(lang)}受理。提交后，工作人员确认内容后会在此聊天中回复您。"),
                "handover": True, "form": FORM_HUMAN, "_slots": slots}

    # ---- ナレッジ兜底 HTML（AI 未接続時に使う） ----
    def _kb_fallback(self, intent_info: dict, lang: str) -> dict:
        if intent_info["type"] == "faq":
            f = intent_info["faq"]
            ans = escape(f["a"]).replace("\n", "<br>")
            # v9：管理画面で登録・差し替えた FAQ は「店舗登録」と表示する（公式サイトの原文と区別する）
            src = (t(lang, "店舗登録の FAQ より", "来自店铺登记的 FAQ") if f.get("source") == "manual"
                   else t(lang, "公式サイト FAQ より", "来自官网 FAQ"))
            return {"text": f'<div class="kb-q">Q：{escape(f["q"])}</div>{ans}'
                            f'<div class="kb-src">📖 {src}{" · " + escape(f["category"]) if f.get("category") else ""}</div>',
                    "solved": True}
        return {"text": t(lang, "以下の商品が見つかりました。", "为您找到以下商品。") + self._product_cards(intent_info["products"]),
                "solved": True}

    # ---- ③ 要件：強制的に有人対応へ引き継ぐ判定と、分類 ----
    def _forced_route(self, text: str) -> Optional[str]:
        """AI に答えさせず有人対応へ引き継ぐべき相談か判定する。'health' / 'complaint' / 'refund' / None。

        不良品の返金（「不良品なので返金して」）は返品・クレームとして扱う。"""
        if any(w in text for w in HEALTH_WORDS):
            return "health"
        if any(w in text for w in COMPLAINT_WORDS):
            return "complaint"
        if any(w in text for w in REFUND_WORDS):
            return "refund"
        return None

    def _policy_faq(self, text: str) -> Optional[dict]:
        """返品・返金の規定を確認する質問に一致する公式 FAQ（v8）。無ければ None（従来どおり有人対応）。

        一致した FAQ 自体が返品・返金・キャンセル等の話題でなければ使わない（無関係な FAQ で答えない）。"""
        if not is_policy_question(text):
            return None
        kb = self.kb.search(text)
        f = kb["faq"]
        if not f or kb["faq_score"] < FAQ_MIN:
            return None
        body = f.get("category", "") + f["q"] + f["a"]
        if not any(w in body for w in ("返品", "交換", "返金", "不良", "破損", "キャンセル")):
            return None
        return f

    def _h_escalate(self, text: str, lang: str, kind: str) -> dict:
        # v7：お問い合わせフォームだけを案内する（受付番号・メールアドレス・オンライン応対の案内はしない）。
        form = self._form_ref(lang)
        if kind == "refund":
            body = t(lang,
                     f"返金のご相談はチャットでは承っておりません。お手数ですが、{form}からご注文番号とご相談内容をお送りください。"
                     "担当者がご注文内容を確認のうえ、ご返信いたします。",
                     f"聊天中无法办理退款。请通过{form}提交订单号和咨询内容，工作人员确认订单后会回复您。")
        elif kind == "health":
            body = t(lang,
                     "お肌や健康に関わるご相談は、安全のため担当者が個別に対応いたします。"
                     f"お手数ですが、{form}から症状やご使用状況をお知らせください。",
                     f"涉及皮肤或健康的咨询，为安全起见将由工作人员单独处理。请通过{form}告知症状和使用情况。")
        else:
            body = t(lang,
                     "返品・不良品・クレームにつきましては、担当者が内容を確認のうえ個別に対応いたします。"
                     f"お手数ですが、{form}からご注文番号とご状況をお送りください。",
                     f"关于退货、不良品及投诉，将由工作人员确认后单独处理。请通过{form}提交订单号和具体情况。")
        return {"text": body, "handover": True, "form": _FORCED_NAME[kind], "_slots": {}}


# ============================================================
# 既定値（knowledge.json に brand / synonyms が無い場合のフォールバック）
# ============================================================

_DEFAULT_BRAND = {
    "name": "いいもの本舗", "botName": "AIサポート",
}

# synonyms は js/knowledge.js から移植（検索精度のため）
_DEFAULT_SYNONYMS = {
    "黒": "ブラック", "白": "ホワイト", "青": "ブルー", "値段": "価格", "いくら": "価格", "料金": "価格",
    "配送料": "送料", "運賃": "送料", "無料": "送料無料", "何日": "発送", "日数": "発送", "いつ届": "発送",
    "宅配": "配送", "運送会社": "配送会社", "伝票番号": "追跡番号", "問い合わせ番号": "追跡番号",
    "インボイス": "適格請求書 登録番号", "レシート": "領収書", "見積もり": "見積", "後払": "後払い 掛け払い",
    "振込": "銀行振込", "月締め": "掛け払い 月締め請求", "まとめ買い": "大口注文", "大量": "大口注文", "業務用": "大口注文",
    "最低": "最小ロット", "何枚から": "最小ロット", "何箱から": "最小ロット", "グローブ": "手袋",
    "料理": "調理 食品", "飲食": "食品", "違う": "違い", "比較": "違い",
    "运费": "送料", "邮费": "送料", "包邮": "送料無料", "免运费": "送料無料",
    "发货": "発送", "出货": "発送", "多久": "いつ どのくらい", "几天": "いつ どのくらい", "什么时候": "いつ",
    "到货": "届き", "送到": "届き", "快递公司": "配送会社", "快递": "配送", "单号": "追跡番号", "追踪": "追跡番号",
    "退货": "返品", "换货": "返品 交換", "取消": "キャンセル",
    "发票": "請求書 発行", "登记号": "登録番号", "开票": "請求書 発行", "收据": "領収書", "领收书": "領収書", "报价": "見積", "报价单": "見積書",
    "付款": "お支払い", "支付": "お支払い", "银行转账": "銀行振込", "转账": "銀行振込", "月结": "掛け払い 月締め請求", "后付": "後払い",
    "积分": "ポイント", "起订": "最小ロット", "最少": "最小ロット", "大批量": "大口注文", "批发": "大口注文",
    "手套": "手袋", "丁腈": "ニトリル", "乳胶": "ラテックス", "一次性": "使い捨て",
    "垃圾袋": "ゴミ袋", "购物袋": "レジ袋", "塑料袋": "レジ袋", "背心袋": "レジ袋", "包装袋": "OPP袋", "自封袋": "OPP袋",
    "口罩": "マスク", "防护服": "ガウン", "隔离衣": "ガウン",
    "食品": "食品 食品衛生法", "做饭": "調理 食品", "烹饪": "調理 食品", "医疗": "医療", "护理": "介護", "养老院": "介護施設",
    "区别": "違い", "不同": "違い", "尺寸": "サイズ", "价格": "価格", "多少钱": "価格",
    "黑色": "ブラック", "白色": "ホワイト", "蓝色": "ブルー",
}
