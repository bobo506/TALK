# Project Progress

## Latest

Updated: 2026-11-29 16:35 (+08:00)
Role: Antigravity 会话（按用户明确授权执行切片 1 编码自测与收尾，搭配独立只读对抗复核子代理）

**当前结论**：**切片 1（前端 4 个 CDN 静态库离线本地化 + `trusted` 本机免密模式同源与 Host 绑定防护）已完成、3 轮独立对抗复核 `APPROVED` 并准备推送至 `origin/codex/terminal-return-codex`**。同时已正式记录上一轮 Antigravity 适配 A–D 与桌面启动器体验修复（`10fe52f`）用户实机人工验收全部通过。

### 1) Current Progress
- **切片 1：离线可用 + 本机安全双补齐（路线图 #1 + #2，已完成并独立复核 `APPROVED`）**：
  - **前端 4 个 CDN 本地化**：`tailwindcss@2.2.19`、`highlight.js@11.11.1`（CSS+JS）、`marked@18.3.0`（UMD）、`dompurify@3.2.7` 已锁定版本本地化至 `web/vendor/` 并附 `MANIFEST.json`（SHA-256 与许可清单），移除悬空 `sourceMappingURL`，`web/index.html` 清零全部外链 CDN，`scripts/build_portable.py` 打包复制与扫描通过。
  - **`trusted` 同源与 Host 绑定校验**：新增 `server/origin_guard.py` 纯 ASGI 中间件 `TrustedOriginMiddleware`（拦截跨站 HTTP `403` 与 WebSocket 握手前 `4003`/HTTP `403`，不缓冲 SSE）、严格 `Origin`/`Sec-Fetch-Site` 解析、防明文 HTTP 无头 DNS Rebinding `GET` 与 `0.0.0.0` Day 过滤、防止默认 loopback `PUBLIC_URL` 导致 LAN/跨端口绕过，并在 `server/main.py` 与 `server/routes/local_shutdown.py`（严禁 `PUBLIC_URL` 回退）落实纵深防御；保持无浏览器头 CLI/MCP/SDK 与 `key` 模式零回归。
- **已完成并人工验收通过**：Antigravity 适配 A–D（`4954e36..e2601c9`）与桌面启动器体验修复（`10fe52f`，含本机 `agent:antigravity-t` 与 Chrome 托盘自动退出）。
- **历史 `v0.1.0` 发布状态（2026-11-18）**：保持不变（https://github.com/bobo506/TALK/releases/tag/v0.1.0 ，详见 `docs/PROGRESS_HISTORY.md`）。

### 2) Open Questions / Pending Confirmation
- **后续改进项授权**：`docs/spec/DEVELOPMENT_ROADMAP.md` 中其余 13 项改进（#3–#15）均未获开工授权，每次仅确认并串行推进 1 个依赖闭环。
- **维护提醒**：未来在 `/api/*` 新增不经 `X-API-Key` 鉴权的公开路由时，须同步登记至 `server/origin_guard.py` 的 `_NON_KEY_AUTH_EXACT_PATHS` / `_NON_KEY_AUTH_PREFIXES`。
- **已知遗留与保留项**：`scripts/talk_desktop.py` 历史 mojibake（未修）；仓库根 5 个既有未跟踪目录（`.codex/`、`.kimi-code/`、`.talk/agents/agent_workbuddy/`、`.workbuddy/`、`Microsoft/`）保持不动。

### 3) Next Plan
1. 从 `docs/spec/DEVELOPMENT_ROADMAP.md` 剩余推荐高性价比批次中择 1 项确认目的、范围、不变项与验收标准后串行推进：
   - **选项 A（分支对齐 + 门面更新，#8 + #12）**：合并 `codex/terminal-return-codex` 至 `main`（清理 37 个已失效 `prunable` 本地 worktree 元数据）+ 替换 `README.md` 两张滞后亮色截图；
   - **选项 B（自动防回归基建，#9 + #10）**：新增轻量 GitHub Actions CI（核心 `pytest` + `ruff`）+ `requirements.lock` + `build_portable.py` 升级 embeddable Python/SHA-256 校验与 `Dockerfile` 对齐；
   - 或从 #3–#7、#11、#13–#15 中任选一项（如 #3 API Key 库内哈希化、#5 `server/db.py` 版本化迁移、#6 运行器探测移出 DB Session + `busy_timeout`）。

### 4) Verification
- **独立对抗复核（`f629f0c7-e75a-4fea-a3aa-b07d315044fb`）**：首审（P1 `PUBLIC_URL` 绕过 + 4×P2）→ 第 2 轮（P1 无头 DNS Rebinding `GET` + P2 `0.0.0.0` Day）→ 集中返修并全量内省 `main.app` 路由依赖 → 第 3 轮定向复验 **`APPROVED`**。
- **自动化回归**：10 套 pytest（`test_origin_guard` / `test_vendor_offline_assets` / `test_auth_trusted` / `test_local_shutdown` / `test_local_workspaces` / `test_websocket::WebSocketTests` / `test_build_portable` / `test_members_auth` / `test_boot_status` / `test_mcp_http`）**104 passed, 69 subtests passed, 0 failed**；核心 3 套 Node UI 套件 **64 pass, 0 fail**；`git diff --check` 退出码 `0`。
- **真实断外网 Chrome 158 离线渲染 E2E**：黑洞代理阻断全部外网后实测加载主页，`tailwindRules=6565`、`hljsCssRules=17`、`externalRes=[]`、`marked` + `DOMPurify`（XSS 清除）+ `hljs.highlightElement` 与同源 WebSocket 全部正常。
- **未验证**：生产服务重启加载及基于新版源码重建便携包。

### 5) Changed Files
- 本轮切片 1：`server/origin_guard.py`、`server/main.py`、`server/routes/local_shutdown.py`、`web/index.html`、`web/vendor/MANIFEST.json`、`web/vendor/tailwind.min.css`、`web/vendor/highlight-github.min.css`、`web/vendor/marked.min.js`、`web/vendor/purify.min.js`、`web/vendor/highlight.min.js`、`tests/test_origin_guard.py`、`tests/test_vendor_offline_assets.py`、`docs/spec/DEVELOPMENT_ROADMAP.md`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。

## Recent Notes
- 完整历史见 `docs/PROGRESS_HISTORY.md`；后续改进明细见 `docs/spec/DEVELOPMENT_ROADMAP.md`；上下文交接见 `docs/HANDOFF_20261118.md`。
- 恢复：新窗口说「继续项目」，先读本文件与规则入口 `AGENTS.md`。
