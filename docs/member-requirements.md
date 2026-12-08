# 会员 / 非会员 区分显示（EC-CUBE 会员联动） 要件定义

> 版本：v0.2（2026-12-08：加第 0 节「第 1 期的决定」，与后面各节不同处以第 0 节为准）
> 状态：**第 1 期已实施**（v19，EC-CUBE 侧用假数据，见第 0 节・`improvements-v19.md`）。第 10 节的待确认事项（EC-CUBE 的版本・托管方式・Web API）确认后做第 2 期
> 范围（预定）：`js/widget.js`、`js/app.js`、`backend/main.py`（会员 API・会话）、`backend/engine.py`（订单照会）、`backend/orders.py`（会员 ID・EC-CUBE 取得）、`admin.html` / `js/admin.js`（会员标记）、EC-CUBE 侧的定制（第 5 节）
> 相关：`improvements-v14.md`（订单照会的失败次数）、`improvements-v15.md`（聊天内表单・会话恢复）、`widget.md`（嵌入方式）、`security.md`

---

## 0. 第 1 期的决定（2026-12-08）

EC-CUBE 侧（令牌接口・会员订单 API）还没有，**第 1 期先在本系统里用假的 EC-CUBE 做**，正式联通（第 2 期）时只换「EC 客户端」和令牌的发行方。

| # | 决定 |
|---|---|
| D-1 | 会员和非会员**只有两处不同**：①订单・配送照会 ②开场白。其他（FAQ・商品・AI 回答・强制转人工・咨询表单）完全相同 |
| D-2 | 非会员照现在的逻辑（订单号 + 邮箱） |
| D-3 | 开场白：非会员加「**ゲスト様**」；会员加「**〇〇さん**」（昵称）。EC-CUBE 标准没有昵称项目，没有昵称时用「**姓＋様**」（例：李様），两者都没有时「会員様」。昵称由服务器验证后返回，画面上转义后显示 |
| D-4 | 会员的订单照会：没有订单号时列出最近的订单（`MEMBER_RECENT_ORDERS` 件），用快捷按钮「注文 100001」选择；本会员的订单不问邮箱；不是本会员的订单走邮箱确认（v14 的次数限制不变） |
| D-5 | 假 EC-CUBE：①令牌发行 = 开发环境专用路由（`/widget-demo` 页面切换「ゲスト / 会員」，`POST /widget-demo/token` 用同一密钥签名）②会员订单 API = `backend/ecshop.py` 的 `DemoEcClient`（演示会员与本系统演示订单 100001～100004 的对应）。**正式环境里这些都不存在，所有人按非会员处理** |
| D-6 | 令牌里不放邮箱（第 1 期用不到；第 4.3 节的表单预填不做） |

### 0.1 流程

```
/widget-demo（开发用的假 EC 页面）上方切换：ゲスト / 会員（たなか）/ 会員（李・昵称なし）/ 会員（まる・注文なし）
  │  切换 = 写入假的登录 Cookie（demo_ec_member）
  │ ① 聊天 iframe 发 ais:member-request → widget.js 调用 data-member-token-url（POST /widget-demo/token）
  │ ② widget.js 用 postMessage 回 ais:member {supported, token}（未设定 token URL 时 supported=false）
  ▼
app.js：
  - 新会话：POST /api/sessions {member_token} → {id, member: {label} | null}
  - 恢复会话：POST /api/sessions/{id}/member {member_token} → 会员相同 → {member}；不同（换人・登出・登录）→ 409 → 开新会话
  - 然后显示开场白（等令牌最多 3 秒；不在 widget 里时不等，按非会员）
  ▼
服务器：验证令牌（HMAC-SHA256・aud・exp・jti 一次性）→ sessions.member_id / member_label / member_at
  ▼
每个回合：member_at 在 MEMBER_SESSION_MINUTES 以内 → 把会员信息交给引擎，并延长 member_at
引擎：订单照会・配送状况 → 会员时向 EC 客户端取「最近的订单」「这个订单是不是本会员的」
```

