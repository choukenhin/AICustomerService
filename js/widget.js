// ============================================================
// EC サイト埋め込み用ローダー（チャットウィジェット）
//
// EC サイトの全ページ共通の場所（フッターなど）に次の 1 行を置くだけで、右下に AI チャットのボタンが出る：
//   <script src="https://<チャットのドメイン>/js/widget.js" async></script>
// 任意の属性：
//   data-teaser="…"      ボタン横の吹き出しの文言（"off" で表示しない）
//   data-position="left" 左下に置く
//   data-member-token-url="/chat/token"  v19：EC サイトの会員トークンの発行 URL（EC サイトと同じドメイン）。
//                        ログイン中の会員はメールアドレスの入力なしで注文照会でき、ようこそメッセージに呼び名が出る。
//                        指定しなければ全員を非会員（ゲスト）として扱う（docs/member-requirements.md）
//
// 仕組み：ボタンを押すと、チャット画面（/?embed=1）を iframe で開く。会話の処理・表示はすべて iframe の中
// （チャットのドメイン）で行うため、EC サイトの CSS・スクリプトとは干渉せず、EC サイトから会話内容も読めない。
// iframe との連絡は postMessage（閉じる・新着の通知、開いたことの通知、v15：担当者に問い合わせ中かどうか、
// v19：会員トークン）だけ。
// スタイルは要素の style プロパティで設定する（EC サイトの CSP が <style> やインライン style 属性を禁じていても動く）。
// 埋め込みを許すサイトは、チャット側の環境変数 EMBED_ALLOWED_ORIGINS で指定する。
// ============================================================

