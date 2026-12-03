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
  document.querySelectorAll(".tab").forEach(t => t.onclick = () => showTab(t.dataset.tab));
  function showTab(name) {
    activeTab = name;
    document.querySelectorAll(".tab").forEach(x => x.classList.toggle("active", x.dataset.tab === name));
    for (const n of ["monitor", "tickets", "orders", "knowledge", "settings"]) $("#tab-" + n).hidden = n !== name;
    if (name === "monitor") refreshMonitor();
    if (name === "tickets") loadTickets();
    if (name === "orders") loadOrders();
    if (name === "knowledge") loadKnowledge();
    if (name === "settings") loadSettings();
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
  mobileMQ.addEventListener("change", () => { if (!isMobile()) document.body.classList.remove("m-sheet"); });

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
    $("#st-llm").textContent = st.llm;
    $("#st-handover").textContent = st.handover;
    $("#st-tickets").textContent = st.open_tickets;
    $("#tab-ticket-n").hidden = !st.open_tickets;
    $("#tab-ticket-n").textContent = st.open_tickets;
  }

  async function loadSessions() {
    const q = $("#search").value.trim();
    const cat = $("#cat-filter").value;
    let data;
    try { data = await api("GET", "/api/admin/sessions?q=" + encodeURIComponent(q) + "&category=" + encodeURIComponent(cat)); }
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
          <span class="badge">${s.message_count} 件</span>
          ${s.llm_count ? `<span class="badge blue">AI ${s.llm_count}</span>` : ""}
          ${s.status === HANDOVER ? `<span class="badge orange">${HANDOVER}</span>` : ""}
        </div>
      </li>`).join("") : `<li class="muted">${q || cat ? "一致する会話はありません" : "まだ会話がありません。右上の「▶ 自動デモ」または「お客様画面を開く」からお試しください"}</li>`;

    document.querySelectorAll("#session-list li[data-id]").forEach(li => li.onclick = () => {
      $("#follow").checked = false;
      userPicked = false;
      openSessionView(li.dataset.id);
    });
    return data.items;
  }

  async function openSession(id, keepSelection) {
    if (id !== currentId) { selectedMsgId = null; userPicked = false; }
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
    $("#d-meta").textContent = `会話 ${s.id} · 開始 ${fmt(s.created_at)} · ${s.status}` + (s.category ? ` · 分類：${s.category}` : "");

    const box = $("#d-messages");
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    const filterCat = $("#cat-filter").value;
    box.innerHTML = data.messages.map(m => {
      const isBot = m.role === "bot";
      const body = isBot ? sanitizeHtml(m.content) : esc(m.content);   // bot はサニタイズ、お客様はテキスト表示
      const mcat = !isBot && m.meta ? m.meta.category : null;
      const meta = isBot
        ? `回答元：${SOURCE[m.source] || "-"}${m.meta && m.meta.solved ? " · 解決" : ""}`
        : [catBadge(mcat), m.intent && esc(m.intent), m.sentiment && m.sentiment !== "中立" && `<span class="senti">${esc(m.sentiment)}</span>`].filter(Boolean).join(" · ");
      // 要件 F-4：絞り込み中は、その分類のメッセージを強調表示
      const hit = filterCat && mcat === filterCat ? "cat-hit" : "";
      return `<div class="msg ${isBot ? "bot" : "user clickable"} ${hit} ${m.id === selectedMsgId ? "selected" : ""}" data-mid="${m.id}">
        <div class="avatar">${isBot ? "AI" : "客"}</div>
        <div class="bubble-wrap">
          <div class="bubble">${body}</div>
          <div class="meta-line">${fmtTime(m.created_at)}${meta ? " · " + meta : ""}</div>
        </div>
      </div>`;
    }).join("");
    if (atBottom || !keepSelection) box.scrollTop = box.scrollHeight;

    box.querySelectorAll(".msg.user").forEach(el => el.onclick = () => {
      userPicked = true;
      selectMessage(Number(el.dataset.mid));
      openSheet();
    });

    // 既定では最新のお客様メッセージを分析表示
    const users = data.messages.filter(m => m.role === "user");
    if (!userPicked && users.length) selectedMsgId = users[users.length - 1].id;
    selectMessage(selectedMsgId);
    renderSessionTickets(data.tickets);
  }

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

  function renderSessionTickets(list) {
    $("#a-tickets").innerHTML = list && list.length
      ? list.map(t => `<li><div><b>${esc(t.id)}</b> · ${esc(t.reason)} <span class="badge ${t.status === "完了" ? "" : "orange"}">${esc(t.status)}</span></div><div class="muted">${esc(t.detail)}</div></li>`).join("")
      : `<li class="muted">チケットはありません</li>`;
  }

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
    if ($("#follow").checked && items.length && items[0].id !== currentId && !(isMobile() && inDetail())) {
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
    catch (e) { $("#ticket-rows").innerHTML = `<tr><td colspan="6" class="muted">${esc(e.message)}</td></tr>`; return; }
    if (document.activeElement && document.activeElement.classList.contains("status-select")) return; // 変更操作中は更新しない
    $("#ticket-rows").innerHTML = data.items.length ? data.items.map(t => `
      <tr>
        <td data-label="受付番号"><b>${esc(t.id)}</b></td>
        <td data-label="種別">${esc(t.reason)}</td>
        <td data-label="内容">${esc(t.detail)}</td>
        <td data-label="会話"><a href="#" data-sid="${esc(t.session_id)}" class="goto">${esc(t.session_title || t.session_id)}</a></td>
        <td data-label="作成日時" class="muted">${fmt(t.created_at)}</td>
        <td data-label="ステータス">
          <select class="status-select st-${STATUSES.indexOf(t.status)}" data-tid="${esc(t.id)}">
            ${STATUSES.map(s => `<option ${s === t.status ? "selected" : ""}>${s}</option>`).join("")}
          </select>
        </td>
      </tr>`).join("") : `<tr><td colspan="6" class="muted">チケットはありません</td></tr>`;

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

  async function loadKnowledge() {
    try { kbData = await api("GET", "/api/admin/knowledge"); } catch (e) { $("#kb-meta").textContent = e.message; return; }
    $("#kb-source").textContent = $("#kb-source").href = kbData.source || "-";
    $("#kb-meta").textContent = kbData.crawled_at
      ? `取得日時 ${kbData.crawled_at} · FAQ ${kbData.faqs.length} 件 · 商品 ${kbData.products.length} 件 · 店舗情報 ${kbData.pages.length} ページ`
      : "まだ取得していません。右のボタンから取得してください";
    renderKnowledge();
  }

  function renderKnowledge() {
    const q = $("#kb-search").value.trim().toLowerCase();
    const m = s => !q || String(s).toLowerCase().includes(q);
    const faqs = kbData.faqs.filter(f => m(f.q + f.a + f.category));
    const prods = kbData.products.filter(p => m(p.name + p.description + p.categories.join("")));
    const pages = kbData.pages.filter(p => m(p.title + p.text));
    $("#kb-faq-n").textContent = faqs.length;
    $("#kb-prod-n").textContent = prods.length;
    $("#kb-faqs").innerHTML = faqs.map(f => `<details><summary><span class="badge">${esc(f.category)}</span> ${esc(f.q)}</summary><p>${esc(f.a).replace(/\n/g, "<br>")}</p></details>`).join("") || `<p class="muted">なし</p>`;
    $("#kb-products").innerHTML = prods.map(p => `<details><summary>${esc(p.name)} <b class="price">${esc(p.price)}</b></summary>
      <p class="muted">${esc(p.categories.join(" / "))} · ${Object.entries(p.options).map(([k, v]) => esc(k + "：" + v.join("/"))).join(" ")} · <a href="${esc(p.url)}" target="_blank" rel="noopener">商品ページ ↗</a></p>
      <p>${esc(p.description).replace(/\n/g, "<br>")}</p></details>`).join("") || `<p class="muted">なし</p>`;
    $("#kb-pages").innerHTML = pages.map(p => `<details><summary>${esc(p.title)}</summary><p class="muted"><a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(p.url)}</a></p><p>${esc(p.text).replace(/\n/g, "<br>")}</p></details>`).join("") || `<p class="muted">なし</p>`;
  }

  $("#kb-search").oninput = () => kbData && renderKnowledge();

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
      return s;
    } catch (e) { renderChip(null); showResult("err", esc(e.message)); }
  }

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

  // ---------- 起動 ----------
  if (history.state && history.state.adminView) history.replaceState(null, "");   // 再読み込み時は一覧から
  loadSettings().then(() => { result.hidden = true; });
  loadCategories().then(refreshMonitor);
})();