- 令牌每次建会话都重新取（「新しい会話」按钮也一样），一个令牌只能绑定一次。
- 会员不一致时**不**调用 `/end`（不让邮件里的恢复链接失效），只忘掉本地记录的咨询中会话。
- 通过邮件链接（`/?resume=`）或直接打开 `/` 时取不到令牌：不做会员检查；会员权限过期后按非会员。

### 0.2 演示会员（`DemoEcClient`）

| 会员 ID | 昵称 | 姓 | 订单 | 用来确认 |
|---|---|---|---|---|
| `M0001` | たなか | 田中 | 100001（発送済み）・100003（配達完了）・100004（発送済み・多商品） | 多件订单的列表、不问邮箱 |
| `M0002` | （无） | 李 | 100002（発送準備中） | 无昵称 →「李様」 |
| `M0003` | まる | 丸山 | （无） | 没有订单 |

会员 A 输入 100002（别人的订单）→「会員さまのご注文には見つかりません」→ 邮箱确认。

### 0.3 第 1 期的改动范围

| 文件 | 内容 |
|---|---|
| `backend/ecshop.py`（新） | 令牌签名・验证、`DemoEcClient`、`MemberContext`（引擎用的会员信息）、设定读取 |
| `backend/main.py` | `sessions` 加 `member_id` / `member_label` / `member_at`；`member_tokens_used` 表；`POST /api/sessions` 接受 `member_token`；`POST /api/sessions/{id}/member`；`history` 返回 `member`；`/widget-demo` 的会员切换和假令牌接口（开发环境）；管理画面的会话里显示会员 |
| `backend/engine.py` | 订单照会・配送状况的会员分支（`member` 参数），其他不变 |
| `backend/orders.py` | 表示用 dict 加订单日（列表用） |
| `js/widget.js` | `data-member-token-url`，回应 `ais:member-request` |
| `js/app.js` | 取令牌、建会话时发送、恢复时检查、开场白 |
| `widget-demo.html` / `css/widget-demo.css` | 会员切换栏 |
| `admin.html` / `js/admin.js` | 会话详情显示「会員：〇〇（ID）」 |

### 0.4 设定

| 变量 | 默认 | 说明 |
|---|---|---|
| `MEMBER_TOKEN_SECRET` | 开发环境：启动时随机生成；正式环境：空 = 不做会员识别 | 与 EC-CUBE 共享的签名密钥（32 字节以上） |
| `MEMBER_SESSION_MINUTES` | 30 | 会员权限的有效期（最后验证・最后一次对话起） |
| `MEMBER_RECENT_ORDERS` | 5 | 列表显示的订单件数 |

第 1 期的正式环境没有 EC 客户端（第 2 期做 `EccubeClient`），所以即使设了密钥也按非会员处理。

---

## 1. 背景与目的

### 1.1 现状

- 客户查配送情况时，先输入订单号，再输入邮箱。订单号和邮箱一致才显示（`engine._lookup_order` / `orders.email_matches`）。同一会话里确认过的订单号记在 `sessions.verified`，不再问。
- 订单号错 3 次（`MAX_ORDER_NO_TRIES`）、邮箱错 3 次（`MAX_EMAIL_TRIES`）后，引导到咨询表单（v14）。
- 聊天画面由 `js/widget.js` 以 iframe（`/?embed=1`）嵌入 EC 网站。**聊天的域名和 EC 网站不同**，iframe 读不到 EC 网站的登录 Cookie，所以现在分不清会员和非会员。
- 订单数据在本系统的 `orders` 表（管理画面导入），只按邮箱和客户对应，没有会员 ID。
- EC 网站 iimono.co.jp 用的是 **EC-CUBE**（2026-12-08 确认；版本未确认）。

### 1.2 目的

1. 已登录 EC 网站的**会员**，查订单・配送情况时**不用输入邮箱**，可以从「最近的订单」里直接选。
2. **非会员**（未登录・购入时未注册）维持现在的方式：订单号 + 邮箱。
3. 按会员 / 非会员，欢迎语・快捷按钮・咨询表单等显示稍有不同（第 4 节）。

