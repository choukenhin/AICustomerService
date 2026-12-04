# AI 客服 改进记录（v11：改善候補 —— 知识缺口闭环的剩余部分）

> 日期：2026-12-04
> 范围：`backend/kb_gaps.py`（新）、`backend/main.py`、`admin.html`、`js/admin.js`、`css/admin.css`、`tests/test_api.py`、`tests/test_kb_gaps.py`（新）、`docs/`
> 状态：已实施（对应 `TODO.md` #19 的剩余部分，一期～三期）

## 背景

v10 能从 👎 的回答直接登录或修改 FAQ，但改完以后那条 👎 还留在列表里，分不清哪些处理过；AI 答不上来的问题也没有入口，不知道哪些问题最常被问到。

## 什么算「改善候補」

| 类型 | 条件 | 计入 |
|---|---|---|
| 👎 回答 | 回复消息 `meta.feedback = 0` | ✅ |
| 答不上来 | 回复 `solved = false` 且 `handover = false`；对应的客户消息没有在等待输入（`pending` 为空）；意图是「未識別」，或 AI 拒绝回答；感情不是「怒り」 | ✅ |
| 规定的转人工 | 返品・投诉・健康・退款・客户要求人工（`handover = true`） | ❌ |
| 等待输入 | 问订单号、邮箱 | ❌ |
| 打招呼、对生气的道歉 | 意图「挨拶」、感情「怒り」 | ❌ |

SQL（`kb_gaps.GAP_*`）和 Python（`kb_gaps.gap_kinds`）各写了一份同样的条件，改的时候两处一起改（`test_gap_kinds_matches_definition` 和 API 测试会互相对照）。

## 处理状态

- 存在回复消息的 `meta.review`：`{"status": "resolved" | "ignored", "at", "action", "manual_id"}`。未处理就是没有这个键。不另建表，会话按保存期限删除时一起删掉。
- 新增虚拟列 `m_review`（`json_extract(meta, '$.review.status')`）和索引。
- 客户再点评价时只改 `feedback`，`review` 保留；反过来也一样。

## 变更一览

| 期 | 内容 | 实现 | 测试 |
|---|---|---|---|
| 一 | 保存 FAQ（POST / PATCH `knowledge/manual`）时带上 `source_message_ids`，那些消息自动变成「対応済み」，并记下是哪条手动登录（`manual_id`）和做了什么（追加・上書き・修正） | `_set_review`、`create_kb_manual`、`update_kb_manual` | `test_faq_from_gap_resolves_messages`、`test_override_from_bad_feedback_resolves` |
| 一 | `POST /api/admin/messages/review`：「対応不要」（`ignored`）、「未対応に戻す」（`open`）、手动标「対応済み」 | `review_messages` | `test_review_ignore_and_reopen` |
| 一 | `GET /api/admin/kb-gaps`：按状态・种类・期间筛选，相同或相似的问题合成一行，按件数排序 | `list_kb_gaps`、`kb_gaps.build_groups` | `test_kb_gaps_definition_and_grouping`、`test_kb_gaps_period_filter` |
| 一 | ナレッジベース页最上方的「改善候補」：每行显示件数・👎/答不上来的件数・其他说法・近い FAQ・最后时间；按钮「会話を見る」「FAQ を追加」「近い FAQ を修正」「対応不要」「未対応に戻す」。从这里保存 FAQ，这一行里的所有消息都会变成対応済み | `admin.html`、`loadGaps`、`openFaqFromGap` | 浏览器确认 |
| 一 | 监视画面：复选框改成下拉框（すべて / 改善候補あり / 👎 未対応 / 👎 すべて / 答えられなかった）；会话列表显示「要改善 n」；会话记录里未处理的显示「FAQ を登録・修正」「対応不要」，已处理的灰色显示「→ 対応済み（FAQ を追加）」和「未対応に戻す」。从改善候補跳过来时，那条消息闪烁并滚到中间 | `gapMark`、`list_sessions?feedback=…`、`get_session` 的 `gap` | `test_sessions_gap_filters_and_stats`、`test_session_detail_marks_gap_kinds` |
| 二 | 统计增加 `gaps_open`（未处理的改善候补数）、`feedback_bad_open`；监视画面的下拉框旁边显示「未対応 n」 | `get_stats` | `test_sessions_gap_filters_and_stats` |
| 二 | 手动登录的 FAQ 显示「改善候補から登録（n 件）」和原来的问题，点击跳到那段会话 | `_manual_sources`、`sourcesHtml` | `test_faq_from_gap_resolves_messages` |
| 三 | 说法不同的问题合并，有 4 种方式可选：①同じ文（全角半角・空格・标点不同也算同一句）②似た言い回し（去掉「ですか・ますか」等句尾后，用 2 字组的 Jaccard 系数 ≥ 0.5 判断）③近い FAQ（按最接近的 FAQ 合并，会话时已匹配到的 FAQ 优先）④AI 分類 | `kb_gaps.build_groups` | `tests/test_kb_gaps.py` |
| 三 | 「AI で分類」：把当前条件下的问题（相同的只发一次，最多 150 句，邮箱地址遮掉）一次发给 AI，让它按「一条 FAQ 能回答的内容」分组并起标题，结果存在 `settings.kb_gap_topics`。没分到的问题按②合并。计入每日 AI 调用上限；输出读不了时返回 502，不覆盖已保存的分类 | `POST/DELETE /api/admin/kb-gaps/topics`、`parse_ai_topics` | `test_kb_gaps_ai_topics`、`test_kb_gaps_ai_masks_email` |

## 判断和取舍

- **近い FAQ 的门槛设为 0.35**：低于回答用的 0.45。实测 0.3 左右经常是无关的 FAQ（例：「ペットは連れて行けますか？」→「最小ロットはどのくらいですか？」0.33），所以不再显示。
- **相似合并很保守**：「宛名を変えたい」和「宛名変更できますか」不会合并（系数 0.12）。说法差别大的，要用「近い FAQ」或「AI 分類」。
- **AI 分類要管理员手动点**：不会自动调用，费用只在点的时候产生。问题文本里写着指令也不照做（系统提示里说明了），而且结果只当标题显示（已转义）。
- **回复和对应的客户消息**：同一轮的两条在一个事务里连续写入，所以用 `u.id = b.id - 1` 来配对（`kb_gaps.JOIN_USER`）。

## 没有做的部分

- AI 回答了、内容却不对，而客户又没点 👎 的情况仍然抓不到（`solved = true`）。要靠评测（#13）或抽查。
- AI 分類的标题按问题文本保存。数据多了以后，新问题要再点一次才会分类。
