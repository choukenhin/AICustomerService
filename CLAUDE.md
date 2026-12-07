# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

AI chat support demo for the EC site iimono.co.jp: FastAPI + SQLite backend, vanilla HTML/JS frontend (no framework, no build step, no linter). Docs and UI text are Japanese — keep new docs/UI text in Japanese. The bot answers in Japanese or Chinese; a conversation keeps the language of its first turn.

## Commands (PowerShell, from `backend/`)

```powershell
# Run (..\start.bat does the same and creates .venv + installs requirements.txt on first run)
.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload

# Tests (first time: .venv\Scripts\python.exe -m pip install -r requirements-dev.txt)
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe -m pytest tests/test_engine.py
.venv\Scripts\python.exe -m pytest tests/test_api.py::test_csp_header_present

# Rebuild the knowledge base (data/knowledge.json) from iimono.co.jp; also triggerable from the admin UI
.venv\Scripts\python.exe crawler.py
```

- Customer UI `http://localhost:8000`, admin `/admin` (user `admin`, password auto-generated into `backend/data/admin_password.txt`), Swagger `/docs` (hidden when `APP_ENV=production`).
- Opening `index.html` via `file://` does not work — the frontend needs the backend.
- `start.bat` runs with `--reload`. A process started without it (e.g. an older `start.bat`) keeps serving old code on port 8000 after `backend/*.py` edits — check the uvicorn command line before blaming the code.
- Admin tabs: リアルタイム監視 (incl. the 担当者として回答 box, v15) / チケット / 注文 / ナレッジベース (incl. 改善候補) / AI モデル設定 (connection + 利用状況・費用) / メール通知.
- Config is env vars only, optionally from `backend/.env` (real env vars win). `main.py` loads `.env` after importing its modules, so a module that reads env vars at import (`llm_usage`, `notify`) must be re-read right after `_load_dotenv` (see bug B13 in `docs/bug-list.md`). API key precedence: `ANTHROPIC_API_KEY` env → key saved in DB via admin UI (development only). Full list in `docs/configuration.md`.

## Architecture

All conversation logic runs server-side; `js/app.js` is a thin client that posts a turn and renders server-generated HTML (prevents forged logs/tickets and stored XSS). It tries `POST /api/sessions/{id}/turn/stream` (SSE) and falls back to `/turn`.

