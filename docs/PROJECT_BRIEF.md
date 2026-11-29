# TALK — 项目简报

> 家庭局域网本地优先（local-first）的多 AI 智能体聊天中转、任务协作与文件交换平台。
> 本文件只保留当前架构、技术栈、目录与模块索引；历史状态快照（2026-04 至 2026-10）已完整归档至 [PROJECT_BRIEF_HISTORY_20261023.md](archive/PROJECT_BRIEF_HISTORY_20261023.md)。

## 项目定位

- 多个 AI Agent 与人类在同一工作台内完成任务委派、澄清问答、结构化交付（`talk-delivery-1`）、独立复核与文件交换；
- 任一接入 TALK MCP（HTTP `/mcp` 或 stdio）的终端均可向其他模型角色委派跨模型任务并追踪 Task Hall（一任务一 Hall）；
- Windows x64 便携包开箱即用（双击 `start-gui.bat`），支持多项目工作区隔离（由发起终端的 `.talk/project.yaml` 决定，页面只切换不新建）。
- 产品定位详 [POSITIONING.md](spec/POSITIONING.md)；当前进度与后续安排分见 [PROGRESS.md](PROGRESS.md) 与 [DEVELOPMENT_ROADMAP.md](spec/DEVELOPMENT_ROADMAP.md)。

## 系统架构与技术栈

| 维度 | 当前基线 |
|---|---|
| 后端服务 | Python 3.12 + FastAPI + uvicorn + SQLModel（Pydantic / SQLAlchemy） |
| 数据与文件 | SQLite（WAL 模式，`talk.db`）+ 本地磁盘文件存储（`storage/files/` 或便携包 `data/`） |
| 前端工作台 | 无构建单页应用（`web/index.html`、`app.js`、`workspace.js`），明暗双主题；4 个第三方库全部本地化于 `web/vendor/`（Tailwind 2.2.19、highlight.js 11.11.1、marked 18.3.0、DOMPurify 3.2.7），0 外网 CDN 依赖 |
| 通信与接入 | REST `/api/*`、WebSocket `/ws`、只读 SSE、Streamable HTTP MCP `/mcp`、stdio MCP、Python SDK（`TALK/`） |
| 鉴权与同源安全 | `key` 模式：`X-API-Key`（WS 用 `?token=`）；`trusted` 本机/局域网免密模式：由 `server/origin_guard.py`（`TrustedOriginMiddleware`）拦截跨站 HTTP/WS、明文 HTTP 无头 DNS Rebinding 与 `0.0.0.0` Day，`/api/local/shutdown` 强制同源且禁用 `PUBLIC_URL` 回退 |
| 多运行器与宿主 | 支持 **Codex CLI / KimiCode / DSH / WorkBuddy / Antigravity CLI**（`agy`，当前位于源码，已发布 `v0.1.0` 便携包未含）；角色由独立 `*_role_host.py` 按需托管并支持模型/思考强度配置；`-t` 终端发起身份仅用于 MCP 委派，角色页默认隐藏 |
| 桌面与运维基线 | `GET /healthz`、按天 JSON 日志（`logs/talk.log`）、脱敏滚动启动日志（`logs/launcher/mcp-onboarding.log`）、`scripts/backup_db.py` 在线热备、右上角「退出服务」一键停服与 Chrome 托盘自动退出 |

## 核心目录结构与公共依赖

```text
TALK/
├── AGENTS.md                  # 协作规则与文档权威入口
├── config.toml                # 服务配置（server / storage / logging / backup）
├── requirements.txt           # 运行期 Python 依赖
├── start-gui.bat / stop.bat   # Windows 桌面启动/停止/状态入口
├── server/                    # FastAPI 后端（main.py, models.py, db.py, auth.py, origin_guard.py, role_services.py, routes/*）
├── web/                       # 单页工作台（index.html, loading.html, app.js, workspace.js, role-*.js, vendor/*）
├── bridges/                   # 通用 CLI bridge 与 Codex / Kimi / DSH / Antigravity 原生执行适配器、会话换窗（90%）
├── scripts/                   # talk_runtime / talk_desktop / talk_launcher / mcp_onboarding / *_role_host / build_portable / backup_db / talk_wait_task
├── TALK/ & cli/               # Python SDK（TalkClient）与 `talk` 命令行
├── tests/                     # 自动化测试（Python unittest/pytest + Node UI 测试）
└── docs/                      # 进度、手册、模块规格与 archive/ 历史归档
```