### 1.3 不做的事

- 聊天窗口里**不做登录**（不输入密码）。会员身份只从 EC-CUBE 的登录状态来。
- 不显示会员的真实姓名・住址・积分等个人信息（共用电脑上可能被别人看到）。开场白只显示**昵称**；没有昵称时显示「姓＋様」（第 0 节 D-3）。
- 不在聊天里修改会员信息・订单（取消・变更地址等仍引导到 EC-CUBE 的 Mypage 或表单）。
- 不改变「退货・退款・投诉・健康相关一定转人工」的规则（`classification-and-rules.md` 第 2 节）。
- 会员信息・订单信息**不发给 AI**（与现在相同）。

---

## 2. 关键问题：怎样可靠地知道「这是哪位会员」

| 方式 | 内容 | 判断 |
|---|---|---|
| EC 页面的 JS 直接把会员 ID・邮箱传给聊天 | 谁都能伪造 | ✗ 不可用（可以冒充别人查订单） |
| **EC-CUBE 服务器生成签名令牌** | EC-CUBE 侧加一个小接口：会员登录中时，用和本系统共享的密钥签名，返回短时有效的令牌。本系统验证签名 | ✓ **采用** |
| 让会员在聊天里再登录一次（OAuth 等） | 体验差，EC-CUBE 标准没有面向会员的 OAuth 提供方 | ✗ 不采用 |

EC-CUBE 一般在自己（或租用）的服务器上运行，可以加定制代码，所以采用签名令牌。**如果是官方云版「ec-cube.co」且不能加定制，本方案不成立**（第 10 节 Q-2）。

---

## 3. 整体流程

```
EC 网站页面（会员已登录）
  │ ① widget.js 调用同一网站的 POST /chat/token（自动带登录 Cookie）
  ▼
EC-CUBE 定制接口：登录中 → 返回签名令牌 {cid, email, exp...}；未登录 → {member:false}
  │ ② widget.js 用 postMessage 把令牌交给聊天 iframe（targetOrigin 指定聊天域名）
  ▼
聊天画面 app.js
  │ ③ POST /api/sessions/{id}/member {token}
  ▼
本系统服务器：验证签名・有效期・一次性 → 会话记为该会员（sessions.member_id）
  │ ④ 会员查订单：按 member_id 找订单（本系统 orders 表 或 EC-CUBE Web API）
  ▼
聊天里显示「最近的订单」按钮 → 选一个 → 显示配送情况（不问邮箱）
```

- 令牌无效・过期・未登录时，**按非会员处理**（不报错，不影响聊天）。
- 直接打开 `/`（不经 widget）时，没有令牌，按非会员处理。

---

## 4. 功能要件

### 4.1 会员识别（M-1）

| 项目 | 要件 |
|---|---|
| 令牌取得 | `widget.js` 在聊天 iframe 发出 `ais:ready` 时（打开窗口・页面加载后预加载时），调用 EC 网站的令牌接口（路径用 `<script data-member-token-url="/chat/token">` 指定，未指定则不做会员识别），得到的结果用 `postMessage({type:"ais:member", token}, BASE)` 交给 iframe。未登录时 `token: null` |
| 等待 | app.js 最多等 3 秒；没收到就按非会员开始 |
| 来源检查 | app.js 只接受 `e.source === window.parent` 且 `e.origin` 在允许的 EC 网站列表（`EMBED_ALLOWED_ORIGINS`，由服务器下发）里的 `ais:member` |
| 服务器验证 | `POST /api/sessions/{id}/member`：签名（HMAC-SHA256，`MEMBER_TOKEN_SECRET`）・`aud`・有效期（`exp`，允许误差 60 秒）・**一次性**（`jti` 用过就拒绝，记到过期为止）。rate_limit，令牌长度上限 2KB |
| 会话记录 | 成功后 `sessions.member_id`、`member_email`、`member_verified_at` |
| 会员权限的有效期 | 最后验证起 `MEMBER_SESSION_MINUTES`（默认 30 分钟）。每次页面加载・打开窗口重新取令牌并刷新。过期后会员功能（订单列表）不可用，按非会员流程（问邮箱） |
| 登录状态变化 | 会话已是会员 A，收到的是会员 B 或「未登录」→ **换新会话**（不继续前一个人的对话）。非会员会话中途登录 → 也换新会话（简单、安全；旧对话的内容不带过去） |
| 会话恢复 | v15 的 `/?resume=`（邮件链接）和 localStorage 的咨询中会话：恢复时**不继承会员权限**，需要重新取令牌 |

