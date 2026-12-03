# AI 客服 改进记录（v6：订单数据入库・退款转人工）

> 日期：2026-11-27
> 范围：`backend/orders.py`（新增）、`engine.py`、`main.py`、`admin.html`、`js/admin.js`、`css/admin.css`、`js/app.js`、`tests/`、`docs/`
> 状态：已实施

## 变更一览

| # | 内容 | 实现 | 测试 |
|---|------|------|------|
| 1 | 订单・商品从 SQLite 读取，替换 `engine.py` 里写死的 `DEMO_ORDERS`。新增 `products` / `orders` / `order_items` / `order_events` 四张表，启动时自动建表 | `orders.py`、`main.init_db` | `test_orders.py` |
| 2 | engine 只接收带 `get(order_no)` 的 `OrderRepo`：应用中用 `SqliteOrderRepo`（每次查库，engine 有缓存也能立即反映数据变化），测试默认用 `MemoryOrderRepo(DEMO_ORDERS)` | `orders.py`、`Engine.__init__`、`main._set_kb` | `test_sqlite_repo_matches_memory_repo`、`test_order_added_to_db_is_visible_without_restart` |
| 3 | 演示数据：订单为空且从未投入过时投入 100001〜100004（100004 为多商品订单）。开发环境默认投入，生产默认不投入（`SEED_DEMO_ORDERS`）。管理员清空后不会重新投入 | `orders.seed_demo` | `test_demo_orders_seeded_in_development`、`test_demo_seed_runs_once`、`test_no_demo_seed_when_disabled` |
| 4 | 订单卡片列出全部商品明细（商品名 × 数量・小计）和合计 | `Engine._order_card` | `test_multi_item_order_card`、`test_order_card_escapes_item_names` |
| 5 | 防止订单号枚举：订单号不存在时也要求输入邮箱，最后统一回复「注文番号またはメールアドレスが一致しませんでした」，并计入尝试次数（上限 3）。等待邮箱时只输入号码视为更正订单号 | `Engine._lookup_order`、`_ask_email`、`handle` | `test_order_query_button_flow`、`test_unknown_and_wrong_email_answer_the_same`、`test_unknown_order_tries_limited`、`test_verified_after_order_no_correction` |
| 6 | 读库失败（DB 锁等）时不当作「不存在」或「不一致」，提示稍后再试并引导人工 | `Engine._order_error` | `test_repo_error_is_not_reported_as_mismatch` |
| 7 | 配送状况按状态分支：注文受付・発送準備中 → 备货中说明；キャンセル → 已取消说明 | `Engine._h_logistics` | `test_logistics_by_status` |
| 8 | **退款不在聊天中办理**：提到「返金・払い戻し・退款・退钱」即转人工（不问订单号、不做本人确认、不问理由），工单 reason 沿用「返金申請」，分类为「返品・不良」。多轮补充中也判定，永不交给 AI。删除退款理由・确认步骤（以及只为「品質不良」理由存在的强制判定例外） | `REFUND_WORDS`、`_forced_route`、`_h_escalate` | `test_refund_forced_to_human`、`test_defect_refund_is_complaint`、`test_forced_route_while_waiting_email`、`test_refund_creates_handover_ticket` |
| 9 | 升级时清除旧版退款流程中途的会话状态（`sessions.pending` 的 intent 为 refund）；engine 也会丢弃未知流程的 pending | `main.init_db`、`Engine.handle` | `test_init_db_drops_old_refund_pending`、`test_old_refund_pending_is_dropped` |
| 10 | 管理 API：订单列表（邮箱打码）・详情・商品列表・JSON 批量导入（一个事务，任一条不合法则全部不保存，单次 ≤500） | `main.py`（`admin_api`） | `test_admin_order_*`、`test_import_*` |
| 11 | 管理画面新增「注文」标签页：搜索・状态筛选・详情・JSON 文件导入 | `admin.html`、`js/admin.js`、`css/admin.css` | 浏览器手动确认 |
| 12 | 邮箱比对统一为 `orders.email_matches`（忽略大小写和首尾空格），engine 与 `main._update_verified` 共用 | `orders.py` | `test_email_matches`、`test_email_match_ignores_case_and_spaces` |

