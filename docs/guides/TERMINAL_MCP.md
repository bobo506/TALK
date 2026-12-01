# 普通终端接入 TALK 任务工具（TH-7a）

这个入口供支持本地 stdio MCP 的终端使用。终端中的主 Agent 可以发现项目角色、委派任务、查询进度、处理澄清和收取成果。目标角色仍由已有 bridge 执行任务。

## 启动前准备

- TALK 服务已经启动；目标项目已注册，角色已同步。
- 使用现有 TALK 成员的 API Key，可向项目管理者获取已分配账号的密钥；此入口不会注册账号或生成新密钥。
- Python 3.11+，已安装仓库的 `requirements.txt`。
- 仅检查连接、角色与历史任务时不需要启动其它 bridge；创建任务后，目标角色的 bridge 在线才会实际执行。

## 先检查连接

在终端或 MCP 客户端中设置 `TALK_API_KEY` 环境变量。密钥只从环境变量读取，不写入项目配置，也没有命令行 `--key` 参数。

以下使用 PowerShell，示例路径应替换为实际 TALK 仓库和参与协作的项目路径：

```powershell
& 'C:/talk/.venv/Scripts/python.exe' -X utf8 'C:/talk/bridges/talk_terminal_mcp.py' --project-root 'D:/my-project' --check
```

`--project-root` 读取该目录下已有的 `.talk/project.yaml`。如果项目还没有本地配置，可以显式指定服务与已注册项目：

```powershell
& 'C:/talk/.venv/Scripts/python.exe' -X utf8 'C:/talk/bridges/talk_terminal_mcp.py' --server 'http://127.0.0.1:8000' --project 'prj_example' --check
```

成功时输出一行 JSON，包含 `ok=true`、当前身份、项目和角色可用状态。`offline` 表示角色当前没有在线实例；检查通过不代表角色已经能执行任务。项目没有配置角色时，`agents` 返回空列表。

检查只读取身份、项目角色和成员，不创建任务或发送消息。失败时退出码为 `1`，错误写入 stderr；常见原因包括未设置密钥、密钥无效（401）、项目不存在（404）或服务不可达。

## 配置 MCP 客户端

将下面的值填入客户端的本地 stdio MCP 配置。使用绝对路径后，客户端从其它目录启动也能运行：

| 字段 | 值示例 |
|---|---|
| command | `C:/talk/.venv/Scripts/python.exe` |
| args | `["-X", "utf8", "C:/talk/bridges/talk_terminal_mcp.py", "--project-root", "D:/my-project"]` |
| env | `TALK_API_KEY`：现有成员密钥 |

正常 MCP 配置不要加 `--check`，因为检查模式会输出报告并退出。正常模式会等待 stdin 请求，stdout 只用于 MCP JSON-RPC；手动启动后没有欢迎文字属于正常现象。

支持的配置优先级：

1. `--server` / `--project` 显式参数。
2. `TALK_BASE_URL` / `TALK_PROJECT_ID` 环境变量。
3. `--project-root` 的 `.talk/project.yaml` 中的 `talk_server` / `project_id`；未传目录时尝试当前工作目录。
4. 服务地址默认 `http://127.0.0.1:8000`；项目必须提供，缺失时拒绝启动。

显式给出的项目目录必须存在有效 `.talk/project.yaml`，错误时不会悄悄换成其它项目。排查项目不符时先核对 `--check` 输出与环境变量。工具参数中显式传入的 `project_id` 仍遵守原有覆盖规则；默认项目不是权限隔离边界，权限由服务端校验。

身份由 API Key 对应的服务端成员决定；独立入口忽略继承的 `TALK_MEMBER_ID`。它不需要 `TALK_GROUP_ID` 或 `TALK_DEFERRED_FILE`。

## 终端适配必查：工具超时与等待预算（2026-10-06）

此要求适用于每个新接入或升级的CLI、桌面、Web宿主及其TALK MCP入口。接入任务包和独立复核必须包含以下内容；仅能发现工具或完成一次派发，不代表主动等待已适配。

### 分别记录三种预算

- **客户端单次工具上限 `T`**：核验实际宿主配置键、取值、单位、作用范围及重载方式，注明依据来自运行配置、模板还是用户实测。不能把另一个终端的上限直接复制过来。
- **TALK单次等待 `W`**：调用时显式传入 `timeout_seconds`，满足 `W + 返回余量 ≤ T`；余量覆盖网络请求、序列化与客户端处理，至少参考5秒，并按终端边界留更多余量。未核验 `T` 时不启用主动长等待，不借通用默认600秒推断宿主支持600秒。
- **执行者任务预算**：bridge执行任务的超时与发起者等结果的时长分别记录。等待到期只结束当前读取，不取消、重新派发或重启执行者任务。

| 当前入口 | 客户端预算依据 | 等待调用策略 |
|---|---|---|
| DeepSeek桌面 | 已核对 `toolCallTimeoutMs: 65000`，65秒 | 显式 `timeout_seconds=50`，留15秒；保持65秒客户端配置，不申请300/600秒等待 |
| Codex当前项目会话 | 用户反馈现用300秒wait未遇超时报错；660秒仅既有文档依据，本轮未重核运行配置 | 保持 `timeout_seconds=300`；新宿主/配置变动时仍核验 `T`，应高于等待预算，例如360秒是建议值而非本轮已写入值 |
| Kimi Code及其它终端 | Kimi模板 `toolTimeoutMs: 660000` 是模板事实，当前宿主上限须各自核验 | 依据实际 `T` 选择显式 `W`，不把模板值当作运行中已验证能力 |

### 正常到期、错误和续等

1. 未完成任务等到预算到期，应正常返回 `return_reason=timeout`；任务轮询命中则提前返回 `matched`。网络/API错误显式报错，客户端超时或取消单独记录，不能把这些错误当成任务已完成或普通等待到期。
2. 原`talk_wait_tasks`仍只执行单次等待。2026-10-26新增的`talk_follow_tasks`以单调时钟强制连接内有限总预算，并在续等/取件/写入前复核本人归属、模式版本和任务控制；不自动取消执行任务。旧消费者的总预算约定不据此变成代码强制。接入方式见[主动跟进指南](INITIATOR_FOLLOWUP.md)，代码与当前宿主实际加载分别验收。
3. 新版3.0 stdio MCP将等待放入有界独立通道，检测取消通知/EOF，允许同连接查询/ping，重复等待立即拒绝。旧运行进程及其它未接通入口仍须独立验证同步阻塞边界。适配须验证正常到期、命中、取消后可继续查询和有无排队；socket请求超时也不提供任意慢响应的端到端硬截止。
4. 本项目默认仍被动收取：派发后结束，用户通知完成再读取。上述预算规则是有限主动等待的接入要求，不自动开启主动模式或改终端运行配置。

### 适配交付与验收证据

接入/复核包至少列明：实际终端版本和入口、`T`配置来源/单位/是否已重载、显式`W`与余量、工具目录和身份核验、正常到期/命中/API错误的分类、取消与同连接后续查询边界。代码层可用假时钟/假HTTP与隔离服务验证；真实宿主调用能否在`T`内返回、重连后工具目录是否刷新，应提供真实终端证据。未验证项明确登记，不要求为验证制造生产侧长等待/真实任务，也不能把代码或模板测试冒充宿主验收。

### 程序轮询 + 完成通知（DSH 桌面端 2026-11-04 已验；Antigravity 桌面应用与 Codex 桌面 App 2026-12-01 已验）

**触发条件（2026-11-04 起由项目调度模式控制）**：派发前读 `talk_list_agents` 的 `controller_mode.requested_mode`，或直接用 `talk_delegate_task` 响应里的 `initiator_wait`（派发瞬间求值）。项目保存为“主动”、且当前终端具备后台唤醒能力时，派发后按本节自动等待；项目为“被动”（默认）、模式读不到、或终端没有唤醒能力时，派发后结束本轮，由操作人告知任务结果后再取件，不得假装仍在等待。例外：操作人当场明确要求等待可覆盖模式；“不用跟”或等人工验收的里程碑按被动处理并说明。

