# Project Progress

## Latest

Updated: 2026-11-29 18:05 (+08:00)
Role: Antigravity 会话（按用户明确授权执行切片 3 核心入口文档瘦身归档，搭配独立只读复核子代理）

**当前结论**：**切片 3（路线图 `#11`：核心入口文档 `PROJECT_BRIEF.md` 与 `DEVELOPMENT_ROADMAP.md` 瘦身并将全部历史无损归档至 `docs/archive/`）已完成、独立只读复核 `APPROVED` 并同步推送至 `origin/codex/terminal-return-codex` 与 `origin/main`**。本轮用户已明确 `#9/#10`（CI 与构建链）及 `#3/#5/#6`（底层改造）暂不做，项目当前进入稳定自用状态。

### 1) Current Progress
- **切片 3：核心入口文档瘦身归档（路线图 `#11`，已完成并独立复核 `APPROVED`）**：
  - 将原 `docs/PROJECT_BRIEF.md`（840 行 / 162 KB）完整归档至 `docs/archive/PROJECT_BRIEF_HISTORY_20261023.md`，原 `docs/spec/DEVELOPMENT_ROADMAP.md` 历史段落（646 行）完整归档至 `docs/archive/DEVELOPMENT_ROADMAP_HISTORY_20261118.md`，所有相对链接均无损调整为 0 断链。
  - 重写精简版 `docs/PROJECT_BRIEF.md`（68 行 / 7.2 KB）与 `docs/spec/DEVELOPMENT_ROADMAP.md`（51 行 / 5.7 KB），与当前真实代码与路线图状态完全对齐，显著降低后续新会话读取成本。
- **近期已完成并同步 `main`（均已独立复核 `APPROVED`）**：
  - 切片 2（`7d4d12d`）：`README.md` 3 张亮色截图刷新 + 38 个失效 worktree 清理 + `main`/`origin/main` 纯 fast-forward 对齐（`#12 + #8`）；
  - 切片 1（`a2507eb`）：前端 4 个 CDN 本地化至 `web/vendor/` + `trusted` 本机免密同源与 Host 绑定防护（`#1 + #2`，用户验收通过）；
  - Antigravity 适配 A–D（`4954e36..e2601c9`）与桌面启动器体验修复（`10fe52f`，用户实机验收通过）。
- **历史 `v0.1.0` 发布状态（2026-11-18）**：保持不变（https://github.com/bobo506/TALK/releases/tag/v0.1.0 ，详见 `docs/PROGRESS_HISTORY.md`）。

### 2) Open Questions / Pending Confirmation
- **当前无待办开工项**：`#3/#5/#6/#9/#10` 本轮经用户评估暂不做；其余远期备忘项（`#4/#7/#13/#14/#15`）均未排期，后续按实际使用需要再单独确认范围后开启。
- **维护提醒**：未来在 `/api/*` 新增不经 `X-API-Key` 鉴权的公开路由时，须同步登记至 `server/origin_guard.py` 的 `_NON_KEY_AUTH_EXACT_PATHS` / `_NON_KEY_AUTH_PREFIXES`。
- **已知遗留与保留项**：`scripts/talk_desktop.py` 历史 mojibake（未修）；本地历史分支及仓库根 5 个既有未跟踪目录（`.codex/`、`.kimi-code/`、`.talk/agents/agent_workbuddy/`、`.workbuddy/`、`Microsoft/`）保持不动。

### 3) Next Plan
- 本切片完成独立复核、提交并同步推送至 `codex/terminal-return-codex` 与 `main` 后即告收尾，进入日常稳定使用阶段；后续若出现新需求或打算发布含 Antigravity CLI 的新版便携包，再新开会话按 `docs/spec/DEVELOPMENT_ROADMAP.md` 择项确认。

### 4) Verification
- **归档与链接自检**：两份归档文件 100% 保留历史正文；脚本核查 `docs/PROJECT_BRIEF.md`（22）、`docs/spec/DEVELOPMENT_ROADMAP.md`（6）、两份 `docs/archive/*.md`（326 + 84）及 `AGENTS.md` 全部本地相对链接 0 断链。
- **独立只读复核（`061fad06-2d2e-4658-b0d7-0a149ff8dbdf`）**：**`APPROVED`**——逐行确认两份归档 100% 无损保留（0 非链接差异）、5 份文档共 451 处本地链接 0 断链、技术事实与路线图 15 项全匹配、变更严格限 6 文件、空白与密钥扫描 0 命中。
- **未改/未验证**：本切片纯文档整理，未改动任何代码、配置或测试，未触碰生产服务/DB/Key。

### 5) Changed Files
- 本轮切片 3：`docs/PROJECT_BRIEF.md`、`docs/spec/DEVELOPMENT_ROADMAP.md`、`docs/archive/PROJECT_BRIEF_HISTORY_20261023.md`、`docs/archive/DEVELOPMENT_ROADMAP_HISTORY_20261118.md`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。

## Recent Notes
- 完整历史见 `docs/PROGRESS_HISTORY.md`；精简架构与模块索引见 `docs/PROJECT_BRIEF.md`；后续备忘与边界见 `docs/spec/DEVELOPMENT_ROADMAP.md`；上下文交接见 `docs/HANDOFF_20261118.md`。
- 恢复：新窗口说「继续项目」，先读本文件与规则入口 `AGENTS.md`。
