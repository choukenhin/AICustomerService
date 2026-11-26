"""
ナレッジベース用クローラー：https://iimono.co.jp/ の商品情報と FAQ を取得し、data/knowledge.json を生成する

使い方（backend ディレクトリで実行）：
    .venv\\Scripts\\python.exe crawler.py
    .venv\\Scripts\\python.exe crawler.py --force   # 件数が大きく減っても上書きする

取得結果が空・前回より大きく減った場合は既存の knowledge.json を変更せず、終了コード 1 で終わる。

ルール：
  - robots.txt を順守（カート・会員ページ・レビューなど禁止されたパスは取得しない）
  - 相手サーバーに負荷をかけないよう、リクエスト間隔を 1.5 秒空ける
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
import urllib.robotparser
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

BASE = "https://iimono.co.jp"
UA = "Mozilla/5.0 (compatible; kb-demo-crawler/1.0)"
DELAY = 1.5
OUT = Path(__file__).resolve().parent / "data" / "knowledge.json"

# 店舗情報ページ（規約・会社案内・選び方ガイド）
INFO_PAGES = [
    "/help/tradelaw",
    "/help/about",
    "/user_data/business",
    "/column/pvc-nitrile-difference",
]

# robots.txt は遅延読み込みにする（import しただけでネットワークに出ないようにする＝テスト可能）。
_robots: urllib.robotparser.RobotFileParser | None = None
_last = 0.0


def robots_ok(url: str) -> bool:
    global _robots
    if _robots is None:
        rp = urllib.robotparser.RobotFileParser(BASE + "/robots.txt")
        try:
            rp.read()
        except Exception as e:  # noqa: BLE001
            print(f"  [警告] robots.txt を取得できません：{e}")
        _robots = rp
    return _robots.can_fetch(UA, url)


def get(path: str) -> str | None:
    global _last
    url = urljoin(BASE, path)
    if not robots_ok(url):
        print(f"  [スキップ] robots.txt で禁止：{url}")
        return None
    wait = DELAY - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    _last = time.time()
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        print(f"  [失敗] {url}: {e}")
        return None


def clean(text: str) -> str:
    text = text.replace("　", " ").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def text_of(el) -> str:
    return clean(el.get_text("\n")) if el else ""


# ------------------------------------------------------------
# FAQ
# ------------------------------------------------------------

def crawl_faqs() -> list[dict]:
    faqs: dict[str, dict] = {}

    def add(q: str, a: str, category: str, source: str):
        q, a = clean(q), clean(a)
        if q and a and q not in faqs:
            faqs[q] = {"category": category, "q": q, "a": a, "source": source}

    # 1) トップページの FAQ（アコーディオン）
    html = get("/")
    if html:
        soup = BeautifulSoup(html, "html.parser")
        for d in soup.select(".iimono-faq details"):
            s = d.find("summary")
            if s:
                ans = d.find("p")
                add(s.get_text(), text_of(ans), "よくあるご質問", BASE + "/")

    # 2) 右下の FAQ チャットボットのデータ（カテゴリが網羅的）
    raw = get("/iimono-faq-chatbot/faqs")
    if raw:
        try:
            for group in json.loads(raw):
                for it in group.get("items", []):
                    a = BeautifulSoup(it.get("a", ""), "html.parser").get_text("\n")
                    add(it.get("q", ""), a, group.get("category", "FAQ"), BASE + "/")
        except (json.JSONDecodeError, AttributeError) as e:
            print(f"  [警告] FAQ データの解析に失敗：{e}")

    return list(faqs.values())


# ------------------------------------------------------------
# 商品
# ------------------------------------------------------------

def parse_product_ids(html: str, known: set[int] | None = None) -> tuple[list[int], bool]:
    """商品一覧ページの HTML から商品 ID と「次へ」の有無を取り出す（ネットワーク不要）。"""
    known = known or set()
    soup = BeautifulSoup(html, "html.parser")
    found: list[int] = []
    for a in soup.select(".ec-shelfGrid__item a[href]"):
        m = re.search(r"/products/detail/(\d+)", a["href"])
        if m:
            pid = int(m.group(1))
            if pid not in known and pid not in found:
                found.append(pid)
    has_next = any("次へ" in a.get_text() for a in soup.select(".ec-pager a"))
    return found, has_next


def product_ids() -> list[int]:
    ids: list[int] = []
    page = 1
    while page <= 20:
        html = get(f"/products/list?pageno={page}")
        if not html:
            break
        found, has_next = parse_product_ids(html, set(ids))
        if not found:
            break
        ids += found
        print(f"  一覧 {page} ページ目：{len(found)} 件")
        if not has_next:
            break
        page += 1
    return ids


def crawl_product(pid: int) -> dict | None:
    html = get(f"{BASE}/products/detail/{pid}")
    return parse_product(html, pid) if html else None


def parse_product(html: str, pid: int) -> dict | None:
    """商品詳細ページの HTML を商品データに変換する（ネットワーク不要）。"""
    url = f"{BASE}/products/detail/{pid}"
    soup = BeautifulSoup(html, "html.parser")
    name = text_of(soup.select_one(".ec-headingTitle"))
    if not name:
        return None
    price = text_of(soup.select_one(".ec-productRole__price .ec-price__price"))
    tax = text_of(soup.select_one(".ec-productRole__price .ec-price__tax"))
    code = text_of(soup.select_one(".ec-productRole__code span"))
    categories = [text_of(a) for a in soup.select(".ec-productRole__category a")]
    options = {}
    for sel in soup.select("select[name^=classcategory_id]"):
        label = soup.find("label", attrs={"for": sel.get("id")})
        vals = [o.get_text(strip=True) for o in sel.find_all("option") if not o.get("value", "").startswith("__")]
        if vals:
            options[text_of(label) or "規格"] = vals
    desc = text_of(soup.select_one(".ec-productRole__description"))
    return {
        "id": pid,
        "name": re.sub(r"\s+", " ", name),
        "price": price,
        "tax": tax,
        "code": code,
        "categories": list(dict.fromkeys(categories)),
        "options": options,
        "description": desc,
        "url": url,
    }


# ------------------------------------------------------------
# 店舗情報ページ（特定商取引法に基づく表記など）
# ------------------------------------------------------------

def crawl_page(path: str) -> dict | None:
    html = get(path)
    return parse_page(html, path) if html else None


def parse_page(html: str, path: str) -> dict:
    """店舗情報ページの HTML を {title, url, text} に変換する（ネットワーク不要）。"""
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "header", "footer", "nav", "form"]):
        t.decompose()
    title = re.sub(r"\s+", " ", text_of(soup.find("h1")) or text_of(soup.find("title")))
    pairs = []
    if path.startswith("/help/"):
        # 規約系ページは定義リスト（dt/dd）なので「【項目】内容」の形に整える
        for dt in soup.select("dt"):
            dd = dt.find_next_sibling("dd")
            if dd:
                pairs.append(f"【{text_of(dt)}】{text_of(dd)}")
    if pairs:
        body = "\n".join(pairs)
    else:
        main = soup.select_one(".ec-layoutRole__main") or soup.select_one("main") or soup.body
        body = text_of(main)
    return {"title": title, "url": urljoin(BASE, path), "text": body[:6000]}


# ------------------------------------------------------------

def main() -> int:
    print("① FAQ を取得中 …")
    faqs = crawl_faqs()
    print(f"   {len(faqs)} 件")

    print("② 商品一覧を取得中 …")
    ids = product_ids()
    print(f"   {len(ids)} 件の商品。詳細を取得します …")
    products = []
    for i, pid in enumerate(ids, 1):
        p = crawl_product(pid)
        if p:
            products.append(p)
            print(f"   [{i}/{len(ids)}] {p['name'][:40]}  {p['price']}")

    print("③ 店舗情報ページを取得中 …")
    pages = [p for p in (crawl_page(x) for x in INFO_PAGES) if p]
    for p in pages:
        print(f"   {p['title']}")

    data = {
        "source": BASE,
        "crawled_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "shop": {
            "name": "いいもの本舗",
            "company": "株式会社ベター・テック",
            "email": "iimono@better-tech.co.jp",
            "contact_url": BASE + "/contact",
            "estimate_url": BASE + "/estimate",
        },
        "faqs": faqs,
        "products": products,
        "pages": pages,
    }
    ok, msg = save_knowledge(data, OUT, force="--force" in sys.argv[1:])
    print(("\n完了：" if ok else "\n[中止] ") + msg)
    return 0 if ok else 1


# v5 #2：取得に失敗したとき（サイトに接続できない・ページ構成が変わった等）に、
# 正常なナレッジベースを空や大幅に欠けたデータで上書きしない。
MIN_KEEP_RATIO = 0.5    # 前回より FAQ・商品がこの割合を下回ったら上書きしない


def check_knowledge(data: dict, old: dict | None) -> str | None:
    """保存してよいか判定する。問題があれば理由を返す（None なら保存してよい）。"""
    for key, label in (("faqs", "FAQ"), ("products", "商品")):
        n = len(data.get(key) or [])
        if n == 0:
            return f"{label} が 1 件も取得できませんでした。サイトの構成変更または接続エラーの可能性があります"
        prev = len((old or {}).get(key) or [])
        if prev and n < prev * MIN_KEEP_RATIO:
            return (f"{label} が前回の {prev} 件から {n} 件に大きく減りました。"
                    "内容を確認し、問題なければ --force を付けて再実行してください")
    return None


def save_knowledge(data: dict, out: Path, *, force: bool = False) -> tuple[bool, str]:
    """チェックしてから原子的に書き込む（一時ファイルに書いてから置き換える）。

    途中まで書かれたファイルをサーバーが読んでしまうことがない。
    チェックに通らなければ既存ファイルは変更しない。
    """
    old = None
    if out.exists():
        try:
            old = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = None              # 既存ファイルが壊れている → 比較せず上書きしてよい
    problem = None if force else check_knowledge(data, old)
    if problem:
        return False, problem + "（既存のナレッジベースはそのままです）"
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, out)
    return True, (f"FAQ {len(data.get('faqs') or [])} 件、商品 {len(data.get('products') or [])} 件、"
                  f"店舗情報 {len(data.get('pages') or [])} ページ → {out}")


if __name__ == "__main__":
    sys.exit(main())
