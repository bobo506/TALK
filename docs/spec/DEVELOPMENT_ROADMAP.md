# TALK 后续开发安排与产品边界

> 本文件只保留当前后续可选改进项与长期已定产品边界，**不构成自动开工授权**；每项启动前须按 [AGENTS.md](../../AGENTS.md) 说明目的、范围、不变项与验收标准并获明确确认。
> 2026-09 至 2026-11-18 的历史待办、排期调整与阶段决策流水账已完整归档至 [DEVELOPMENT_ROADMAP_HISTORY_20261118.md](../archive/DEVELOPMENT_ROADMAP_HISTORY_20261118.md)。

## 一、2026-11 项目全面体检改进清单状态

### 已完成（2026-11-24 至 2026-11-29）

| 批次 / 编号 | 内容 | 状态与提交 |
|---|---|---|
| 前置（切片 A–D + 启动器修复） | Antigravity CLI 全链路适配（MCP 自动接入、`agy` 执行通道、3 模型与思考强度约束、受管宿主与代理脱敏）+ Chrome 托盘自动退出与 MCP 脱敏诊断日志 | 已完成，用户实机人工验收通过（`4954e36..e2601c9`、`10fe52f`） |
| 切片 1（`#1 + #2`） | 前端 4 个 CDN 静态库本地化至 `web/vendor/`（含 `MANIFEST.json`）+ `trusted` 本机免密模式 `TrustedOriginMiddleware` 同源与 Host 绑定防护 | 已完成，独立对抗复核 `APPROVED`，用户验收通过（`a2507eb`） |
| 切片 2（`#8 + #12`） | 隔离沙箱统一刷新 `README.md` 全部 3 张亮色截图 + `git worktree prune` 清理 38 个失效 worktree + `main`/`origin/main` 纯 fast-forward 对齐 | 已完成，独立只读复核 `APPROVED`（`7d4d12d`） |
| 切片 3（`#11`） | 核心入口文档瘦身归档（`PROJECT_BRIEF.md` 与本文件历史流水账无损移入 `docs/archive/`，入口压缩至百行内） | 已完成，独立只读复核 `APPROVED`（`2f847e3`） |
| 主动模式切片 A（`#14` 子片 1） | Antigravity 桌面应用主动模式适配：`talk_wait_task.py` 新增 `--member-id` 安全查 Key 与 `TALK_BASE_URL` 校验、`initiator_wait_plan` 生成可直接运行的调用者等待命令、完成 Antigravity 桌面应用隔离实机 0-token 后台自动唤醒 E2E | 已完成，独立对抗复核 `APPROVED`（`f8846be`） |
| 主动模式切片 B（`#14` 子片 2） | Codex 桌面 App 主动模式适配：实测 `codex-cli 0.171.0-alpha.13.2` `codex queue --thread` 空闲唤醒、`talk_wait_task.py` 新增 `--notify-codex` / `--detach` 与沙箱预检、`agent:codex-t` 派发命令自动衔接、完成隔离实机脱离唤醒 E2E | 已完成，独立对抗复核 `APPROVED`（2026-12-01） |

### 本轮评估暂不做（个人/家庭局域网自用暂无需求）

2026-11-29 用户确认以下工程基建与底层改造当前无实际收益，暂不实施；后续如出现对应真实场景（例如发新版便携包、多人协作或高并发锁库）再按需重开：

| 编号 | 事项 | 适用触发场景 |
|---|---|---|
| `#3` | API Key 库内哈希存储与 HTTP MCP 进程内直调 | 部署到非受信网络或需要防御数据库文件离线泄露时 |
| `#5` | `server/db.py` 833 行 `init_db()` 改为 `PRAGMA user_version` 版本化迁移 | 冷启动建表明显变慢或需要跨大版本升级脚本时 |
| `#6` | 运行器能力探测移出 DB Session + SQLite `PRAGMA busy_timeout` | 多角色高并发写入出现明显卡顿或 `database is locked` 时（若遇锁库建议优先） |
| `#9` | 轻量 GitHub Actions CI + `ruff` 静态检查 | 进入持续高频多人迭代或需要 PR 自动门禁时 |
| `#10` | `requirements.lock` + `build_portable.py` 升级 embeddable Python/SHA-256 校验 + `Dockerfile` 对齐 Python 3.12 | 准备构建发布新版便携包或采用 Docker 部署时 |