(function () {
  "use strict";
  if (window.__aisWidgetLoaded) return;          // 2 回読み込まれても 1 つだけ
  window.__aisWidgetLoaded = true;

  const script = document.currentScript || document.querySelector('script[src*="/js/widget.js"]');
  if (!script) return;
  const BASE = new URL(script.src, location.href).origin;
  const teaserAttr = script.getAttribute("data-teaser");
  const TEASER = teaserAttr === "off" ? "" :
    (teaserAttr || "ご不明な点は AI チャットでお気軽にどうぞ。24 時間すぐにお答えします。");
  const LEFT = script.getAttribute("data-position") === "left";
  const MEMBER_TOKEN_URL = script.getAttribute("data-member-token-url") || "";
  const PRIMARY = "#2563eb";
  const Z = "2147483000";
  const mobileMQ = window.matchMedia("(max-width: 600px)");

  // ページ移動しても開閉状態・吹き出しの表示済みを保つ（同じタブの間だけ）
  const store = {
    get(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { v == null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch (e) {} },
  };
  // v15：担当者に問い合わせ中か（期限のミリ秒）。タブを閉じても残す（EC サイト側の localStorage。会話の内容は置かない）
  const waiting = {
    get() { try { return Number(localStorage.getItem("ais-waiting")) > Date.now(); } catch (e) { return false; } },
    set(until) { try { until ? localStorage.setItem("ais-waiting", String(until)) : localStorage.removeItem("ais-waiting"); } catch (e) {} },
  };
  const css = (el, styles) => { Object.assign(el.style, styles); return el; };
  const el = (tag, styles, attrs) => {
    const e = css(document.createElement(tag), styles || {});
    for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
    return e;
  };
  const side = v => (LEFT ? { left: v, right: "auto" } : { right: v, left: "auto" });

  let open = false, frame = null, panel = null, unread = 0;
  let savedOverflow = null;

  // ---------- 起動ボタン ----------
  const launcher = el("button", {
    position: "fixed", zIndex: Z, border: "0", padding: "0", margin: "0", cursor: "pointer",
    borderRadius: "50%", background: PRIMARY, boxShadow: "0 6px 20px rgba(37, 99, 235, .45)",
    display: "grid", placeItems: "center", transition: "transform .15s", boxSizing: "border-box",
  }, { type: "button", "aria-label": "AI チャットで質問する", "aria-expanded": "false", "aria-controls": "ais-panel" });
  const icon = el("img", {
    width: "72%", height: "72%", borderRadius: "50%", background: "#fff", objectFit: "contain", display: "block",
  }, { src: BASE + "/img/avatar-deer.png", alt: "" });
  const closeIcon = el("span", { display: "none", color: "#fff", fontSize: "26px", lineHeight: "1", fontFamily: "sans-serif" });
  closeIcon.textContent = "✕";
  const badge = el("span", {
    position: "absolute", top: "-2px", right: "-2px", minWidth: "20px", height: "20px", borderRadius: "10px",
    padding: "0 6px", background: "#ef4444", color: "#fff", font: "700 12px/20px sans-serif",
    border: "2px solid #fff", boxSizing: "content-box", display: "none",
  }, { "aria-hidden": "true" });
  launcher.append(icon, closeIcon, badge);
  launcher.addEventListener("mouseenter", () => { launcher.style.transform = "scale(1.06)"; });
  launcher.addEventListener("mouseleave", () => { launcher.style.transform = ""; });
  launcher.addEventListener("click", () => setOpen(!open));

  // ---------- 吹き出し ----------
  // チャットを閉じているページでは毎回表示する。✕ で閉じたときだけ、以後（このタブでは）表示しない。
  // チャットを開いたときは、そのページでだけ隠す（次のページでパネルが閉じていればまた出る）。
  let teaser = null;
  if (TEASER && !store.get("ais-seen")) {
    teaser = el("div", {
      position: "fixed", zIndex: Z, background: "#fff", color: "#1f2937", maxWidth: "240px",
      borderRadius: LEFT ? "14px 14px 14px 4px" : "14px 14px 4px 14px", padding: "10px 14px",
      font: "13px/1.6 -apple-system, 'Hiragino Sans', 'Yu Gothic UI', Meiryo, sans-serif",
      boxShadow: "0 6px 24px rgba(0,0,0,.15)", cursor: "pointer", display: "none", boxSizing: "border-box",
    }, { role: "status" });
    teaser.textContent = TEASER;
    const tClose = el("button", {
      position: "absolute", top: "-8px", [LEFT ? "right" : "left"]: "-8px", width: "20px", height: "20px",
      borderRadius: "50%", border: "0", background: "#6b7280", color: "#fff", font: "11px/20px sans-serif",
      padding: "0", cursor: "pointer",
    }, { type: "button", "aria-label": "閉じる" });
    tClose.textContent = "✕";
    tClose.addEventListener("click", e => { e.stopPropagation(); hideTeaser(true); });
    teaser.appendChild(tClose);
    teaser.addEventListener("click", () => setOpen(true));
  }
  function hideTeaser(forever) {
    if (teaser) { teaser.remove(); teaser = null; }
    if (forever) store.set("ais-seen", "1");
    renderBadge();
  }

  // ---------- パネル（iframe は初めて開くときに作る：開かない訪問者には負荷をかけない） ----------
  function ensurePanel() {
    if (panel) return;
    panel = el("div", {
      position: "fixed", zIndex: Z, background: "#fff", overflow: "hidden", display: "none",
      boxShadow: "0 12px 48px rgba(0, 0, 0, .22)", opacity: "0", transform: "translateY(16px) scale(.98)",
      transition: "opacity .18s, transform .18s", boxSizing: "border-box",
    }, { id: "ais-panel", role: "dialog", "aria-label": "チャットサポート" });
    frame = el("iframe", { width: "100%", height: "100%", border: "0", display: "block", colorScheme: "normal" },
      { src: BASE + "/?embed=1", title: "チャットサポート" });
    panel.appendChild(frame);
    document.body.appendChild(panel);
    layout();
  }

  // ---------- 配置（PC：右下の小窓 / スマートフォン：全画面） ----------
  function layout() {
    const mobile = mobileMQ.matches;
    const size = mobile ? "58px" : "64px";
    css(launcher, { width: size, height: size, bottom: mobile ? "16px" : "24px", ...side(mobile ? "16px" : "24px"),
                    display: mobile && open ? "none" : "grid" });
    if (teaser) css(teaser, { bottom: mobile ? "24px" : "34px", ...side(mobile ? "84px" : "100px"),
                              maxWidth: mobile ? "200px" : "240px" });
    if (panel) {
      if (mobile) {
        css(panel, { top: "0", bottom: "auto", left: "0", right: "auto", width: "100%", height: "100%",
                     maxHeight: "none", borderRadius: "0" });
        fitViewport();
      } else {
        css(panel, { top: "auto", bottom: "100px", ...side("24px"), width: "380px", height: "600px",
                     maxHeight: "calc(100vh - 124px)", borderRadius: "16px" });
      }
    }
    // スマートフォンで開いている間は、後ろの EC ページがスクロールしないようにする
    const lock = mobile && open;
    if (lock && savedOverflow === null) {
      savedOverflow = document.documentElement.style.overflow;
      document.documentElement.style.overflow = "hidden";
    } else if (!lock && savedOverflow !== null) {
      document.documentElement.style.overflow = savedOverflow;
      savedOverflow = null;
    }
  }
  // iOS ではキーボードが出ても固定要素が縮まないので、見えている範囲（visualViewport）に合わせる
  function fitViewport() {
    const vv = window.visualViewport;
    if (!panel || !vv || !mobileMQ.matches || !open) return;
    css(panel, { top: vv.offsetTop + "px", height: vv.height + "px" });
  }

  function renderBadge() {
    // 一度もチャットを開いていない間は、吹き出しと一緒に「1」（ようこそメッセージ）を出す
    const n = unread || (teaser && !store.get("ais-opened") ? 1 : 0);
    badge.textContent = n > 9 ? "9+" : String(n);
    badge.style.display = n && !open ? "block" : "none";
  }

  function setOpen(v) {
    if (v === open) return;
    open = v;
    store.set("ais-open", open ? "1" : null);
    launcher.setAttribute("aria-expanded", String(open));
    launcher.setAttribute("aria-label", open ? "AI チャットを閉じる" : "AI チャットで質問する");
    icon.style.display = open ? "none" : "block";
    closeIcon.style.display = open ? "block" : "none";
    if (open) {
      hideTeaser(false);
      store.set("ais-opened", "1");
      unread = 0;
      ensurePanel();
      panel.style.display = "block";
      requestAnimationFrame(() => requestAnimationFrame(() => css(panel, { opacity: "1", transform: "none" })));
      frame.focus();
      if (frame.contentWindow) frame.contentWindow.postMessage({ type: "ais:open" }, BASE);
    } else if (panel) {
      const hadFocus = document.activeElement === frame;
      css(panel, { opacity: "0", transform: "translateY(16px) scale(.98)" });
      setTimeout(() => { if (!open) panel.style.display = "none"; }, 180);
      if (hadFocus) launcher.focus();
    }
    renderBadge();
    layout();
  }

  // ---------- iframe からの連絡（チャットのドメインからのものだけ受け付ける） ----------
  window.addEventListener("message", e => {
    if (!frame || e.source !== frame.contentWindow || e.origin !== BASE) return;
    const type = e.data && e.data.type;
    if (type === "ais:close") setOpen(false);
    else if (type === "ais:bot" && !open) { unread++; renderBadge(); }
    else if (type === "ais:waiting") waiting.set(Number(e.data.until) || 0);   // v15
    else if (type === "ais:done") waiting.set(0);
    else if (type === "ais:member-request") sendMemberToken();   // v19
  });

  // ---------- v19：会員トークン ----------
  // チャット画面が会話を作る・開き直すたびに求めてくる。EC サイトのトークン発行 URL（同じドメインなので
  // ログインの Cookie が付く）から受け取り、チャットのドメインだけに渡す。トークンは 1 回しか使えない。
  async function sendMemberToken() {
    let token = null;
    if (MEMBER_TOKEN_URL) {
      try {
        const res = await fetch(MEMBER_TOKEN_URL, {
          method: "POST", credentials: "same-origin", cache: "no-store",
          headers: { "X-Requested-With": "XMLHttpRequest" },
        });
        const data = res.ok ? await res.json() : null;
        if (data && data.member && typeof data.token === "string") token = data.token;
      } catch (e) { /* 取れなければゲストとして扱う */ }
    }
    if (frame && frame.contentWindow) {
      frame.contentWindow.postMessage({ type: "ais:member", supported: !!MEMBER_TOKEN_URL, token }, BASE);
    }
  }
  document.addEventListener("keydown", e => { if (e.key === "Escape" && open) setOpen(false); });
  // bug B12：iOS 13 以前の Safari は MediaQueryList.addEventListener が無い（あると例外でウィジェット全体が止まる）
  if (mobileMQ.addEventListener) mobileMQ.addEventListener("change", layout);
  else if (mobileMQ.addListener) mobileMQ.addListener(layout);
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", fitViewport);
    window.visualViewport.addEventListener("scroll", fitViewport);
  }

  // ---------- 起動 ----------
  function mount() {
    document.body.appendChild(launcher);
    if (teaser) {
      document.body.appendChild(teaser);
      setTimeout(() => { if (teaser && !open) { teaser.style.display = "block"; renderBadge(); } }, 1500);
    }
    layout();
    if (store.get("ais-open")) setOpen(true);     // 別のページで開いていた → 開いたまま
    // v15：担当者に問い合わせ中なら、閉じたままチャット画面を読み込んでおく。担当者の回答が届いていれば
    // チャット画面が ais:bot を送り、ボタンに未読の数を出す
    else if (waiting.get()) ensurePanel();
  }
  if (document.body) mount();
  else document.addEventListener("DOMContentLoaded", mount);
})();
