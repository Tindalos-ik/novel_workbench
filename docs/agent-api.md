# Agent API 与驱动规范

Agent 模块挂载在 `/api/v1/agents`（核心实现见 `backend/app/agents/api.py`、`runtime.py`、`store.py`、`settings.py`、`resources.py`）。

除 SSE 事件流外，所有请求须携带 `X-Workbench-Agent: 1`；项目级接口同时携带 `X-Project-Id: <project_id>`。

## HTTP 接口

### Provider 与配置

| 方法与路径 | 说明 |
| --- | --- |
| `GET /providers` | 列出 `omp`、`codex`、`agy` 的发现路径、版本探测、连接状态、能力映射与配置字段 |
| `POST /providers/{provider}/probe` | 执行 `<exe> --version`（4 秒超时）探测版本 |
| `PUT /providers/{provider}/executable` | `{path: string \| null}`：保存或清除本机可执行文件绝对路径覆盖 |
| `POST /providers/{provider}/connection` | 在临时目录启动原生 CLI 完成握手并拉取 `state` 后关闭，返回连接状态 |
| `GET /providers/{provider}/models?session_id=` | 获取模型目录（传入已有会话时复用该会话进程，否则起临时连接） |
| `GET/PUT /preferences?scope=global\|project` | 读写默认 Provider（`defaultProvider` 与生效值 `effectiveDefaultProvider`） |
| `GET/PUT /settings/{provider}?scope=global\|project` | 读写全局或项目级配置；`PUT` 传 `{values}` 整体替换该层，传 `{}` 恢复继承 |

### 会话、消息与控制

| 方法与路径 | 说明 |
| --- | --- |
| `GET /sessions?q=&group=&archived=false&limit=100&offset=0` | 分页列出当前项目会话（按最近活动倒序，`q` 匹配标题、分组及用户输入/助手文本） |
| `GET /groups?archived=false` | 返回当前项目已使用的非空分组列表 |
| `POST /sessions` | `{provider, title?, group?, config?}`：创建会话记录（`201`，不立即启动 CLI） |
| `GET / PATCH / DELETE /sessions/{sid}` | 查询、编辑（`title`/`group`/`archived`）或删除工作台会话；运行中禁止归档或删除（`409`） |
| `GET/PUT /sessions/{sid}/settings` | 读写会话级配置覆盖；全部变更均为 `immediate`/`nextTurn` 时直接热应用到活进程，否则下次重连生效 |
| `POST /sessions/{sid}/messages` | `{text, resourceRefs?, attachments?}`：异步发起一轮任务，返回 `202 Task`；已有进行中任务返回 `409` |
| `GET /sessions/{sid}/tasks` / `GET /sessions/{sid}/tasks/{tid}` | 查询任务列表或单个任务状态 |
| `POST /sessions/{sid}/stop` | 取消当前进行中的任务（保留进程与会话） |
| `POST /sessions/{sid}/close` | 停止活动任务并关闭底层 CLI 子进程，保留会话记录与原生映射 |
| `POST /sessions/{sid}/resume` | 根据已保存的 `native_id` 重新启动 CLI 并恢复原生会话 |
| `POST /sessions/{sid}/approvals/{request_id}` | `{optionId}`：回复挂起的原生审批请求（`204`） |
| `POST /sessions/{sid}/actions/{name}` | 执行原生动作：`state`、`models`、`configure`、`compact`、`fork`、`queue`、`steer`，请求体 `{data: {...}}` |

### 历史、事件流与导出

| 方法与路径 | 说明 |
| --- | --- |
| `GET /sessions/{sid}/history` | 查询持久化事件，支持 `latest=true`（附带 `asOfSeq`、`sessionState`、`pendingApprovals`）、`before=<seq>` 或 `after=<seq>`（三者互斥），默认 `limit=200` 且单页负载上限 8 MiB |
| `GET /sessions/{sid}/events?project_id=<id>&after=0` | SSE 实时事件流，每条带 `id: <seq>`，重连时优先使用 `Last-Event-ID` 续接，每 15 秒空闲发 `: keep-alive` |
| `GET /sessions/{sid}/export` | 导出 `text/markdown` 对话文件（包含用户输入与助手公开正文） |

### 小说资源引用与项目指令

| 方法与路径 | 说明 |
| --- | --- |
| `GET /resources?collection=&q=&limit=50` | 搜索当前项目的受管资源（返回 `collection`、`id`、`title`、`kind`、`path`、`version`） |
| `GET /resources/{collection}/{id}` | 读取指定资源的已保存正文 |
| `GET/PUT /instructions/{provider}` | 读写项目指令文件：OMP 为 `.omp/AGENTS.md`，Codex 与 Antigravity 为 `AGENTS.md`（上限 24,000 字节，带 SHA-256 `version` 乐观锁） |

## 状态、配置与输入限制