### 4.2 订单・配送照会（M-2）

| 场景 | 会员 | 非会员（现状不变） |
|---|---|---|
| 「注文状況を確認したい」等，没有订单号 | 显示最近 `MEMBER_RECENT_ORDERS`（默认 5）件订单的按钮（订单号・订单日・商品摘要・状态），选择后显示详情 | 问订单号 → 问邮箱 |
| 输入了订单号，是本会员的订单 | 直接显示（不问邮箱），记入 `verified` | 问邮箱 |
| 输入了订单号，不是本会员的订单 | 「会員さまのご注文に見つかりません」→ 可能是用别的邮箱以非会员身份购买的，**改走邮箱确认**（现有流程，次数限制相同） | — |
| 没有订单 | 「ご注文履歴がありません」，并提示可以输入订单号 | — |
| 会员权限过期 | 按非会员流程 | — |

- 订单号不存在 / 不属于本会员时，失败次数照 v14 计入 `order_fails`（防止用会员身份试探别人的订单号）。
- 订单详情的显示内容（状态・商品・配送公司・追踪号・经过）与现在相同。

### 4.3 显示的区别（M-3）

| 项目 | 非会员 | 会员 |
|---|---|---|
| 欢迎语 | 现在的内容 | 加一句「ログイン中の会員さまは、ご注文番号やメールアドレスの入力なしでご注文状況を確認できます」。**不显示姓名** |
| 快捷按钮 | 现在的内容 | 加「最近のご注文を確認」 |
| 订单照会的说明 | 加一句「ログインすると注文番号の入力なしで確認できます」（可设定关闭） | — |
| 咨询表单的邮箱 | 自己填（任意） | 预填会员邮箱（可修改） |
| 页头 | — | 小字「会員としてご利用中」（不显示姓名・邮箱） |

文案为草案，实施时确认（第 10 节 Q-7）。语言：日文 / 中文，跟会话语言（与现在相同）。

### 4.4 管理画面（M-4）

- 实时监视・会话详情：显示「会員」标记和会员 ID（邮箱遮挡显示，与订单管理相同的 `mask_email`）。
- 工单：记录会员 ID，担当者可在 EC-CUBE 管理画面查该会员。
- 处理流程（processing flow）里记录「会員確認：OK / 期限切れ / 署名不正」等，不记录令牌本身。

### 4.5 订单数据的取得（M-5）

| 方案 | 内容 | 评价 |
|---|---|---|
| A. 本系统 `orders` 表 + `member_id` | 导入（`POST /api/admin/orders/import`）时带 EC-CUBE 的会员 ID | 最简单；但订单要定期导入，不是最新 |
| **B. EC-CUBE Web API 实时查询**（推荐，待确认） | 新的 `OrderRepo` 实现（`EccubeOrderRepo`）：照会时通过官方 Web API 插件（OAuth2 + GraphQL）按会员 ID・订单号查询，短时缓存（1～5 分钟） | 数据最新，本系统不保存全部订单。**需要确认 API 能否按会员筛选、能否取到追踪号**（Q-4） |
| C. 定期同步 | 定时用 Web API 取最近的订单存入 `orders` | B 不能按会员筛选时的替代 |
| D. 令牌接口顺便返回订单 | EC-CUBE 定制接口返回该会员最近的订单（签名） | Web API 不可用时的替代；EC-CUBE 侧定制变多 |