长等待不再依赖同步阻塞；按不同终端能力启动后台轮询：

```powershell
# DSH 桌面端 / Antigravity 桌面应用（放入终端原生后台 job）：
python -B -X utf8 -m scripts.talk_wait_task --task-id <id> --member-id agent:antigravity-t --interval 15 --timeout 3600

# Codex 桌面 App（在放行本机回环网络/非沙箱模式下运行，立即脱离返回 TALK_WAIT_DETACHED）：
python -B -X utf8 -m scripts.talk_wait_task --task-id <id> --member-id agent:codex-t --notify-codex --detach --interval 15 --timeout 3600

# 或显式指定仓库外密钥文件（最高优先级）：
python -B -X utf8 -m scripts.talk_wait_task --task-id <id> --key-file "$env:USERPROFILE\.talk\agent-deepseek.key" --interval 15 --timeout 3600
```

- 工具只读 `GET /api/tasks/{id}`，不领取、不完成、不取消任务；服务地址按 `--base-url` > `TALK_BASE_URL` > `http://127.0.0.1:8000` 解析（仅允许无凭据的 `http`/`https`）。Key 解析顺序：`--key-file` 与 `--member-id` 互斥（均优先于环境变量），其次 `TALK_API_KEY`、`TALK_WAIT_KEY_FILE`；Key 绝不进命令行、不打印、不落日志。设置 `TALK_KEYS_DIR` 时严格锁定该目录，不回退用户主目录。
- 输出单行 `TALK_TASK_DONE task=… status=… workflow=… result=… elapsed=…s`；超时输出 `TALK_TASK_TIMEOUT`，错误输出 `TALK_TASK_ERROR`；脱离启动成功输出 `TALK_WAIT_DETACHED task=… pid=… notify=codex thread=…`。退出码：0=已到终态或已成功脱离后台等待、1=超时（**检查点，不是任务失败**）、2=等待错误（含 Key/沙箱禁网/Codex 线程缺失等配置错误）、3=需要人工动作、64=用法错误。
- **Windows PowerShell 5.1 退出码折叠注意（2026-12-01 实测定位）**：PowerShell 5.1 执行多段命令（如 `;` 拼接）默认会把 `3`/`2`/`64` 等全部非零退出码折叠为 `1`。因此唤醒后必须优先按**单行输出前缀**（`TALK_TASK_DONE` / `TALK_TASK_ATTENTION` / `TALK_TASK_TIMEOUT` / `TALK_TASK_ERROR`）分类处理，或在命令末尾显式追加 `; exit $LASTEXITCODE`。
- 待澄清或需人工决策时输出单行 `TALK_TASK_ATTENTION task=… status=… workflow=… reason=<clarification|decision> elapsed=…s`；退出码 3（PowerShell 下可能折叠为 1）不表示交付完成。发起者读取任务和 Hall 问题，能回答时通过 `talk_reply_task` 的 `submit_clarification_answer` 在同一任务答复，答完重新启动等待 job；不能回答时转给操作人。不要新建任务，也不要当成交付。`--json` 的 `outcome` 为 `done`、`attention`、`timeout`、`detached` 或 `error`，`reason` 仅在 attention 时为 `clarification` 或 `decision`，其余为 null。
- 用法：启动后台轮询（或 `--detach` 返回 `TALK_WAIT_DETACHED`）后**结束回合**；终态/澄清/检查点触发终端通知或 `codex queue` 唤醒后，发起者再醒来取件。等待期间不调用模型，成本只落在通知后的取件回合。
- **2026-11-04 DSH 桌面端 POC**：任务 417 等待 231 秒一次等到终态；另测 420 秒单次阻塞等待未被截断；90 秒哑任务结束后自动唤醒空闲会话（无轮询回合）。
- **2026-12-01 Antigravity 桌面应用（Antigravity 2.0）POC 与预算核对**：
  - 官方 MCP 默认单工具超时 `timeoutSeconds=180`（连接 `300` 秒），仅用于普通 MCP 存活检测，不用于长等待；
  - 主动等待使用 Antigravity 原生 `run_command`（`WaitMsBeforeAsync=500`、`IsDaemon=false`、`NotificationTimeoutSeconds=3600`）后台运行 `scripts.talk_wait_task` 后立即结束回合，等待期 0 模型调用；
  - 隔离沙箱实机 E2E（独立 loopback 服务 + `TALK_KEYS_DIR` 隔离密钥，未碰生产 DB/Key/服务）：真实 `talk_delegate_task` 返回 `--base-url ... --member-id agent:antigravity-t`，3 条并发后台任务在会话空闲后全部自动唤醒——终态命中（`TALK_TASK_DONE`，退出码 `0`，15s）、待澄清（`TALK_TASK_ATTENTION ... reason=clarification`，15s，同时实测确认 PowerShell 5.1 折叠退出码 `3→1`）、短检查点超时（`TALK_TASK_TIMEOUT`，10s）。
- **2026-12-01 Codex 桌面 App（内置 `codex-cli 0.171.0-alpha.13.2`）POC 与安全边界**：
  - Codex 原生 `exec_command` 后台命令退出不会自动开启新回合，但 Codex 桌面 App 在每次 shell 调用中注入 `CODEX_THREAD_ID` 与 `CODEX_APP_RUNTIME_CLI_PATH`（指向桌面自带 `codex.exe`）；
  - 主动等待使用 `scripts.talk_wait_task ... --member-id agent:codex-t --notify-codex --detach`（`talk_delegate_task` 对 `agent:codex-t` 自动拼出该命令）：预检一次 `GET /api/tasks/{id}`（若已终态/待澄清直接同步返回且不重复入队；若命中 `CODEX_SANDBOX_NETWORK_DISABLED=1` 禁网沙箱立即报错 `sandbox_network_disabled` 且不派生孤儿进程），随后以 Windows `CREATE_BREAKAWAY_FROM_JOB`（拒绝时自动回退）+ `CREATE_NO_WINDOW` 脱离后台轮询并立即退出返回 `TALK_WAIT_DETACHED`，会话结束本轮（0 token 等待）；
  - 后台轮询到 `done / attention / timeout / error` 时，以 `shell=False` 纯列表 `argv` 调用 `<codex.exe> queue --thread <CODEX_THREAD_ID> --message "<单行脱敏摘要>"`（绝不传 `--resume`，不复活已关闭会话；可执行文件校验绝对路径、非符号链接/联接且基名限 `codex`/`codex.exe`/`codex.cmd`；消息剔除 `.cmd` 元字符且绝不含 Key）；
  - 隔离沙箱实机验证：实测 `codex.exe queue --thread` 自动唤醒空闲 Codex 桌面 App 测试对话并回复 `OK`；隔离沙箱 E2E 经真实 `talk_delegate_task` 派发 → `0.27s` 脱离返回（`TALK_WAIT_DETACHED`）→ 6s 后翻终态 → 脱离轮询进程自动投递 `codex queue` 并干净退出（0 残留进程）。
  - 注意：Codex 桌面 App 默认 `workspace` 沙箱带 `CODEX_SANDBOX_NETWORK_DISABLED=1`，执行 `--notify-codex --detach` 需放行网络/非沙箱审批（仅在派发主动等待时执行一次，立即返回）。
- 预算与检查点：客户端 MCP 超时（DSH 65 秒、Antigravity 默认 180 秒、Codex 按宿主配置）只用于普通 MCP 调用存活检测；本机制不使用该超时。单次 job 默认 `--timeout` 为 **3600 秒（1 小时检查点）**，不是任务总时限。到时未终态时发起者必须醒来核对：任务状态、领取/心跳、执行进程 CPU 时间与工作集增量、TCP 连接与输出增长；**心跳只是租约续期，不能证明有产出**。有活动但未完成→重启 job 继续等；**零活动必须持续**（建议 ≥10–15 分钟 CPU/内存均不增长、且无新输出/产物）才按最小范围终止卡住的执行进程，任务记 failed/blocked，报告用户定夺，不自动重派；刚有产出（刚写文件、刚有 CPU/内存增量）时即使当前采样为 0，也先重启等待，不得立即终止。轮询间隔 10–30 秒。
- 未适配终端：Antigravity CLI（`agy 1.5.17`）、Codex CLI 纯命令行 TUI、KimiCode、WorkBuddy 尚未完成独立端到端适配，仍按各自能力或默认被动；不得把桌面端结果外推。
- 回退：会话关闭或进程退出后通知丢失（`codex queue` 亦不传 `--resume`），按被动处理、不补造；等待期间不挂 active goal（或按项目要求暂停），避免 goal 自动轮次与通知叠加。