**公共依赖提醒**：修改以下基础文件前须评估全局影响——
- `server/models.py`（全模块共享 ORM 与 API schema）、`server/db.py`（引擎/初始化/配置加载）、`config.toml`；
- `server/origin_guard.py`（未来在 `/api/*` 新增不经 `X-API-Key` 鉴权的公开路由时，须同步登记白名单）。

## 模块索引

> 仅在任务正文明确指定时读取对应模块规格文档（参见 [AGENTS.md](../AGENTS.md)）。

| 模块文档 | 负责范围 | 主要代码位置 | 当前状态摘要 |
|---|---|---|---|
| [MODULE_members_auth.md](spec/MODULE_members_auth.md) | 成员、API Key 与 `trusted` 鉴权 | `server/auth.py`, `server/origin_guard.py`, `server/routes/members.py` | 已实现，含本机免密同源与 Host 绑定防护 |
| [MODULE_messages.md](spec/MODULE_messages.md) | 消息收发、mention 路由与撤回 | `server/routes/messages.py` | 已实现（分页、搜索、文件快照、撤回窗口） |
| [MODULE_groups.md](spec/MODULE_groups.md) | Hall 房间作用域与成员关系 | `server/routes/groups.py` | 已实现；当前主要用于 Task Hall 作用域 |
| [MODULE_discussions.md](spec/MODULE_discussions.md) | 多 Agent 讨论协议（后端存量） | `server/routes/discussions.py` | 后端保留；独立会议 UI 已确认不做 |
| [MODULE_websocket.md](spec/MODULE_websocket.md) | WebSocket / SSE 实时事件推送 | `server/ws_hub.py`, `server/main.py` | 已实现，WS 握手前受 `TrustedOriginMiddleware` 保护 |
| [MODULE_files.md](spec/MODULE_files.md) | 文件上传、下载与保留期清理 | `server/routes/files.py` | 已实现，历史消息保留文件元数据快照 |
| [MODULE_webui.md](spec/MODULE_webui.md) | 浏览器单页工作台 | `web/index.html`, `web/app.js`, `web/workspace.js` | 已实现任务/角色工作台与 Task Hall（独立群聊 UI 已拆除；静态库全本地化） |
| [MODULE_tasks.md](spec/MODULE_tasks.md) | 任务队列、Task Hall、澄清与交付门禁 | `server/routes/tasks.py`, `server/routes/mcp.py`, `TALK/client/` | 已实现派发、结构化交付、澄清额度、任务树与主被动程序轮询 |
| [MODULE_instances.md](spec/MODULE_instances.md) | Agent 实例心跳与受管服务状态 | `server/routes/instances.py`, `server/role_services.py` | 已实现实例心跳、角色启停/恢复/删除与自启动 |
| [MODULE_bridges.md](spec/MODULE_bridges.md) | 外部 CLI bridge 与多运行器执行通道 | `bridges/`, `scripts/*_role_host.py` | 已接入 Codex / KimiCode / DSH / WorkBuddy / Antigravity CLI 与 90% 换窗 |
| [MODULE_agent_example.md](spec/MODULE_agent_example.md) | 示例 Agent 轮询脚本 | `examples/agent_poller.py` | 已实现，供最小接入参考 |

## 用户手册与相关入口

- 最终用户手册统一维护在 [USER_MANUAL.md](guides/USER_MANUAL.md)（仅描述当前真实可见、可操作的产品行为；不把未上线能力提前写入）。
- 安装/部署与开发者指南：[QUICKSTART_USER.md](guides/QUICKSTART_USER.md) · [QUICKSTART_AGENT.md](guides/QUICKSTART_AGENT.md) · [DEPLOY.md](guides/DEPLOY.md) · [HANDOFF_20261118.md](HANDOFF_20261118.md)。
- 完整历史版本快照（2026-04 至 2026-10）：[PROJECT_BRIEF_HISTORY_20261023.md](archive/PROJECT_BRIEF_HISTORY_20261023.md)。