- 第 1 期先用 A（本系统已有的数据结构 + `member_id`），会员识别和画面先做出来；第 2 期换成 B（或 C / D）。
- EC-CUBE Web API 的 OAuth 是管理员授权（Authorization Code），本系统保存 refresh token（`settings`，不显示在画面上），过期・失败时管理画面显示错误，照会时告诉客户「現在ご注文情報を確認できません」并引导表单。

---

## 5. EC-CUBE 侧的定制（令牌接口）

### 5.1 接口规格

| 项目 | 内容 |
|---|---|
| 路径 | `POST /chat/token`（EC 网站同一域名） |
| 条件 | 请求头 `X-Requested-With: XMLHttpRequest`（防止被其他网站的表单直接调用）；**不设 CORS**（其他域名读不到结果） |
| 响应（登录中） | `{"member": true, "token": "<payload>.<sig>"}`，`Cache-Control: no-store` |
| 响应（未登录） | `{"member": false}` |
| payload | base64url(JSON)：`v`（1）・`aud`（`"ais"`）・`cid`（会员 ID，字符串）・`email`・`iat`・`exp`（iat + 300 秒）・`jti`（随机 128bit） |
| 签名 | base64url(HMAC-SHA256(payload 字符串, 共享密钥))。密钥 32 字节以上，EC-CUBE 和本系统都只放在环境变量里 |

### 5.2 实现例（EC-CUBE 4.2，未测试）

`app/Customize/Controller/ChatTokenController.php`：

```php
<?php
namespace Customize\Controller;

use Eccube\Controller\AbstractController;
use Eccube\Entity\Customer;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\Routing\Annotation\Route;

class ChatTokenController extends AbstractController
{
    /**
     * @Route("/chat/token", name="chat_token", methods={"POST"})
     */
    public function token(Request $request)
    {
        $res = new JsonResponse();
        $res->headers->set('Cache-Control', 'no-store');
        $customer = $this->getUser();
        if (!$request->isXmlHttpRequest() || !$customer instanceof Customer) {
            $res->setData(['member' => false]);
            return $res;
        }
        $b64 = function ($s) { return rtrim(strtr(base64_encode($s), '+/', '-_'), '='); };
        $now = time();
        $payload = $b64(json_encode([
            'v' => 1, 'aud' => 'ais',
            'cid' => (string) $customer->getId(), 'email' => $customer->getEmail(),
            'iat' => $now, 'exp' => $now + 300, 'jti' => bin2hex(random_bytes(16)),
        ]));
        $sig = $b64(hash_hmac('sha256', $payload, getenv('AIS_MEMBER_TOKEN_SECRET'), true));
        $res->setData(['member' => true, 'token' => $payload . '.' . $sig]);
        return $res;
    }
}
```

- 4.3 系（Symfony 6）用 PHP attribute 写路由；2 系・3 系结构不同，要另写（Q-1）。
- 放进 Customize 目录后清缓存。由谁来实施・维护，见 Q-3。

---

## 6. 数据模型（草案）

| 表 | 变更 |
|---|---|
| `sessions` | 加 `member_id TEXT`、`member_email TEXT`、`member_verified_at REAL` |
| `member_token_used`（新） | `jti TEXT PRIMARY KEY, exp REAL`（一次性检查；过期的定时删除） |
| `orders` | 加 `member_id TEXT`（索引）。导入 CSV / JSON 加可选列 `member_id`（方案 A） |
| `tickets` | 加 `member_id TEXT` |

会员信息随会话按 `RETENTION_DAYS` 删除（与现在相同）。

---

## 7. 设定（环境变量，草案）

| 变量 | 默认 | 说明 |
|---|---|---|
| `MEMBER_TOKEN_SECRET` | （空 = 不做会员识别） | 与 EC-CUBE 共享的签名密钥。32 字节以上 |
| `MEMBER_SESSION_MINUTES` | 30 | 会员权限的有效期（最后验证起） |
| `MEMBER_RECENT_ORDERS` | 5 | 「最近的订单」显示件数 |
| `ECCUBE_API_URL` / `ECCUBE_CLIENT_ID` / `ECCUBE_CLIENT_SECRET` | （空） | 第 2 期：EC-CUBE Web API |