## C2-A1工具实现与重连验收（2026-10-06）

#156实现经#157独立审查、#158修正F-1和#159定向复核通过；代码已具备下列能力，运行中的MCP进程和缓存工具描述须重新加载后才可使用。

- `talk_wait_tasks` 新增严格布尔 `controlled_wait`，默认false。缺省/false保留旧等待默认/最大600秒、请求/返回语义；终端适配调用仍须显式传预算。true须显式有限正数预算、项目上下文、Key反查agent身份（human凭据拒绝）、服务端返回模式字段且requested_mode=active、显式非空严格正整数task_ids（非法项整批拒绝），并逐唯一ID核验任务存在/可见、属于本项目且created_by=调用者本人；任一不满足明确拒绝，不静默降级、不等待合法子集。旧的固定主控指定不再是受控门禁条件。（能力描述已按 I-1 新发起者合同 G1–G8 重写；上方 #156–#159 开发/复核结论为历史记录，不重写。）
- true路径从身份核验起按单次deadline记账，HTTP用剩余预算，30秒只重读项目模式字段（不再读取或比对主控指定），模式值/版本变化或字段失效按mode_changed退出；正常到期使用最近成功任务集合，无任务轮询则为空。等待全程只读，不更改任务状态/权限或伪造effective_mode。
- 项目 `talk_list_agents.caller_identity` 固定为member_id/kind/note三键；成功身份来自API Key、note为null，身份读取失败两身份字段为null加短原因但不阻断角色清单；非项目为null且不新增身份请求。
- 运行期任务轮询/项目重读的API错误统一显式报错，带真实已等待秒数/轮询次数且只落一条api_error统计；失败HTTP尝试仍计数。failure_stage只在JSONL统计，不加入工具返回的query_stats。

加载检查可按以下只读步骤进行，日常用户Web操作步骤没有变化：

1. 在终端客户端重新连接并重新加载TALK MCP进程/工具目录；若只刷新目录仍无新字段，按宿主方式重建该MCP进程，必要时新开独立会话。无需为此新增worker/member或切换执行CLI；只刷新TALK网页不会重新加载Python MCP源码。
2. 检查工具目录仍为九个，wait的schema含controlled_wait默认false；项目list_agents返回caller_identity、controller_mode和controller_assignment（历史兼容字段，已弃用，不再决定任何协调/调度）。返回身份应对应自己的Key，不能因提示词/模型名称猜成agent。
3. 对本人有权读取的已提交/完成历史任务，显式短预算读取，确认能提前命中且随后查询可用；不为此新建生产任务或做300/600秒长等。human身份、项目模式非active、或task_ids含非本人创建任务时，true门禁按新G4/G6/G7/G8拒绝是预期行为，不更改凭据或冒用他人任务来绕过。
4. 记录工具加载和宿主实测结论。本轮代码独立复核不等于真实主动链路已验收：主被动界面C2-B、约定消费者/指南C2-C、真正取消C2-D仍待开发，effective_mode仍null/not_bound；旧连接可能继续使用旧实现。

## Kimi Code 独立会话入口（L1-1 准备）

上面是通用说明；本节是官方 Kimi Code CLI 的独立发起者入口准备。**它只做到“配置可用 + 工具可发现”，真实模型发起者闭环尚未运行**，三层结论见本节末尾。

### 本机已核对事实（2026-09-15 只读检查）

| 项 | 结果 | 依据 |
|---|---|---|
| CLI 路径 | `C:\Users\Administrator\.kimi-code\bin\kimi.exe` | 文件系统只读检查；它是单文件 Node 运行时（内部名 `node`，文件版本 24.15.0 是内置 Node 版本，不是 CLI 版本） |
| CLI 版本 | 已安装 `0.38.0`；更新通道最新 `0.43.0` | CLI 自身更新日志 `~/.kimi-code/updates/rollout.log` 的 `current` / `latest` 字段 |
| 用户级配置 | `~/.kimi-code/config.toml` 仅有 `providers` / `models` / `thinking` / `services` 段 | 只读解析段名，未输出任何值 |
| 用户级 MCP | **不存在** `~/.kimi-code/mcp.json` | 目录枚举；新增工作区级配置不会覆盖已有用户级 MCP 配置 |
| 工作区可信 | `D:\claude-test\TALK` 已登记为可信目录 | `~/.kimi-code/workspace-trust/wd_talk_59d2e3395d35` |
| 会话隔离 | Kimi 会话按工作区分目录保存 | `~/.kimi-code/sessions/wd_talk_59d2e3395d35/...` |
| 本片未测 | `kimi --version`、`kimi doctor`、`/mcp` 均未执行 | 当前沙箱拒绝启动工作区外程序（`Access is denied`）且无审批通道；这是环境限制，不是 Kimi 或 TALK 的产品失败 |

官方一手文档（2026-09-15 抓取；已安装 CLI 为 `0.38.0`，与文档不保证逐条对应）：

- MCP 配置：<https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp.html> —— `mcp.json` 分用户级 `~/.kimi-code/mcp.json`（`$KIMI_CODE_HOME/mcp.json`）与工作区级 `<工作目录>/.kimi-code/mcp.json` 两级，同名条目工作区级覆盖用户级；stdio 条目支持 `command` / `args` / `env` / `cwd` / `enabled` / `startupTimeoutMs` / `toolTimeoutMs` / `enabledTools` / `disabledTools`；**会话进行中修改 `mcp.json` 不会注册进已打开的会话**，只对新会话生效；MCP 工具名为 `mcp__<server>__<tool>`。
- 命令参考：<https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-command.html> —— 主命令参数为 `-p` / `--session` / `--continue` / `--model` / `--agent` / `--agent-file` / `--skills-dir` / `--add-dir` 等，**没有** `--mcp-config` 这类“按会话指定 MCP 文件”的参数，所以本项目的“按会话加载”只能靠工作区级 `.kimi-code/mcp.json`（且只影响新会话）。
- Agents：<https://www.kimi.com/code/docs/en/kimi-code-cli/customization/agents.html> —— agent 文件的 `tools` 白名单同时决定“模型可见工具”和“执行前复核”，MCP 工具按 `mcp__<server>__*` 匹配。

### 入口组成（本片新增，未改任务协议）

| 文件 | 作用 |
|---|---|
| `deploy/kimi-code/mcp.talk.template.json` | 无密钥配置模板；占位符必须用下面的命令替换，模板本身不会被 CLI 读取 |
| `scripts/kimi_talk_precheck.py` | `config` 生成/写入配置；`check` 用真实身份做只读连接检查；`probe` 按配置真实拉起 stdio MCP 并核对工具目录 |
| `scripts/kimi_talk_mcp_launch.py` | Kimi 侧 `command` 指向的无密钥启动器：先取 `TALK_API_KEY`（环境变量优先，其次仓库外密钥文件），再交给既有终端入口 |
| `bridges/talk_terminal_mcp.py` | 既有普通终端入口，本片未修改；工具集与只读边界仍由它决定 |

### 三步接入

