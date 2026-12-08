# AI 客服 改进记录（v18：管理画面「Amazon 問い合わせ」标签页）

> 日期：2026-12-08
> 状态：已实施（用演示数据验证；真实的亚马逊邮件未联通，见第 5 节）
> 范围：`backend/amazon.py`（新）、`backend/notify.py`、`backend/main.py`、`admin.html`、`js/admin.js`、`css/admin.css`、`tests/test_amazon.py`（新）、`deploy/ai-support.env.example`、`docs/`
> 相关：`amazon-inquiry-operation.md`（操作说明，日文）、`improvements-v17.md`（乐天标签页）

## 背景

希望在一个系统里回复各电商平台的客户咨询。乐天有 API（v17）；亚马逊的 SP-API **没有读取・回复买家消息的 API**（Messaging API 只能按订单发规定模板）。亚马逊会把买家消息转发到卖家登记的邮箱（发件人是中转地址 `…@marketplace.amazon.co.jp`），回复这个地址就会经亚马逊送到买家，并留在 Seller Central 的消息记录里。所以亚马逊用邮件接入。

## 已确认的决定（2026-12-08）

| # | 决定 |
|---|---|
| D-1 | 在「楽天問い合わせ」旁新增「Amazon 問い合わせ」标签页 |
| D-2 | 用邮件：IMAP 收、SMTP 回复到中转地址。收件用专用邮箱，在 Seller Central 登记 |
| D-3 | 「完了」只在本系统里管理（亚马逊侧没有接口） |
| D-4 | 附件只显示文件名 |
| D-5 | AI 草稿这次一起做（复用乐天的做法） |

## 功能

| 项目 | 内容 |
|---|---|
| 取得 | `MailClient`：IMAP SSL，文件夹用**只读**打开，`BODY.PEEK[]`（不改已读），不删・不移。只搜中转域名（`AMAZON_RELAY_DOMAINS`）发来的邮件，以及自己的地址发出的邮件（在邮件软件里直接回复的部分，如果在该文件夹里）。记住 UIDVALIDITY 和最后的 UID（`settings.amazon_imap_state`），下次只读新的；1 次最多 200 封 |
| 解析 | `parse_mail`：发件人必须是中转域名（买家）或自己的地址→中转地址（店铺）；其他邮件不保存（计为 `ignored`）。正文优先 text/plain，没有时把 HTML 转成文本。买家消息部分：有亚马逊的分隔线（`Begin message` / `メッセージ:` … `End message` / `メッセージ終了`）就取中间；没有就去掉引用（`>` 行、`… wrote:` 等以下）；都不行就存整封正文并标 `parsed = 0`（画面显示「メール全文」）。订单号 `\d{3}-\d{7}-\d{7}` 从标题或正文取。显示名去掉「- Amazon Marketplace」 |
| 归类 | 同一中转地址 + 同一订单号 → 同一个问い合わせ（`AMZ-` 流水号，`settings.amazon_seq`，删除后也不重号）。没有订单号的邮件归到该买家最新的问い合わせ；先来的无订单号的问い合わせ遇到有订单号的邮件时补上订单号。按 Message-ID 去重 |
| 回复 | 发到该问い合わせ的中转地址（**只允许中转域名**），件名 `Re: <买家最后一封的件名>`，带 `In-Reply-To` / `References`。差出人 `AMAZON_EMAIL_FROM`（Seller Central 登记的地址），SMTP 用 v13 的设定。**发送成功才保存**；失败显示原因、输入保留。未対応 → 対応中 |
| 状态 | 未対応 / 対応中 / 完了，只在本系统。完了后买家来新邮件 → 対応中 |
| 24 小时 | 一览返回 `awaiting_since`（最后是买家时，买家最后一封的时间）；画面 20 小时后显示「残り N 時間」，24 小时后「24 時間超過」 |
| AI 草稿 | `amazon_draft_rules`：同乐天，另加亚马逊规则（不引导到亚马逊外・不宣传・不要求评价）；【要確認：Amazon の条件を確認】/【要確認：セラーセントラルで注文状況を確認】；署名「{店名}」。不发买家名・中转地址・订单号・问い合わせ番号，正文里的订单号也遮掉。用量 `amazon_draft` |
| 发送前检查 | 回复里有 URL・邮箱・电话的样子时，确认框提醒亚马逊的规则（不阻止） |
| 模式 | `mail`（IMAP 3 项 + 差出人 + `SMTP_HOST`）/ `demo`（开发环境未设定：内存里 4 封演示邮件，回复不发出）/ `off`（正式环境未设定：显示缺哪些环境变量） |
| 保存期限 | 随 `RETENTION_DAYS` 删除；邮箱和 Seller Central 的原件不受影响 |

## 代码整理

- `notify.send_mail` 加可选参数 `sender` / `headers`，返回 Message-ID（v13 的调用不变）。
- 下书き材料：乐天和亚马逊共用 `_inquiry_draft_material`（遮挡和要注意判断相同）。
- 画面 JS：乐天和亚马逊共用 `mallInquiryTab(cfg)`，差别写在 cfg 里；乐天的筛选按钮改为 `data-status-filter`。CSS 的 `#rk-…` 改为共用类（`.rk-list` / `.rk-detail` / `.rk-messages`）。手机上详情标题栏的状态・链接换到下一行。

## 5. 未确认・遗留

- **真实邮件未联通**：亚马逊转发邮件的格式（分隔线、件名、订单号的位置、显示名）是按公开信息设想的，要用真实卖家账号收几封确认，不同就改 `parse_mail()`。
- Seller Central「返信不要」、退货・退款・A-to-z 只能在 Seller Central 做。
- 用 SP-API 补充订单信息（商品名等）没做（需要另外申请，涉及买家个人信息的数据保护要求）。
- 同一买家没有订单号的新问题会并入最新的问い合わせ（无法区分）。

## 测试

- `tests/test_amazon.py` 20 条：邮件解析（分隔线・引用・HTML・附件・无 Message-ID・非亚马逊邮件・自己发的回复）、IMAP（只读・PEEK・增量・UIDVALIDITY 变化・密码不出现在错误里・连不上）、发送的邮件头、模式判定、登录要求、取得・去重・归类规则・一览・搜索・详情、回复（收件人・件名・In-Reply-To/References・之后取到自己发的邮件不重复）、发送失败不保存、只发往中转地址、状态（完了后来新邮件 → 対応中）、取得失败显示、正式环境未设定、保存期限删除（删后不重号）、AI 草稿（未接 AI、个人信息不发送、要注意标记）。全部 417 passed。
- 浏览器（开发环境・演示数据）：PC 1400px 一览（「残り 2 時間」显示）・详情・AI 草稿（真实 AI，haiku）・含 URL 时的确认・演示发送；乐天标签页共用代码后的一览・详情；手机 375px 的一览・详情。
