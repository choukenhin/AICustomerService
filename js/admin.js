// ============================================================
// 管理画面：リアルタイム監視（会話・メッセージ分析・処理フロー）／チケット／注文／ナレッジベース／AI モデル設定
// ============================================================

(function () {
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // 返信 HTML はサーバーが生成するが、多層防御として管理画面でも表示前にサニタイズする（improvements #1）。
  // 許可したタグ・属性だけを残し、スクリプトや on* ハンドラ等は除去する。
  const ALLOWED_TAGS = new Set(["DIV", "SPAN", "B", "I", "STRONG", "EM", "BR", "UL", "OL", "LI", "P", "A"]);
  const ALLOWED_ATTR = { "class": true, "href": true, "target": true, "rel": true };
  function sanitizeHtml(html) {
    const tpl = document.createElement("template");
    tpl.innerHTML = String(html ?? "");
    const walk = node => {
      for (const el of [...node.children]) {
        if (!ALLOWED_TAGS.has(el.tagName)) { el.replaceWith(...el.childNodes); continue; }
        for (const attr of [...el.attributes]) {
          const name = attr.name.toLowerCase();
          if (!ALLOWED_ATTR[name]) { el.removeAttribute(attr.name); continue; }
          if (name === "href" && !/^https?:\/\//i.test(attr.value.trim())) el.removeAttribute(attr.name);
        }
        walk(el);
      }
    };
    walk(tpl.content);
    return tpl.innerHTML;
  }
  const fmt = ts => new Date(ts * 1000).toLocaleString("ja-JP");
  const fmtTime = ts => new Date(ts * 1000).toLocaleTimeString("ja-JP");

  async function api(method, path, body) {
    let res;
    try {
      res = await fetch(path, { method, headers: body ? { "content-type": "application/json" } : undefined, body: body ? JSON.stringify(body) : undefined });
    } catch (e) { throw new Error("バックエンドに接続できません。start.bat が起動しているか確認してください"); }
    if (res.status === 401) {   // ログインの有効期限切れ → ログイン画面へ
      location.href = "/admin/login";
      throw new Error("ログインが必要です");
    }
    let data = null;
    try { data = await res.json(); } catch (e) {}
    if (!res.ok) throw new Error((data && typeof data.detail === "string") ? data.detail : `HTTP ${res.status}`);
    return data;
  }

  $("#logout").onclick = async () => {
    try { await fetch("/api/admin/logout", { method: "POST" }); } catch (e) {}
    location.href = "/admin/login";
  };

  // ---------- タブ ----------
  let activeTab = "monitor";
  let draftBusy = false, draftUsed = false;     // v16：AI の下書きを作成中か・今の回答欄が下書きを使っているか
  document.querySelectorAll(".tab").forEach(t => t.onclick = () => showTab(t.dataset.tab));
  function showTab(name) {
    activeTab = name;
    document.querySelectorAll(".tab").forEach(x => x.classList.toggle("active", x.dataset.tab === name));
    for (const n of ["monitor", "tickets", "orders", "knowledge", "settings", "notify", "rakuten", "amazon"]) $("#tab-" + n).hidden = n !== name;
    if (name === "monitor") refreshMonitor();
    if (name === "tickets") loadTickets();
    if (name === "orders") loadOrders();
    if (name === "knowledge") loadKnowledge();
    if (name === "settings") loadSettings();
    if (name === "notify") loadNotify();
    if (name === "rakuten") rakutenTab.load();
    if (name === "amazon") amazonTab.load();
    if (isMobile()) {
      const t = document.querySelector(".tab.active");
      if (t) t.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }
  $("#llm-chip").onclick = () => showTab("settings");

  // ---------- スマートフォン（860px 以下）：一覧 → 会話ログ → 分析シート ----------
  // PC では body のクラスを付けても CSS が効かないため、レイアウト・動作は従来どおり。
  // 画面の切り替えは履歴に積み、Android の戻るボタン・iOS のスワイプでも戻れるようにする（d = 積んだ深さ）。
  const mobileMQ = window.matchMedia("(max-width: 860px)");
  const isMobile = () => mobileMQ.matches;
  const inDetail = () => document.body.classList.contains("m-detail");
  let listScroll = 0;

  function applyMobileView(view) {           // "list" | "detail" | "sheet"
    const body = document.body;
    if (view === "list" && inDetail()) {
      body.classList.remove("m-detail");
      $("#session-list").scrollTop = listScroll;      // 非表示にすると位置が失われるので戻す
    } else if (view !== "list" && !inDetail()) {
      listScroll = $("#session-list").scrollTop;
      body.classList.add("m-detail");
    }
    body.classList.toggle("m-sheet", view === "sheet");
  }
  function pushView(view, d) {
    applyMobileView(view);
    history.pushState({ adminView: view, d }, "");
  }
  function backTo(depth) {                   // depth：戻った先の深さ（0 = 一覧, 1 = 会話ログ）
    const cur = (history.state && history.state.d) || 0;
    if (cur > depth) history.go(depth - cur);
    else applyMobileView(depth ? "detail" : "list");
  }
  window.addEventListener("popstate", e => applyMobileView((e.state && e.state.adminView) || "list"));
  const onMQ = () => { if (!isMobile()) document.body.classList.remove("m-sheet"); };
  if (mobileMQ.addEventListener) mobileMQ.addEventListener("change", onMQ); else mobileMQ.addListener(onMQ);   // 古い Safari（bug B12 と同じ）

  // 会話を開く。スマートフォンでは会話ログ画面へ切り替え、最新メッセージまでスクロール
  async function openSessionView(id) {
    await openSession(id);
    if (!isMobile()) return;
    if (!inDetail()) pushView("detail", 1);
    const box = $("#d-messages");
    box.scrollTop = box.scrollHeight;
  }
  function openSheet() {
    if (isMobile() && !document.body.classList.contains("m-sheet")) pushView("sheet", 2);
  }
  $("#d-back").onclick = () => backTo(0);
  $("#a-close").onclick = () => backTo(1);
  $("#sheet-backdrop").onclick = () => backTo(1);
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && document.body.classList.contains("m-sheet")) backTo(1);
  });

  // ============================================================
  // リアルタイム監視
  // ============================================================
  let currentId = null;      // 表示中の会話
  let selectedMsgId = null;  // 分析中のお客様メッセージ
  let sessionCache = null;   // 表示中の会話の詳細
  let userPicked = false;    // 手動でメッセージを選んだら、最新メッセージへの自動切り替えを止める

  const SOURCE = { rule: "ルールエンジン", faq: "ナレッジベース", llm: "AI モデル" };
  const HANDOVER = "有人対応へ転送";

  // ---------- 分類（docs/classification-requirements.md） ----------
  const RISK_CATS = new Set(["返品・不良", "健康・安全"]);
  let categories = [];          // [{name, desc}]（サーバー定義・表示順）
  const catBadge = c => c ? `<span class="badge cat ${RISK_CATS.has(c) ? "risk" : ""}">${esc(c)}</span>` : "";

  async function loadCategories() {
    try { categories = (await api("GET", "/api/admin/categories")).items || []; }
    catch (e) { console.error("分類一覧の取得に失敗しました（会話一覧の応答から再取得します）:", e); }
    renderCategoryOptions({});
  }

  // 要件 F-1：選択肢ごとに「その分類を含む会話数」を表示。選択状態は保つ（F-6）
  function renderCategoryOptions(counts) {
    const sel = $("#cat-filter");
    if (!categories.length) return;
    // 操作中（選択肢を開いている間）は書き換えない。ただし選択肢がまだ無いときは必ず描画する
    if (document.activeElement === sel && sel.options.length > 1) return;
    const cur = sel.value;
    sel.innerHTML = `<option value="">すべての分類</option>` + categories.map(c =>
      `<option value="${esc(c.name)}" title="${esc(c.desc)}">${esc(c.name)}（${counts[c.name] || 0}）</option>`).join("");
    sel.value = cur;
    sel.classList.toggle("on", !!sel.value);
  }

  // v5 #9：集計は全メッセージを数えるため重い。一覧（3 秒ごと）とは別 API にし、30 秒ごとに取得する。
  // 削除・チケット更新など、数が変わる操作の直後はすぐに取り直す。
  const STATS_INTERVAL = 30000;
  let gapStats = null;
  // v11：改善候補の絞り込みの横の数。選んでいる種別の数を出す（以前は常に合計で、👎 を選ぶと合計 2・一覧 0 に見えた）
  function renderGapBadge() {
    const b = $("#gap-open-n"), st = gapStats;
    if (!st || !st.gaps_open && !st.feedback_bad) { b.hidden = true; return; }
    const f = $("#gap-filter").value;
    const text = {
      bad_open: `👎 未対応 ${st.feedback_bad_open}`,
      bad: `👎 ${st.feedback_bad}`,
      unanswered_open: `答えられず 未対応 ${st.unanswered_open}`,
    }[f] || `未対応 ${st.gaps_open}`;
    b.hidden = false;
    b.textContent = text;
    b.title = `未対応の改善候補 ${st.gaps_open} 件：👎 ${st.feedback_bad_open} 件・答えられなかった質問 ${st.unanswered_open} 件`
      + `（両方に当たる回答は合計では 1 件と数える）。👎 の総数（対応済みを含む）${st.feedback_bad} 件`;
  }
  let catCounts = {};
  let statsAt = 0;
  async function loadStats() {
    let data;
    try { data = await api("GET", "/api/admin/stats"); } catch (e) { console.error("集計の取得に失敗しました:", e); return; }
    statsAt = Date.now();
    catCounts = data.category_counts || {};
    renderCategoryOptions(catCounts);
    const st = data.stats;
    $("#st-sessions").textContent = st.sessions;
    $("#st-questions").textContent = st.questions;
    $("#st-rate").textContent = st.solve_rate == null ? "-" : st.solve_rate + "%";
    $("#st-sat").textContent = st.satisfaction == null ? "-" : `${st.satisfaction}%（${st.feedback_count}件）`;
    gapStats = st;
    renderGapBadge();
    $("#st-llm").textContent = st.llm;
    $("#st-handover").textContent = st.handover;
    $("#st-tickets").textContent = st.open_tickets;
    $("#tab-ticket-n").hidden = !st.open_tickets;
    $("#tab-ticket-n").textContent = st.open_tickets;
  }

  async function loadSessions() {
    const q = $("#search").value.trim();
    const cat = $("#cat-filter").value;
    const gapF = $("#gap-filter").value;
    let data;
    try { data = await api("GET", "/api/admin/sessions?q=" + encodeURIComponent(q) + "&category=" + encodeURIComponent(cat) + "&feedback=" + encodeURIComponent(gapF)); }
    catch (e) { $("#session-list").innerHTML = `<li class="muted">${esc(e.message)}</li>`; return null; }
    if (Array.isArray(data.categories) && data.categories.length) categories = data.categories;
    renderCategoryOptions(catCounts);

    const now = Date.now() / 1000;
    $("#session-list").innerHTML = data.items.length ? data.items.map(s => `
      <li data-id="${esc(s.id)}" class="${s.id === currentId ? "active" : ""}">
        <div class="t">${now - s.updated_at < 60 ? '<i class="dot live"></i>' : ""}${esc(s.title || "（タイトルなし）")}</div>
        <div class="m muted">
          ${fmt(s.updated_at)}
          ${catBadge(s.category)}
          ${s.member_id ? `<span class="badge green" title="EC サイトにログイン中の会員（${esc(s.member_id)}）">会員</span>` : ""}
          <span class="badge">${s.message_count} 件</span>
          ${s.llm_count ? `<span class="badge blue">AI ${s.llm_count}</span>` : ""}
          ${s.fb_bad ? `<span class="badge red" title="お客様が「役に立たなかった」と評価した回答の数">👎 ${s.fb_bad}</span>` : ""}
          ${s.gaps_open ? `<span class="badge orange" title="未対応の改善候補（👎・答えられなかった質問）の数">要改善 ${s.gaps_open}</span>` : ""}
          ${s.status === HANDOVER ? `<span class="badge orange">${HANDOVER}</span>` : ""}
        </div>
      </li>`).join("") : `<li class="muted">${q || cat || gapF ? "一致する会話はありません" : "まだ会話がありません。右上の「▶ 自動デモ」または「お客様画面を開く」からお試しください"}</li>`;

    document.querySelectorAll("#session-list li[data-id]").forEach(li => li.onclick = () => {
      $("#follow").checked = false;
      userPicked = false;
      openSessionView(li.dataset.id);
    });
    return data.items;
  }

  // v11：改善候補（👎・答えられなかった）の表示と対応状況
  const REVIEW_ACTION = { faq_add: "FAQ を追加", faq_override: "回答を上書き", faq_edit: "FAQ を修正", faq_hide: "FAQ を非表示", manual: "" };
  function gapMark(m) {
    const gap = m.gap || [];
    const fb = m.meta ? m.meta.feedback : null;
    if (!gap.length) return fb === 1 ? ` · <span class="badge">👍 役に立った</span>` : "";
    const tags = (gap.includes("bad") ? `<span class="badge red">👎 役に立たなかった</span> ` : "")
      + (gap.includes("unanswered") ? `<span class="badge orange">答えられなかった</span> ` : "");
    const rv = m.meta && m.meta.review;
    if (rv) {
      const what = rv.status === "resolved" ? "対応済み" + (REVIEW_ACTION[rv.action] ? `（${REVIEW_ACTION[rv.action]}）` : "") : "対応不要";
      return ` · <span class="gap-done">${tags}→ ${what}</span> <button class="gap-act" type="button" data-act="open" data-mid="${m.id}">未対応に戻す</button>`;
    }
    return ` · ${tags}<button class="fb-fix" type="button" data-mid="${m.id}">FAQ を登録・修正</button> `
      + `<button class="gap-act" type="button" data-act="ignored" data-mid="${m.id}" title="FAQ で対応する必要がない（いたずら・業務外の質問など）">対応不要</button>`;
  }

  async function openSession(id, keepSelection, focusMid) {
    if (id !== currentId) {
      selectedMsgId = null; userPicked = false;
      $("#d-reply-text").value = "";            // v15：別の会話に回答の下書きを送らないように
      $("#d-reply-note").textContent = "";
      draftUsed = false;
    }
    currentId = id;
    document.querySelectorAll("#session-list li").forEach(li => li.classList.toggle("active", li.dataset.id === id));
    let data;
    try { data = await api("GET", "/api/admin/sessions/" + encodeURIComponent(id)); }
    catch (e) { return; }
    sessionCache = data;
    const s = data.session;
    $("#detail-empty").hidden = true;
    $("#detail").hidden = false;
    $("#d-title").textContent = s.title || "（タイトルなし）";
    $("#d-meta").textContent = `会話 ${s.id} · 開始 ${fmt(s.created_at)} · ${s.status}` + (s.category ? ` · 分類：${s.category}` : "")
      + (s.member_id ? ` · 会員：${s.member_label || ""}（${s.member_id}）` : " · ゲスト");   // v19

    const box = $("#d-messages");
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    const filterCat = $("#cat-filter").value;
    box.innerHTML = data.messages.map(m => {
      const isBot = m.role === "bot", isAgent = m.role === "agent";
      // bot・担当者の回答はサニタイズ、お客様はテキスト表示
      const body = isBot || isAgent ? sanitizeHtml(m.content) : esc(m.content);
      const mcat = !isBot && !isAgent && m.meta ? m.meta.category : null;
      // v10/v11：お客様の評価・改善候補。未対応なら「FAQ を登録・修正」「対応不要」ボタンを付ける
      const fbMark = isBot ? gapMark(m) : "";
      const gapOpen = isBot && (m.gap || []).length && !(m.meta && m.meta.review);
      // v15：お問い合わせフォームを出した回答
      const form = isBot && m.meta && m.meta.form;
      const formMark = form ? ` · <span class="badge ${form.status === "sent" ? "" : "orange"}">フォーム${form.status === "sent" ? "送信済み" : "表示（未送信）"}</span>` : "";
      const meta = isAgent ? "担当者の回答" + (m.meta && m.meta.draft ? " · AI の下書きを使用" : "")
        : isBot
        ? `回答元：${SOURCE[m.source] || "-"}${m.meta && m.meta.solved ? " · 解決" : ""}${formMark}${fbMark}`
        : [catBadge(mcat), m.intent && esc(m.intent), m.sentiment && m.sentiment !== "中立" && `<span class="senti">${esc(m.sentiment)}</span>`].filter(Boolean).join(" · ");
      // 要件 F-4：絞り込み中は、その分類のメッセージを強調表示
      const hit = (filterCat && mcat === filterCat ? "cat-hit" : "") + (gapOpen ? " fb-bad" : "")
        + (m.id === focusMid ? " flash" : "");
      const cls = isAgent ? "agent" : isBot ? "bot" : "user clickable";
      return `<div class="msg ${cls} ${hit} ${m.id === selectedMsgId ? "selected" : ""}" data-mid="${m.id}">
        <div class="avatar">${isAgent ? "担当" : isBot ? "AI" : "客"}</div>
        <div class="bubble-wrap">
          <div class="bubble">${body}</div>
          <div class="meta-line">${fmtTime(m.created_at)}${meta ? " · " + meta : ""}</div>
        </div>
      </div>`;
    }).join("");
    if (atBottom || !keepSelection) box.scrollTop = box.scrollHeight;
    const focusEl = focusMid && box.querySelector(`.msg[data-mid="${focusMid}"]`);
    if (focusEl) focusEl.scrollIntoView({ block: "center" });

    box.querySelectorAll(".msg.user").forEach(el => el.onclick = () => {
      userPicked = true;
      selectMessage(Number(el.dataset.mid));
      // 分析を隠しているときにメッセージを選んだら、分析パネルを再表示する（PC）
      if (document.body.classList.contains("wide-detail") && innerWidth > 860) $("#d-wide").click();
      openSheet();
    });
    box.querySelectorAll(".fb-fix").forEach(b => b.onclick = ev => {
      ev.stopPropagation();
      openFaqFromMessage(Number(b.dataset.mid)).catch(e => alert(e.message));
    });
    box.querySelectorAll(".gap-act").forEach(b => b.onclick = async ev => {
      ev.stopPropagation();
      b.disabled = true;
      try { await setReview([Number(b.dataset.mid)], b.dataset.act); } catch (e) { alert(e.message); }
      await openSession(currentId, true);
      loadStats();
    });

    // 既定では最新のお客様メッセージを分析表示
    const users = data.messages.filter(m => m.role === "user");
    if (!userPicked && users.length) selectedMsgId = users[users.length - 1].id;
    selectMessage(selectedMsgId);
    renderSessionTickets(data.tickets);
    // v15：お問い合わせフォームが送信された会話だけ、担当者として回答できる
    const canReply = (data.tickets || []).some(t => t.body != null);
    if ($("#d-reply").hidden === canReply) $("#d-reply-note").textContent = "";
    $("#d-reply").hidden = !canReply;
    // v16：AI の下書き（AI 未接続なら押せない）
    if (!draftBusy) {
      $("#d-reply-draft").disabled = !data.llm_enabled;
      $("#d-reply-draft").title = data.llm_enabled
        ? "会話とお問い合わせの内容から、AI が回答の下書きを作ります（送信はしません。AI モデルを 1 回呼び出します）"
        : "AI モデルが未接続です（「AI モデル設定」で接続してください）";
    }
  }

  // v16：AI で回答の下書きを作る。下書きは回答欄に入れるだけで、送信は担当者が確認してから行う
  $("#d-reply-text").addEventListener("input", () => { if (!$("#d-reply-text").value.trim()) draftUsed = false; });
  $("#d-reply-draft").onclick = async () => {
    if (!currentId || draftBusy) return;
    const ta = $("#d-reply-text");
    if (ta.value.trim() && !confirm("入力中の回答を AI の下書きで置き換えますか？")) return;
    const sid = currentId, btn = $("#d-reply-draft");
    draftBusy = true;
    btn.disabled = true;
    btn.textContent = "作成中…";
    try {
      const r = await api("POST", `/api/admin/sessions/${encodeURIComponent(sid)}/draft`);
      if (sid !== currentId) return;              // 作成中に別の会話を開いた
      ta.value = r.draft;
      draftUsed = true;
      $("#d-reply-note").textContent = "AI の下書きです。内容を確認・修正してから送信してください。"
        + (r.needs_check ? "【要確認】の箇所は必ず確認して書き換えてください。" : "");
      ta.focus();
    } catch (e) { alert(e.message); }
    finally {
      draftBusy = false;
      btn.disabled = false;
      btn.textContent = "AI で下書き";
    }
  };

  // v15：担当者として回答する
  const MAIL_NOTE = {
    queued: "お客様に「回答が届きました」のお知らせメールを送ります。",
    throttled: "少し前にお知らせメールを送ったため、今回は送りません。",
    no_email: "メールアドレスの登録が無いため、お客様がチャットを開いたときに表示されます。",
    not_configured: "メール送信が未設定のため、お知らせメールは送りません（チャットには表示されます）。",
    error: "お知らせメールを登録できませんでした（チャットには表示されます）。",
  };
  const replyDraft = () => !!$("#d-reply-text").value.trim() || document.activeElement === $("#d-reply-text");
  $("#d-reply-send").onclick = async () => {
    const text = $("#d-reply-text").value.trim();
    if (!currentId || !text) return;
    // v16：AI の下書きの【要確認】が残っていたら知らせる（送信は止めない）
    if (text.includes("【要確認") && !confirm("【要確認】の箇所が残っています。このまま送信しますか？")) return;
    if (!confirm("この内容をお客様のチャット画面に送信しますか？送信後は取り消せません。")) return;
    const btn = $("#d-reply-send");
    btn.disabled = true;
    try {
      const r = await api("POST", `/api/admin/sessions/${encodeURIComponent(currentId)}/reply`,
                          { text, draft_used: draftUsed });
      $("#d-reply-text").value = "";
      draftUsed = false;
      $("#d-reply-note").textContent = "送信しました。" + (MAIL_NOTE[r.mail] || "");
      await openSession(currentId, true);
      loadStats();
    } catch (e) { alert(e.message); }
    finally { btn.disabled = false; }
  };

  function selectMessage(mid) {
    selectedMsgId = mid;
    document.querySelectorAll("#d-messages .msg").forEach(el => el.classList.toggle("selected", Number(el.dataset.mid) === mid));
    const msgs = sessionCache ? sessionCache.messages : [];
    const i = msgs.findIndex(m => m.id === mid);
    const m = msgs[i];
    if (!m) { $("#a-empty").hidden = false; $("#a-body").hidden = true; $("#a-trace").innerHTML = `<li class="muted">—</li>`; return; }
    const reply = msgs[i + 1] && msgs[i + 1].role === "bot" ? msgs[i + 1] : null;
    const meta = m.meta || {};
    $("#a-empty").hidden = true;
    $("#a-body").hidden = false;
    $("#a-text").textContent = "「" + m.content + "」";
    $("#a-category").innerHTML = catBadge(meta.category) || "-";
    $("#a-handling").textContent = meta.handling || "-";
    $("#a-intent").textContent = m.intent || "-";
    const conf = typeof meta.confidence === "number" ? meta.confidence : null;
    $("#a-conf").textContent = conf == null ? "-" : Math.round(conf * 100) + "%";
    $("#a-conf-bar").style.width = conf == null ? "0" : conf * 100 + "%";
    $("#a-hit").textContent = (meta.hit || []).join("、") || "-";
    const score = meta.sentimentScore || 0;
    $("#a-senti").textContent = (m.sentiment || "-") + ((meta.sentimentHits || []).length ? `（${meta.sentimentHits.join("、")}）` : "");
    $("#a-senti").className = "pill " + (score < -0.5 ? "red" : score < 0 ? "orange" : "green");
    $("#a-slots").textContent = meta.pending ? `${meta.pending.intent}：「${meta.pending.need}」待ち ${JSON.stringify(meta.pending.slots)}` : "なし";
    $("#a-source").textContent = reply ? (SOURCE[reply.source] || "-") + (reply.meta && reply.meta.solved ? " · 解決" : "") : "-";
    $("#a-trace").innerHTML = (meta.trace || []).map(t => `<li><b>${esc(t.step)}</b><span>${esc(t.detail)}</span></li>`).join("") || `<li class="muted">記録なし</li>`;
  }

  // v15：チケットはお問い合わせフォームの送信で作られる（body = ご相談内容。null は v14 以前のフォームを使わない記録）
  const ticketBody = t => t.body != null ? esc(t.body) : `<span class="muted">（旧形式：フォーム未使用）</span>`;
  const ticketMail = t => t.body == null ? "" : t.has_email ? "メール通知あり" : "メールアドレスなし";
  function renderSessionTickets(list) {
    $("#a-tickets").innerHTML = list && list.length
      ? list.map(t => `<li><div><b>${esc(t.id)}</b> · ${esc(t.reason)} <span class="badge ${t.status === "完了" ? "" : "orange"}">${esc(t.status)}</span></div>
          <div class="ticket-body">${ticketBody(t)}</div>
          <div class="muted">${t.detail ? "きっかけの質問：" + esc(t.detail) + " · " : ""}${ticketMail(t)}${t.replies ? ` · 回答 ${t.replies} 件` : ""}</div></li>`).join("")
      : `<li class="muted">チケットはありません</li>`;
  }

  // 「回答欄を広げる」：分析パネルを畳んで会話ログと回答の入力欄を広く表示する（PC のみ。状態はブラウザに保存）
  const WIDE_KEY = "admin.wideDetail";
  const setWide = (on) => {
    document.body.classList.toggle("wide-detail", on);
    const b = $("#d-wide");
    b.classList.toggle("on", on);
    b.textContent = on ? "元の表示に戻す" : "回答欄を広げる";
    b.title = on ? "右にメッセージ分析を表示します" : "右のメッセージ分析を閉じて、会話ログと回答の入力欄を広く表示します";
    try { localStorage.setItem(WIDE_KEY, on ? "1" : "0"); } catch (e) { /* 保存できなくても表示は切り替える */ }
  };
  let wideSaved = false;
  try { wideSaved = localStorage.getItem(WIDE_KEY) === "1"; } catch (e) { /* 既定は表示 */ }
  setWide(wideSaved);
  $("#d-wide").onclick = () => setWide(!document.body.classList.contains("wide-detail"));

  $("#d-delete").onclick = async () => {
    if (!currentId || !confirm("この会話のすべての記録（チケットを含む）を削除しますか？削除すると元に戻せません。")) return;
    try { await api("DELETE", "/api/admin/sessions/" + encodeURIComponent(currentId)); } catch (e) { alert(e.message); return; }
    currentId = null; sessionCache = null;
    $("#detail").hidden = true;
    $("#detail-empty").hidden = false;
    selectMessage(null);
    renderSessionTickets([]);
    backTo(0);
    loadSessions();
    loadStats();
  };

  async function refreshMonitor() {
    if (Date.now() - statsAt >= STATS_INTERVAL) loadStats();
    const items = await loadSessions();
    if (!items) return;
    // スマートフォンで会話ログを見ている間は、新しい会話へ勝手に切り替えない
    // v15：担当者の回答を入力中は、新しい会話へ切り替えない
    if ($("#follow").checked && items.length && items[0].id !== currentId && !(isMobile() && inDetail()) && !replyDraft()) {
      await openSession(items[0].id);
    } else if (currentId) {
      await openSession(currentId, true);
    }
  }

  let searchTimer;
  $("#search").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadSessions, 300); };
  $("#cat-filter").onchange = () => {
    $("#cat-filter").blur();
    $("#cat-filter").classList.toggle("on", !!$("#cat-filter").value);
    refreshMonitor();
  };
  $("#follow").onchange = () => { if ($("#follow").checked) { userPicked = false; refreshMonitor(); } };
  $("#gap-filter").onchange = () => {
    $("#gap-filter").blur();
    $("#gap-filter").classList.toggle("on", !!$("#gap-filter").value);
    renderGapBadge();
    refreshMonitor();
  };

  // v11：改善候補の対応状況を変える（resolved / ignored / open）
  const setReview = (ids, status) => api("POST", "/api/admin/messages/review", { ids, status });

  // v10：👎 と評価された回答から FAQ を登録・修正する。
  // 一致した FAQ があればそれを（公式なら回答を上書き、手動登録なら編集）、無ければ質問を入れた新規追加を開く。
  const htmlToText = html => {
    const tpl = document.createElement("template");
    tpl.innerHTML = sanitizeHtml(String(html ?? "").replace(/<br\s*\/?>/gi, "\n"));
    return tpl.content.textContent.trim();
  };
  async function openFaqFromMessage(botMid) {
    const msgs = sessionCache ? sessionCache.messages : [];
    const i = msgs.findIndex(m => m.id === botMid);
    const bot = msgs[i];
    const user = i > 0 && msgs[i - 1].role === "user" ? msgs[i - 1] : null;
    if (!bot || !user) throw new Error("対象のメッセージが見つかりません");
    if (!kbData) await loadKnowledge();
    if (!kbData) throw new Error("ナレッジベースを読み込めませんでした");
    const context = { question: user.content, answer: htmlToText(bot.content),
                      title: (bot.gap || []).includes("bad") ? "👎 と評価された回答" : "答えられなかった質問" };
    const sourceIds = [botMid];                 // v11：保存したらこの回答を「対応済み」にする
    const faqQ = (user.intent || "").startsWith("FAQ・") ? user.intent.slice(4) : null;
    const f = faqQ && kbData.faqs.find(x => x.q === faqQ);
    if (f && f.source === "manual" && f.manual_id) return openKbDialog({ mode: "edit", id: f.manual_id, context, sourceIds });
    if (f && f.key) return openKbDialog({ mode: "override", key: f.key, context, sourceIds });
    openKbDialog({ mode: "add", q: user.content, context, sourceIds });
  }

  // 自動更新（該当タブを表示中、かつページが表示されているときのみ）
  setInterval(() => {
    if ($("#auto-refresh").checked && activeTab === "monitor" && !document.hidden) refreshMonitor();
    if (activeTab === "tickets" && !document.hidden) loadTickets();
  }, 3000);

  // ============================================================
  // チケット
  // ============================================================
  const STATUSES = ["未対応", "対応中", "完了"];
  let ticketFilter = "";
  document.querySelectorAll(".filter").forEach(b => b.onclick = () => {
    ticketFilter = b.dataset.status;
    document.querySelectorAll(".filter").forEach(x => x.classList.toggle("active", x === b));
    loadTickets();
  });

  async function loadTickets() {
    let data;
    try { data = await api("GET", "/api/admin/tickets?status=" + encodeURIComponent(ticketFilter)); }
    catch (e) { $("#ticket-rows").innerHTML = `<tr><td colspan="7" class="muted">${esc(e.message)}</td></tr>`; return; }
    if (document.activeElement && document.activeElement.classList.contains("status-select")) return; // 変更操作中は更新しない
    $("#ticket-rows").innerHTML = data.items.length ? data.items.map(t => `
      <tr>
        <td data-label="受付番号"><b>${esc(t.id)}</b></td>
        <td data-label="種別">${esc(t.reason)}</td>
        <td data-label="ご相談内容"><div class="ticket-body">${ticketBody(t)}</div><div class="muted">${ticketMail(t)}</div></td>
        <td data-label="会話"><a href="#" data-sid="${esc(t.session_id)}" class="goto">${esc(t.session_title || t.session_id)}</a></td>
        <td data-label="受付日時" class="muted">${fmt(t.created_at)}</td>
        <td data-label="回答">${t.replies ? `${t.replies} 件<div class="muted">${fmt(t.last_reply_at)}</div>` : `<span class="muted">未回答</span>`}</td>
        <td data-label="ステータス">
          <select class="status-select st-${STATUSES.indexOf(t.status)}" data-tid="${esc(t.id)}">
            ${STATUSES.map(s => `<option ${s === t.status ? "selected" : ""}>${s}</option>`).join("")}
          </select>
        </td>
      </tr>`).join("") : `<tr><td colspan="7" class="muted">チケットはありません</td></tr>`;

    document.querySelectorAll(".status-select").forEach(sel => sel.onchange = async () => {
      try { await api("PATCH", "/api/admin/tickets/" + encodeURIComponent(sel.dataset.tid), { status: sel.value }); }
      catch (e) { alert(e.message); }
      sel.blur();
      loadTickets();
      loadStats();          // 未完了チケット数のバッジを更新
    });
    document.querySelectorAll(".goto").forEach(a => a.onclick = e => {
      e.preventDefault();
      $("#follow").checked = false;
      showTab("monitor");
      openSessionView(a.dataset.sid);
    });
  }

  // ============================================================
  // 注文（v6：DB の注文データ。一覧のメールアドレスはサーバー側で伏せ字）
  // ============================================================
  const yen = n => "¥" + Number(n || 0).toLocaleString("ja-JP");
  let ordTimer = null;

  async function loadOrders() {
    const q = $("#ord-search").value.trim(), st = $("#ord-status").value;
    let data;
    try { data = await api("GET", "/api/admin/orders?q=" + encodeURIComponent(q) + "&status=" + encodeURIComponent(st)); }
    catch (e) { $("#ord-rows").innerHTML = `<tr><td colspan="7" class="muted">${esc(e.message)}</td></tr>`; return; }
    $("#ord-meta").textContent = `（${data.total} 件${data.total > data.items.length ? `、新しい順に ${data.items.length} 件を表示` : ""}）`;
    $("#ord-rows").innerHTML = data.items.length ? data.items.map(o => `
      <tr>
        <td data-label="注文番号"><a href="#" class="ord-open" data-no="${esc(o.order_no)}"><b>${esc(o.order_no)}</b></a></td>
        <td data-label="注文日時" class="muted">${fmt(o.ordered_at)}</td>
        <td data-label="商品">${esc(o.product)}</td>
        <td data-label="合計">${yen(o.total)}</td>
        <td data-label="ステータス"><span class="badge">${esc(o.status)}</span></td>
        <td data-label="配送" class="muted">${esc([o.carrier, o.tracking_no].filter(Boolean).join(" ") || "-")}</td>
        <td data-label="メール" class="muted">${esc(o.email)}</td>
      </tr>`).join("") : `<tr><td colspan="7" class="muted">注文はありません</td></tr>`;
    document.querySelectorAll(".ord-open").forEach(a => a.onclick = e => { e.preventDefault(); openOrder(a.dataset.no); });
  }

  async function openOrder(no) {
    let o;
    try { o = await api("GET", "/api/admin/orders/" + encodeURIComponent(no)); } catch (e) { alert(e.message); return; }
    const box = $("#ord-detail");
    box.hidden = false;
    box.innerHTML = `<h3>ご注文 ${esc(o.order_no)}</h3>
      <div class="kv"><span>メールアドレス（本人確認用）</span><b>${esc(o.email)}</b></div>
      <div class="kv"><span>ステータス</span><b>${esc(o.status)}</b></div>
      <div class="kv"><span>注文日時</span><b>${fmt(o.ordered_at)}</b></div>
      <div class="kv"><span>配送</span><b>${esc([o.carrier, o.tracking_no].filter(Boolean).join(" ") || "-")}</b></div>
      <div class="kv"><span>合計</span><b>${yen(o.total)}</b></div>
      <div class="table-scroll"><table class="ticket-table"><thead><tr><th>SKU</th><th>商品名</th><th>単価</th><th>数量</th><th>小計</th></tr></thead><tbody>
        ${o.items.map(i => `<tr><td class="muted">${esc(i.sku || "-")}</td><td>${esc(i.name)}</td><td>${yen(i.unit_price)}</td><td>${esc(i.qty)}</td><td>${yen(i.unit_price * i.qty)}</td></tr>`).join("")}
      </tbody></table></div>
      <h3>配送履歴</h3>
      <ul class="track">${o.events.map(ev => `<li>${fmt(ev.at)} ${esc(ev.text)}</li>`).join("") || `<li class="muted">なし</li>`}</ul>`;
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  $("#ord-search").oninput = () => { clearTimeout(ordTimer); ordTimer = setTimeout(loadOrders, 300); };
  $("#ord-status").onchange = loadOrders;
  $("#ord-import").onclick = () => $("#ord-file").click();
  $("#ord-file").onchange = async () => {
    const f = $("#ord-file").files[0];
    $("#ord-file").value = "";
    if (!f) return;
    let body;
    try { body = JSON.parse(await f.text()); }
    catch (e) { alert("JSON として読み込めませんでした：" + e.message); return; }
    if (Array.isArray(body)) body = { orders: body };
    const n = (body.orders || []).length, p = (body.products || []).length;
    if (!confirm(`注文 ${n} 件・商品 ${p} 件を取り込みますか？
同じ注文番号の注文は、明細・配送履歴ごと置き換えます。`)) return;
    try {
      const r = await api("POST", "/api/admin/orders/import", body);
      alert(`取り込みました：注文 追加 ${r.inserted} 件・更新 ${r.updated} 件、商品 ${r.products} 件`);
    } catch (e) { alert("取り込みに失敗しました（何も保存していません）：" + e.message); }
    loadOrders();
  };

  // ============================================================
  // ナレッジベース
  // ============================================================
  let kbData = null;
  let kbManual = [];             // v9：手動登録（追加・上書き・非表示）
  const nl2br = s => esc(s).replace(/\n/g, "<br>");

  async function loadKnowledge() {
    try {
      [kbData, kbManual] = await Promise.all([
        api("GET", "/api/admin/knowledge"),
        api("GET", "/api/admin/knowledge/manual").then(r => r.items),
      ]);
    } catch (e) { $("#kb-meta").textContent = e.message; return; }
    loadGaps();
    $("#kb-source").textContent = $("#kb-source").href = kbData.source || "-";
    const mn = kbData.manual || {};
    $("#kb-meta").textContent = (kbData.crawled_at
      ? `取得日時 ${kbData.crawled_at} · FAQ ${kbData.faqs.length} 件 · 商品 ${kbData.products.length} 件 · 店舗情報 ${kbData.pages.length} ページ`
      : "まだ取得していません。右のボタンから取得してください")
      + ` · 手動：追加 ${mn.added || 0} / 上書き ${mn.overridden || 0} / 非表示 ${mn.hidden || 0}`;
    renderKnowledge();
  }

  // FAQ 1 件の表示。取得分には「回答を上書き」「非表示」、手動分には「編集」「削除」等を付ける
  function faqItem(f) {
    let badge = "", actions = "";
    if (f.source === "manual" && f.overridden) {
      badge = `<span class="badge orange">上書き</span> `;
      actions = `<button data-kb="edit" data-id="${f.manual_id}">上書きを編集</button>
                 <button data-kb="delete" data-id="${f.manual_id}" data-confirm="上書きをやめて、公式サイトの回答に戻しますか？">元に戻す</button>`;
    } else if (f.source === "manual") {
      badge = `<span class="badge blue">手動追加</span> `;
      actions = `<button data-kb="edit" data-id="${f.manual_id}">編集</button>
                 <button class="danger" data-kb="delete" data-id="${f.manual_id}" data-confirm="この FAQ を削除しますか？">削除</button>`;
    } else {
      actions = `<button data-kb="override" data-key="${esc(f.key)}">回答を上書き</button>
                 <button data-kb="hide" data-key="${esc(f.key)}">非表示にする</button>`;
    }
    const cat = f.category ? `<span class="badge">${esc(f.category)}</span> ` : "";   // カテゴリは任意
    const src = f.manual_id ? sourcesHtml(kbManual.find(r => r.id === f.manual_id)) : "";
    return `<details><summary>${badge}${cat}${esc(f.q)}</summary>
      <p>${nl2br(f.a)}</p>${src}<div class="kb-actions">${actions}</div></details>`;
  }

  // v11（二期）：手動登録のもとになった改善候補（お客様の質問）
  function sourcesHtml(r) {
    const src = r && r.sources;
    if (!src || !src.count) return "";
    return `<div class="kb-sources muted"><b>改善候補から登録（${src.count} 件）：</b>`
      + src.items.map(i => `<a href="#" class="gap-goto" data-sid="${esc(i.session_id)}" data-mid="${i.mid}">「${esc(i.question)}」</a>`).join(" ")
      + (src.count > src.items.length ? ` ほか ${src.count - src.items.length} 件` : "") + `</div>`;
  }

  const KIND_LABEL = { add: ["手動追加", "blue"], override: ["上書き", "orange"], hide: ["非表示", ""] };
  function manualItem(r) {
    const [label, cls] = KIND_LABEL[r.kind];
    const title = r.kind === "add" ? r.q : r.target_q;
    const state = (r.missing ? ` <span class="badge red">元の FAQ が見つかりません</span>` : "")
      + (r.enabled ? "" : ` <span class="badge">無効</span>`);
    const body = r.kind === "hide" ? `<p class="muted">この公式 FAQ はお客様への回答・AI の根拠に使いません。</p>`
      : (r.kind === "override" ? `<p class="muted">元の回答：${nl2br(r.target_a || "（取得分に見つかりません）")}</p>` : "")
        + `<p>${nl2br(r.a)}</p>`;
    const toggle = `<button data-kb="toggle" data-id="${r.id}">${r.enabled ? "無効にする" : "有効にする"}</button>`;
    const edit = r.kind === "hide" ? "" : `<button data-kb="edit" data-id="${r.id}">編集</button>`;
    return `<details class="${r.enabled ? "" : "off"}"><summary><span class="badge ${cls}">${label}</span>${state} ${esc(title)}</summary>
      ${body}${sourcesHtml(r)}<p class="muted">更新 ${fmt(r.updated_at)}</p>
      <div class="kb-actions">${edit}${toggle}<button class="danger" data-kb="delete" data-id="${r.id}" data-confirm="この手動登録を削除しますか？">削除</button></div></details>`;
  }

  function renderKnowledge() {
    const q = $("#kb-search").value.trim().toLowerCase();
    const m = s => !q || String(s).toLowerCase().includes(q);
    const faqs = kbData.faqs.filter(f => m(f.q + f.a + f.category));
    const prods = kbData.products.filter(p => m(p.name + p.description + p.categories.join("")));
    const pages = kbData.pages.filter(p => m(p.title + p.text));
    const manual = kbManual.filter(r => m(r.q + r.a + r.category + r.target_q));
    $("#kb-faq-n").textContent = faqs.length;
    $("#kb-prod-n").textContent = prods.length;
    $("#kb-manual-n").textContent = manual.length;
    $("#kb-faqs").innerHTML = faqs.map(faqItem).join("") || `<p class="muted">なし</p>`;
    $("#kb-manual").innerHTML = manual.map(manualItem).join("") || `<p class="muted">まだありません。FAQ 欄の「＋ FAQ を追加」や、各 FAQ の「回答を上書き」「非表示にする」から登録できます。</p>`;
    $("#kb-products").innerHTML = prods.map(p => `<details><summary>${esc(p.name)} <b class="price">${esc(p.price)}</b></summary>
      <p class="muted">${esc(p.categories.join(" / "))} · ${Object.entries(p.options).map(([k, v]) => esc(k + "：" + v.join("/"))).join(" ")} · <a href="${esc(p.url)}" target="_blank" rel="noopener">商品ページ ↗</a></p>
      <p>${esc(p.description).replace(/\n/g, "<br>")}</p></details>`).join("") || `<p class="muted">なし</p>`;
    $("#kb-pages").innerHTML = pages.map(p => `<details><summary>${esc(p.title)}</summary><p class="muted"><a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.url)}</a></p><p>${esc(p.text).replace(/\n/g, "<br>")}</p></details>`).join("") || `<p class="muted">なし</p>`;
  }

  $("#kb-search").oninput = () => kbData && renderKnowledge();

  // ---------- v11：改善候補（👎・答えられなかった質問） ----------
  let gaps = [];
  let gapSeq = 0;
  async function loadGaps() {
    const qs = ["status", "kind", "days", "group"].map(k => `${k}=${encodeURIComponent($("#gap-" + k).value)}`).join("&");
    const seq = ++gapSeq;
    let data;
    try { data = await api("GET", "/api/admin/kb-gaps?" + qs); }
    catch (e) { $("#gap-list").innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
    if (seq !== gapSeq) return;                  // 条件を続けて変えたときは最後の結果だけ表示
    gaps = data.items;
    $("#gap-ai").disabled = !data.llm_enabled;
    $("#gap-ai").title = data.llm_enabled ? "今の条件の質問を AI に送り、内容ごとに分類します（AI モデルを 1 回呼び出します）" : "AI モデルが未接続です";
    $("#gap-n").textContent = data.total + (data.truncated ? "+" : "");
    const aiNote = $("#gap-group").value === "ai" && !data.topics
      ? `<p class="muted">まだ AI で分類していません。「AI で分類」を押すと、内容の近い質問がまとまります（未分類の質問は言い回しの近さでまとめます）。</p>` : "";
    $("#gap-list").innerHTML = aiNote + (gaps.map(gapItem).join("")
      || `<p class="muted">${$("#gap-status").value === "open" ? "未対応の改善候補はありません 🎉" : "この期間の改善候補はありません"}</p>`);
  }

  function gapItem(g, i) {
    const st = g.status;
    const open = st.open > 0;
    const kinds = (g.bad ? `<span class="badge red">👎 ${g.bad}</span> ` : "") + (g.unanswered ? `<span class="badge orange">答えられなかった ${g.unanswered}</span> ` : "");
    const state = !open ? `<span class="badge">${st.resolved ? "対応済み" : "対応不要"}</span> `
      : (st.resolved || st.ignored ? `<span class="badge">一部対応済み ${st.resolved + st.ignored}</span> ` : "");
    const label = g.label ? `<div class="gap-label">${esc(g.label)}</div>` : "";
    const variants = g.variants.length
      ? `<div class="muted">ほかの言い方：${g.variants.map(v => "「" + esc(v) + "」").join(" ")}${g.variant_count > g.variants.length ? ` ほか ${g.variant_count - g.variants.length} 件` : ""}</div>` : "";
    const nf = g.near_faq;
    const near = nf ? `<div class="muted">近い FAQ：${nf.source === "manual" ? `<span class="badge blue">手動</span> ` : ""}${esc(nf.q)}</div>` : "";
    const acts = [`<button data-gap="view" data-i="${i}">会話を見る</button>`];
    if (open) {
      acts.push(`<button class="primary" data-gap="add" data-i="${i}">FAQ を追加</button>`);
      if (nf) acts.push(`<button data-gap="fix" data-i="${i}" title="近い FAQ の回答を直して対応します">近い FAQ を修正</button>`);
      acts.push(`<button data-gap="ignored" data-i="${i}" title="FAQ で対応する必要がない（いたずら・業務外の質問など）">対応不要</button>`);
    }
    if (st.resolved || st.ignored) acts.push(`<button data-gap="open" data-i="${i}">未対応に戻す</button>`);
    return `<div class="gap-item ${open ? "" : "off"}">
      ${label}
      <div class="gap-q"><b class="gap-count">${g.count}</b> <span class="gap-text">${esc(g.question)}</span></div>
      <div class="gap-meta">${state}${kinds}<span class="muted">最終 ${fmt(g.last_at)}</span></div>
      ${variants}${near}
      <div class="kb-actions">${acts.join("")}</div>
    </div>`;
  }

  // 改善候補から開く FAQ 登録：保存すると、まとめた質問すべてを「対応済み」にする
  function openFaqFromGap(g, mode) {
    const ids = g.message_ids;          // 対応済みのものを含めても、そのまま「対応済み」で上書きされるだけ
    const context = { title: `改善候補（${g.count} 件）`, question: g.question, variants: g.variants };
    const nf = g.near_faq;
    if (mode === "fix" && nf) {
      if (nf.source === "manual" && nf.manual_id) return openKbDialog({ mode: "edit", id: nf.manual_id, context, sourceIds: ids });
      if (nf.key) return openKbDialog({ mode: "override", key: nf.key, context, sourceIds: ids });
    }
    openKbDialog({ mode: "add", q: g.question, context, sourceIds: ids });
  }

  function gotoMessage(sid, mid) {
    $("#follow").checked = false;
    showTab("monitor");
    openSession(sid, false, mid).then(() => {
      if (isMobile() && !inDetail()) pushView("detail", 1);
    });
  }

  for (const k of ["status", "kind", "days", "group"]) $("#gap-" + k).onchange = () => loadGaps();
  $("#gap-list").addEventListener("click", async ev => {
    const btn = ev.target.closest("button[data-gap]");
    if (!btn) return;
    const g = gaps[Number(btn.dataset.i)];
    if (!g) return;
    const act = btn.dataset.gap;
    if (act === "view") return gotoMessage(g.latest.session_id, g.latest.mid);
    if (act === "add" || act === "fix") return openFaqFromGap(g, act);
    if (act === "ignored" && !confirm(`「${g.question}」${g.count > 1 ? `ほか ${g.count - 1} 件` : ""}を「対応不要」にしますか？`)) return;
    btn.disabled = true;
    try { await setReview(g.message_ids, act); } catch (e) { alert(e.message); btn.disabled = false; return; }
    loadGaps();
    loadStats();
  });
  $("#gap-ai").onclick = async () => {
    const btn = $("#gap-ai");
    if (!confirm("今の条件（対応状況・種別・期間）の質問を AI モデルに送り、内容ごとに分類しますか？（AI を 1 回呼び出します。メールアドレスは伏せて送ります）")) return;
    btn.disabled = true; btn.textContent = "分類中…";
    try {
      const r = await api("POST", "/api/admin/kb-gaps/topics",
        { status: $("#gap-status").value, kind: $("#gap-kind").value, days: Number($("#gap-days").value) });
      $("#gap-group").value = "ai";
      if (!r.classified) alert("分類する質問がありません");
      await loadGaps();
    } catch (e) { alert(e.message); }
    finally { btn.textContent = "AI で分類"; btn.disabled = false; }
  };
  // 手動登録欄の「改善候補から登録」のリンク → その会話を開く
  $("#tab-knowledge").addEventListener("click", ev => {
    const a = ev.target.closest("a.gap-goto");
    if (!a) return;
    ev.preventDefault();
    gotoMessage(a.dataset.sid, Number(a.dataset.mid));
  });

  // ---------- v9：手動登録の編集 ----------
  const dlg = $("#kb-dialog");
  let dlgTarget = null;          // { mode: "add" | "override" | "edit", id?, key? }

  function openKbDialog(target) {
    dlgTarget = target;
    const row = target.id ? kbManual.find(r => r.id === target.id) : null;
    const kind = row ? row.kind : target.mode;
    const orig = kind === "override"
      ? (row ? { q: row.target_q, a: row.target_a || "" } : kbData.faqs.find(f => f.key === target.key))
      : null;
    $("#kb-dlg-title").textContent = row ? "手動登録を編集" : (kind === "override" ? "回答を上書き" : "FAQ を追加");
    // v10：👎 の回答から開いたときは、お客様の質問と評価された回答を参考に表示する
    const ctx = target.context;
    const ctxHtml = ctx ? `<b>${esc(ctx.title || "👎 と評価された回答")}</b><p>お客様：${esc(ctx.question)}</p>`
      + (ctx.variants && ctx.variants.length ? `<p class="muted">ほかの言い方：${ctx.variants.map(v => "「" + esc(v) + "」").join(" ")}</p>` : "")
      + (ctx.answer ? `<p class="muted">${esc(ctx.answer)}</p>` : "")
      + (target.sourceIds && target.sourceIds.length ? `<p class="muted">保存すると、この${target.sourceIds.length > 1 ? ` ${target.sourceIds.length} 件の` : ""}質問を「対応済み」にします。</p>` : "") : "";
    const origHtml = orig ? `<b>公式サイトの FAQ</b><p>Q：${esc(orig.q)}</p><p class="muted">${esc(orig.a)}</p>` : "";
    $("#kb-dlg-orig").hidden = !(orig || ctx);
    // 一致した FAQ とお客様の質問の内容が違うこともある → 新規追加に切り替えられるようにする
    $("#kb-dlg-switch").hidden = !(ctx && kind !== "add");
    $("#kb-dlg-orig").innerHTML = ctxHtml + (ctxHtml && origHtml ? "<hr>" : "") + origHtml;
    $("#kb-f-q-wrap").hidden = kind !== "add";
    $("#kb-f-cat").value = row ? row.category : "";
    $("#kb-f-q").value = row ? row.q : (target.q || "");
    $("#kb-f-a").value = row ? row.a : (orig ? orig.a : "");
    $("#kb-f-enabled").checked = row ? row.enabled : true;
    $("#kb-dlg-error").hidden = true;
    dlg.showModal();
    (kind === "add" && !target.q ? $("#kb-f-q") : $("#kb-f-a")).focus();
  }

  $("#kb-add").onclick = () => openKbDialog({ mode: "add" });
  $("#kb-dlg-cancel").onclick = () => dlg.close();
  $("#kb-dlg-switch").onclick = () => {
    const ctx = dlgTarget && dlgTarget.context;
    dlg.close();
    openKbDialog({ mode: "add", q: ctx ? ctx.question : "", context: ctx, sourceIds: dlgTarget && dlgTarget.sourceIds });
  };

  $("#kb-form").onsubmit = async ev => {
    ev.preventDefault();
    const body = { category: $("#kb-f-cat").value, a: $("#kb-f-a").value, enabled: $("#kb-f-enabled").checked };
    if (!$("#kb-f-q-wrap").hidden) body.q = $("#kb-f-q").value;
    if (dlgTarget.sourceIds && dlgTarget.sourceIds.length) body.source_message_ids = dlgTarget.sourceIds;
    try {
      if (dlgTarget.id) await api("PATCH", `/api/admin/knowledge/manual/${dlgTarget.id}`, body);
      else await api("POST", "/api/admin/knowledge/manual", { ...body, kind: dlgTarget.mode, target_key: dlgTarget.key });
      dlg.close();
      await loadKnowledge();
      if (body.source_message_ids) {             // v11：対応済みになったので監視画面の表示・件数も更新
        loadStats();
        if (currentId && activeTab === "monitor") openSession(currentId, true);
      }
    } catch (e) {
      $("#kb-dlg-error").textContent = e.message;
      $("#kb-dlg-error").hidden = false;
    }
  };

  // FAQ 欄・手動登録欄のボタン（イベント委譲。CSP のためインラインの onclick は使わない）
  $("#tab-knowledge").addEventListener("click", async ev => {
    const btn = ev.target.closest("button[data-kb]");
    if (!btn) return;
    const { kb: action, confirm: msg } = btn.dataset;
    const id = btn.dataset.id ? Number(btn.dataset.id) : null;
    if (msg && !confirm(msg)) return;
    try {
      if (action === "override") return openKbDialog({ mode: "override", key: btn.dataset.key });
      if (action === "edit") return openKbDialog({ mode: "edit", id });
      btn.disabled = true;
      if (action === "hide") {
        if (!confirm("この公式 FAQ を非表示にしますか？（お客様への回答・AI の根拠に使わなくなります。手動登録欄から元に戻せます）")) { btn.disabled = false; return; }
        await api("POST", "/api/admin/knowledge/manual", { kind: "hide", target_key: btn.dataset.key });
      } else if (action === "toggle") {
        const r = kbManual.find(x => x.id === id);
        await api("PATCH", `/api/admin/knowledge/manual/${id}`, { enabled: !r.enabled });
      } else if (action === "delete") {
        await api("DELETE", `/api/admin/knowledge/manual/${id}`);
      }
      await loadKnowledge();
    } catch (e) { alert(e.message); btn.disabled = false; }
  });

  $("#kb-crawl").onclick = async () => {
    if (!confirm("iimono.co.jp の FAQ・商品・店舗情報を再取得しますか？（約 1 分かかります）")) return;
    const btn = $("#kb-crawl");
    btn.disabled = true; btn.textContent = "取得中…（約 1 分）";
    try {
      const r = await api("POST", "/api/admin/knowledge/crawl");
      alert(`取得が完了しました：FAQ ${r.faqs} 件、商品 ${r.products} 件、店舗情報 ${r.pages} ページ。\nお客様画面を再読み込みすると反映されます。`);
      await loadKnowledge();
    } catch (e) { alert(e.message); }
    finally { btn.disabled = false; btn.textContent = "⟳ 公式サイトから再取得"; }
  };

  // ============================================================
  // AI モデル設定
  // ============================================================
  const result = $("#cfg-result");
  function showResult(type, html) { result.hidden = false; result.className = "test-result " + type; result.innerHTML = html; }

  function renderChip(s) {
    $("#llm-dot").className = "dot " + (s && s.connected ? "" : "gray");
    $("#llm-text").textContent = s && s.connected ? `接続中 ${s.model}` : "AI モデル未接続";
  }

  async function loadSettings() {
    try {
      const s = await api("GET", "/api/admin/settings");
      renderChip(s);
      $("#cfg-status").innerHTML = s.connected ? `<span class="pill green">接続中</span>` : `<span class="pill orange">キー未設定</span>`;
      $("#cfg-model").textContent = s.model;
      $("#cfg-key").textContent = s.api_key_masked || "-";
      $("#cfg-url").textContent = s.base_url || s.default_base_url + "（公式）";
      $("#cfg-source").textContent = s.key_source === "env" ? "サーバーの環境変数（ANTHROPIC_API_KEY）"
        : s.key_source === "db" ? "データベース（開発環境のみ）" : "-";
      $("#cfg-usage").textContent = `${s.llm_used_today} / ${s.llm_daily_limit > 0 ? s.llm_daily_limit : "無制限"}`;
      $("#cfg-retention").textContent = s.retention_days > 0 ? `${s.retention_days} 日後に自動削除` : "削除しない";
      $("#new-url").value = s.base_url || "";
      $("#new-key").value = "";
      // 本番環境・環境変数で設定済みの場合は画面から変更できない
      $("#new-key").disabled = $("#toggle-new-key").disabled = $("#cfg-clear").disabled = !s.key_editable;
      $("#new-key").placeholder = s.key_editable ? "sk-ant-..." : "サーバーの環境変数で管理（画面からは変更不可）";
      $("#new-url").disabled = !s.base_url_editable;
      $("#cfg-save").disabled = !s.key_editable && !s.base_url_editable;
      $("#cfg-env-note").hidden = s.key_editable;
      loadUsage();
      return s;
    } catch (e) { renderChip(null); showResult("err", esc(e.message)); }
  }

  // ---------- 利用状況・費用（推定） ----------
  const num = n => Number(n || 0).toLocaleString("ja-JP");
  function money(usd) {   // 推定費用は米ドルのみで表示する
    const u = Number(usd || 0);
    return "$" + (u < 1 ? u.toFixed(4) : u.toFixed(2));
  }
  async function loadUsage() {
    let d;
    try { d = await api("GET", "/api/admin/llm-usage?days=30"); }
    catch (e) { $("#usage-warn").hidden = false; $("#usage-warn").textContent = "利用状況を読み込めません：" + e.message; return; }
    const t = d.today, m = d.month;
    $("#usage-today-cost").textContent = money(t.cost_usd);
    $("#usage-today-sub").textContent = `${num(t.calls)} 回`;
    $("#usage-month-cost").textContent = money(m.cost_usd);
    $("#usage-month-sub").textContent = `${num(m.calls)} 回（うち回答 ${num(m.answers)}）`;
    $("#usage-calls").textContent = `${num(m.calls)} 回` + (m.estimated ? `（うち推定 ${num(m.estimated)}）` : "");
    $("#usage-tokens").textContent = `${num(m.input_tokens)} / ${num(m.output_tokens)}`;
    $("#usage-cache").textContent = `${num(m.cache_write)} / ${num(m.cache_read)}`;
    $("#usage-hit").textContent = m.cache_hit_rate == null ? "-" : (m.cache_hit_rate * 100).toFixed(1) + "%";
    $("#usage-per").textContent = m.cost_per_answer_usd == null ? "-" : money(m.cost_per_answer_usd);
    // 注意書き：現在のモデルの単価が分からない／単価不明の記録がある
    const warns = [];
    if (!d.current_model_priced) warns.push(`現在のモデル（${d.current_model}）の単価が登録されていないため、費用は計算されません（環境変数 LLM_PRICES_JSON で追加できます）。`);
    if (m.unpriced) warns.push(`今月 ${num(m.unpriced)} 件は単価不明のため費用に含まれていません。`);
    $("#usage-warn").hidden = !warns.length;
    $("#usage-warn").textContent = warns.join(" ");
    // 日別の棒グラフ（高さは JS で指定。CSP でインライン style 属性は使えない）
    const chart = $("#usage-chart");
    chart.textContent = "";
    const max = Math.max(...d.daily.map(x => x.cost_usd), 0);
    for (const x of d.daily) {
      const bar = document.createElement("div");
      bar.className = "usage-bar";
      bar.title = `${x.day}：${money(x.cost_usd)}・${num(x.calls)} 回`;
      const fill = document.createElement("i");
      fill.style.height = max > 0 ? Math.max(x.cost_usd > 0 ? 3 : 0, x.cost_usd / max * 100) + "%" : "0";
      bar.appendChild(fill);
      chart.appendChild(bar);
    }
    $("#usage-axis-from").textContent = d.daily.length ? d.daily[0].day.slice(5) : "";
    $("#usage-axis-to").textContent = d.daily.length ? d.daily[d.daily.length - 1].day.slice(5) : "";
    $("#usage-axis-max").textContent = max > 0 ? "最大 " + money(max) : "";
    // モデル別
    $("#usage-models").innerHTML = d.by_model.length ? d.by_model.map(x => `<tr><td>${esc(x.model)}</td><td>${num(x.calls)}</td>` +
      `<td>${num(x.input_tokens + x.cache_write + x.cache_read)}</td><td>${num(x.output_tokens)}</td>` +
      `<td>${x.unpriced === x.calls ? "単価不明" : money(x.cost_usd)}</td></tr>`).join("")
      : `<tr><td colspan="5" class="muted">まだ記録がありません</td></tr>`;
  }
  $("#usage-reload").onclick = loadUsage;

  // ---------- v13：有人対応のメール通知 ----------
  const NTF_STATUS = { pending: ["送信待ち", "orange"], sent: ["送信済み", "green"], failed: ["失敗", "red"] };
  const NTF_KIND = { handover: "有人対応", recipients_changed: "通知先の変更", reply_notice: "お客様への回答のお知らせ" };
  function ntfResult(type, text) {
    const r = $("#ntf-result");
    r.hidden = !text; r.className = "test-result " + type; r.textContent = text || "";
  }
  const ntfAddresses = () => $("#ntf-to").value.split(/[\s,;、]+/).map(a => a.trim()).filter(Boolean);
  function renderNotify(n) {
    $("#ntf-smtp").textContent = n.smtp_configured ? `${n.smtp_host}:${n.smtp_port}` : "未設定";
    $("#ntf-from").textContent = n.sender || "-";
    $("#ntf-limits").textContent = `同じ会話は ${n.interval_minutes} 分に 1 通・1 日 ${n.daily_limit > 0 ? n.daily_limit + " 通まで" : "無制限"}`;
    $("#ntf-enabled").checked = n.enabled;
    $("#ntf-to").value = n.recipients.join("\n");
    $("#ntf-to-note").textContent = `（1 行に 1 件、最大 ${n.max_recipients} 件）` +
      (n.recipients_source === "env" ? "・現在はサーバーの環境変数の値です" : "");
    $("#ntf-test").disabled = !n.smtp_configured;
    const warns = [];
    if (!n.smtp_configured) warns.push("送信サーバーが設定されていないため、通知は送られません。サーバーの環境変数 SMTP_HOST・SMTP_USER・SMTP_PASSWORD などを設定してください（宛先の保存はできます）。");
    else if (!n.enabled) warns.push("通知はオフです。");
    else if (!n.recipients.length) warns.push("通知先がないため、通知は送られません。");
    if (n.smtp_configured && !n.link_enabled) warns.push("環境変数 PUBLIC_BASE_URL が未設定のため、メールに会話へのリンクが入りません（受付番号のみ）。");
    $("#ntf-warn").hidden = !warns.length;
    $("#ntf-warn").textContent = warns.join(" ");
    $("#ntf-recent").innerHTML = n.recent.length ? n.recent.map(x => {
      const [label, color] = NTF_STATUS[x.status] || [x.status, "gray"];
      return `<tr><td>${esc(fmt(x.created_at))}</td><td>${esc(NTF_KIND[x.kind] || x.kind)}</td>` +
        `<td><span class="pill ${color}">${esc(label)}</span>` +
        (x.last_error ? `<div class="muted ntf-err">${esc(x.last_error)}</div>` : "") + `</td></tr>`;
    }).join("") : `<tr><td colspan="3" class="muted">まだ送信していません</td></tr>`;
  }
  async function loadNotify() {
    try { renderNotify(await api("GET", "/api/admin/notify")); }
    catch (e) { ntfResult("err", "通知設定を読み込めません：" + e.message); }
  }
  $("#ntf-save").onclick = async () => {
    try {
      renderNotify(await api("PUT", "/api/admin/notify", { enabled: $("#ntf-enabled").checked, recipients: ntfAddresses() }));
      ntfResult("ok", "通知設定を保存しました");
    } catch (e) { ntfResult("err", "保存に失敗しました：" + e.message); }
  };
  $("#ntf-test").onclick = async () => {
    const to = ntfAddresses();
    if (!to.length) { ntfResult("err", "通知先メールアドレスを入力してください"); return; }
    ntfResult("info", "送信しています…");
    $("#ntf-test").disabled = true;
    try {
      const r = await api("POST", "/api/admin/notify/test", { recipients: to });
      ntfResult("ok", `✅ テストメールを送信しました（${r.recipients.join(", ")}・${r.ms} ms）。届いたか確認してください。宛先を変えた場合は「保存」も押してください`);
    } catch (e) { ntfResult("err", "❌ " + e.message); }
    finally { $("#ntf-test").disabled = false; }
  };

  $("#toggle-new-key").onclick = () => { const i = $("#new-key"); i.type = i.type === "password" ? "text" : "password"; };

  async function test() {
    const key = $("#new-key").value.trim();
    if (key && !key.startsWith("sk-")) { showResult("err", "キーの形式が正しくないようです（通常は sk-ant- で始まります）"); return false; }
    showResult("info", "接続しています…");
    try {
      const r = await api("POST", "/api/admin/settings/test", { api_key: key || null, base_url: $("#new-url").value.trim() });
      showResult("ok", `✅ 接続に成功しました（${r.ms} ms）。モデルの応答：${esc(r.reply)}`);
      return true;
    } catch (e) { showResult("err", "❌ " + esc(e.message)); return false; }
  }

  $("#cfg-test").onclick = test;
  $("#cfg-save").onclick = async () => {
    const ok = await test();
    if (!ok && !confirm("接続テストに失敗しました。それでも保存しますか？")) return;
    const key = $("#new-key").value.trim();
    try { await api("PUT", "/api/admin/settings", { api_key: key || null, base_url: $("#new-url").value.trim() }); }
    catch (e) { showResult("err", "保存に失敗しました：" + esc(e.message)); return; }
    await loadSettings();
    showResult(ok ? "ok" : "info", "設定を保存しました。お客様画面を再読み込みすると反映されます");
  };
  $("#cfg-clear").onclick = async () => {
    if (!confirm("接続を解除し、保存済みのキーを削除しますか？")) return;
    try { await api("DELETE", "/api/admin/settings"); } catch (e) { showResult("err", esc(e.message)); return; }
    await loadSettings();
    showResult("info", "キーを削除しました。お客様画面はルールエンジンのみで回答します");
  };

  // ---------- v17：楽天の問い合わせ（R-Messe）/ v18：Amazon の購入者メッセージ ----------
  // どちらも「取得した問い合わせを表示し、担当者が回答を送る（自動では送らない）」画面。違いは cfg に書く。
  //   楽天：RMS の API で取得・回答。Amazon：メール（IMAP で受信・SMTP で中継アドレスに返信）。
  // 設定が無い開発環境ではデモの問い合わせ（サーバーのメモリ上）を表示する。
  function mallInquiryTab(cfg) {
    const p = cfg.p, el = id => $(`#${p}-${id}`), tabEl = $(`#tab-${cfg.tab}`);
    const S = { status: null, filter: "", selected: null, seq: 0, sending: false, draftBusy: false, draftUsed: false };
    const enc = encodeURIComponent;
    function showError(text) {
      el("error").hidden = !text;
      el("error").textContent = text || "";
    }
    function renderStatus(st) {
      S.status = st;
      const n = st.counts["未対応"] || 0;
      $(`#tab-${cfg.tab}-n`).hidden = !n;
      $(`#tab-${cfg.tab}-n`).textContent = n;
      el("n-未対応").textContent = st.counts["未対応"] ? `(${st.counts["未対応"]})` : "";
      el("n-対応中").textContent = st.counts["対応中"] ? `(${st.counts["対応中"]})` : "";
      el("mode").textContent = cfg.modes[st.mode] || st.mode;
      el("mode").className = "badge " + (st.mode === "demo" ? "orange" : st.mode === "off" ? "red" : "blue");
      el("sync-meta").textContent = st.last_sync ? `最終取得 ${fmt(st.last_sync)}` : "まだ取得していません";
      el("note").textContent = cfg.note(st);
      el("sync").disabled = st.mode === "off";
      showError(st.last_error ? `前回の取得に失敗しました（${fmt(st.last_error.at)}）：${st.last_error.message}` : "");
    }
    async function loadStatus() {
      try { renderStatus(await api("GET", `${cfg.api}/status`)); } catch (e) { /* 起動時の件数表示だけなので無視 */ }
    }
    async function sync(quiet) {
      el("sync").disabled = true;
      try {
        const r = await api("POST", `${cfg.api}/sync`);
        renderStatus(r);
        if (!quiet && r.result && !r.result.skipped) {
          el("note").textContent = `取得しました：${r.result.fetched} 件（新着 ${r.result.new}・更新 ${r.result.updated}）`;
        }
      } catch (e) {
        showError("取得に失敗しました：" + e.message);
      } finally {
        el("sync").disabled = !S.status || S.status.mode === "off";
      }
    }
    async function load() {
      try { renderStatus(await api("GET", `${cfg.api}/status`)); }
      catch (e) { showError(e.message); return; }
      // 開いたとき、前回の取得から間が空いていれば取り直す（本番では裏でも定期的に取得している）
      const stale = !S.status.last_sync || Date.now() / 1000 - S.status.last_sync > 60;
      if (S.status.mode !== "off" && stale) await sync(true);
      await loadList();
      if (S.selected) open(S.selected, true);
    }
    async function loadList() {
      const seq = ++S.seq;
      const q = el("search").value.trim();
      let data;
      try { data = await api("GET", `${cfg.api}/inquiries?status=${enc(S.filter)}&q=${enc(q)}`); }
      catch (e) { el("list").innerHTML = `<li class="muted">${esc(e.message)}</li>`; return; }
      if (seq !== S.seq) return;
      el("list").innerHTML = data.items.length ? data.items.map(i => `
        <li data-no="${esc(i.inquiry_no)}" class="${i.inquiry_no === S.selected ? "active" : ""}">
          <div class="t">${cfg.listTitle(i)}</div>
          <div class="p">${esc(i.preview || "")}</div>
          <div class="m">
            <span class="muted">${esc(fmt(i.reg_at))}</span>
            <span class="badge ${i.status === "未対応" ? "red" : i.status === "対応中" ? "orange" : ""}">${esc(i.status)}</span>
            ${cfg.awaitingBadge(i)}
            ${cfg.listExtra(i)}
          </div>
        </li>`).join("")
        : `<li class="muted">${S.status && S.status.mode === "off" ? cfg.offListText : (q || S.filter ? "一致する問い合わせはありません" : "問い合わせはありません")}</li>`;
      el("list").querySelectorAll("li[data-no]").forEach(li => li.onclick = () => open(li.dataset.no));
    }
    function renderDetail(d) {
      const i = d.inquiry;
      el("empty").hidden = true;
      el("detail").hidden = false;
      el("title").textContent = cfg.detailTitle(i);
      el("meta").innerHTML = cfg.detailMeta(i);
      el("status").value = i.status;
      const url = S.status && cfg.openUrl(S.status);
      el("open").hidden = !url;
      if (url) el("open").href = url;
      const box = el("messages");
      box.innerHTML = d.messages.map(m => {
        const shop = m.sender === "shop";
        const atts = (m.attachments || []).length ? `<div class="meta-line">添付：${m.attachments.map(esc).join("、")}（${cfg.attachWhere}で確認してください）</div>` : "";
        return `<div class="msg ${shop ? "agent rk-shop" : "bot"}">
          <div class="avatar">${shop ? "店舗" : "客"}</div>
          <div class="bubble-wrap">
            <div class="bubble">${esc(m.message) || '<span class="muted">（本文なし）</span>'}</div>
            ${atts}
            <div class="meta-line">${esc(fmt(m.reg_at))}${shop ? " · 店舗の回答" + (m.sent_by ? "（この画面から送信）" : "") + (m.draft_used ? " · AI の下書きを使用" : "") : " · お客様"}${cfg.msgExtra ? cfg.msgExtra(m) : ""}</div>
          </div>
        </div>`;
      }).join("");
      box.scrollTop = box.scrollHeight;
      // AI の下書き（AI 未接続なら押せない）
      if (!S.draftBusy) {
        el("reply-draft").disabled = !d.llm_enabled;
        el("reply-draft").title = d.llm_enabled
          ? "問い合わせとやり取りから、AI が回答の大まかな下書きを作ります（送信はしません。お客様名・連絡先・注文番号は AI に送りません。AI モデルを 1 回呼び出します）"
          : "AI モデルが未接続です（「AI モデル設定」で接続してください）";
      }
    }
    async function open(no, keepInput) {
      S.selected = no;
      el("list").querySelectorAll("li[data-no]").forEach(li => li.classList.toggle("active", li.dataset.no === no));
      if (!keepInput) { el("reply-text").value = ""; el("reply-note").textContent = ""; S.draftUsed = false; }
      tabEl.classList.add("rk-show-detail");
      try { renderDetail(await api("GET", `${cfg.api}/inquiries/${enc(no)}`)); }
      catch (e) { showError(e.message); }
    }
    el("back").onclick = () => tabEl.classList.remove("rk-show-detail");
    el("sync").onclick = async () => { await sync(false); await loadList(); if (S.selected) open(S.selected, true); };
    let searchTimer = null;
    el("search").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(loadList, 250); };
    const filters = tabEl.querySelectorAll("[data-status-filter]");
    filters.forEach(b => b.onclick = () => {
      S.filter = b.dataset.statusFilter;
      filters.forEach(x => x.classList.toggle("active", x === b));
      loadList();
    });
    el("status").onchange = async () => {
      const status = el("status").value;
      try {
        renderDetail(await api("POST", `${cfg.api}/inquiries/${enc(S.selected)}/status`, { status }));
        loadStatus();
        loadList();
      } catch (e) {
        showError("状態を変更できませんでした：" + e.message);
        open(S.selected, true);           // 元の状態に戻して表示
      }
    };
    // AI で回答の大まかな下書きを作る。回答欄に入れるだけで、送信は担当者が修正してから行う
    el("reply-text").addEventListener("input", () => { if (!el("reply-text").value.trim()) S.draftUsed = false; });
    el("reply-draft").onclick = async () => {
      if (!S.selected || S.draftBusy) return;
      const ta = el("reply-text");
      if (ta.value.trim() && !confirm("入力中の回答を AI の下書きで置き換えますか？")) return;
      const no = S.selected, btn = el("reply-draft");
      S.draftBusy = true;
      btn.disabled = true;
      btn.textContent = "作成中…";
      try {
        const r = await api("POST", `${cfg.api}/inquiries/${enc(no)}/draft`);
        if (no !== S.selected) return;              // 作成中に別の問い合わせを開いた
        ta.value = r.draft;
        S.draftUsed = true;
        el("reply-note").textContent = "AI の大まかな下書きです。内容を修正してから送信してください。"
          + (r.needs_check ? cfg.checkNote : "");
        ta.focus();
      } catch (e) { showError("下書きを作れませんでした：" + e.message); }
      finally {
        S.draftBusy = false;
        btn.disabled = false;
        btn.textContent = "AI で下書き";
      }
    };
    el("reply-send").onclick = async () => {
      const text = el("reply-text").value.trim();
      if (!text) { el("reply-note").textContent = "回答を入力してください"; return; }
      if (S.sending || !S.selected) return;
      // AI の下書きの【要確認】が残っていたら知らせる（送信は止めない）
      if (text.includes("【要確認") && !confirm("【要確認】の箇所が残っています。このまま送信しますか？")) return;
      if (cfg.checkText && !cfg.checkText(text)) return;
      const demo = S.status && S.status.mode === "demo";
      if (!confirm(demo ? cfg.confirmDemo : cfg.confirmSend)) return;
      S.sending = true;
      el("reply-send").disabled = true;
      el("reply-note").textContent = "送信しています…";
      try {
        renderDetail(await api("POST", `${cfg.api}/inquiries/${enc(S.selected)}/reply`, { text, draft_used: S.draftUsed }));
        el("reply-text").value = "";
        S.draftUsed = false;
        el("reply-note").textContent = demo ? "デモデータに追加しました" : cfg.sentNote;
        showError("");
        loadStatus();
        loadList();
      } catch (e) {
        el("reply-note").textContent = "";
        showError("送信できませんでした（入力した回答は残っています）：" + e.message);
      } finally {
        S.sending = false;
        el("reply-send").disabled = false;
      }
    };
    // タブを開いている間は 1 分ごとに一覧を読み直す（取得自体はサーバーの裏で行う）
    setInterval(() => { if (activeTab === cfg.tab && !document.hidden) { loadStatus(); loadList(); } }, 60000);
    return { load, loadStatus };
  }

  const rakutenTab = mallInquiryTab({
    tab: "rakuten", p: "rk", api: "/api/admin/rakuten",
    modes: { api: "楽天 API", demo: "デモデータ", off: "未設定" },
    note: st => st.mode === "off"
      ? "楽天 API が設定されていません。サーバーの環境変数 RAKUTEN_SERVICE_SECRET・RAKUTEN_LICENSE_KEY・RAKUTEN_SHOP_ID を設定して再起動してください。"
      : st.mode === "demo"
        ? "楽天 API の認証情報が無いため、デモの問い合わせを表示しています（回答は楽天には送られません）。"
        : `直近 ${st.sync_days} 日の問い合わせを ${st.sync_minutes} 分ごとに自動で取得します。回答は「楽天に送信」を押したときだけ送られます。`,
    offListText: "楽天 API が設定されていません",
    listTitle: i => `${esc(i.user_name || "お客様")}${i.category ? ` <span class="muted">· ${esc(i.category)}</span>` : ""}`,
    awaitingBadge: i => i.awaiting ? `<span class="badge blue" title="最後の連絡がお客様から（店舗の回答待ち）">返信待ち</span>` : "",
    listExtra: i => i.reply_count ? `<span class="muted">やり取り ${i.reply_count}</span>` : "",
    detailTitle: i => `${i.user_name || "お客様"}${i.category ? "　" + i.category : ""}`,
    detailMeta: i => [
      `問い合わせ ${esc(i.inquiry_no)}`,
      i.order_no && `注文 ${esc(i.order_no)}`,
      i.item_name && (i.item_url ? `<a href="${esc(i.item_url)}" target="_blank" rel="noopener noreferrer">${esc(i.item_name)}</a>` : esc(i.item_name)),
      i.user_mask_email && `<span title="楽天がマスクしたアドレス">${esc(i.user_mask_email)}</span>`,
    ].filter(Boolean).join(" · "),
    openUrl: st => st.rmesse_url,
    attachWhere: "RMS",
    checkNote: "【要確認】の箇所は楽天市場店の条件・RMS で確かめて書き換えてください。",
    confirmDemo: "デモデータに回答を追加します（楽天には送られません）。よろしいですか？",
    confirmSend: "この回答を楽天のお客様に送信します。送信後は取り消せません。よろしいですか？",
    sentNote: "楽天に送信しました",
  });

  // Amazon：最後の連絡がお客様からなら、24 時間の目安までの残りを出す（20 時間を過ぎたら目立たせる）
  function amazonDue(i) {
    if (!i.awaiting) return "";
    if (!i.awaiting_since) return `<span class="badge blue">返信待ち</span>`;
    const h = (Date.now() / 1000 - i.awaiting_since) / 3600;
    if (h >= 24) return `<span class="badge red" title="Amazon は 24 時間以内の回答を求めています">24 時間超過</span>`;
    if (h >= 20) return `<span class="badge orange" title="Amazon は 24 時間以内の回答を求めています">残り ${Math.max(1, Math.ceil(24 - h))} 時間</span>`;
    return `<span class="badge blue" title="最後の連絡がお客様から（店舗の回答待ち）">返信待ち</span>`;
  }
  const amazonTab = mallInquiryTab({
    tab: "amazon", p: "az", api: "/api/admin/amazon",
    modes: { mail: "メール受信", demo: "デモデータ", off: "未設定" },
    note: st => st.mode === "off"
      ? `Amazon のメール受信が設定されていません。サーバーの環境変数 ${(st.missing || []).join("・")} を設定して再起動してください。`
      : st.mode === "demo"
        ? "メール受信（IMAP）・送信（SMTP）が設定されていないため、デモのメッセージを表示しています（回答は送られません）。"
        : `直近 ${st.sync_days} 日の Amazon の購入者メッセージを ${st.sync_minutes} 分ごとにメールから取得します。回答は「Amazon に送信」を押したときだけ送られます。`,
    offListText: "Amazon のメール受信が設定されていません",
    listTitle: i => `${esc(i.buyer_name || "購入者")}${i.subject ? ` <span class="muted">· ${esc(i.subject)}</span>` : ""}`,
    awaitingBadge: amazonDue,
    listExtra: i => i.message_count > 1 ? `<span class="muted">やり取り ${i.message_count - 1}</span>` : "",
    detailTitle: i => `${i.buyer_name || "購入者"}${i.subject ? "　" + i.subject : ""}`,
    detailMeta: i => [
      `問い合わせ ${esc(i.inquiry_no)}`,
      i.order_no && `注文 ${esc(i.order_no)}`,
    ].filter(Boolean).join(" · "),
    openUrl: st => st.seller_central_url,
    attachWhere: "セラーセントラル",
    msgExtra: m => m.parsed === 0 ? ` · <span title="メッセージ部分を切り出せなかったため、メールの本文全体を表示しています">メール全文</span>` : "",
    checkNote: "【要確認】の箇所は Amazon での条件・セラーセントラルで確かめて書き換えてください。",
    // Amazon のルール：外部へのリンク・連絡先の案内は禁止。気づけるように確認する（送信は止めない）
    checkText: t => !/https?:\/\/|www\.|[\w.+-]+@[\w-]+\.[\w.-]+|0\d{1,4}-\d{1,4}-\d{3,4}/i.test(t)
      || confirm("回答に URL・メールアドレス・電話番号のようなものがあります。Amazon のルールでは購入者を Amazon の外へ案内できません。このまま送信しますか？"),
    confirmDemo: "デモデータに回答を追加します（Amazon には送られません）。よろしいですか？",
    confirmSend: "この回答をメールで Amazon に送り、購入者に届けます。送信後は取り消せません。よろしいですか？",
    sentNote: "Amazon に送信しました（セラーセントラルのメッセージにも残ります）",
  });

  // ---------- 起動 ----------
  if (history.state && history.state.adminView) history.replaceState(null, "");   // 再読み込み時は一覧から
  loadSettings().then(() => { result.hidden = true; });
  loadCategories().then(refreshMonitor);
  rakutenTab.loadStatus();     // v17：タブの未対応の件数
  amazonTab.loadStatus();      // v18
  // v13：通知メールのリンク（/admin?session=会話 ID）から開いたら、その会話を表示する
  const linked = new URLSearchParams(location.search).get("session") || "";
  if (/^[\w-]{1,80}$/.test(linked)) {
    history.replaceState(history.state, "", location.pathname);
    $("#follow").checked = false;
    showTab("monitor");
    openSessionView(linked);
  }
})();