```powershell
# 1) 在仓库外准备本人密钥（不回显、不写进仓库；-Encoding ascii 避免写入 BOM）
$k = Read-Host '粘贴 agent:kimi 的 TALK API Key'
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.talk" | Out-Null
Set-Content -Path "$env:USERPROFILE\.talk\agent-kimi.key" -Value $k -NoNewline -Encoding ascii
Remove-Variable k

# 2) 生成配置（默认只打印；确认后再写入工作区）
python scripts/kimi_talk_precheck.py config
python scripts/kimi_talk_precheck.py config --write D:/claude-test/TALK --allow-git-workspace

# 3) 预检：真实身份（只读）与工具目录
python scripts/kimi_talk_precheck.py check --project-root D:/claude-test/TALK --expect-member agent:kimi --expect-project prj_e8fe7066bbec
python scripts/kimi_talk_precheck.py probe --config D:/claude-test/TALK/.kimi-code/mcp.json
```

- 密钥只从环境变量或那个仓库外文件读取；`mcp.json` 里只有真实绝对路径与该文件位置，**没有任何密钥正文**。密钥文件若落在仓库内，启动器会直接拒绝并提示改到仓库外。
- 密钥文件只应包含一行可打印 ASCII：写入了 BOM（PowerShell 5.1 的 `-Encoding utf8` 会写）会被容忍并剥掉，但混入空格、换行以外的多余内容会被明确拒绝，避免真正调用时只得到难懂的编码错误。
- `check` 会用 `GET /api/members/me` 核对“凭证对应的成员与项目”；身份不是 `--expect-member`（默认 `agent:kimi`）时判失败，避免拿 `human:bobo` 等他人凭证冒充本人身份通过。
- `probe` 只发 `initialize` + `tools/list`，用占位密钥、不访问服务端，因此输出里 `identity_verified=false`；它证明的是“配置可解析、进程可启动、工具目录正确”。
- 写入 `D:/claude-test/TALK/.kimi-code/mcp.json` 会让**该工作区的新 Kimi 会话**多出这九个工具；是否提交到 Git 由操作者决定（本片未改 `.gitignore`），用完可删除该文件即回到原状。

### 与 bridge worker 的分离

- bridge 的任务会话由 `bridges/kimi_bridge.py` 用 `--agent-file` 启动，生成的 agent 文件只列 `Read / Grep / Glob / Bash`（`tools` 档加 `Edit / Write`）且 `subagents: []`；按官方 agents 文档的 `tools` 白名单语义，`mcp__talk__*` 不在其中，因此 bridge worker 不会拿到发起者工具。
- 普通终端入口（本节入口）与 bridge worker 是两套独立启动：前者由工作区级 `mcp.json` 拉起一个只含 TALK 任务工具的 stdio 进程，后者由 bridge 拉起并隐藏发起者工具。`probe` 的输出可用于核对独立入口的工具目录，不代表 bridge worker 的可见工具。

### 三层结论（必须分开表述）

1. **配置可用**：本片已验证——生成/写入的配置是合法 JSON、只含真实绝对路径，按其中 `command`/`args`/`cwd` 能真实拉起 stdio MCP 并返回 `serverInfo`。
2. **连接预检**：依赖**本人 `agent:kimi` 凭证**。本片执行环境没有该凭证（`check` 返回中文失败原因），因此真实项目/身份核对在本片是**阻塞项**，需由凭证持有人按上面第 1、3 步执行。
3. **真实模型主控闭环**：**未运行**。本片不派发嵌套任务、不启动额外模型 Agent、不做等待实验；闭环属于下一片。

### 下一片：Kimi 真实主控闭环的有限任务包（本片未执行）

- **工作区/会话**：在 `D:\claude-test\TALK` 新开独立 Kimi 会话，不复用 bridge worker 会话，也不复用本次准备片所用的会话。
- **身份**：`agent:kimi`（`decision_tier=execution`，见 `AGENTS.md`）；按明确项目与任务授权，不因模型名称升权，不改 `groups.yaml` 角色等级、不新建管理员。
- **有限协调授权**：由项目管理者显式授予本次“主控协调”职责；子任务须遵守服务端 parent / epoch / 预算门禁；单次独立顶层测试需明确业务授权，不能只因 API 允许创建就视为获得授权。本次 #67 经 Codex 明确授权为唯一顶层 general，不增加子任务预算。
- **1 个无破坏性委派**：委派 `agent:deepseek` 完成一个只读、范围明确、可回滚的切片（顶层任务、省略 `task_kind` 即 `general`），正文写清范围、验收标准和交付包路径。
- **不同角色复核**：由与被委派者不同的身份（`agent:codex` 或人工）独立复核实际代码/交付，不只采信执行者结论。
- **原会话读取与汇总**：回到发起会话，`talk_wait_tasks` 等状态 → `talk_get_delivery` 读取完整交付摘要（按 `read_more` 分页补读）→ `talk_collect_result` 收取 → 在会话内给出汇总。
- **成功证据**：工具调用记录、真实任务号、交付摘要中的 `delivery_conclusion` 与验证证据、`collect` 后 `workflow_status=completed`；同时确认未串项目、未自派递归、未重复主控、未越权新增预算。
- **失败清理**：未领取任务用 `talk_cancel_task` 取消；已运行任务由原请求者或人工走既有 `cancel-tree`；不删除历史任务与服务数据；Kimi 会话记录删除或保留由操作者决定。

## 首轮验收

1. 用 `--check` 确认身份和默认项目正确。
2. 新版MCP应有十个任务工具：`talk_list_agents`、`talk_delegate_task`、`talk_get_task`、`talk_list_tasks`、`talk_wait_tasks`、`talk_reply_task`、`talk_cancel_task`、`talk_collect_result`、`talk_get_delivery`、`talk_follow_tasks`。目录只证明加载；主动接入另按[指南](INITIATOR_FOLLOWUP.md)核预算及完整链路。
3. 调用 `talk_list_agents` 确认目标角色并读取顶层 `development_requirements` 最新项目要求；经用户授权后委派一个范围明确的任务。REQ-1新实现会在 `talk_delegate_task` 创建任务时将非空要求追加到正文作为快照，旧任务不会随项目要求变化。
4. 目标 bridge 在线时执行任务；终端通过查询或有界等待读取进展，需要补充信息时在同一任务中回复并提交澄清答复。
5. 任务进入 `submitted` 后先检查成果，再调用 `talk_collect_result`；预期变为 `completed`，并可在现有任务页面看到结果。

## 当前范围与验证

- 这是 TH-7 的第一片接入包装，没有修改任务协议、页面、数据库或 bridge 的执行方式。
- 2026-10-26新版终端入口增加`talk_follow_tasks`共十个工具；bridge入口另含延迟`talk_send`共十一个。普通终端不展示或接受依赖bridge回收的延迟发送。下方早期九工具验证仍为当时版本记录，不倒改原证据；新增消费者见[指南](INITIATOR_FOLLOWUP.md)。
- 没有自动安装到任何桌面客户端、编辑用户级 MCP 配置、启动角色服务或开放远程 MCP 服务；具体客户端安装与真实模型验收属于下一片。
- L1-1 只新增 Kimi 独立会话的模板、生成/预检脚本与启动器，并核对既有入口的工具目录；没有修改 `bridges/` 下任何工具合同，没有激活任何工作区级 `mcp.json`（避免影响现有与新开的 bridge 会话）。
- 自动化已在隔离服务和数据库中验证：中文与空格目录启动、配置优先级、只读检查、错误诊断、stdio 工具目录、委派→提交→查询→收取。执行方通过测试 API 模拟，没有调用真实模型或修改现有验收数据。
- Kimi 相关新增验证在隔离环境完成：配置生成/写盘边界、密钥来源与仓库外约束、身份不符拒绝、按生成的配置真实拉起 stdio MCP 得到九个工具。受限沙箱禁止匿名管道时，stdio 探针退化为文件型通道并在 stderr 留下 `STDIO_FALLBACK_FILE_STDIO` 标记。

回归命令（TALK 仓库根目录）：

```powershell
python -X utf8 -m unittest tests.test_kimi_talk_entry tests.test_dsh_talk_entry tests.test_talk_terminal_mcp tests.test_talk_task_tools -q
```


### 2026-09-15 独立复核补充（#63）

