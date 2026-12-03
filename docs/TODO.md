# 待办事项

> 已决定要做、尚未实施的改动。实施后把对应内容移到 `improvements-vN.md`（改进记录），并在这里删除或勾选。

## 客户画面适配手机（响应式布局）

> 登记：2026-12-03
> 范围：`index.html`、`css/style.css`、`js/app.js`（后端、服务器生成的回复 HTML 不改）
> 状态：待实施
> 前提：只做独立页面（`/`）。若以后要嵌入 iimono.co.jp 做成右下角悬浮窗（PC 小窗 / 手机全屏），另立项目。

### 现状问题

| # | 问题 | 位置 | 手机上的表现 |
|---|---|---|---|
| 1 | 高度用 `height: 100%`，不跟随动态视口 | `style.css` `html, body` | iOS Safari 地址栏/工具栏遮住底部，输入框可能看不见 |
| 2 | 软键盘弹出无处理 | `app.js` | iOS 键盘盖住输入框和最后几条消息；页面被顶起，标题栏滚出屏幕 |
| 3 | 输入框字号 14px | `style.css` `body` / `.composer input` | iOS 聚焦时字号 <16px 会自动放大页面，且不缩回 |
| 4 | 底部隐私说明常驻（3 句） | `index.html` `.privacy` | 360px 宽约占 5–6 行，键盘弹出后可用高度只剩一半左右 |
| 5 | 标题栏挤不下 | `index.html` `.chat-head` | logo 40px + 长标题 +「↻ 新しい会話」在 320–375px 宽时换行、撑高 |
| 6 | 触控目标太小 | `.quick button`（padding 4px）、`.fb-btn`（2px） | 高约 26–29px，低于 44px 建议值，易误触 |
| 7 | `:hover` 在触屏上残留 | `button:hover`、`.fb-btn:hover` | 点过的按钮一直高亮 |
| 8 | 未处理刘海 / Home 条安全区 | — | 横屏、全屏时内容贴进安全区 |
| 9 | 横屏高度只有约 360px | — | 标题栏 + 隐私说明 + 输入框几乎占满，消息区所剩无几 |
| 10 | 头像占宽 | `.avatar` 34px + gap 10px | 窄屏上每条消息少约 44px 宽度 |

注意：

- `style.css` 由客户画面和管理画面共用（`.msg`、`.chat` 等），手机专用规则一律写在 `body.front` 下，避免影响管理画面的监控面板。现有 600px / 860px 两个断点混在一起，借此整理。
- 服务器返回的回复 HTML（`.card`、`.track`、知识库答案、LLM 文本里的链接）都在 `.bubble` 里，继承 `word-break: break-word`；`engine.py` / `agent.py` 中没有表格、`<pre>`、图片等会撑破宽度的标签，回复内容本身无需修改。

### 任务

#### 1. `index.html`

- [ ] viewport 改为 `width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content`
  - `viewport-fit=cover`：可使用 `env(safe-area-inset-*)`
  - `interactive-widget=resizes-content`：Android Chrome 弹出键盘时缩小布局视口（iOS 不支持，靠任务 3 补）
- [ ] 增加 `theme-color`（浅色 `#ffffff` / 深色 `#181c24`，用 `media="(prefers-color-scheme: …)"` 区分）
- [ ] 输入框加 `enterkeyhint="send"`
- [ ] 重置按钮拆成 `<span class="ico">↻</span><span class="lbl"> 新しい会話</span>`，加 `aria-label="新しい会話"`，窄屏只显示图标
- [ ] 隐私说明改为可折叠：一行摘要（例：「個人情報は入力しないでください · 詳細」）+ `<details>` 展开全文（不需要 JS）。备选：全文放进欢迎消息，底部只留一行

#### 2. `css/style.css`

- [ ] 高度：`body.front { height: 100%; height: var(--app-h, 100dvh); }`（`100%` 作后备）
- [ ] `@media (max-width: 600px)` 内（全部限定 `body.front`）：
  - [ ] 标题栏：padding `8px 12px`、gap 8px，logo 高 28px，标题 `nowrap + ellipsis`，`#reset .lbl` 隐藏
  - [ ] 输入区：padding 底部加 `env(safe-area-inset-bottom)`；输入框 `font-size: 16px`；发送按钮 `min-height: 44px`
  - [ ] 消息区：padding `12px 10px`，`overscroll-behavior: contain`
  - [ ] 消息：`.msg { max-width: 100% }`；隐藏用户头像；bot 头像 28px / 字号 12px
  - [ ] 触控目标：`.quick button` padding `8px 14px`，`.feedback .fb-btn` padding `6px 12px`
- [ ] 横屏：`@media (max-height: 500px) and (orientation: landscape)` 隐藏 `.privacy`，压缩标题栏上下 padding
- [ ] hover 效果包进 `@media (hover: hover)`
- [ ] 快捷问题按钮：先保持换行，只把按钮加大。横向滑动一行（`nowrap + overflow-x: auto + scroll-snap`）作为备选，用户可能发现不了后面的按钮，暂不采用
- [ ] 860px 断点（`.msg { max-width: 92% }`、`.panel` 相关）保持不动，不影响管理画面

#### 3. `js/app.js`（主要补 iOS 软键盘）

- [ ] 用 `visualViewport` 跟踪可见高度，写入 CSS 变量 `--app-h`，变化时滚到底部：
  ```js
  const vv = window.visualViewport;
  if (vv) {
    const fit = () => {
      document.documentElement.style.setProperty("--app-h", vv.height + "px");
      msgBox.scrollTop = msgBox.scrollHeight;
    };
    vv.addEventListener("resize", fit); fit();
  }
  ```
- [ ] 输入框 `focus` 时滚到最新消息
- [ ] 自动滚动改为「距底部 <80px 时才跟随」：现在每条消息/每个流式增量都强制滚到底，用户往上翻时会被拉回（PC 也受益）
- [ ] 不写内联脚本/样式，CSP 无需修改

### 验证

- [ ] Chrome DevTools 设备模式：320 / 375 / 390 / 414px 宽 + 横屏
- [ ] **真机**：iOS Safari、Android Chrome（键盘、地址栏伸缩、聚焦放大在模拟器里基本复现不了）。用 `--host 0.0.0.0` 启动，手机连同一局域网访问
- [ ] 回归检查：欢迎消息与快捷按钮、订单查询卡片（`.card` / `.track`）、流式回复中途上翻、评价按钮、深色模式、管理画面监控面板未受影响
- [ ] `pytest` 全部通过（`test_csp_header_present` 等）
