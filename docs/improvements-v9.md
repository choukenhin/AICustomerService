# AI 客服 改进记录（v9：知识库的手动登录）

> 日期：2026-12-04
> 范围：`backend/kb_manual.py`（新增）、`main.py`、`engine.py`、`admin.html`、`js/admin.js`、`css/admin.css`、`tests/`、`docs/`
> 状态：已实施（对应 `TODO.md` #18 的 FAQ 部分）

## 方针

手动新增和修改的 FAQ 与爬虫数据**分开保存**：爬虫照旧写 `knowledge.json`，手动内容写进 SQLite 的 `kb_manual` 表。读取知识库时（`load_kb()`）把两者**合并**，规则检索和 AI 系统提示词只看到合并后的结果。这样重新抓取不会覆盖手动内容。

## 变更一览

| # | 内容 | 实现 | 测试 |
|---|------|------|------|
| 1 | 新表 `kb_manual`，一行一个操作：`add`（新增 FAQ）、`override`（替换某条爬取 FAQ 的回答）、`hide`（不再使用某条爬取 FAQ）。爬取的 FAQ 没有 ID，用「问题文本规范化后的哈希」（`faq_key`）指定；同一条爬取 FAQ 只能有一个覆盖或隐藏设置（唯一索引） | `kb_manual.py` | `test_kb_manual.py` |
| 2 | 合并规则：手动新增的排在最前（规则检索同分时优先，提示词条数上限时也先进去）；被覆盖的保留原问题、换成手动回答；被隐藏的去掉。合并结果中每条 FAQ 带 `source`（manual / crawl） | `kb_manual.merge` | `test_merge_*` |
| 3 | `load_kb()` 的缓存判断从「文件修改时间」改为「文件修改时间 + DB 路径 + `settings.kb_version`」。手动登录每次修改都把 `kb_version` 加 1，保存后立即生效，不用重启。`knowledge.json` 损坏时继续用上一次读到的爬取数据，并重新合并手动内容 | `main.load_kb`、`kb_manual.bump_version` | `test_load_kb_survives_corrupt_file`、`test_kb_manual_survives_recrawl` |
| 4 | 管理 API：`GET/POST /api/admin/knowledge/manual`、`PATCH/DELETE /api/admin/knowledge/manual/{id}`。会校验必填项、覆盖对象是否存在（404）、重复设置（409）、上限 500 条、字数（问题 300、回答 3000） | `main.py`（`admin_api`） | `test_kb_manual_*` |
| 5 | 管理画面「ナレッジベース」：FAQ 栏新增「＋ FAQ を追加」按钮；每条官网 FAQ 有「回答を上書き」「非表示にする」；新增「手動登録・変更」栏，可编辑、启用/停用、删除，并提示「元の FAQ が見つかりません」 | `admin.html`、`js/admin.js`、`css/admin.css` | 浏览器手动确认 |
| 6 | 客户画面：手动 FAQ 的原文显示「店舗登録の FAQ より」（官网的显示「公式サイト FAQ より」）。v8 的返品规定确认也适用于手动 FAQ | `Engine._kb_fallback` | `test_kb_manual_add_is_used_for_answers` |
| 7 | 系统提示词：手动 FAQ 放在官网 FAQ 前面的独立一节「店舗からの最新情報（最優先）」，并指示内容冲突时以它为准、回答中不提信息来源和「ナレッジベース」等内部用语 | `build_system_prompt` | `test_kb_manual_add_is_used_for_answers`、`test_kb_manual_hide` |

## 浏览器确认（2026-12-04，claude-haiku-5-5）

- 新增「定休日はいつですか？」→ AI 按手动回答作答。
- 覆盖「送料はいくらですか？」的回答 → 「送料はいくらですか？」「送料って無料になる条件ありますか」都按覆盖后的回答作答。
- 起初在每行前加【店舗登録】标记，AI 会在回答里解释「ナレッジベースの【店舗登録】を優先して…」。改成独立一节，并明确禁止内部用语后，不再出现。
- **限制**：「5000円以上買えば送料無料ですか？」仍按特商法页面的原文回答。只覆盖 FAQ，商品说明和店舗情報页面里的同一内容改不到 → `TODO.md` #54。

## 没有做的部分（记入 TODO）

- 覆盖商品说明、店舗情報页面（#54）
- 保存时提示相似 FAQ、中文回答字段、修改历史（#55）
- 业务规则（自由文本写进提示词）（#18 剩余部分）