- `backend/main.py` — FastAPI app: API routes, admin auth (signed cookie), rate limiting, SQLite persistence (`data/app.db`: `sessions`, `messages`, `tickets`, `settings`), security headers/CSP, retention cleanup, startup migration of old data, and `build_system_prompt` (puts the whole knowledge base into the Claude system prompt for caching; no tools). Sends the last 10 messages as history (`_load_history`).
- `backend/engine.py` — rule-based dialogue engine; works with no AI connected. Per message: sentiment → forced human handover for returns/defects/complaints and health topics (`COMPLAINT_WORDS` / `HEALTH_WORDS`; never sent to the LLM; exception: a return/refund *policy* question that matches an official FAQ gets the FAQ text verbatim — `is_policy_question`, `docs/improvements-v8.md`) → order-number extraction (only in order context) → multi-turn slot filling (`sessions.pending`) → intent detection vs. knowledge search → reply → classification → persistence. Every step is recorded as a "processing flow" shown in the admin monitor.
- `backend/agent.py` — Claude calls (`MODEL` / `MODEL_SIMPLE`; `main.py` reads `agent.MODEL`). Output must go through `render_llm_text()` before display. If the LLM call fails, the turn falls back to the rule answer.
- `js/widget.js` — loader the EC site embeds with one `<script>` tag: a launcher button that opens `/?embed=1` in an iframe (lazy-created, or preloaded hidden while an inquiry is waiting; postMessage `ais:close` / `ais:bot` / `ais:open` / v15 `ais:waiting` / `ais:done` only). Only `/` may be framed — CSP `frame-ancestors 'self'` + `EMBED_ALLOWED_ORIGINS`, no `X-Frame-Options`; everything else stays `DENY`. `app.js` keeps the session ID in `sessionStorage` and redraws it via `GET /api/sessions/{id}/history` (expires after `SESSION_RESUME_MINUTES`). See `docs/widget.md`.
- `backend/crawler.py` — builds `data/knowledge.json` (pages in `INFO_PAGES`), respects robots.txt.
- `backend/kb_manual.py` — FAQs added/overridden/hidden in the admin UI live in the `kb_manual` table, never in `knowledge.json` (a re-crawl must not wipe them). `main.load_kb()` merges crawl + manual (`kb_manual.merge`) and rebuilds when the file mtime or `settings.kb_version` changes; engine and `build_system_prompt` only see the merged dict (FAQs carry `source: manual|crawl`). Crawled FAQs are addressed by `faq_key(q)`. See `docs/improvements-v9.md`.
- `backend/kb_gaps.py` — 改善候補 (v11, `docs/improvements-v11.md`): bot replies with 👎 (`meta.feedback = 0`) or unanswered (not solved, not handover, no pending slot, intent 未識別 or LLM refusal, not anger). Status lives in bot `meta.review` (`resolved` / `ignored`; open = absent; generated column `m_review`). The SQL fragments (`GAP_*`) and `gap_kinds()` must stay in sync. Saving a manual FAQ with `source_message_ids` marks them resolved.
- `backend/llm_usage.py` — v12 (`docs/improvements-v12.md`): every AI call (`answer` / `test` / `classify`) writes one `llm_usage` row with the API's `usage` tokens and the cost at the price table `PRICES` (override: `LLM_PRICES_JSON`). Record through `main.record_llm_usage` (never fails the turn); a stream cut off by the customer has no usage, so it is estimated (`estimated = 1`). Admin: `GET /api/admin/llm-usage`, shown in the AI モデル設定 tab. Answers cut at `max_tokens` (`truncated`) are not counted as solved.
- `backend/notify.py` — v13 (`docs/improvements-v13.md`): when an inquiry form is submitted (v15; formerly at handover), `submit_inquiry` queues one admin e-mail in the `notifications` table (outbox; a background thread sends it with retries); the mail carries reason / ticket id / an `/admin?session=` link, never conversation text or customer e-mail. v15 adds `reply_notice` mails to customers, sent only when staff reply (never triggered by customer actions), without reply content. Nothing happens unless `SMTP_HOST` is set. Recipients: `settings.notify_to` (admin UI) else `NOTIFY_EMAIL_TO`; changing them notifies the old recipients. Tests replace `notify.send_mail` and call `notify.process_due`. Setup steps (Google Workspace): `docs/mail-notification.md`.
- `backend/orders.py` — orders/products in SQLite (`orders`, `order_items`, `order_events`, `products`; created by `init_db`). `Engine` only gets an `OrderRepo` (`get(order_no)` → view dict): `SqliteOrderRepo` in `main.py` (reads the DB every call — the engine is cached), `MemoryOrderRepo(DEMO_ORDERS)` by default/in tests. Demo orders 100001–100004 are seeded once into an empty DB unless `SEED_DEMO_ORDERS=0` (default in production). Admin: `/api/admin/orders`, `/orders/{no}`, `/products`, `POST /orders/import`.
- Order lookup requires identity check (order number + email; since v14 an unknown order number is told to the customer and re-asked; failures are counted per conversation in `sessions.order_fails` — `MAX_ORDER_NO_TRIES` unknown numbers / `MAX_EMAIL_TRIES` wrong emails, then form guidance; `docs/improvements-v14.md`). Refunds are never processed in chat: `REFUND_WORDS` force a handover like complaints/health.
- Handover = an in-chat お問い合わせフォーム (v15, `docs/improvements-v15.md`; the external contact-page link is gone). Engine results carry `form: <reason>` (forced handover, 有人対応, anger, order-lookup failures, 未識別); the LLM marks unanswerable replies with a leading `[[NO_ANSWER]]` (`agent.split_no_answer` / `strip_no_answer_stream`) which also shows the form and is not counted as solved. The form is rendered by `app.js` from the bot message's `meta.form`; **tickets are created only when the customer submits it** (`POST /api/sessions/{id}/inquiry`, which also queues the v13 admin mail). Staff reply later, asynchronously, from the admin conversation view (`POST /api/admin/sessions/{id}/reply` → `role='agent'` message); the customer page polls `/updates`, inquiry sessions are resumable for `INQUIRY_RESUME_DAYS` (localStorage), and customers who left an optional email get a content-free "reply arrived" mail with a `/?resume=<token>` link (`resume_tokens`, hash only). No ticket number shown to the customer; no live chat (decided in v7; the old live-handover spec was deleted, see git history). v16 (`docs/improvements-v16.md`): the admin 「AI で下書き」 button calls `POST /api/admin/sessions/{id}/draft` (`draft_rules` + the KB-only prompt `kb_reference_text()`, usage purpose `draft`, counts toward the daily AI limit); the draft is only put into the reply box — staff edit and send it; customer e-mail and order data are never sent to the AI.

### Tests

`tests/test_api.py` sets env vars before importing `main`, with `ANTHROPIC_API_KEY=""` so only the rule path runs; the `client` fixture points `main.DB_PATH` at a tmp file and resets `main.limiter`. LLM paths are tested by monkeypatching `main.current_api_key` and `main._run_llm` — follow that pattern rather than calling the real API.

## Extension conventions (from `docs/development.md`)

- New intent: add `{id, name, keywords}` to `INTENTS` and a `_h_<id>` method in `engine.py` (`Engine._dispatch` calls it). Handlers return `{"ask": slot, "text": ...}` to request input next turn, `{"text": html, "solved": True}` when done, or `{"text": ..., "form": <reason>}` to hand over (v15: shows the in-chat form; the ticket is created when the customer submits it).
- Synonyms: `_DEFAULT_SYNONYMS` in `engine.py`. Canned reply text / store info: `_h_*` handlers and `brand` in `engine.py`; welcome message and quick-question buttons: `welcome` in `js/app.js`; LLM answer rules: `build_system_prompt`.
- Any user input placed into HTML must go through `engine.escape()` (server) / `escapeHtml` (frontend).
- Admin APIs go on `admin_api` (`/api/admin/...`) — login is enforced automatically there. Public APIs must have `rate_limit` and input-size limits.
- `docs/improvements*.md` and `docs/*-requirements.md` are change history / requirement specs — read the relevant one (and `docs/classification-and-rules.md`) before changing classification or human-handover behavior.

`backend/data/` holds runtime data and secrets (`admin_password.txt`, `secret_key`, `app.db`); it is gitignored except `knowledge.json`. Deployment (Alibaba Cloud Tokyo: Ubuntu + Nginx + systemd) is in `docs/deployment.md` and `deploy/`.