### 远期可选备忘（未排期，按需开启）

- **`#4` 核心大文件按领域拆包**：`bridges/cli_bridge.py`、`server/models.py`、`scripts/role_service_host.py`、`scripts/role_provision.py`、`web/app.js`、`server/routes/tasks.py`、`server/routes/projects.py`、`web/workspace.js` 等按领域拆包（前端保持原生 ES Modules、不引构建工具）。
- **`#7` 已下线/取消功能存量代码安全剥离**：对独立群聊后端兼容、旧连接内主动跟进（`talk_follow_tasks` / `controlled_wait`）、定时任务表（`agent_task_schedules`）做废弃标注或安全剥离。
- **`#13` 干净机器首启 + 跨版本便携包无痛升级脚本**：在第二台全新 Windows 上做首启实测，并支持保留 `data/` 与 `config/` 一键升级（可同步产出含 Antigravity CLI 的新版便携包）。
- **`#14` 主动模式跨终端泛化**：将 0-token 后台程序轮询 + 完成通知扩展至更多终端（当前已完成 **DSH 桌面端**、**Antigravity 桌面应用**与 **Codex 桌面 App**；Codex CLI 纯终端 / KimiCode / WorkBuddy / `agy` CLI 暂未排期）。
- **`#15` 协作效率看板**：基于已有任务耗时、返工关系与 90% 换窗记录增加轻量统计视图。

## 二、长期已定产品边界（继续有效）

- **任务视图**：保持「每任务一个 Task Hall」，已取消按对话窗口聚合（2026-11-04）。
- **已拆除/取消功能**：独立群聊 UI 已拆除（保留任务详情「查看完整对话」）；会议功能、定时任务项目化与桌面运行器接入均已取消不开发（2026-11-05 / 11-12 / 11-13）。
- **调度模式**：`active` = 发起者派发后由后台程序轮询、就绪时通知（0 token，当前已在 DSH 桌面端、Antigravity 桌面应用与 Codex 桌面 App 验证通过）；`passive` = 派发后结束本轮。旧连接内主动跟进已取消继续接入（2026-11-04）。
- **工作区模型**：工作区由发起任务的终端目录（`.talk/project.yaml`）决定，页面仅切换不新建；切换工作区不停止原工作区在途任务（2026-11-06）。
- **新布局与宿主治理**：分发版新实例统一 `workspace-v1` 布局（`workspaces/<project>/roles/<member>/…`），`legacy` 仅作当前开发实例存量兼容；按需宿主与多项目资源治理见 [HOST_LIFECYCLE_DECISION.md](HOST_LIFECYCLE_DECISION.md)（2026-11-08）。
- **WorkBuddy 边界**：ACP 5.9.3 无头适配已关闭（官方未开放网关 token 接入），保留版本警告与 `effort_error` 提示（2026-11-13）。
- **历史结案项**：2026-11-14 决定结案的旧项（347/348 历史候选、Mac 启动器端到端、旧开发分支归档、历史实例清理等）不再重开。

## 三、关联入口

- 当前进度快照：[PROGRESS.md](../PROGRESS.md)
- 已完成切片完整历史：[PROGRESS_HISTORY.md](../PROGRESS_HISTORY.md)
- 2026-09 至 2026-11-18 完整路线图与决策历史归档：[DEVELOPMENT_ROADMAP_HISTORY_20261118.md](../archive/DEVELOPMENT_ROADMAP_HISTORY_20261118.md)
