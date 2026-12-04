# Bug 清单

> 已确认的 bug。修复后勾选，并写明怎么修的、测试结果。
> 功能上的改进和新需求写在 `TODO.md`，不写在这里。

## 2026-12-04 全代码检查

范围：`backend/*.py`、`js/*.js`、`deploy/`。12 条全部已修复（2026-12-04）。

### 测试结果汇总

| 项目 | 结果 |
|---|---|
| 全部自动测试（`pytest`） | **296 passed**（修复前 267 条，本次新增 29 条，原有测试全部通过） |
| 新增测试 | `test_engine.py` 15 条（B1・B2・B11）、`test_agent.py` 5 条（B3・B4）、`test_api.py` 9 条（B7～B11） |
| 修复前是否能复现 | B1～B4：修复前用脚本跑出错误结果；B8・B9・B11：换回旧实现再跑，确认会出错（数字见各条）；B5・B6・B10・B12：读代码确认，修复后在浏览器或测试里确认 |
| 浏览器确认（临时数据库，端口 8001） | B5・B6・B12 通过（见各条） |

### 正常使用中就会遇到

- [x] **B1 英文单词里的 "hi" 被当成打招呼**
  - 位置：`engine.py` `INTENTS` 的 greeting 关键词 `"hi"`；`_classify` 原来按「是否包含」判断
  - 现象：「white の手袋はありますか」「shipping は何日？」被判为「挨拶」，只回一句问候
  - 修复：新增 `engine.keyword_in()`。只由英文字母、数字组成的关键词，必须作为完整单词出现才算命中；日文、中文仍按包含判断
  - 测试：`test_b1_hi_inside_word_is_not_greeting`（white / shipping / thin / chiyoda 4 例都不再判为挨拶）、`test_b1_real_greeting_still_detected`（hi / Hi! / hello / 「hi、送料を教えて」/ こんにちは 仍判为挨拶）、`test_b1_keyword_in` → **通过**

- [x] **B2 邮箱写在句子里，本人确认失败**
  - 位置：`engine.py` 等待邮箱时，整句话被当作邮箱；`main._update_verified` 也用整句比对
  - 现象：「メールは tanaka@example.com です」→「一致しませんでした」，并用掉 1 次尝试
  - 修复：新增 `engine.extract_email()`（先把全角转半角，再取出句子里的第一个邮箱）。上面两处都改成用取出的邮箱比对。全角「＠」也能识别为邮箱输入
  - 测试：`test_b2_email_inside_sentence_verifies`（4 例：句中、后面紧接日文、全角、大写加空格，全部通过本人确认）、`test_b2_wrong_email_in_sentence_still_fails`（句中写错的邮箱仍判为不一致，并计 1 次）、`test_b2_extract_email` → **通过**。修复过程中，测试发现全角「＠」原来不算邮箱输入，已一起修复

- [x] **B3 AI 回答里的链接把后面的日文也包进去**
  - 位置：`agent.render_llm_text`
  - 修复：网址只匹配 ASCII 字符，不包含括号；句末的 `.,;:!?` 不算进网址
  - 测试：`test_b3_url_stops_at_japanese`、`test_b3_trailing_punctuation_and_brackets_not_in_url`、`test_b3_query_string_kept` → **通过**。原有的 XSS 测试（`test_agent.py`）也全部通过

- [x] **B4 Markdown 链接显示混乱**
  - 位置：`agent.render_llm_text`
  - 修复：先对全文转义，再把 `[文字](https://…)` 转成 `<a>`。只认 http / https 链接
  - 测试：`test_b4_markdown_link`（输出与预期完全一致）、`test_b4_markdown_link_is_safe`（`javascript:` 不会变成链接；文字里的 `<img onerror>`、网址里的 `"onmouseover=` 都被转义）→ **通过**

### 特定条件下出现

- [x] **B5 页面长时间开着不动，之后发不出消息**
  - 位置：`main.purge_old_sessions` 会删除旧会话；`js/app.js` 收到 404 时不换新会话
  - 修复：`app.js` 发消息时如果收到 404，就新建会话、重发一次，并提示「前回の会話の有効期限が切れたため、新しい会話としてお受けしました」。为此 `api()` 抛出的错误带上 `status`
  - 测试（浏览器）：先发一条消息，再用管理 API 删掉这个会话（模拟自动删除），然后再发「いつ発送されますか？」→ 显示上面的提示和正常回答，`sessionStorage` 换成新的会话 ID → **通过**