- **会话状态（`Session.status`）**：`idle` → `starting` → `running` ↔ `waiting_approval` → `cancelling` → `ready` / `closed` / `failed`。
- **任务状态（`Task.status`）**：`starting` → `running` ↔ `waiting_approval` → `cancelling` → 终态 `completed` / `cancelled` / `failed`。
- **配置分层与生效时机**：按 `字段默认 < 全局 < 项目 < 会话` 合并。字段 `apply` 支持 `immediate`（立即）、`nextTurn`（下一轮）、`restart`（重启子进程）与 `newSession`（新建会话）。后端统一拦截危险权限值（如 `yolo`、`bypasspermissions`、`unrestricted` 等）。
- **输入与资源引用（`resources.py`）**：
  - 单条消息请求体上限 `6 MiB`，文本上限 `24,000` 字符。
  - `resourceRefs` 最多 12 项，单项正文上限 `128 KiB`，合计 `256 KiB`；后端按 ID 读取磁盘已保存正文并拼接到本轮输入，事件库只存引用元数据。
  - `attachments` 最多 4 项，单项 `2 MiB`，合计 `4 MiB`（Base64 编码）。文本附件（`text/plain`、`text/markdown`）内联到提示词；图片（PNG/JPEG/WebP/GIF，按魔数校验）透传给支持 `images` 能力的 Provider。
- **文件跳转与输出过滤**：原生事件中的 `file.change` 与 `tool.*` 路径会映射为项目相对路径；命中受管文件时附加 `resource: {collection, id, path, line?}` 供前端点击跳转，越界路径会被过滤。流式输出经过 `TextFilter`（`text.py`）实时移除控制字符并脱敏常见凭据模式，每轮公开输出上限 `4 MiB`。

## 统一事件类型

每条事件格式为 `{seq, sessionId, taskId, time, kind, data}`：

| `kind` | `data` 内容 |
| --- | --- |
| `session.state` | `{status, connected, activeTaskId}` |
| `task.started` / `task.finished` | `Task` 对象（含 `status`、起止时间、`error`） |
| `message.user` | `{text, resourceRefs, attachments}`（附件只含名称、MIME 和大小） |
| `message.start` / `text.delta` / `message.end` | `{messageId?, role?, text?}`（`message.end` 的 `text` 为该消息最终完整文本） |
| `reasoning.delta` / `reasoning.summary` | `{messageId?, text}`（Provider 提供的公开思考摘要） |
| `tool.start` / `tool.update` / `tool.end` | `{toolCallId, name?, title?, status?, arguments?, result?, isError?, resource?}` |
| `approval.request` / `approval.resolved` | `{requestId, description, options: [{id, label}], expiresAt, resource?}` / `{requestId, outcome}` |
| `file.change` | `{path, operation?, resource?}` |
| `context.update` | `{usedTokens?, maxTokens?, estimated?}` |
| `usage.update` | `{turn?, session?, cost?, rateLimits?}` |
| `queue.update` | `{items: [{id?, text}]}` |
| `notice` / `compaction.start` / `compaction.end` | 通知与上下文压缩进度 |

## 后端 Provider Driver 接入规范

每个适配器位于 `backend/app/agents/providers/<id>.py`（在 `registry.py` 的 `IDS` 中注册），导出一个 `PROVIDER` 描述对象：

- `id`：Provider 标识（`omp`、`codex`、`agy`）。
- `commands`：自动发现的可执行文件名列表（Windows 只接受原生 `.exe` 并校验 `MZ` 头）。
- `capabilities`：20 个标准能力布尔映射（`streaming`、`modelSelection`、`modelSwitch`、`thinkingLevel`、`reasoningSummary`、`tools`、`approval`、`contextUsage`、`contextContents`、`compact`、`resume`、`fork`、`interrupt`、`queue`、`steer`、`fileReferences`、`images`、`usage`、`cost`、`rateLimits`）。
- `fields`：静态配置字段定义列表（`id`、`label`、`type`、`options`、`default`、`apply`、`allowCustom` 等）。
- `async open(executable, cwd, state_dir, native_id, config, emit)`：启动并握手，返回一个会话级 `Driver` 实例。

`Driver` 实例需要实现：

- `native_id`：当前原生会话 ID（供 Runtime 持久化到 SQLite）。
- `async send(text, attachments)`：发送一轮输入并等待原生回合结束，通过 `await emit(kind, data)` 推送归一化事件。
- `async approve(request_id, option_id)`：把用户选择的原生 `optionId` 回传给 CLI（Runtime 为浏览器另行分配公开 `requestId` 并管理 120 秒超时上限）。
- `async cancel()`：请求中断当前回合。
- `async close()`：停止任务、关闭子进程并清理临时文件。
- `async action(name, data)`：实现 `state`、`models`、`configure`、`compact`、`fork`、`queue`、`steer`；`fork` 返回 `{"nativeId": ...}` 后，Runtime 会创建新工作台会话并绑定到同一 `state_key` 目录。
- `wait_closed()`（可选）或触发内部事件 `process.exit`：用于在子进程意外退出时通知 Runtime 结算会话状态。若支持定点分支，可在回合中发送内部事件 `task.anchor {anchor}` 并在 `state.actions` 声明 `forkBefore: true`。

具体三个适配器的实现细节见：[OMP](agent-omp.md) · [Codex](agent-codex.md) · [Antigravity](agent-agy.md)。