- 上文“本片未测”描述 #62 开发环境的限制。#63 已实测 Kimi CLI `0.38.0 --version/--help`，并以真实匿名管道发现九个工具；本人 `agent:kimi` 环境变量凭证对项目 `prj_e8fe7066bbec` 的只读身份检查通过。没有把占位凭证的工具探针当作身份验证。
- 运行 `check` 时显式指定 `--expect-project`，才能与独立给定的期望项目比较；省略时使用配置解析的项目，不能额外证明选择的是操作者期望项目。
- 激活前应明确本机 `.kimi-code/` 配置的 Git 忽略策略，当前不自动添加忽略项或激活配置。外部本人密钥文件实测、真实会话加载配置、模型委派与收取闭环仍未完成。


### 2026-09-15 Kimi 0.38.0 真实闭环实测（#64–#69）

- **信任是加载前提**：该版本仅在可信工作区加载项目级MCP配置。未受信的 headless `-p` 会话会跳过配置；配置生成/stdio探针通过不代表原生会话已加载。用户应在指定目录的Kimi信任提示中确认；`/mcp` 可用于无模型状态自检（本次未实测TUI路径，实际通过模型工具清单及调用确认加载）。不要为了诊断而信任更大目录或覆盖用户级配置。
- 本次用户授权信任 `D:/claude-test/TALK/.tmp/l1-kimi-live/session-workspace`，该目录仅保存无密钥MCP配置，启动器绑定实际TALK项目根。仓库根 `.kimi-code/mcp.json` 已撤回；信任与隔离配置保留，未推广到所有工作区。API Key从本人runner环境继承，不落盘。
- 用 `--agent-file` 新开会话，白名单仅 Read/Grep/Glob 与9个TALK工具，禁用子代理。实际 `wire.jsonl` 工具集为12个；不能只靠prompt禁止派生。首次启动和恢复以 `subprocess` 列表argv传参，避免PowerShell原生命令引号截断。
- 同会话续接使用本机help支持的 `kimi --output-format stream-json -S <session_id> -p <提示正文>`，cwd保持一致；不要同时传 `--agent-file`。本次实测 profile 白名单在恢复后保持不变，仍需每次核对，不保证其它版本/会话相同。
- 真实链路：Kimi创建#67→DeepSeek交付→Codex独立检查→原session读取消息2542并收取。当前主控直接读该Hall会403，必须由原请求者合法转交成果，不能读取数据库或借用其它身份绕过。成果有JSON围栏导致summary为unknown时，按稳定结果引用读取detail并校验原文；不能仅凭runner成功验收。
- #67收取返回completed，时间为2026-09-15T14:12:22.756535Z。此结论覆盖单项目、单次显式授权委派、人工独立验收/唤回；不是连续无人值守、多工作区、DSH/WorkBuddy或页面进程管理验收。此前“未运行”小节保留为准备阶段记录，以本次补充为最新状态。


## DeepSeek Harness（DSH）独立会话入口（L1-2；#70 开发、#71 复核、#72 返工）

DSH 是 `@deepseek-ai/dsh` 承载的独立会话入口，与上面“普通终端”和“Kimi Code”两节是并列关系。**本节只做到“配置可生成 + 组合树可核对 + 工具可发现”，真实模型主控闭环仍未运行**（三层结论见 Kimi 一节同一写法）。

### 入口组成（新增文件，未改任务协议）

| 文件 | 作用 |
|---|---|
| `deploy/dsh/talk-mcp.patch.template.yml` | 无密钥 `--patch` 覆盖层模板；占位符必须由生成命令替换，模板本身不能被 DSH 直接读取 |
| `scripts/dsh_talk_precheck.py` | `config` 渲染/写盘覆盖层；`dump` 让 DSH 组合覆盖层并导出配置树；`probe` 按覆盖层拉起 stdio MCP 核对工具目录；`check` 做只读身份与项目核对 |
| `scripts/dsh_talk_mcp_launch.py` | DSH 侧 `command` 指向的无密钥启动器：先在自身进程内解析密钥（环境变量优先，其次仓库外密钥文件），再交给既有终端入口 |
| `bridges/talk_terminal_mcp.py` | 既有普通终端入口，未修改；工具集与只读边界仍由它决定 |

覆盖层同时做两件事：注册 `mcp-talk`（九个 TALK 工具）与收窄原生工具（13 条 `disabled` 行 + `read-only` 沙箱 + `approval: never`）。这些是**组合层事实**，不是提示词约定。

### 生成与预检步骤

```powershell
# 1) 在仓库外准备本人密钥（启动器默认读 ~/.talk/agent-deepseek.key；不回显、不写进仓库）
# 2) 生成覆盖层：默认只打印；--write 默认拒绝写进仓库与已存在文件
python scripts/dsh_talk_precheck.py config
python scripts/dsh_talk_precheck.py config --write "<隔离目录>/talk-mcp.patch.yml"     # 仓库外
python scripts/dsh_talk_precheck.py config --write ".tmp/<切片>/talk-mcp.patch.yml" --allow-in-repo

# 3) 零模型预检：组合树 / 工具目录 / 只读身份
python scripts/dsh_talk_precheck.py dump --patch "<覆盖层>" --dsh-home "<隔离 DSH_HOME>" --out "<dump 输出路径>"
python scripts/dsh_talk_precheck.py probe --patch "<覆盖层>"
python scripts/dsh_talk_precheck.py check --server http://127.0.0.1:8000 --project prj_e8fe7066bbec `
    --expect-member agent:deepseek --expect-project prj_e8fe7066bbec
