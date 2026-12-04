// ============================================================
// お客様向け画面（薄いクライアント）
//
// 対話処理はすべてサーバー（backend）で行う。
// このスクリプトは、入力を /api/sessions/{id}/turn に送り、返ってきた返信 HTML を表示するだけ。
// 以前はブラウザ側に対話エンジン・ナレッジ・注文データ・LLM 呼び出しがあったが、
// ログ/チケットの偽造（improvements #2）と管理画面の保存型 XSS（#1）を防ぐためサーバーへ移した。
// ============================================================

(function () {
  const $ = s => document.querySelector(s);
  const msgBox = $("#messages");
  const input = $("#input");

  let sessionId = null;
  let online = false;
  let brand = { name: "いいもの本舗", botName: "AIサポート" };
  let busy = false;

  const params = new URLSearchParams(location.search);
  const DEMO = params.get("demo") === "1";

  // ---------- EC サイトのチャットウィジェット（js/widget.js）の中で表示されているとき：/?embed=1 ----------
  const EMBED = params.get("embed") === "1" && window.parent !== window;
  if (EMBED) document.body.classList.add("embed");
  // 親ページ（EC サイト）への連絡。中身は種類だけ（会話内容は送らない）なので宛先は限定しない。
  // 埋め込める親ページ自体はサーバーの CSP frame-ancestors（EMBED_ALLOWED_ORIGINS）で制限している。
  function notifyParent(type) {
    if (EMBED) window.parent.postMessage({ type }, "*");
  }
  const canHover = window.matchMedia("(hover: hover)").matches;   // スマートフォンでは自動フォーカスしない（キーボードが出るため）
  if (EMBED) {
    $("#close").onclick = () => notifyParent("ais:close");
    document.addEventListener("keydown", e => { if (e.key === "Escape") notifyParent("ais:close"); });
    window.addEventListener("message", e => {
      if (e.source === window.parent && e.data && e.data.type === "ais:open" && canHover) input.focus();
    });
    $("#privacy-more").onclick = () => document.body.classList.add("privacy-open");
  }

  // ---------- 会話の復元（#28）：再読み込み・EC サイト内のページ移動後も、同じタブなら会話を続ける ----------
  const SID_KEY = "ais-session";
  function saveSid(id) {
    try { id ? sessionStorage.setItem(SID_KEY, id) : sessionStorage.removeItem(SID_KEY); } catch (e) {}
  }
  function savedSid() {
    try { return sessionStorage.getItem(SID_KEY); } catch (e) { return null; }
  }

  function time(ts) {
    const d = ts ? new Date(ts * 1000) : new Date();
    return d.toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  async function api(method, path, body) {
    let res;
    try {
      res = await fetch(path, {
        method,
        headers: body ? { "content-type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch (e) {
      throw new Error("バックエンドに接続できません。start.bat が起動しているか確認してください");
    }
    let data = null;
    try { data = await res.json(); } catch (e) {}
    if (!res.ok) {
      const d = data && data.detail;
      const err = new Error(typeof d === "string" ? d : `バックエンドエラー（HTTP ${res.status}）`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  // html は 2 種類：お客様の入力（escapeHtml 済みの文字列）と、サーバー生成の返信 HTML（信頼できる）。
  function addMsg(role, html, quick, ts) {
    const div = document.createElement("div");
    div.className = "msg " + role;
    div.innerHTML = `
      <div class="avatar">${role === "bot" ? "AI" : "私"}</div>
      <div class="bubble-wrap">
        <div class="bubble">${html}</div>
        <div class="time">${time(ts)}</div>
      </div>`;
    if (quick && quick.length) {
      const q = document.createElement("div");
      q.className = "quick";
      quick.forEach(label => {
        const b = document.createElement("button");
        b.textContent = label;        // ボタン文言はテキストとして設定（XSS 回避）
        b.onclick = () => send(label);
        q.appendChild(b);
      });
      div.querySelector(".bubble-wrap").appendChild(q);
    }
    msgBox.appendChild(div);
    msgBox.scrollTop = msgBox.scrollHeight;
    return div;
  }

  function showTyping() {
    const d = document.createElement("div");
    d.className = "msg bot typing";
    d.innerHTML = `<div class="avatar">AI</div><div class="bubble-wrap"><div class="bubble"><span></span><span></span><span></span></div></div>`;
    msgBox.appendChild(d);
    msgBox.scrollTop = msgBox.scrollHeight;
    return d;
  }

  async function send(text) {
    text = (text ?? input.value).trim();
    if (!text || busy) return;
    // bug B6：会話の作成に失敗していたら、送信の前にもう一度作る
    if (online && !sessionId) await createSession();
    if (!online || !sessionId) {
      addMsg("user", escapeHtml(text));
      addMsg("bot", "申し訳ございません。ただいまサービスに接続できません。少し時間をおいて、ページを再読み込みしてください。");
      input.value = "";
      return;
    }
    busy = true;
    input.value = "";
    addMsg("user", escapeHtml(text));
    const typing = showTyping();
    try {
      await streamTurn(text, typing);         // #13：SSE で逐次表示
    } catch (e) {
      // ストリーミングが使えない／開始前に失敗 → 通常の /turn にフォールバック
      try {
        let res, renewed = false;
        try {
          res = await api("POST", `/api/sessions/${encodeURIComponent(sessionId)}/turn`, { text });
        } catch (e1) {
          // bug B5：ページを開いたまま時間が経ち、会話がサーバーで削除されていた（404）→ 新しい会話でもう一度送る
          if (e1.status !== 404 || !(await createSession())) throw e1;
          renewed = true;
          res = await api("POST", `/api/sessions/${encodeURIComponent(sessionId)}/turn`, { text });
        }
        if (typing.isConnected) typing.remove();
        if (renewed) addMsg("bot", "前回の会話の有効期限が切れたため、新しい会話としてお受けしました。");
        finishBot(addMsg("bot", "", null), res);
      } catch (e2) {
        if (typing.isConnected) typing.remove();
        addMsg("bot", escapeHtml(e2.message), ["有人対応"]);
      }
    } finally {
      busy = false;
    }
  }

  // bot 返信の最終状態を描画する（HTML・クイック返信・評価）
  function finishBot(div, res) {
    const bubble = div.querySelector(".bubble");
    if (bubble) bubble.innerHTML = res.reply;    // サーバー生成の信頼できる HTML
    const wrap = div.querySelector(".bubble-wrap");
    if (res.quick && res.quick.length && wrap) {
      const q = document.createElement("div");
      q.className = "quick";
      res.quick.forEach(label => {
        const b = document.createElement("button");
        b.textContent = label;
        b.onclick = () => send(label);
        q.appendChild(b);
      });
      wrap.appendChild(q);
    }
    if (res.solved && res.message_id) addFeedback(div, res.message_id);
    notifyParent("ais:bot");                    // チャットウィジェットが閉じていれば、ボタンに未読の印を出す
    // v7：有人対応はお問い合わせフォームの案内だけなので、ヘッダーの状態（オンライン）は切り替えない
  }

  async function streamTurn(text, typing) {
    const res = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/turn/stream`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!res.ok || !res.body) throw new Error("stream unavailable");

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "", botDiv = null, bubble = null, acc = "", done = false;

    const ensureBubble = () => {
      if (!botDiv) {
        if (typing.isConnected) typing.remove();
        botDiv = addMsg("bot", "", null);
        bubble = botDiv.querySelector(".bubble");
      }
    };

    while (true) {
      const { value, done: rdDone } = await reader.read();
      if (rdDone) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();                         // 最後は未完かもしれないので残す
      for (const part of parts) {
        const line = part.split("\n").find(l => l.startsWith("data:"));
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line.slice(5).trim()); } catch (_) { continue; }
        if (ev.type === "delta") {
          ensureBubble();
          acc += ev.text;
          bubble.textContent = acc;            // 増分はテキストとして表示（XSS 回避）
          msgBox.scrollTop = msgBox.scrollHeight;
        } else if (ev.type === "done") {
          ensureBubble();
          finishBot(botDiv, ev);               // 最終 HTML に差し替え
          done = true;
        } else if (ev.type === "error") {
          if (!botDiv) throw new Error(ev.message || "error");
          ensureBubble();
          bubble.textContent = ev.message || "エラーが発生しました";
          done = true;
        }
      }
    }
    if (!done && !botDiv) throw new Error("no response");  // 何も届かず → フォールバック
  }

  // 回答への評価（improvements #7）。解決扱いの回答にだけ表示する。
  function addFeedback(botDiv, messageId) {
    const wrap = botDiv.querySelector(".bubble-wrap");
    if (!wrap) return;
    const fb = document.createElement("div");
    fb.className = "feedback";
    fb.innerHTML = `<span class="fb-label">この回答は役に立ちましたか？</span>`;
    const done = text => { fb.innerHTML = `<span class="fb-label">${escapeHtml(text)}</span>`; };
    [["👍 はい", true], ["👎 いいえ", false]].forEach(([label, helpful]) => {
      const b = document.createElement("button");
      b.className = "fb-btn";
      b.textContent = label;
      b.onclick = async () => {
        try {
          await api("POST", `/api/sessions/${encodeURIComponent(sessionId)}/feedback`,
                    { message_id: messageId, helpful });
          done(helpful ? "ありがとうございます！" : "ご不便をおかけしました。改善に努めます。");
        } catch (e) { done("送信に失敗しました"); }
      };
      fb.appendChild(b);
    });
    wrap.appendChild(fb);
  }

  function welcome() {
    msgBox.innerHTML = "";
    addMsg("bot",
      `<b>${escapeHtml(brand.name)}</b>（業務用手袋・ゴミ袋・衛生用品の通販）へようこそ！${escapeHtml(brand.botName)}がご質問にお答えします。<br>日本語・中国語どちらでもご質問いただけます。よくあるご質問はこちら：`,
      ["送料はいくら？", "いつ発送されますか？", "食品に使える手袋は？", "PVC手袋とニトリル手袋の違い", "注文照会", "有人対応"]);
  }

  function showStatus() {
    $("#status").innerHTML = online ? `<i class="dot"></i>オンライン` : `<i class="dot gray"></i>オフライン`;
  }

  // 会話を作る。失敗したら sessionId を空にする（bug B6：以前は古い会話 ID が残り、新しい会話のつもりで古い会話に書き込んでいた）
  async function createSession() {
    try { sessionId = (await api("POST", "/api/sessions")).id; }
    catch (e) { console.warn(e); sessionId = null; }
    saveSid(sessionId);
    return !!sessionId;
  }

  async function newConversation() {
    if (busy) return;
    welcome();
    showStatus();
    sessionId = null;
    if (online) await createSession();
  }

  // 保存しておいた会話を描き直す。期限切れ・削除済みなら false（新しい会話を始める）
  async function restoreConversation(id) {
    let data;
    try { data = await api("GET", `/api/sessions/${encodeURIComponent(id)}/history`); } catch (e) { return false; }
    sessionId = id;
    welcome();
    showStatus();
    for (const m of data.messages) {
      if (m.role === "user") {
        addMsg("user", escapeHtml(m.content), null, m.created_at);
      } else {
        const div = addMsg("bot", m.content, null, m.created_at);   // サーバーが生成・保存した返信 HTML
        if (m.solved && m.feedback == null) addFeedback(div, m.id);
      }
    }
    return true;
  }

  // ---------- イベント ----------
  $("#send").onclick = () => send();
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) send(); });
  $("#reset").onclick = () => newConversation();

  // デモ：管理画面の「自動デモ」から /?demo=1 で開く
  async function runDemo() {
    const script = ["こんにちは", "送料はいくらですか？", "食品に使える手袋はどれ？", "注文状況を確認したい",
                    "100001", "tanaka@example.com", "注文 100003 を返金したい", "対応が遅すぎる！！！最悪",
                    "有人対応をお願いします"];
    for (const s of script) {
      await new Promise(r => setTimeout(r, 900));
      await send(s);
    }
  }

  // ---------- 起動 ----------
  (async () => {
    welcome();
    try {
      const status = await api("GET", "/api/status");
      online = !!status.online;
      if (status.shop_name) brand.name = status.shop_name;   // v5 #3：店名は /api/status から
    } catch (e) {
      online = false;
    }
    if (online) {
      // ようこそメッセージも店名つきで描画し直す。自動デモは毎回新しい会話で始める
      const saved = DEMO ? null : savedSid();
      if (!(saved && await restoreConversation(saved))) await newConversation();
    } else {
      $("#status").innerHTML = `<i class="dot gray"></i>オフラインモード`;
    }
    if (EMBED && canHover) input.focus();
    if (DEMO) runDemo();
  })();
})();
