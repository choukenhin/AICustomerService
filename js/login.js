// 管理画面ログイン。
// CSP（script-src 'self'）に適合させるため、HTML のインラインスクリプトから外部ファイルへ移した。
document.getElementById("login-form").addEventListener("submit", async e => {
  e.preventDefault();
  const err = document.getElementById("login-error");
  const btn = document.getElementById("login-btn");
  err.hidden = true;
  btn.disabled = true;
  try {
    const res = await fetch("/api/admin/login", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        username: document.getElementById("username").value,
        password: document.getElementById("password").value,
      }),
    });
    if (res.ok) { location.href = "/admin"; return; }
    let msg = "ログインに失敗しました";
    try { const d = await res.json(); if (typeof d.detail === "string") msg = d.detail; } catch (_) {}
    err.textContent = msg;
    err.hidden = false;
  } catch (_) {
    err.textContent = "サーバーに接続できません";
    err.hidden = false;
  } finally {
    btn.disabled = false;
  }
});
