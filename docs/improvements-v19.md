# AI 客服 改进记录（v19：会员 / 游客区分 第 1 期）

> 日期：2026-12-08
> 状态：已实施（EC-CUBE 侧用假数据；正式联通是第 2 期，见第 5 节）
> 范围：`backend/ecshop.py`（新）、`backend/main.py`、`backend/engine.py`、`backend/orders.py`、`js/widget.js`、`js/app.js`、`js/admin.js`、`widget-demo.html`、`css/widget-demo.css`、`css/style.css`、`css/admin.css`、`tests/test_member.py`（新）、`deploy/ai-support.env.example`、`docs/`
> 相关：`member-requirements.md`（要件，第 0 节是本次的决定）、`widget.md`、`improvements-v14.md` / `improvements-v15.md`

## 背景

EC 网站 iimono.co.jp 是 EC-CUBE。希望登录中的会员查订单时不用输入邮箱，并按会员 / 游客改变开场白。EC-CUBE 侧的令牌接口和订单 API 还没有，先在本系统里用假的 EC-CUBE 把流程做出来。

## 已确认的决定（2026-12-08）

| # | 决定 |
|---|---|
| D-1 | 会员和游客只有两处不同：订单・配送照会、开场白。其他功能完全相同 |
| D-2 | 游客照现在的逻辑（订单号 + 邮箱） |
| D-3 | 开场白：游客「ゲスト様、…」；会员「〇〇さん、…」（昵称），没有昵称「姓＋様」，都没有「会員様」 |
| D-4 | 会员：没有订单号 → 列出最近的订单（按钮「注文 100001」）；本人的订单不问邮箱；别人的订单走邮箱确认 |
| D-5 | 假 EC-CUBE：`/widget-demo` 切换登录状态 + 假令牌接口；会员订单由 `DemoEcClient` 提供。正式环境全部按游客 |

## 功能

| 项目 | 内容 |
|---|---|
| 会员令牌 | `ecshop.py`：`base64url(JSON).base64url(HMAC-SHA256)`，内容 `v` / `aud`（`ais`）/ `cid` / `nick` / `name` / `iat` / `exp` / `jti`。验证签名（常数时间比较）・用途・有效期（发行到期限最多 10 分钟，时钟误差 60 秒）・会员 ID 形式；昵称・姓去掉控制字符、最多 20 字。**一次性**：绑定会话时把 `jti` 记入 `member_tokens_used`（过期后删除）。令牌不正、过期、用过 → 按游客，不报错 |
| 令牌的传递 | 聊天 iframe 每次建会话・恢复会话时发 `ais:member-request`；`widget.js` 有 `data-member-token-url` 时 `POST` 该 URL（同域，带登录 Cookie，`X-Requested-With`），用 `ais:member {supported, token}` 回给聊天的 origin。3 秒没回应（旧的 widget.js 等）→ 按游客，以后不再等 |
| 建会话 | `POST /api/sessions {member_token}` → `{id, member: {label} | null}`；`sessions.member_id` / `member_label` / `member_at` |
| 恢复会话 | `POST /api/sessions/{id}/member {member_token}`：登录状态与会话相同 → 200；不同（换会员・登出・登录）→ 409，画面开新会话。不一致时不消耗令牌；咨询中的会话只忘掉本地记录，不调用 `/end`（邮件链接仍可用）。邮件链接或直接打开 `/` 时取不到令牌，不检查 |
| 有效期 | `member_at` 起 `MEMBER_SESSION_MINUTES`（默认 30 分钟）；会员每说一句话就延长；过期后订单照会按游客流程，`history` 的 `member` 为 null |
| 订单照会（引擎） | `Engine.handle(member=)`，只影响 `order_query` / `logistics`。没有订单号 → `_member_orders`：最近 `MEMBER_RECENT_ORDERS` 件（订单号・订单日・状态・商品）+ 按钮；有订单号 → `_lookup_order` 先问 EC 客户端「是不是本会员的」，是就直接显示，不是就「ログイン中の会員さまのご注文には見つかりませんでした」+ 邮箱确认（v14 的次数限制照旧）。EC 读取失败 →「確認できません」（不说找不到）。处理流程记录「会員」步骤 |
| 开场白 | `app.js`：嵌入时先确认会员再显示；会员加一句「ご注文番号やメールアドレスの入力なしで…」，快捷按钮「注文照会」→「最近のご注文を確認」。呼び名由服务器返回、`escapeHtml` 后显示 |
| 管理画面 | 会话一览「会員」徽章；会话详情「会員：たなかさん（M0001）」/「ゲスト」 |
| 假 EC-CUBE | `DemoEcClient`：M0001 たなか（100001・100003・100004）、M0002 昵称なし・李（100002）、M0003 まる（无订单）。`/widget-demo` 上方黑色栏切换（Cookie `demo_ec_member`，HttpOnly），`POST /widget-demo/token` 代替 EC-CUBE 的 `/chat/token`。开发环境的签名密钥未设定时启动时随机生成 |
| 正式环境 | 第 1 期没有 EC 客户端 → `ecshop.enabled()` 为 False，全员游客；`/widget-demo` 系列路由不存在 |

## 代码整理

- `orders.build_view` 的表示用 dict 加 `ordered_at` / `ordered`（列表用的订单日）。
- `_page()` 可以替换占位符（开发用页面的会员切换栏）。

## 5. 未确认・遗留（第 2 期）

- EC-CUBE 的版本・托管方式・定制由谁做・Web API 能否按会员取订单（`member-requirements.md` 第 10 节 Q-1～Q-8）。
- 正式的 EC 客户端（`EccubeClient`）和 EC-CUBE 侧的 `/chat/token`（第 5 节有 4.2 的示例）。
- EC-CUBE 标准没有昵称项目：要昵称需要在 EC-CUBE 加字段，否则显示「姓＋様」。
- 游客订单照会仍读本系统的 `orders` 表（管理画面导入）；会员订单来自 EC 客户端。第 2 期统一为 EC-CUBE 的数据。
- 同一浏览器标签里直接打开 `/`（不经 widget）会恢复该标签的会话，会员有效期内显示会员的呼び名（正式环境聊天域名与 EC 不同，不会和 EC 页面共用）。

## 测试

- `tests/test_member.py` 28 条：令牌（往返・呼び名规则・签名错・其他密钥・过期・用途错・期限过长・会员 ID 不正・格式错・过长・控制字符）、建会话（会员・无令牌・不正令牌）、一次性、恢复时的会员检查（同一会员・换会员・登出・游客→登录・不一致不消耗令牌・404）、`history` 的 `member`、会员订单列表和选择、开场白按钮、配送状况・直接说订单号、别人的订单走邮箱、无订单的会员、游客流程不变、过期、对话延长有效期、EC 故障、正式环境无效、处理流程和管理 API、使用过的令牌删除、假 EC 页面（登录切换・令牌接口・no-store・未知 ID）、表示用 dict 的订单日。全部 445 passed。
- 浏览器（开发环境 `/widget-demo`）：PC 1400px 游客开场白「ゲスト様」→ 切换会员たなか → 新会话「たなかさん」→「最近のご注文を確認」→ 列表 → 选择 100004 显示订单（不问邮箱）→ 换页后会话继续 → 切换李 →「李様」、100001 走邮箱确认 → 登出 →「ゲスト様」；手机 375px 的开场白・订单列表。管理画面的会员徽章只用 API 测试确认，浏览器未看。