```

边界：

- `dump`/`probe`/`check` 的路径参数一律按**调用者当前目录**解析成绝对路径后再传下游。`dump` 的子进程 cwd 固定为 `dsh_home.parent`，而 DSH 会把 `--patch` 原样拼在自己的 cwd 上，所以相对 `--patch` 必须由脚本先解析；否则 DSH 会去 `<dsh_home.parent>/<相对路径>` 找覆盖层并报 `failed to read overlay`（#71 定位、#72 修复并补回归）。
- `dump` 在覆盖层不存在、子进程无法启动或超时时，输出中文短错误并返回 1，不再抛 traceback；`--out` 的父目录会自动创建。
- `probe` 只用占位密钥、只发 `initialize` + `tools/list`，不访问服务端：`tools_match=true` 只证明“配置可解析、进程可启动、工具目录正确”，不代表身份核对或真实主控通过。
- `check` 需要**本人 `agent:deepseek` 凭证**；显式给出 `--expect-project` 时按它核对，避免只比较“实际请求的项目”。

### 已核对事实与对 #70 诊断偏差的纠正（#71 复核、#72 返工）

- 版本与环境：本机 DSH `0.1.5-rc.1`。修复后按**相对** `--patch`（含中文与空格目录）运行 `dump` 退出码 0，组合树含 `mcp-talk` 行、`read-only` 与 13 条 `disabled` 行；同一命令在修复前返回 1，stderr 显示被拼成 `<dsh_home.parent>/<相对路径>` 的 ENOENT。
- 凭证传递（纠正 #70）：**只在启动环境注入 `TALK_API_KEY` 不足以通过 `dsh-mcp-client` 的基座过滤**——DSH 子进程 seam 按 `/KEY|PASSWORD|SECRET|TOKEN/i` 与 `DSH_*` 清洗父环境，`mcp-client` 又以清洗结果为基座。可行做法只有：覆盖层 `config.env` 给出**求值为 string** 的值，或让启动器在自身进程内读**仓库外密钥文件**；后者的真实可读性尚未经真实被测会话验证。
- 会话恢复（纠正 #70）：`headless` **没有** resume；`dsh-agent-loop` 的声明式 `resumeSessionId` 只在启动时恢复“配置 agent”，而 `headless run()` 不使用配置 agent、自造新会话，因此 patch 无法让新会话变成旧会话。`dsh-sdk-jsonrpc-server` 无持久会话恢复（只有 `initialize/session/prompt/shutdown`）；原生续接能力在 ACP（`session/resume`），该方案**尚未实测**，属后续切片。
- 权限（纠正 #70）：不要把 `danger-full-access` 写成默认建议；受限沙箱里的 EPERM 属嵌套执行现象，普通受控终端即可复核 spawn，并保持 `read-only` 沙箱与 `approval: never` 不变，不修改安全控制。
- 仍未验证：DSH 原生主控链路（模型侧工具可见、委派 `agent:kimi`、异身份验收、同会话收取）**未发生**；上述 `dump`/`probe` 证据停在配置层与进程层。

### ACP 原生会话入口（L1-2 续；#74）

`headless` 不能恢复原会话，原生续接能力在 ACP。本片新增一个**薄驱动**（验证工具，不是正式页面功能），
它只做 ACP 传输、会话控制与输出取证，不实现模型推理循环、不代替模型调用 TALK 工具。

| 文件 | 作用 |
|---|---|
| `scripts/dsh_acp_drive.py` | ACP v1 薄驱动：`spec` 渲染无密钥会话规格；`handshake` 零模型真实握手；`lifecycle` 零模型建会话→持久化→同 ID 恢复→失配/未知/重复拒绝；`prompt` 单条提示（需 `--allow-model`） |
| `deploy/dsh/acp-session.template.json` | 无密钥会话规格模板：`session/new` / `session/resume` 的 `mcpServers` 只含 TALK 启动器绝对路径与 `TALK_DSH_KEY_FILE`（路径，不是密钥） |
| `deploy/dsh/acp-overlay.template.yml` | ACP profile 的 `--patch` 覆盖层（**无占位符、可直接使用**）：仍禁 13 条原生/派生工具、只读沙箱；**不再覆盖 `approval`**（#76：`read-only + policy: never` 不匹配任何 preset），**不再 insert MCP**（ACP 的 MCP 是按会话声明的） |
| `scripts/dsh_talk_precheck.py` | `dump` 新增 `--profile`（默认 `headless`，行为不变）；ACP 覆盖层的组合树用 `--profile acp` 核对 |
| `tests/test_dsh_acp_drive.py` | 模拟 ACP 进程 + 隔离 TALK 服务的针对性测试（传输/下游参数/失败/恢复语义/权限/超时/凭证遮蔽/工具可达） |

#### 从本机原生代码核对的 ACP 契约（只读核对，非实测）

本机 `dsh` 核心为 `0.1.5-rc.1`（与 #71 一致），它自带并挂载的 ACP 插件
`@deepseek-ai/dsh-acp` / `@deepseek-ai/dsh-acp-app` 为 `0.1.5-rc.2`，ACP SDK 为 `1.4.0`；
ACP 协议版本为 `1`：

- 方法：`initialize` / `session/new` / `session/list` / `session/resume` / `session/close` /
  `session/prompt` / `session/cancel`；服务端反向请求 `session/request_permission`，通知 `session/update`。
- `initialize` 返回 `agentCapabilities.sessionCapabilities = {close, list, resume}`；
  `session/new` 参数为 `{cwd, mcpServers}`，返回 `{sessionId, configOptions}`；
  `session/resume` 参数为 `{sessionId, cwd, mcpServers?}`，**返回结果里没有 sessionId**——
  所以“同 ID 恢复”不能靠返回值自证，驱动改用四条证据：服务端接受该 ID、工作区不符被拒、
  **重复 resume（会话已在活动中）被拒**、恢复后该 ID 不再出现在 `session/list`。
- `session/list` **过滤活动会话**（#75 真机实证）：新建后该 ID 应不可见，`session/close`
  之后才作为持久化条目可见；驱动据此把“close 后可见”当作持久化证据（#76 D3）。
- `session/resume` 的错误分支（工作区不符 / 会话不可恢复 / 已在活动中）都是 `invalidParams`。
- stdio MCP 条目的 `env` 是 `{name, value}` 数组；`dsh-mcp-client` 的子进程环境 =
  `{...scrubbedParentEnv(), ...声明的 env}`，而 `scrubbedParentEnv()` 会按
  `/KEY|PASSWORD|SECRET|TOKEN/i` 与 `DSH_*` 清洗父环境——这正是 #70 记录的过滤现象，
  也是本片把 TALK 凭证改成“**声明 env 里只放密钥文件路径**”的原因。
- `dsh --profile acp` 由 `@deepseek-ai/dsh-acp-app` 提供：无额外参数，占用 stdio，stdin EOF 触发退出。

#### 使用步骤（零模型优先）

```powershell
# 1) 仓库外准备本人密钥（不回显、不写进仓库）
$k = Read-Host '粘贴 agent:deepseek 的 TALK API Key'
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.talk" | Out-Null
Set-Content -Path "$env:USERPROFILE\.talk\agent-deepseek.key" -Value $k -NoNewline -Encoding ascii
Remove-Variable k

# 2) 渲染无密钥会话规格（只打印；写盘需显式 --write）
#    ACP 覆盖层无占位符，可直接用仓库内文件；下表命令统一用变量 $overlay 指代。
$overlay = 'D:/claude-test/TALK/deploy/dsh/acp-overlay.template.yml'
python -X utf8 scripts/dsh_acp_drive.py spec --cwd D:/claude-test/TALK `
    --key-file "$env:USERPROFILE\.talk\agent-deepseek.key"

# 3) 零模型：真实 ACP 握手（不发起任何模型请求）
python -X utf8 scripts/dsh_acp_drive.py handshake --with-list `
    --dsh-home "<隔离或真实 DSH_HOME>" --patch $overlay `
    --cwd "<会话工作区>" --out "<取证 JSON>"

# 4) 零模型：建会话 → 持久化 → 同 ID 恢复 → 失配/未知/重复拒绝（模型调用数为 0）
python -X utf8 scripts/dsh_acp_drive.py lifecycle `
    --dsh-home "<DSH_HOME>" --patch $overlay --cwd "<会话工作区>" `
    --session-ref-out "<会话引用 JSON>"

# 5) 配置层：让 DSH 组合 acp profile + 覆盖层并导出配置树
python -X utf8 scripts/dsh_talk_precheck.py dump --profile acp `
    --patch $overlay --dsh-home "<DSH_HOME>" --out "<dump 输出>"

# 6) 模型阶段（**条件允许时才跑**）：单条提示，最多一次
python -X utf8 scripts/dsh_acp_drive.py prompt `
    --dsh-home "<DSH_HOME>" --patch $overlay --cwd "<会话工作区>" `
    --session-spec "<会话规格>" --allow-model --prompt-timeout 600 `
    --prompt-text "<任务正文>"
```

边界：

- `--patch` / `--dsh-home` 与 #72 一样先按调用者目录解析成绝对路径；ACP 服务进程的 cwd 固定为
  会话工作区，因此覆盖层里的 `!!js process.cwd()` 与会话工作区一致。
- 驱动**不会**把 `session/resume` 退化成 `session/new`，也不伪造同 ID；服务端拒绝时按失败退出。
- 下游参数（`--server-arg` / `--mcp-server-arg`，#76 D1）：**等号写法总是可用**
  （`--server-arg=-X`、`--server-arg=--profile`）；分离写法 `--server-arg -X` 也可用，但值不得与本
  驱动已注册的选项同名（如 `--cwd`），否则按用法错误退出（退出码 2），不把驱动选项静默传给下游。
- 权限请求默认按最保守的 `reject-once` 应答（`--permission allow` 才放行），应答内容进取证；
  覆盖层保留 DSH 默认的 `ask`，不存在自动批准路径。
- 超时、进程中途退出、MCP 启动失败都不会被记成成功；取证的 `model_calls` 如实区分 0/1。
- 驱动只把 `mcpServers` 原样交给 ACP 服务端：工具目录由被测会话内的模型可见性决定，
  **`probe` 式的“工具可发现”不等于模型已能委派**。
- ACP 服务进程的 stderr 默认写到系统临时目录的 `talk-dsh-acp-server.stderr.log`（可用
  `--stderr-log` 改到别处），取证里只带最后一段并做凭据遮蔽；stdout 只承载协议流量。