widget 侧：`<script src=".../js/widget.js" data-member-token-url="/chat/token" async></script>`。

---

## 8. 安全・个人信息

- 令牌：短时（5 分钟）・一次性・`aud` 固定・签名用常数时间比较（`hmac.compare_digest`）。令牌不写日志・不存数据库（只存 `jti`）。
- 密钥泄漏 = 可以冒充任意会员。只放环境变量；更换时两边同时换（可支持新旧两个密钥并存的过渡期）。
- `postMessage` 双向都指定 targetOrigin / 检查 origin（现在 app.js → 父页面用 `"*"`，只传不含个人信息的通知；会员令牌**只从父页面 → iframe**，指定聊天的 origin）。
- 订单列表只在会员权限有效期内显示。共用电脑：EC-CUBE 退出登录后，下次页面加载会换新会话（4.1）。
- 会员 ID・邮箱・订单内容不发给 AI；`_mask_for_llm` 照旧。
- 管理画面的会员邮箱遮挡显示。

---

## 9. 实施阶段

| 阶段 | 内容 |
|---|---|
| 第 1 期 | M-1 会员识别、M-2 订单照会（方案 A：本系统 `orders` + `member_id`，演示数据带会员 ID）、M-3 显示区别、M-4 管理画面。开发环境用**演示令牌接口**（本系统的开发用路由生成令牌，模拟 EC-CUBE），测试不依赖 EC-CUBE |
| 第 2 期 | M-5 方案 B（EC-CUBE Web API 实时查询）或 C / D。EC-CUBE 侧接口上线、正式环境联通测试 |

### 测试（第 1 期）

- 令牌：正确 / 签名错误 / 过期 / `aud` 不同 / 重复使用 / 格式错误 / 过长 → 只有正确的成为会员，其他按非会员，不报 500。
- 会员：无订单号 → 订单列表；本人的订单号 → 不问邮箱；别人的订单号 → 走邮箱确认，失败次数计入。
- 会员权限过期 → 问邮箱。会员 A → B / 退出登录 → 新会话。
- 非会员：现有测试全部照旧通过。
- app.js：只接受允许 origin 的 `ais:member`；3 秒超时按非会员开始。
- 浏览器：PC・手机，会员 / 非会员的欢迎语・按钮・表单预填。

---

## 10. 待确认事项

| # | 问题 | 影响 |
|---|---|---|
| Q-1 | EC-CUBE 的**版本**（2 系 / 3 系 / 4.0～4.3） | 定制代码的写法；Web API 插件只支持 4 系 |
| Q-2 | **托管方式**：自己 / 租用服务器，还是官方云「ec-cube.co」 | 云版若不能加定制，本方案不成立 |
| Q-3 | EC-CUBE 侧定制（第 5 节）**由谁实施・维护** | 日程；密钥的交接方法 |
| Q-4 | **Web API 插件**：是否已装 / 能否装；能否按会员 ID 筛选订单；能否取到配送公司・追踪号 | M-5 选 B / C / D |
| Q-5 | 配送状态・追踪号在哪里管理（EC-CUBE 出荷管理 / 物流系统 / 其他） | 订单数据的来源 |
| Q-6 | 会员登录后，EC-CUBE 的订单是否都绑定会员（非会员购入后再注册的情况） | 「不是本会员的订单」的比例；文案 |
| Q-7 | 会员用的欢迎语・按钮文案，是否显示「会員としてご利用中」 | M-3 |
| Q-8 | 非会员是否显示「ログインすると…」的提示 | M-3 |

---

## 11. 参考资料

- EC-CUBE4 Web API 插件（受注查询）：https://doc4.ec-cube.net/eccube-api4/query/orders
- EC-CUBE4 的 Web API 介绍（第 62 回 EC-CUBE 関西 UG）：https://speakerdeck.com/okazy/ec-cube4-false-web-api-wohong-tutemiyou-di-62hui-ec-cubeguan-xi-ug
- ※ Web API 的部分信息来自 β 版 / RC 版时期，正式版的功能以官方文档为准。
