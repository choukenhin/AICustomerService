# AI 客服 改进记录（v8：返品・返金的「规定确认」用 FAQ 回答）

> 日期：2026-12-04
> 范围：`backend/engine.py`、`tests/test_engine.py`、`docs/classification-and-rules.md`
> 状态：已实施

## 背景

`_forced_route()` 只要看到 `COMPLAINT_WORDS` / `REFUND_WORDS` 里的词就转人工。结果「返品できますか？」这类**只是询问规定**的问题也被转走，知识库里现成的 FAQ「返品できますか？」永远显示不出来，客户只能去填表单。

## 变更一览

| # | 内容 | 实现 | 测试 |
|---|------|------|------|
| 1 | 返品・返金的**规定确认**（不是针对自己订单的申请）如果和官网 FAQ 一致，就直接显示 FAQ 原文，后面附一句「已购商品请通过お問い合わせフォーム提交」。不转人工、不建工单、**不交给 AI**（只显示官网原文） | `is_policy_question()`、`Engine._policy_faq()`、`Engine.handle` | `test_return_policy_question_answered_by_faq` |
| 2 | 判定条件（拿不准时一律转人工）：① 出现的强制词只能是 `POLICY_TOPIC_WORDS`（返品・返金・交換・不良品・破損 等），含クレーム・苦情・壊れ・不具合 等仍转人工；② 是疑问句（`POLICY_QUESTION_MARKS`）；③ 不含申请或已发生事件的表达（`INCIDENT_MARKS`：したい・お願い・届いた・ました・我想・收到 等），也不含订单号这类 4 位以上数字；④ 情感不是「怒り」或「ネガティブ」；⑤ 一致的 FAQ 本身是返品・返金・取消类话题（不拿无关 FAQ 来回答） | 同上 | `test_return_request_still_forced_to_human` |
| 3 | 没有一致的 FAQ（例：「返金の規定を教えてください」，官网没有返金 FAQ）→ 和以前一样转人工，不推测着回答 | `Engine._policy_faq` | `test_policy_question_without_matching_faq_goes_to_human` |
| 4 | 订单查询流程中（等待订单号时）问规定，也用 FAQ 回答，并结束该流程 | `Engine.handle` | `test_policy_question_during_order_flow` |
| 5 | 分类保持「返品・不良」（统计口径不变），处理方式记为「自動回答」；处理流程里记录「規定の確認 → 公式 FAQ の原文で回答」 | `categorize`（未改） | `test_return_policy_question_answered_by_faq` |

## 没有改的部分

- **健康・皮肤相关（`HEALTH_WORDS`）仍然一律转人工**。「ラテックスアレルギーでも使える手袋は？」这类问题本质是问商品，但回答涉及安全，而且知识库里没有人工审核过的相关 FAQ，所以暂不放开（`test_health_forced_to_human` 加了这条例句）。放开的条件记在 `TODO.md`。
- 中文提问（「可以退货吗？」）显示的是日文 FAQ 原文 + 中文表单引导。返品话题不交给 AI，所以不翻译。