#### #76 返工：D1–D3 的结论与证据

- **D1（下游参数）**：`--server-arg` 现在接受前导连字符值，`-X utf8` 与 DSH `--profile` 都能传下去；
  测试用真实子进程的 `sys.orig_argv` 核对参数确实到达下游，并保留“缺值 / 与驱动选项同名”两个负例。
- **D2（覆盖层权限组合）**：真机 `dump --profile acp` 显示原生 preset 表为
  `read-only→ask`、`workspace-write→ask`、`danger-full-access→never`；原覆盖层强制
  `policy: never` 却保持只读沙箱，两个值不构成任何 preset，真实 `session/new` 报 `-32603 match no preset`。
  现覆盖层**不再覆盖 `approval`**，组合树里该行回落到 profile 默认表达式，在只读沙箱下求值为 `ask`
  （不自动放行，也不放宽沙箱）；**最终有效组合 = sandbox `read-only` + approval `ask`**，
  权限拒绝仍由驱动 `--permission reject`（默认）承担。未改全局 profile 与 headless 覆盖层。
- **D3（会话列表语义）**：`session/list` 过滤活动会话，因此 lifecycle 改为
  “活动期隐藏 → close 后可见 → resume 同 ID 后再次隐藏”，并新增重复 resume 负例与
  “持久化条目数正好少一条”的身份证据；模拟进程在 `session/new` 时即登记 active，不再按驱动预期伪造协议。

#### 三层结论（#79独立复核后的当前状态）

1. **配置层**：D1–D3修正已核验，ACP采用 `read-only + ask`，驱动默认拒绝权限；13条原生/派生工具禁用，规格只传密钥文件路径。headless配置未改。
2. **零模型ACP生命周期与回归**：#77在隔离DSH_HOME中实测真实初始化、建会话、关闭持久化、列表及同ID恢复通过，错误工作区/未知ID/重复恢复拒绝符合协议。#79独立复跑ACP 30项、入口18项全部通过，补齐开发环境因CreatePipe拒绝而未运行的18项。假密钥夹具显式放在仓库外并清理，缺密钥负例隔离HOME，不弱化仓库内凭证禁令。九工具可达与环境传递证据来自模拟ACP服务进程，不能等同真实模型工具可见。模拟管道仍有一条ResourceWarning（unclosed file），未影响用例结果，后续处理。
3. **模型阶段（#80–#84）**：真实DSH deepseek-v4-flash已完成单任务闭环：本人身份调用工具→委派Kimi只读任务82→Codex独立验收→同一ACP session通过 `prompt --resume <会话引用文件>` 读取并收取82。DeepSeek执行宿主CreatePipe受限，实际由Kimi可运行环境操作原生DSH，未由操作员替代模型委派/收取。两次驱动prompt不代表两次底层模型请求。仅验证有人值守、同工作区；多工作区/无人值守/页面适配仍未验收。原始会话与脱敏证据保留在 `.tmp/l1-dsh-live/`，隔离模型凭证副本在试验结束后删除，后续恢复须重新准备合法模型配置。

### 回归命令

```powershell
python -X utf8 -m unittest tests.test_dsh_talk_entry tests.test_dsh_acp_drive -q
```


### WorkBuddy桌面验证结果（2026-09-17）

WorkBuddy5.5.6通过用户级MCP界面导入TALK条目，复用现有 `bridges/talk_terminal_mcp.py`，无需本轮修改业务代码。专用身份为 `agent:workbuddy`，凭证与准备配置留在仓库外；请勿将含密钥配置提交版本库。项目级文件自动读取尚未验证，不把包内CodeBuddy CLI/ACP能力等同桌面能力。

用户在桌面选kimi-k3完成任务90、选deepseek-v4-pro完成任务91：一次委派→执行者交付→原对话只读读取→Codex人工验收→明确指令原对话收取。服务端日志分别于北京时间15:39:30与15:45:18确认专用身份POST collect-result返回200；同对话及模型选择由用户回传支持。88提前收取的具体会话来源仍未定位，91补测不改变这一历史边界。

结论仅覆盖有人值守的单任务流程，不覆盖跨重启会话恢复、多工作区、无人值守和TALK页面运行器适配。连接先看实际MCP状态与只读工具调用，不预设必须重启。

## 2026-09-18 项目开发要求接入边界

REQ-1后端与任务工具已通过独立复核；项目API支持最新纯文本要求，角色页编辑区REQ-2已通过独立复审，页面效果待用户验收。MCP工具仍为九个，`talk_list_agents` 顶层新增要求字段，`talk_delegate_task` 派发时读取并保存正文快照，读取失败即报错，不静默创建缺少要求的任务。要求不能覆盖宿主系统指令或自动授予权限。

本片未重启服务或MCP；部署新服务代码并完成数据库启动迁移、让MCP加载新实现后方可使用。工具描述刷新需要客户端重连，不能把代码提交当作运行中宿主已经更新。直接REST、定时任务和旧pi TypeScript入口不自动追加快照。完整字段/清空/权限合同见 `docs/spec/PROJECT_INTEGRATION.md` 的REQ-1节。

角色页使用与人工验收见 [项目开发要求验收指南](PROJECT_REQUIREMENTS_ACCEPTANCE.md)。任务发起者派发前读取项目最新要求；没有有效分工且本次会话无明确指定时，先请用户配置，不自动套用示例。

## 2026-09-19 调度模式只读状态（C1a）

新实现的talk_list_agents顶层controller_mode读取项目保存的requested_mode/requested_version；这只是配置意向。effective_mode当前恒为null、effective_status为not_bound，不表示发起者已自动推进或会话已被唤回。旧后端缺字段时明确unsupported，无项目时null；与开发要求复用同一项目读取。

human可经专用 `PATCH /api/projects/{project_id}/controller-mode` 配置mode及expected_version；版本冲突409后须先重新读取，超出0..2**63-1的整数422。模式不改变任务授权或派发/收取流程，当前仍按用户通知后取件。C1b身份/生效与C2按钮尚未实现，本片未重启服务/MCP，不能把代码提交当作当前连接已经支持该字段。完整合同见PROJECT_INTEGRATION.md的C1a节。


## I-1加载验收（2026-10-06，源码通过、当前连接待刷新）

I-1源码已独立复核通过（172/173，162项及七探针），当前连接仍返回旧G1–G7/controller_changed和旧指定说明。因此目录与运行时加载尚未验收，I-2须在I-1加载确认之后开展。

1. 按现有配置重连TALK MCP入口，让进程加载已提交源码；若现有会话工具目录没有刷新，重开会话后读取PROGRESS恢复。此步骤不修改Key、真实模式、指定或执行者在途任务。
2. 核对当前连接仍九工具，wait描述为G1–G8、正常退出不含controller_changed；talk_list_agents实际返回assignment历史兼容/弃用注记和发起者模式说明。目录和运行时注记应一致，旧目录/旧进程不得混作已加载。
3. 如实记录服务端caller_identity。当前human:bobo保持管理/旧任务收尾身份，不把它猜成agent:codex；effective_mode仍null/not_bound。
4. 可用已收取任务做显式短预算（如1秒）false只读命中检查及后续查询；human的true短入口应G4拒绝，不创建生产测试任务或主动长等待。该短路径不能证明Agent G8真实主动链路或宿主长等待适配。
5. 新I-1加载后，协调资格依据具体任务created_by/项目归属，主控指定仅兼容输出；旧连接仍受旧门禁限制。I-0自身Key、I-2 UI、I-3约定/指南就绪后再做I-4真实消费者验收。

客户端实际T/W/返回余量、取消/同连接排队、socket非端到端硬截止等仍按本文通用要求分别验证。加载检查不等于真实主动宿主适配通过。


### 2026-10-07 当前Codex入口I-1加载核验通过

