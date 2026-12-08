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
  let inquiryLang = "ja";     // v15：問い合わせ中の会話の言語（確認ダイアログの文言）
  let online = false;
  let brand = { name: "いいもの本舗", botName: "AIサポート" };
  let busy = false;
  let member = null;          // v19：ログイン中の会員 {label}（「たなかさん」等）。非会員は null

  const params = new URLSearchParams(location.search);
  const DEMO = params.get("demo") === "1";
  // v15：お知らせメールのリンク（/?resume=トークン）。トークンは URL から消してから使う
  const RESUME = params.get("resume");
  if (RESUME) {
    params.delete("resume");
    history.replaceState(null, "", location.pathname + (params.toString() ? "?" + params : ""));
  }

  // ---------- EC サイトのチャットウィジェット（js/widget.js）の中で表示されているとき：/?embed=1 ----------
  const EMBED = params.get("embed") === "1" && window.parent !== window;
  if (EMBED) document.body.classList.add("embed");
  // 親ページ（EC サイト）への連絡。中身は種類だけ（会話内容は送らない）なので宛先は限定しない。
  // 埋め込める親ページ自体はサーバーの CSP frame-ancestors（EMBED_ALLOWED_ORIGINS）で制限している。
  // v15：ais:waiting（お問い合わせ中。until = 期限のミリ秒）/ ais:done（お問い合わせの会話を終えた）
  function notifyParent(type, extra) {
    if (EMBED) window.parent.postMessage({ type, ...(extra || {}) }, "*");
  }
  const canHover = window.matchMedia("(hover: hover)").matches;   // スマートフォンでは自動フォーカスしない（キーボードが出るため）
  if (EMBED) {
    $("#close").onclick = () => notifyParent("ais:close");
    document.addEventListener("keydown", e => { if (e.key === "Escape") notifyParent("ais:close"); });
    window.addEventListener("message", e => {
      if (e.source !== window.parent || !e.data || e.data.type !== "ais:open") return;
      markSeen();                                  // 開いた → 担当者の回答は見た
      // 非表示のまま先読みした間はスクロールが効かないので、開いたときに一番下（最新）へ
      scrollToBottom();
      if (canHover) input.focus();
    });
    $("#privacy-more").onclick = () => document.body.classList.add("privacy-open");
  }

  // ---------- v19：会員トークン（EC サイトのログイン状態） ----------
  // widget.js に ais:member-request を送ると、EC サイトから受け取ったトークンを ais:member で返してくる。
  // トークンは 1 回しか使えないので、会話を作る・開き直すたびに求める。返事が無い（古い widget.js・
  // 埋め込みでない）ときは非会員として扱い、以後は待たない。トークンの確認はサーバーが行う。
  let memberSupported = EMBED ? null : false;
  let memberWaiter = null;
  if (EMBED) {
    window.addEventListener("message", e => {
      if (e.source !== window.parent || !e.data || e.data.type !== "ais:member" || !memberWaiter) return;
      const w = memberWaiter;
      memberWaiter = null;
      w({ supported: !!e.data.supported, token: typeof e.data.token === "string" ? e.data.token : null });
    });
  }
  function requestMemberToken() {
    if (memberSupported === false) return Promise.resolve({ supported: false, token: null });
    return new Promise(resolve => {
      const timer = setTimeout(() => {
        memberWaiter = null;
        memberSupported = false;
        resolve({ supported: false, token: null });
      }, 3000);
      memberWaiter = r => { clearTimeout(timer); memberSupported = r.supported; resolve(r); };
      notifyParent("ais:member-request");
    });
  }

  // ---------- 会話の復元（#28）：再読み込み・EC サイト内のページ移動後も、同じタブなら会話を続ける ----------
  const SID_KEY = "ais-session";
  function saveSid(id) {
    try { id ? sessionStorage.setItem(SID_KEY, id) : sessionStorage.removeItem(SID_KEY); } catch (e) {}
  }
  function savedSid() {
    let id = null;
    try { id = sessionStorage.getItem(SID_KEY); } catch (e) {}
    const inq = inquiryRec();
    return id || (inq && inq.id) || null;
  }

  // ---------- v15：お問い合わせ中の会話（タブを閉じても INQUIRY_RESUME_DAYS 日は開ける） ----------
  // localStorage に {id, until, seen} を置く。seen = お客様が見た最後のメッセージ id（未読の数を出すため）
  const INQ_KEY = "ais-inquiry";
  function inquiryRec() {
    try {
      const r = JSON.parse(localStorage.getItem(INQ_KEY) || "null");
      return r && r.id && r.until > Date.now() ? r : null;
    } catch (e) { return null; }
  }
  function setInquiryRec(r) {
    try { r ? localStorage.setItem(INQ_KEY, JSON.stringify(r)) : localStorage.removeItem(INQ_KEY); } catch (e) {}
  }
  function rememberInquiry(days) {
    const old = inquiryRec();
    const until = Date.now() + days * 86400000;
    setInquiryRec({ id: sessionId, until, seen: old && old.id === sessionId ? old.seen || 0 : 0 });
    notifyParent("ais:waiting", { until });
  }
  function forgetInquiry() {
    setInquiryRec(null);
    notifyParent("ais:done");
  }
  function markSeen() {
    const r = inquiryRec();
    if (r && r.id === sessionId && lastId > (r.seen || 0)) setInquiryRec({ ...r, seen: lastId });
  }

  let lastId = 0;            // 表示した最後のメッセージ id（未読の数・markSeen 用）
  // 担当者の回答をどこまで取ったか（/updates?after=）。lastId とは分ける：
  // 担当者が回答した後、次の確認より前にお客様が送信すると、AI の返信の id で lastId が担当者の回答を追い越し、
  // after=lastId では担当者の回答が二度と取れなくなっていた
  let agentAfter = 0;
  let pollTimer = null, pollSec = 30;
  const seeId = id => { if (id && id > lastId) lastId = id; };

  // 確認の間隔は状況で変える（基準 = サーバーの INQUIRY_POLL_SEC。docs/improvements-v15.md）
  // ・担当者の回答が届いてから FAST_MS の間：FAST_SEC 秒（続けての質問・やり取りに早く応える）
  // ・最後の動き（送信・回答・問い合わせ）から 10 分以上：2 倍、60 分以上：4 倍（上限 MAX_SEC 秒。空振りを減らす）
  const FAST_SEC = 10, FAST_MS = 10 * 60000, MAX_SEC = 300;
  let fastUntil = 0, lastActivity = 0;
  function pollDelaySec() {
    const now = Date.now();
    if (now < fastUntil) return Math.min(FAST_SEC, pollSec);
    const idle = now - lastActivity;
    const factor = idle < 10 * 60000 ? 1 : idle < 60 * 60000 ? 2 : 4;
    return Math.min(pollSec * factor, Math.max(pollSec, MAX_SEC));
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      await pollUpdates();
      if (pollTimer) schedulePoll();      // stopPolling 済みなら次は無い
    }, pollDelaySec() * 1000);
  }
  // 動きがあった（お問い合わせの送信・会話の復元・お客様の送信）→ 間隔を基準に戻す
  function pollActivity() {
    lastActivity = Date.now();
    if (pollTimer) schedulePoll();
  }
  function startPolling(sec) {
    if (sec) pollSec = sec;
    lastActivity = Date.now();
    schedulePoll();
  }
  function stopPolling() {
    clearTimeout(pollTimer);
    pollTimer = null;
    fastUntil = 0;
  }
  // 画面が見えていない間は確認しないので、戻ってきたら次の間隔を待たずにすぐ確認する
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && pollTimer) pollUpdates();
  });
  // 担当者の回答を取りに行く（お問い合わせを送信した会話だけ。画面が見えていないときは行わない）
  async function pollUpdates() {
    if (document.hidden || busy || !sessionId) return;
    const sid = sessionId;
    let data;
    try {
      data = await api("GET", `/api/sessions/${encodeURIComponent(sid)}/updates?after=${agentAfter}`);
    } catch (e) {
      if (e.status === 404) { stopPolling(); forgetInquiry(); }
      return;
    }
    if (sid !== sessionId) return;
    for (const m of data.messages) {
      if (m.id <= agentAfter) continue;
      agentAfter = m.id;
      addMsg("agent", m.content, null, m.created_at);    // サーバーが escape 済みの HTML
      seeId(m.id);
      notifyParent("ais:bot");                            // ウィジェットが閉じていれば未読の印
    }
    if (data.messages.length && (!EMBED || document.hasFocus())) markSeen();
    if (!data.inquiry_active) { stopPolling(); return; }
    if (data.messages.length) {
      // 担当者の回答が届いた → しばらく短い間隔で確認する
      fastUntil = Date.now() + FAST_MS;
      pollActivity();
    }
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
  // v15：role = agent は担当者の回答（管理画面で入力され、サーバーが escape した HTML）
  const AVATAR = { bot: "AI", user: "私", agent: "担当" };
  function addMsg(role, html, quick, ts) {
    const div = document.createElement("div");
    div.className = "msg " + role;
    div.innerHTML = `
      <div class="avatar">${AVATAR[role] || ""}</div>
      <div class="bubble-wrap">
        ${role === "agent" ? `<div class="who">担当者より</div>` : ""}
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

  // 一番下までスクロールする。描画（フォント・画像・フォーム）が後から伸びても届くよう、次の描画後にもう一度合わせる
  function scrollToBottom() {
    msgBox.scrollTop = msgBox.scrollHeight;
    requestAnimationFrame(() => { msgBox.scrollTop = msgBox.scrollHeight; });
    stickBottom = true;
  }
  // 一番下を見ている間は、画面の大きさが変わっても一番下に留める
  // （ウィジェットを開くと iframe の大きさが後から戻る・スマートフォンでキーボードが出る等）
  let stickBottom = true;
  msgBox.addEventListener("scroll", () => {
    if (msgBox.clientHeight > 0) stickBottom = msgBox.scrollHeight - msgBox.scrollTop - msgBox.clientHeight < 40;
  });
  window.addEventListener("resize", () => { if (stickBottom) msgBox.scrollTop = msgBox.scrollHeight; });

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
    markSeen();
    pollActivity();                           // お問い合わせ中なら確認の間隔を基準に戻す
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
        finishBot(addMsg("bot", "", null), res, text);
      } catch (e2) {
        if (typing.isConnected) typing.remove();
        addMsg("bot", escapeHtml(e2.message), ["有人対応"]);
      }
    } finally {
      busy = false;
    }
  }

  // bot 返信の最終状態を描画する（HTML・クイック返信・評価・v15：お問い合わせフォーム。question はフォームの初期値）
  function finishBot(div, res, question) {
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
    if (res.form && res.message_id) addInquiryForm(div, res.message_id, res.form, question);
    seeId(res.message_id);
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
          finishBot(botDiv, ev, text);         // 最終 HTML に差し替え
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

  // ---------- v15：チャット内のお問い合わせフォーム ----------
  // 入力欄は DOM で作る（サーバーの HTML に <form> やスクリプトは入れない。CSP：script-src 'self'）。
  const FORM_TEXT = {
    ja: {
      title: "お問い合わせフォーム", body: "ご相談内容", email: "メールアドレス（任意）",
      emailHelp: "担当者から回答が届いたときに、お知らせメールをお送りします（回答の内容はメールに記載しません）。",
      consent: "メールアドレスを回答のお知らせにのみ使うことに同意します（対応の完了後、一定期間で削除します）",
      noEmail: "メールアドレスを入力しない場合、回答はこのチャットに表示されます。同じブラウザでこのページを開いてご確認ください。",
      submit: "送信する", sending: "送信中…", sent: "✓ お問い合わせを送信しました",
      errBody: "ご相談内容を入力してください", errConsent: "メールアドレスの利用への同意にチェックしてください",
      endConfirm: "担当者に問い合わせ中の会話です。新しい会話を始めると、この画面では担当者の回答を確認できなくなります（お知らせメールのリンクも無効になります）。よろしいですか？",
    },
    zh: {
      title: "咨询表单", body: "咨询内容", email: "邮箱（选填）",
      emailHelp: "工作人员回复后，我们会发送通知邮件（邮件中不包含回复内容）。",
      consent: "我同意邮箱仅用于回复通知（处理完成后一段时间内删除）",
      noEmail: "如不填写邮箱，回复将显示在此聊天中。请用同一浏览器打开本页面查看。",
      submit: "提交", sending: "提交中…", sent: "✓ 已提交咨询",
      errBody: "请填写咨询内容", errConsent: "请勾选同意邮箱的使用",
      endConfirm: "此对话正在等待工作人员回复。开始新对话后，将无法在此页面查看回复（通知邮件中的链接也会失效）。确定吗？",
    },
  };
  const formText = lang => FORM_TEXT[lang] || FORM_TEXT.ja;

  function markFormSent(box, T) {
    box.className = "inq inq-sent";
    box.textContent = T.sent;
  }

  function addInquiryForm(botDiv, messageId, form, question) {
    const wrap = botDiv.querySelector(".bubble-wrap");
    if (!wrap) return;
    const T = formText(form.lang);
    inquiryLang = form.lang || "ja";
    const box = document.createElement("div");
    wrap.appendChild(box);
    if (form.status === "sent") return markFormSent(box, T);
    box.className = "inq";
    box.innerHTML = `
      <div class="inq-title"></div>
      <label class="inq-field"><span class="inq-label t-body"></span><textarea rows="3" maxlength="2000"></textarea></label>
      <label class="inq-field"><span class="inq-label t-email"></span><input type="email" maxlength="254" autocomplete="email"></label>
      <div class="inq-help"></div>
      <label class="inq-consent" hidden><input type="checkbox"><span class="t-consent"></span></label>
      <div class="inq-error" hidden></div>
      <button type="button" class="primary inq-send"></button>`;
    // 文言はテキストとして入れる（XSS 回避）
    box.querySelector(".inq-title").textContent = T.title;
    box.querySelector(".t-body").textContent = T.body;
    box.querySelector(".t-email").textContent = T.email;
    box.querySelector(".t-consent").textContent = T.consent;
    const ta = box.querySelector("textarea");
    const mail = box.querySelector('input[type="email"]');
    const consentRow = box.querySelector(".inq-consent");
    const consent = consentRow.querySelector("input");
    const help = box.querySelector(".inq-help");
    const err = box.querySelector(".inq-error");
    const btn = box.querySelector(".inq-send");
    ta.value = (question || "").slice(0, 2000);
    btn.textContent = T.submit;
    const syncEmail = () => {
      const has = !!mail.value.trim();
      consentRow.hidden = !has;
      help.textContent = has ? T.emailHelp : T.noEmail;
    };
    mail.oninput = syncEmail;
    syncEmail();
    const showErr = m => { err.textContent = m; err.hidden = !m; };
    btn.onclick = async () => {
      const body = ta.value.trim(), email = mail.value.trim();
      if (!body) return showErr(T.errBody);
      if (email && !consent.checked) return showErr(T.errConsent);
      showErr("");
      btn.disabled = true;
      btn.textContent = T.sending;
      let res;
      try {
        res = await api("POST", `/api/sessions/${encodeURIComponent(sessionId)}/inquiry`,
                        { message_id: messageId, body, email, consent: consent.checked });
      } catch (e) {
        btn.disabled = false;
        btn.textContent = T.submit;
        if (e.status === 409) return markFormSent(box, T);   // 別のタブで送信済み
        return showErr(e.message);
      }
      markFormSent(box, T);
      addMsg("bot", res.reply, null);                       // 受付のお知らせ（サーバー生成）
      seeId(res.message_id);
      rememberInquiry(res.resume_days);
      startPolling(res.poll_sec);
    };
    msgBox.scrollTop = msgBox.scrollHeight;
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

  // v19：会員は呼び名（ニックネーム「〇〇さん」／姓「〇〇様」）、非会員は「ゲスト様」で呼びかける
  function welcome() {
    msgBox.innerHTML = "";
    const who = member ? escapeHtml(member.label) : "ゲスト様";
    const note = member ? "<br>ログイン中の会員さまは、ご注文番号やメールアドレスの入力なしでご注文状況を確認できます。" : "";
    addMsg("bot",
      `${who}、<b>${escapeHtml(brand.name)}</b>（業務用手袋・ゴミ袋・衛生用品の通販）へようこそ！${escapeHtml(brand.botName)}がご質問にお答えします。${note}<br>日本語・中国語どちらでもご質問いただけます。よくあるご質問はこちら：`,
      ["送料はいくら？", "いつ発送されますか？", "食品に使える手袋は？", "PVC手袋とニトリル手袋の違い",
       member ? "最近のご注文を確認" : "注文照会", "有人対応"]);
  }

  function showStatus() {
    $("#status").innerHTML = online ? `<i class="dot"></i>オンライン` : `<i class="dot gray"></i>オフライン`;
  }

  // 会話を作る。失敗したら sessionId を空にする（bug B6：以前は古い会話 ID が残り、新しい会話のつもりで古い会話に書き込んでいた）
  async function createSession() {
    const { token } = await requestMemberToken();          // v19：ログイン中の会員なら会話に結び付ける
    try {
      const res = await api("POST", "/api/sessions", token ? { member_token: token } : undefined);
      sessionId = res.id;
      member = res.member || null;
    }
    catch (e) { console.warn(e); sessionId = null; }
    saveSid(sessionId);
    return !!sessionId;
  }

  async function newConversation(ask) {
    if (busy) return;
    // v15：担当者に問い合わせ中の会話を終えるときは確認し、お知らせメールのリンクも無効にする（共用 PC 向け）
    const inq = inquiryRec();
    if (inq && inq.id === sessionId) {
      if (ask && !confirm(formText(inquiryLang).endConfirm)) return;
      api("POST", `/api/sessions/${encodeURIComponent(sessionId)}/end`).catch(() => {});
      forgetInquiry();
    }
    stopPolling();
    lastId = 0;
    agentAfter = 0;
    sessionId = null;
    member = null;
    if (online) await createSession();     // v19：会員かどうかで、ようこそメッセージの呼びかけが変わる
    welcome();
    showStatus();
  }

  // 保存しておいた会話を描き直す。期限切れ・削除済みなら false（新しい会話を始める）
  async function restoreConversation(id) {
    let data;
    // v19：EC サイトのログイン状態が、この会話の会員と違えば（別の会員・ログアウト・ログイン）新しい会話にする。
    // お問い合わせ中の会話でも /end は呼ばない（お知らせメールのリンクからは引き続き開ける）
    const tk = await requestMemberToken();
    if (tk.supported) {
      try { await api("POST", `/api/sessions/${encodeURIComponent(id)}/member`, { member_token: tk.token }); }
      catch (e) {
        if (e.status === 409) {                    // 404 等は下の履歴の取得で扱う
          const inq = inquiryRec();
          if (inq && inq.id === id) forgetInquiry();
          saveSid(null);
          return false;
        }
      }
    }
    try { data = await api("GET", `/api/sessions/${encodeURIComponent(id)}/history`); }
    catch (e) {
      const inq = inquiryRec();
      if (inq && inq.id === id) forgetInquiry();      // v15：期限切れ・削除済みのお問い合わせは忘れる
      return false;
    }
    sessionId = id;
    saveSid(id);
    member = data.member || null;
    stopPolling();
    lastId = 0;
    welcome();
    showStatus();
    const prev = inquiryRec();
    let question = "", unseen = 0;
    for (const m of data.messages) {
      if (m.role === "user") {
        addMsg("user", escapeHtml(m.content), null, m.created_at);
        question = m.content;
      } else {
        // サーバーが生成・保存した返信 HTML（agent は担当者の回答）
        const div = addMsg(m.role === "agent" ? "agent" : "bot", m.content, null, m.created_at);
        if (m.role === "bot" && m.solved && m.feedback == null) addFeedback(div, m.id);
        if (m.form) addInquiryForm(div, m.id, m.form, question);
        if (m.role === "agent" && prev && prev.id === id && m.id > (prev.seen || 0)) unseen++;
      }
      seeId(m.id);
    }
    agentAfter = lastId;     // 履歴にある担当者の回答は表示済み。これより新しいものを /updates で取る
    // 評価ボタン・フォームは addMsg のスクロールの後に付くので、最後にまとめて一番下へ
    scrollToBottom();
    if (data.inquiry_active) {
      rememberInquiry(data.resume_days);
      startPolling(data.poll_sec);
      for (let i = 0; i < unseen; i++) notifyParent("ais:bot");   // 閉じている間に届いた担当者の回答
      if (!EMBED) markSeen();
    }
    return true;
  }

  // ---------- イベント ----------
  $("#send").onclick = () => send();
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) send(); });
  $("#reset").onclick = () => newConversation(true);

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
    // v19：埋め込み時は会員かどうかが分かってから、ようこそメッセージを出す（呼びかけが変わるため）
    if (!EMBED) welcome();
    try {
      const status = await api("GET", "/api/status");
      online = !!status.online;
      if (status.shop_name) brand.name = status.shop_name;   // v5 #3：店名は /api/status から
    } catch (e) {
      online = false;
    }
    if (online) {
      // ようこそメッセージも店名つきで描画し直す。自動デモは毎回新しい会話で始める
      let restored = false, resumeError = null;
      if (RESUME) {
        // v15：お知らせメールのリンクから開いた
        try { restored = await restoreConversation((await api("POST", "/api/resume", { token: RESUME })).id); }
        catch (e) { resumeError = e.message; }
      }
      const saved = DEMO ? null : savedSid();
      if (!restored && !(saved && await restoreConversation(saved))) await newConversation(false);
      if (resumeError) addMsg("bot", escapeHtml(resumeError));
    } else {
      welcome();
      $("#status").innerHTML = `<i class="dot gray"></i>オフラインモード`;
    }
    if (EMBED && canHover) input.focus();
    if (DEMO) runDemo();
  })();
})();
