"""crawler.py の HTML 解析のテスト（v2 #8）。

ネットワークには一切出ない。import 時に robots.txt を読まない（遅延読み込み）ことと、
固定の HTML 断片からの抽出ロジックを検証する。
"""

import json
import pathlib
import sys

BACKEND = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

import crawler  # noqa: E402  （import しても通信しないこと自体がテスト対象）


def test_import_does_no_network():
    # import 直後は robots.txt 未取得（遅延読み込み）であること
    assert crawler._robots is None


def test_clean_collapses_whitespace():
    assert crawler.clean("  あ　 い う \t え\n\n\nお ") == "あ い う え\nお"


def test_parse_product_ids_and_next():
    html = """
    <div class="ec-shelfGrid__item"><a href="/products/detail/101">A</a></div>
    <div class="ec-shelfGrid__item"><a href="/products/detail/102">B</a></div>
    <div class="ec-shelfGrid__item"><a href="/products/detail/101">A(重複)</a></div>
    <div class="ec-pager"><a href="?pageno=2">次へ</a></div>
    """
    ids, has_next = crawler.parse_product_ids(html)
    assert ids == [101, 102]          # 重複は除外
    assert has_next is True


def test_parse_product_ids_excludes_known():
    html = '<div class="ec-shelfGrid__item"><a href="/products/detail/101">A</a></div>'
    ids, has_next = crawler.parse_product_ids(html, known={101})
    assert ids == []
    assert has_next is False


def test_parse_product():
    html = """
    <h1 class="ec-headingTitle">ニトリル手袋 ブルー</h1>
    <div class="ec-productRole__price">
      <span class="ec-price__price">8,140</span><span class="ec-price__tax">税込</span>
    </div>
    <div class="ec-productRole__code"><span>NBR-001</span></div>
    <div class="ec-productRole__category"><a>手袋</a><a>ニトリル</a></div>
    <div class="ec-productRole__description">食品にも使えます。</div>
    """
    p = crawler.parse_product(html, 102)
    assert p["name"] == "ニトリル手袋 ブルー"
    assert p["price"] == "8,140"
    assert p["tax"] == "税込"
    assert p["code"] == "NBR-001"
    assert p["categories"] == ["手袋", "ニトリル"]
    assert p["url"].endswith("/products/detail/102")
    assert "食品" in p["description"]


def test_parse_product_without_name_is_none():
    assert crawler.parse_product("<div>no title</div>", 1) is None


def test_parse_page_definition_list():
    html = """
    <h1>特定商取引法に基づく表記</h1>
    <main class="ec-layoutRole__main">
      <dl><dt>送料</dt><dd>5,000円以上で無料</dd>
          <dt>支払方法</dt><dd>クレジット・銀行振込</dd></dl>
    </main>
    """
    pg = crawler.parse_page(html, "/help/tradelaw")
    assert pg["title"] == "特定商取引法に基づく表記"
    assert "【送料】5,000円以上で無料" in pg["text"]
    assert "【支払方法】" in pg["text"]
    assert pg["url"].endswith("/help/tradelaw")


def test_parse_page_truncates_body():
    big = "<main>" + ("あ" * 10000) + "</main>"
    pg = crawler.parse_page(big, "/column/x")
    assert len(pg["text"]) <= 6000


# ---------- v5 #2：取得に失敗しても既存のナレッジベースを壊さない ----------

def _kb(n_faq, n_prod):
    return {"faqs": [{"q": f"q{i}"} for i in range(n_faq)],
            "products": [{"name": f"p{i}"} for i in range(n_prod)], "pages": []}


def test_save_knowledge_writes_new_file(tmp_path):
    out = tmp_path / "knowledge.json"
    ok, _ = crawler.save_knowledge(_kb(3, 3), out)
    assert ok and json.loads(out.read_text(encoding="utf-8"))["faqs"][0]["q"] == "q0"
    assert not (tmp_path / "knowledge.json.tmp").exists()          # 一時ファイルは残らない


def test_save_knowledge_refuses_empty(tmp_path):
    out = tmp_path / "knowledge.json"
    crawler.save_knowledge(_kb(10, 10), out)
    before = out.read_text(encoding="utf-8")
    ok, msg = crawler.save_knowledge(_kb(0, 0), out)                # 接続エラー等で何も取れなかった
    assert not ok and "FAQ" in msg
    assert out.read_text(encoding="utf-8") == before                # 既存ファイルはそのまま


def test_save_knowledge_refuses_large_drop_unless_forced(tmp_path):
    out = tmp_path / "knowledge.json"
    crawler.save_knowledge(_kb(10, 10), out)
    ok, msg = crawler.save_knowledge(_kb(10, 3), out)              # 商品が 10 → 3 件
    assert not ok and "--force" in msg
    ok, _ = crawler.save_knowledge(_kb(10, 3), out, force=True)
    assert ok and len(json.loads(out.read_text(encoding="utf-8"))["products"]) == 3