当前九工具目录已为G1–G8、正常退出无controller_changed，实际talk_list_agents返回assignment历史兼容/弃用与发起者note一致。显式timeout_seconds=1的false对已收取173立即matched（HTTP1/poll1），human true按G4拒绝，后续get173正常；证据.tmp/initiator-mode-tools-loadcheck/2026-10-07-loaded.json。前述“当前连接仍旧版”是2026-10-06及首次恢复时快照，此次由实测替代；原失败记录不追改。

uvicorn命令启动的是TALK HTTP服务，Codex配置的talk_terminal_mcp.py是独立stdio进程；只重启HTTP服务不会刷新该工具目录。加载检查须同时看目录和实际返回，不能仅以服务重启或源码--check认定连接刷新。

当前入口仍human:bobo、模式passive/version4、effective null/not_bound；未切自身Key、未改模式/指定、未试派加载任务。只认可当前Codex入口I-1加载与短只读路径，不代表真实Agent G8、主动消费者、长等待/取消/排队或其它终端已适配；I-2已按前置条件派174，UI/身份/指南/真实验收仍按原依赖执行。

## Codex自身TALK身份切换准备（2026-10-07）

I-0清单经176开发/177独立复核通过并收取，正式步骤见[Codex TALK成员身份切换与回退](CODEX_TALK_IDENTITY_SWITCH.md)。当前入口仍human:bobo，尚未切Key/修改配置/备份/重连/试派，准备通过不等于真实身份或主动适配通过。

实际执行须先按已审I-0步骤确认范围，核当前宿主配置目标/安全Key来源与重载方式、刷新旧human任务并完成本链收取，然后只换目标TALK MCP的TALK_API_KEY。成功判据是服务端反查member_id=agent:codex且kind=agent、新任务created_by=agent:codex；TALK_MEMBER_ID/模型名/标签不可自证，旧human任务继续由原身份收取。T/W/返回余量与外层交还仍按本指南预算节分别核验，不将660秒常量或bridge历史3600秒误作Codex当前已验证客户端能力。

## Codex TALK配置已切Key（2026-10-07配置实施快照；重连结果见下节）

- 用户2026-10-07明确授权“切换到codex吧”；现已备份用户配置并只替换TALK MCP的`env.TALK_API_KEY`为既有`agent:codex`凭据。服务端`/api/members/me`核`agent:codex / agent`、未禁用且在册；新凭据独立`--check`通过。当前聊天实际MCP仍返回`human:bobo / human`，宿主重连待用户操作，未创建新任务；不宣称当前会话切换成功。
- 目标用户config.toml的[mcp_servers.talk.env].TALK_API_KEY已核；command/args/项目指向与其它配置保持。完整仓库外备份和无密钥回执见PROGRESS与正式切换清单。
- 切换前本项目human可见返回177项/human创建164项、在途0，176/177已收取；7项旧failed（122/35/31/24/21/14/12）保持。只读核旧human凭据仍可读177，历史created_by不迁移。项目响应整体不变：passive/version6、兼容assignment agent:codex/version13；当前MCP仍effective null/not_bound。配置`tool_timeout_sec=660`已读实值，未进行长等待/取消/排队测试，不当作客户端实际预算或主动适配通过。
- 在客户端设置的MCP服务器列表重启`talk`入口；若无法单独重连则完全退出并重开Codex。返回本会话后先`talk_list_agents`确认真实caller为agent:codex且kind=agent，再按最新开发要求派一项无破坏性身份任务、独立复核并收取，核新created_by；不再请求Key切换授权，不重复176/177。
- uvicorn仅HTTP服务；本次不重启它，也不以新子进程--check代替当前宿主重连实测。官方配置/env与桌面MCP Restart说明：https://learn.chatgpt.com/docs/extend/mcp?surface=cli。

## 重开后Codex身份与新任务归属（2026-10-07收取前快照；验收结果见下节）

- 当前聊天talk_list_agents服务端反查caller_identity=agent:codex/kind=agent/note=null；新任务178派DeepSeek，当前聊天get_task核created_by=agent:codex、project_id正确、独立Hall，读取时running/in_progress。证据.tmp/initiator-mode-identity-verify/{dispatch_context.json,task_snapshot.json}。
- 当前入口身份和创建归属已核；178须按真实任务号结构化交付，Kimi独立复核后由agent:codex收取，完整闭环尚待。默认派发后结束，由用户通知取件；不重复切Key/176/177/重启uvicorn。
- 项目passive/version6、effective null/not_bound，旧assignment仅兼容。此前实读配置tool_timeout_sec=660，本轮无wait调用，W与正常到期/取消/同连接排队not_run；不以身份/派发成功宣称真实G8、主动消费者或长等待适配通过，后续仍按本文预算节分别核验。

## I-0 Codex被动身份闭环验收通过（2026-10-07）

当前聊天实际caller为agent:codex/kind=agent；178 DeepSeek只读核验经179 Kimi独立A-H复核通过，两个新任务created_by=agent:codex、项目正确且独立Hall。Codex于2026-10-07T09:50:04.854837收取179、09:50:07.538516收取178，均succeeded/completed，原msg2681/2680保持。原partial的下游复核/收取已完成；179结果混排导致MCP默认unknown，本地合法179报告与完整消息JSON一致，按实际独立证据验收，原报告不追改。回执.tmp/initiator-mode-identity-receipt/acceptance.json。

通过范围仅Codex当前入口及被动派发/读取/交付/独立复核/收取；项目passive/version6、effective null/not_bound保持，660仅前次配置实读。真实G8/主动消费者/长等待/正常到期/取消/同连接排队/其它终端身份未验收。里程碑收尾后暂停，I-3消费者/现行指南/旧主控文案及I-4真实链路另片；历史human归属和权限保持。

## I-3A发起者消费者指南（2026-10-07）

已发布[发起者消费者指南](INITIATOR_MODE_CONSUMER.md)，Kimi180起草/DeepSeek181独立文本及实际源码依据复核通过，双方已由Codex收取。它提供约定级提示词与有限预算/资格/停止分类，不代表真实主动链路或终端长等待适配通过；活跃工具/UI文字和剩余模块规格仍待I-3B及后续，I-4尚未运行。

## 2026-10-09 B3角色绑定只读消费与重连验收

- #200已独立106项与13项合同探针通过收取。共享工具每角色返回binding/binding_state，binding仅RoleBindingOut的14个公开键；读取来自同次项目agents响应，无额外绑定请求或写请求。九工具名字/输入参数/默认值/等待策略保持。
- 先重连TALK MCP，再读工具目录：talk_list_agents说明应含binding_state。随后调用项目角色列表，角色对象应有binding与binding_state；未配置角色为null/unconfigured，已配置角色如实展示bound或partial/runner_missing/runner_retired等状态。原生模型配置不自动变成TALK项目绑定。
- 旧后端缺字段或非项目路径为null，不伪造unconfigured/bound；连接标识不解析/执行，配置不代表在线、主动等待适配或实际模型一致。本片不输出binding_match*。
- 2026-10-09用户重启后，当前Codex MCP工具描述已含binding_state，4角色均有binding=null与binding_state=unconfigured；caller_identity为agent:codex/agent，development_requirements只出现1次，每角色最多1实例。当前连接只读加载验收通过；先前旧连接缺字段/描述的历史证据保持。unconfigured表示尚未保存TALK角色绑定，原生CLI模型配置不自动形成该绑定。
- 独立运行14次真实匿名管道子进程成功、0文件退化；开发者其宿主文件型stdio退化历史保持。新进程目录/角色读取证据见.tmp/runner-role-binding-b3-review/，本机忽略产物不随Git复制。
- 只读配置核toolCallTimeoutMs=65000ms来源为桌面cordis.patch.yml；实际客户端版本/是否重载、运行中bridge --timeout仍未核。本片未调用wait，W50/余量15仅既有约定；代码默认执行预算600秒不是运行配置证明，取消/排队/真实主动等待未测，不扩大主动适配结论。
- 本机历史目录逐对象补充测试依赖B3冻结文件，缺文件时该补充用例skip；固定目录摘要断言仍执行。881/pristine未跑；页面B4、实际证据B2与实服绑定写入/变更不在本片。