## v7：转人工只引导到咨询表单（2026-11-27）

用户决定：转人工的方式只允许用お問い合わせフォーム，不显示受付番号，不提供聊天内的人工在线回答。

| # | 内容 | 实现 | 测试 |
|---|------|------|------|
| 13 | 有人対応・返金・返品・クレーム・健康相談的回复只引导到お問い合わせフォーム（带链接）。删除受付番号、营业时间、邮箱地址、「担当者におつなぎします／正在为您转接人工」等文字 | `Engine._form_link`、`_h_human`、`_h_escalate` | `test_handover_guides_to_form_only` |
| 14 | 其它提示中的「「有人対応」とご入力ください」改为直接引导到表单（本人确认失败、订单读取失败、无法识别、愤怒时的道歉、AI 拒答、AI 日上限） | `engine.py`、`agent.REFUSAL_REPLY`、`main.py` | `test_agent_reply_refusal`、`test_stream_history_masks_email_and_refusal_not_solved` |
| 15 | system 提示词：联系工作人员的方式只介绍咨询表单，不说「为您转接」、不发受付番号、不介绍邮件・电话联系 | `main.build_system_prompt` | — |
| 16 | 客户画面的状态栏转人工时不再切换（原为「担当スタッフにおつなぎしています」），始终显示「オンライン」 | `js/app.js` `finishBot` | — |
| 17 | 联系地址不是 http(s) 时不生成链接，只显示文字 | `Engine._form_link` | `test_form_link_without_contact_url` |

- 工单（tickets）仍在后台生成，作为「哪些会话被转给人工」的记录，管理画面的工单列表照常使用；只是不再显示给客户。
- 快捷按钮「有人対応」保留，点击后的回复也是引导到表单。
- `human-handover-requirements.md`（聊天内人工实时接管）标记为不采用。

## 订单号输错后无法更正的修复（2026-11-27）

实际会话记录中发现：客人第一次输入了位数不对的订单号（如「1000001」），之后再输入正确的「100001」，系统也不认识。

原因：
1. 等待订单号时，「1000001」不是 6 位，提取失败；同时它在知识库检索中命中了商品（「1000枚」等），被当成换了话题，订单查询流程被中断并交给 AI。
2. 流程中断后，单独输入「100001」同样命中商品检索，交给 AI，AI 回答「聊天中无法查询订单」。
3. 全角数字「１００００１」被原样提取（`\d` 也匹配全角），和数据库的半角订单号不一致。

| # | 内容 | 实现 | 测试 |
|---|------|------|------|
| 18 | 输入几乎只有数字（5〜20 位，允许空格・连字符和「です」这类 2 个字以内的附加）时视为「想输入订单号」：等待订单号或邮箱时不中断流程，位数不对就提示「ご入力の番号「1000001」は 7 桁です。ご注文番号は 6 桁の数字です」并要求重新输入 | `number_attempt`、`order_no_from_attempt`、`Engine._ask_order_no` | `test_wrong_length_number_stays_in_flow`、`test_wrong_length_number_while_waiting_email`、`test_wrong_then_correct_order_no_full_stack` |
| 19 | 没有进行中的流程时，只输入号码也按订单查询处理，不交给 AI | `Engine.handle`（意图识别前） | `test_number_only_without_flow_is_order_query`、`test_number_after_completed_lookup_uses_verified` |
| 20 | 订单号先做 NFKC 规范化（全角→半角），只匹配半角数字；「100-001」这类带分隔符的 6 位数字也接受 | `extract_order_no`、`order_no_from_attempt` | `test_order_no_normalized` |

句子中的号码（「郵便番号は1234567です」）和 4 位以下的数字不受影响（`test_non_order_numbers_not_hijacked`）。

## 设计决定

- `products` 只作为订单明细引用和后台查看用的商品主数据；聊天中的商品介绍仍使用 `knowledge.json`。
- `order_items` 保存下单时的商品名和单价快照，商品改名・改价不影响历史订单。
- `orders.email` 不允许为空：所有订单都必须本人确认（旧代码中「没有 email 就跳过确认」的分支已删除）。
- 订单数据不随会话保存期限（`RETENTION_DAYS`）删除。
- 暂不提供后台对单条订单的编辑・删除（可通过导入覆盖）。
