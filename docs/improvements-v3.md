# AI 客服 改进记录（第四轮复查）

> 日期：2026-11-26
> 范围：v1（`improvements.md`）、v2（`improvements-v2.md`）及第三轮追加项全部完成后的再次复查。
> 状态：下列 8 项已全部修复。测试由 71 项增至 **81 项，全绿**。

| # | 分类 | 问题 | 优先级 | 状态 |
|---|------|------|--------|------|
| 1 | 成本 | AI 每日上限可被「退还」绕过 | 🔴 高 | ✅ |
| 2 | 健壮性 | 流式路径的读状态/处理不在会话锁内（v2 #5 修复不完整） | 🔴 高 | ✅ |
| 3 | 体验/安全 | 已验证订单未被复用；邮箱验证可无限尝试 | 🟠 中 | ✅ |
| 4 | 正确性/可观测 | 第 11 轮起历史以 assistant 开头；LLM 异常被静默吞掉 | 🟠 中 | ✅ |
| 5 | 部署 | Nginx 仍对已删除的 `/api/chat` 限流，turn 接口无专门保护 | 🟡 低 | ✅ |
| 6 | 文档 | README 写 Opus、实际 Haiku；`MODEL` 定义两处 | 🟡 低 | ✅ |
| 7 | 健壮性 | 会话锁清理可能拆散正在获取的锁 | 🟡 低 | ✅ |
| 8 | 卫生 | 工作目录根下遗留 scp 误操作文件和旧 tarball | 🟡 低 | ✅（移至回收站） |

## 详情

1. **每日上限被绕过**：`rate_limit("llm")` 或 `consume_daily_llm_quota()` 抛出的 429 也会执行 `refund_daily_llm_quota()`，导致达到上限后计数被减回，约每两次请求就有一次能调用 Claude；分钟级限流触发时也会把从未扣过的额度退回。
   → 加 `consumed` 标志，只在真正扣除后调用失败时才退还（`/turn` 与 `/turn/stream` 两处）。
2. **流式竞态**：`/turn/stream` 在加锁前就执行了 `_load_turn_state` 和 `engine.handle`。
   → 先用 `_ensure_session` 在开始流式前返回 404；读状态 → 处理 → 保存全部放进 `with session_lock(sid)`，处理主体抽成 `_stream_turn`。
3. **本人验证**：`verified` 虽写入 DB，但 `engine.handle()` 收不到。
   → `handle(text, pending, verified)`，订单类处理器（`ORDER_INTENTS`）跳过已验证订单的邮箱确认；邮箱不一致达到 `MAX_EMAIL_TRIES`（3 次）后终止并引导有人対応。
4. **历史与日志**：`history[-10:]` 在交替历史长度为 21 时以 assistant 开头。
   → `agent.trim_history()` 去掉开头的 assistant；LLM 失败通过 `_log_llm_failure` 以 WARNING（含堆栈）记入 `ai-support` logger。
5. **Nginx**：删除 `/api/chat`，新增 `^/api/sessions/[^/]+/turn(/stream)?$`：40 次/分（与 `TURN_RATE_PER_MIN` 一致）、`proxy_read_timeout 90s`、`proxy_buffering off`。部署时需重新应用 nginx 配置。
6. **模型 ID**：`main.MODEL = agent.MODEL`，README / configuration.md 同步。
7. **会话锁**：`session_lock` 改为带引用计数的上下文管理器，计数归零才从字典移除，不再需要按大小清理。
8. 根目录 `root@47.245.31.103`（`scp` 漏写冒号生成的本地副本）与旧的 `ai-support.tar.gz` 已移至回收站；两者均不含密钥或数据库。

## 新增测试

- `test_api.py`：每日上限不被退还绕过、分钟限流不退额度、LLM 失败退额度并写日志、流式未知会话 404、流式路径下已验证订单不再要邮箱、会话锁用后清理
- `test_engine.py`：已验证订单跳过邮箱、邮箱尝试上限
- `test_agent.py`：`trim_history` 以 user 开头、Agent 实际发送裁剪后的历史