- [x] **B6 「新しい会話」创建失败时沿用旧会话**
  - 位置：`js/app.js` `newConversation`
  - 修复：新增 `createSession()`，失败时把 `sessionId` 清空。发消息前如果没有会话，先重新创建
  - 测试（浏览器）：让第一次 `POST /api/sessions` 失败，点「新しい会話」→ 保存的会话 ID 变成空，不再是旧 ID；接着发消息 → 自动建了新会话，消息存进新会话；旧会话的消息数没变（2 条）→ **通过**

- [x] **B7 接口测试可能用明文 http 发送 API 密钥**
  - 位置：`main.test_settings`
  - 修复：和保存设置一样，只接受 https:// 开头的地址，其他返回 400
  - 测试：`test_b7_settings_test_rejects_http`（http 地址返回 400，且没有调用 AI；https 地址照常调用）→ **通过**

- [x] **B8 客户评价和管理员处理同时发生时互相覆盖**
  - 位置：`main.feedback`、`main._set_review`（原来都是读出整个 `meta` 再整体写回）
  - 修复：改用 SQLite 的 `json_set` / `json_remove`，一条 UPDATE 只改 `feedback` 或 `review` 这一个键
  - 测试：`test_b8_feedback_and_review_concurrent`（20 条消息，评价和处理同时用 40 个线程写入，两个键都留下、其他键也不丢）、`test_b8_feedback_unknown_message_404` → **通过**
  - 换回旧实现再跑同样的场景：**20 次中有 14 次丢掉了其中一个键**

### 影响很小

- [x] **B9 每日 AI 调用上限可能超出几次**
  - 位置：`main.consume_daily_llm_quota`（原来先查次数再加一，分成两步）
  - 修复：先 INSERT 拿到写锁，再用一条带条件的 UPDATE（未到上限才加一）；更新 0 行就返回 429
  - 测试：`test_b9_daily_quota_is_atomic`（上限 5，30 个线程同时调用 → 正好成功 5 次，计数为 5）→ **通过**
  - 换回旧实现再跑：**30 次全部成功**（上限是 5）

- [x] **B10 客户中途关闭页面时，记录和计费对不上**
  - 位置：`main._stream_turn`
  - 修复：AI 生成到一半时连接断开（`GeneratorExit`），把已经生成的部分作为 AI 回答保存（`source=llm`，保存原文，`solved=false`），处理流程里记「回答中にお客様が切断（途中まで保存）」。费用已经产生，所以不退回当日计数
  - 测试：`test_b10_stream_disconnect_saves_partial_llm`（收到 2 段后断开 → 保存为「駐車場はございません」，来源 llm，当日计数 1）、`test_b10_stream_disconnect_before_ai_text_keeps_rule`（还没生成任何内容就断开 → 不当作 AI 回答）→ **通过**

- [x] **B11 工单编号可能重复，重复的被静默丢弃**
  - 位置：`engine._make_ticket`、`main._persist_turn`（`INSERT OR IGNORE`）
  - 修复：新增 `engine.new_ticket_id()`，格式为「T + 毫秒时间 + 48 位随机数」。保存时如果编号重复，重新生成编号再存（最多 5 次），仍失败就记错误日志
  - 测试：`test_b11_ticket_ids_unique`（连续生成 2 万个，没有重复）、`test_b11_duplicate_ticket_id_is_renumbered`（故意让编号固定，两个会话转人工 → 2 张工单都保存了，编号不同）→ **通过**
  - 旧的编号生成方式连续生成 2 万个：**有 19,973 个重复**。Windows 的 `time.time_ns()` 精度粗，同一毫秒内后面那段数字基本相同。所以短时间内连续转人工时，这个问题比原先估计的更容易出现

- [x] **B12 旧版 iOS（13 及以前）上挂件不工作**
  - 位置：`js/widget.js` `mobileMQ.addEventListener`
  - 修复：浏览器没有 `addEventListener` 时，改用 `addListener`。管理画面 `js/admin.js` 有同样的写法，也一起改了
  - 测试（浏览器）：在 `/widget-demo` 把 `MediaQueryList.prototype.addEventListener` 设为 undefined，模拟旧 Safari，再重新加载 widget.js → 没有报错，按钮出现，`addListener` 被调用 1 次，点按钮后聊天面板正常打开 → **通过**

### 不算 bug（设计取舍，记录备查）

- 「返品について教えて」这种不带问句形式的说法仍转人工（v8：拿不准时转人工）
- 单独输入电话号码会被当成注文番号，提示「位数不对」
- `load_kb` 每次请求都读一次数据库中的版本号（性能问题，不影响结果）
