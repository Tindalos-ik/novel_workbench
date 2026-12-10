# V2.0 · Codex 原生协议（阶段一）

**选型：本地后端托管已安装的 `codex app-server --listen stdio://`。** 用 Codex 的 thread、turn、item、工具和审批，不重建 Agent 循环。`codex exec --json` 是非交互批处理事件流，不作为多轮 UI 和双向审批的主接口。CLI 本地运行不代表模型离线；提交的正文和附件可能发给所选 provider。

## 证据与版本

- 本机 Windows x64：PATH 上的 npm 启动器与包内原生 `codex.exe` 均报告 `codex-cli 0.160.1`。`codex --help`、`codex app-server --help`、`codex app-server generate-json-schema --help`、`codex exec --help` 均可用；`app-server` 子命令标为 experimental，stdio 是默认传输。
- 同一二进制的 `generate-json-schema` 在临时目录生成普通（314 份 JSON）和 `--experimental`（440 份 JSON）两套产物。下表的「原生」指 **0.160.1** 的 Schema/源码存在该能力，不代表当前账号可用；研究优先使用本机 Schema 和版本标签，而非滚动文档。
- 官方入口：[App Server](https://developers.openai.com/codex/app-server)、[非交互模式](https://developers.openai.com/codex/noninteractive)、[0.160.1 发布](https://github.com/openai/codex/releases/tag/rust-v0.160.1)、[版本化协议和方法注册](https://github.com/openai/codex/tree/rust-v0.160.1/codex-rs/app-server-protocol/src/protocol)、[版本化服务端实现](https://github.com/openai/codex/tree/rust-v0.160.1/codex-rs/app-server/src)、[版本化实现补充](https://github.com/openai/codex/blob/rust-v0.160.1/codex-rs/app-server/README.md)。

## 原生登录补充验收

在授权下直接启动已安装的 `codex.exe`，**继承通常的原生环境，不覆盖 `CODEX_HOME`、provider、模型或凭据存储**。新建临时空小说目录作为进程 cwd；只在本次启动参数设置 `read-only` / `never`，禁用 shell 工具及快照、hooks、apps、远程插件、multi-agent（含 v2）、memories、goals 和 web 搜索，不改登录或用户配置。只记录脱敏的 `account/read {refreshToken:false}` 和目录结果；未读取、复制或打印凭据文件。

| 验收项 | 本机观测 |
| --- | --- |
| 已有登录与目录 | stdio 握手成功（Windows、`0.160.1`）。`account/read` 返回非空 `account`，`requiresOpenaiAuth:true`。`model/list` 可见 6 项，唯一 `isDefault:true` 为 **`gpt-6.1-terra`**，没有 `gpt-6.2-sol`。不据此推断账号的所有模型权限。 |
| 真实标记与跨进程续聊 | 默认不是 Sol，按验收条件在目录检查后停止。未创建线程、未发 `turn/start`、未显式选模型、未发生额度错误或重试。**原生环境的推理和续聊未验收**；stdio 进程在 stdin EOF 后退出，退出码 `0`。 |

复验沿用下节的握手、分页、事件和 EOF 操作；不设置临时 `CODEX_HOME`，去掉 `cli_auth_credentials_store` 覆盖，`thread/start`、`turn/start` 和 `thread/resume` 省略 `model`。仅当目录默认是 Sol 且 `thread/start` 回显同一个 Sol 时发送标记；如需要显式选择，只允许 `gpt-6.2-sol`，不能用它绕过非 Sol 默认的停止条件。第一轮须 `completed` 且完成的 `agentMessage.text` 匹配标记；重启后以原 ID 恢复，核对历史，再只问上一轮的标记，不在新输入中泄露标记。只接受第二次 `completed` 且回答匹配；额度拒绝立即停止，不重发。

## 匿名隔离对照与复验

在 Windows 以原生 `codex.exe` 启动两个独立进程。两者使用同一个新建空工作目录 `WORK` 和同一个独立临时 `CODEX_HOME`（首次为空）；子进程只继承 `PATH`、`SYSTEMROOT`、`TEMP` 等运行所需的 OS 环境，不继承认证、provider 或代理覆盖。不读取、复制或传入用户凭据，不使用用户的小说、项目配置或历史。仅启动本机已安装的程序：

```sh
codex app-server --listen stdio:// \
  --disable shell_tool --disable shell_snapshot --disable hooks --disable apps \
  --disable remote_plugin --disable multi_agent \
  -c 'sandbox_mode="read-only"' -c 'approval_policy="never"' \
  -c 'web_search="disabled"' -c 'cli_auth_credentials_store="file"' \
  -c 'analytics.enabled=false'
```

复验用 `subprocess.Popen` 等直接启动并打开 stdin/stdout/stderr 管道，`cwd=WORK`、`CODEX_HOME` 指向另一临时目录。上例是参数清单；Windows 用原生 exe 和 argv 数组，不经 shell 插值。每个请求下表写为 `method` 与 `params`，实际每行一个 `{"id":1,"method":"…","params":{…}}`，同进程每个请求用不同 `id`，不要加 `jsonrpc`。`initialized` 是通知，单独发 `{"method":"initialized","params":{}}`。持续读 stdout、另行排空 stderr；只记录已知状态、合成消息是否匹配，不保存原始日志。不要把请求全部写完后立即关 stdin。

| 顺序 | 请求与判据 | 本机观测 |
| --- | --- | --- |
| 1. 进程 A 握手 | `initialize {"clientInfo":{"name":"novel_workbench_probe","version":"0.0.1"}}`，收到结果后发 `initialized`。`account/read {"refreshToken":false}`；`model/list {"cursor":null,"limit":100,"includeHidden":false}`，按 `nextCursor` 翻页。 | `platformFamily=windows`、`platformOs=windows`，`userAgent` 含 `0.160.1`。`account:null`、`requiresOpenaiAuth:true`；目录 8 项，默认 `gpt-6.1-sol`，不含 `gpt-6.2-sol`。只说明隔离配置未登录和该次目录内容。 |
| 2. 真实提示 | `thread/start {"cwd":"<WORK 的绝对路径>","model":"gpt-6.2-sol","sandbox":"read-only","approvalPolicy":"never","ephemeral":false}`；保存 `result.thread.id`。`turn/start {"threadId":"<threadId>","input":[{"type":"text","text":"Remember the marker NW_PROBE_762. Reply with exactly NW_PROBE_762. Do not use any tool."}]}`；保存 `result.turn.id`，等同一 thread/turn 的 `turn/completed`。 | `thread/started`；模型回显 `gpt-6.2-sol`，provider `openai`，策略为 `{type:"readOnly",networkAccess:false}` / `never`。回合 ACK 为 `inProgress`；有 `turn/started`、`userMessage` 的 `item/started` / `item/completed` 及异步 `error`。终态 **`failed`**，`turn.error.codexErrorInfo` 的键为 `httpConnectionFailed`，错误消息含 **`missing bearer`**。无 `agentMessage`、无文字增量。应用只发起一次 `turn/start`；多条错误是 CLI 自己的事件，不是应用重发。 |
| 3. 关闭 / 进程 B 原生恢复 | A 在终态后关闭 stdin 并等待退出。以原 `WORK`、`CODEX_HOME` 启动 B，重复握手；`thread/resume {"threadId":"<threadId>","cwd":"<WORK 的绝对路径>","model":"gpt-6.2-sol","sandbox":"read-only","approvalPolicy":"never","excludeTurns":true}`。接着 `thread/turns/list {"threadId":"<threadId>","limit":10}`、`thread/items/list {"threadId":"<threadId>","turnId":"<turnId>","limit":10}`。最后同样关闭 B。 | A、B 均在 stdin EOF 后以 `0` 退出。恢复返回同一 thread ID；列表找到同一 turn ID，状态仍为 `failed`；`data[].item` 中 `userMessage.content[].text` 与原提示完全匹配。确认的是跨进程持久历史，不是模型成功或续聊记忆。 |

这里的 `missing bearer` 来自本次主动使用空 `CODEX_HOME` 且不继承认证环境的测试条件，**不是用户原生 CLI 不可用的证据**。也不能把线程回显 `gpt-6.2-sol` 当成上游已使用该模型。

## 能力与限制

| 能力 | 0.160.1 原生协议 | 本次实测 / 不可用或不确定 |
| --- | --- | --- |
| 会话、流式消息 | `initialize {clientInfo,capabilities?}` → `initialized`；`thread/start`；`turn/start {threadId,input}`；`turn/started`、`item/started`、`item/agentMessage/delta {threadId,turnId,itemId,delta}`、`item/completed {threadId,turnId,item}`、`turn/completed {threadId,turn}`。 | 两种环境都握手成功。仅匿名对照提交了用户消息并观察到失败终态；未得到 `agentMessage` 或文本 delta。 |
| 模型列表、选择、动态切换 | `model/list {cursor,limit,includeHidden}` → `{data,nextCursor}`，条目含 `model`、`isDefault`、`inputModalities`、`defaultReasoningEffort`、`supportedReasoningEfforts`。`thread/start.model` / `thread/resume.model`；`turn/start.model` 对本轮和之后的轮次生效。实验 `thread/settings/update` 等 `thread/settings/updated` 确认；实验 `turn/settings/update {threadId,turnId,model,…}` 的 `applied` 只对以后捕获设置的步骤可见；`targetUnavailable` 表示目标已不可用。`model/rerouted {fromModel,toModel,reason,…}` 可报告改路由。 | 两次列表均未列出 `gpt-6.2-sol`；匿名对照回显请求模型，不代表可推理。原生目录默认 Terra，按条件未提交。模型推理及动态切换未验收。 |
| 思考强度、公开摘要 | `turn/start.effort` 取模型目录下发的 `supportedReasoningEfforts[].reasoningEffort`，不硬编码档位。`summary` 为 `auto`、`concise`、`detailed`、`none`。公开摘要可消费 `item/reasoning/summaryPartAdded`、`item/reasoning/summaryTextDelta` 和完成的 `reasoning` item 的 `summary`。 | 未实测输出。原生有 `item/reasoning/textDelta` 不代表能取到模型私有思维链；不展示或记录该流。摘要可为空。 |
| 工具 | Codex 执行；item 类型包括 `commandExecution`、`fileChange`、`mcpToolCall`、`webSearch` 等。MCP 有 `mcpServerStatus/list`。实验 `thread/start.dynamicTools` 声明由客户端实现的工具，Codex 发 `item/tool/call {threadId,turnId,callId,tool,arguments,…}`，客户端回 `{success,contentItems}`。 | 本次关闭命令工具、shell 快照、hooks、apps、远程插件及子 Agent，禁用 web 搜索；未验证工具、MCP 或动态工具。阶段一不接工具。 |
| 审批与权限 | `thread/start` / `resume` 的 `sandbox:"read-only"`、`approvalPolicy:"never"` 或 `"on-request"`；`turn/start.sandboxPolicy` 用 `{type:"readOnly",networkAccess:false}` 这样的对象。`approvalsReviewer:"user"` 用于人工审核。实验 `approvalPolicy:{granular:{…}}` 区分沙箱提升、规则、MCP、权限等类别；旧 `untrusted` 即使出现在 Schema 也不是推荐选项。 | 实测只读、无命令网络、`never` 的配置回显；没运行命令或验证 Windows 沙箱的拦截。`never` 不是自动批准，也不是禁用 app-server 的模型 HTTP 请求。 |
| 审批应答 | 服务端请求 `item/commandExecution/requestApproval` / `item/fileChange/requestApproval` 以原 JSON-RPC `id` 回 `{result:{decision:"decline"}}`；`accept`、`acceptForSession`、`cancel` 也在相应 Schema，命令另有策略修订决策。`item/permissions/requestApproval` 使用 `{permissions,scope,…}`，不是 `decision`；MCP elicitation 用 `{action,content,…}`。`serverRequest/resolved` 可撤销已失效的提示。 | 未实测；产品沿用原生审批，由用户处理，不自动代批。 |
| 上下文用量、内容 | `thread/tokenUsage/updated {threadId,turnId,tokenUsage:{last,total,modelContextWindow}}`。`last` 和窗口可供上下文估算；`total` 是累计，不能当成窗口占用。`thread/read`、`thread/turns/list`、`thread/items/list` 是会话投影，不是完整模型请求、隐藏指令或压缩后逐条有效上下文。 | 会话投影已实测；未见 token 更新。完整有效 prompt 和精确剩余 token 不承诺，缺字段不显示为零。 |
| 上下文压缩 | `thread/compact/start {threadId}` 提交手动压缩，不等于压缩完成；按 turn 与 `contextCompaction` item 生命周期观察，旧 `thread/compacted` 仅兼容。自动阈值为 `model_auto_compact_token_limit` 等配置；这不是磁盘 rollout 文件压缩。 | 未实测压缩、摘要保留内容或各 provider 行为。 |
| 用量、成本、速率额度 | `tokenUsage.last/total` 含 `inputTokens`、`cachedInputTokens`、`cacheWriteInputTokens`、`outputTokens`、`reasoningOutputTokens`、`totalTokens`。`account/usage/read` 可返回账户摘要或按 `{threadId}` 返回可选 `threadUsage`：`estimatedUsageCreditsMicros`、`estimatedUsageUsdMicros`、`groups`。`account/rateLimits/read`、`account/rateLimits/updated` 提供 `rateLimits` / `rateLimitsByLimitId`、窗口 `usedPercent` / `resetsAt` / `windowDurationMins` 等。 | 未验证计费或额度。估算不当账单；缺失不当零、也不当不限。账号套餐与 API key 计费不同，见 [官方定价](https://developers.openai.com/codex/pricing)。 |
| 恢复、fork | 持久线程 `thread/resume {threadId,excludeTurns:true,…}`；使用 `thread/turns/list {threadId,cursor?,limit?}`、`thread/items/list {threadId,turnId,cursor?,limit?}` 读历史，后者 `data[]` 为 `{turnId,item,…}`。`thread/fork {threadId,lastTurnId?,ephemeral?,…}` 可产生新 ID；`forkedFromId` 标识来源（如提供）。 | 匿名对照重启后同 ID、失败轮和原用户消息均读回；原生登录未起轮。未验证恢复后的模型记忆。带失败轮 `lastTurnId` 的临时 fork 返回 JSON-RPC `-32600`，未拿到新 ID，不能推广为 fork 不可用。 |
| 取消、排队与 steer | `turn/interrupt {threadId,turnId}` 后以对应 `turn/completed.turn.status` 为准，不能撤销已完成的副作用。`turn/steer {threadId,expectedTurnId,input,clientUserMessageId?}` 注入活动轮，不是新轮。`turn/start` 在已有活动轮时也可能走原生 steer。实验 `thread/queue/{add,list,update,delete,reorder,start}` 有独立队列项 ID，`thread/queue/changed` 后重读；队列 `start` 要求线程已加载且空闲。 | 本次探针在 fork 错误后没有发出取消请求；未实测 steer 或队列。产品不能用隐式 `turn/start` 冒充排队。 |
| 引用、文件、图片 | `input[]` 支持 `{type:"text",text,text_elements?}`，`text_elements[].byteRange` 是 UTF-8 字节范围；`{type:"mention",name,path}` 和 `{type:"skill",name,path}`；图片 `{type:"image",url,…}` / `{type:"image",fileId,…}` 或 `{type:"localImage",path,…}`。`thread/attachment/{add,list,remove}` 是持久引用元数据，不等于上传、读文件或注入模型。 | 本次仅 text。没有通用 `UserInput` 文件附件类型；`mention`、路径或 Codex 输出链接不保证正文已经进入上下文。小说引用由工作台解析稳定 ID、展示并显式提交获准摘录；图片先确认 `inputModalities` 和受控本地路径，再单独验收。 |
| 原生指令来源 | Codex 按 [AGENTS.md 规则](https://developers.openai.com/codex/guides/agents-md) 合并 `CODEX_HOME` 指令与项目根到 cwd 的指令；每层优先 `AGENTS.override.md`，然后 `AGENTS.md`、`project_doc_fallback_filenames`，受 `project_doc_max_bytes` 限制。`thread/start` / `resume` / `fork` 有 `baseInstructions`、`developerInstructions` 参数，响应 `instructionSources` 列出当前加载的文件路径，不是指令正文。`model_instructions_file` 可替换模型内建指令。 | 空环境返回 `instructionSources:[]`；没有读取或暴露用户指令，未测多层优先级。小说内容不作为开发者指令。 |
| 错误与退出 | 请求错误 `{id,error:{code,message,data?}}`；异步 `error {threadId,turnId,willRetry,error}`；终态看 `turn/completed.turn.{status,error}`，`error` 含 `message`、`codexErrorInfo`、`additionalDetails`。另处理启动失败、超时、协议坏帧、进程断开。stdio 连接可用 EOF 结束独立子进程。 | 实测 turn 失败、RPC 拒绝和 EOF 退出；没有把重试事件或进程退出码当作推理结果，没有遇到或重试额度错误。 |

## 配置字段和生效时机

- **进程 / 新配置解析：** `CODEX_HOME` 决定原生身份、配置和历史的隔离范围；`-c key=value` 可覆盖默认。按[配置优先级](https://developers.openai.com/codex/config-basic)，启动覆盖高于受信任的项目 `.codex/config.toml`、profile、用户、托管默认和系统默认；强制要求不是默认值，不能被覆盖。provider 路由（`model_provider` / `model_providers`）、`model_catalog_json`、凭据存储、平台沙箱实现与 feature 应按启动配置管理，不假设活动线程可热换 provider。详见[配置参考](https://developers.openai.com/codex/config-reference)。
- **建线程 / 恢复：** `cwd` 由后端根据项目根设置；未显式选择模型时不传 `model`。权限默认交由 Codex 解析，仅在用户明确选择时传对应原生参数；核对响应的 cwd、模型和有效权限。`ephemeral:true` 不用于持久恢复。`model_reasoning_effort`、`model_reasoning_summary`、`model_context_window`、`model_auto_compact_token_limit`、`compact_prompt` 是原生配置，不是任意前端透传字段。`default_permissions` 与 `sandbox_mode` 选一套；该版 RPC `permissions` 是实验字段，不与 `sandbox` / `sandboxPolicy` 混用。
- **已加载线程：** `turn/start` 的 `model`、`effort`、`summary`、`cwd`、`approvalPolicy`、`sandboxPolicy` 等可更新本轮及后续默认，不是一轮后自动还原。`outputSchema` 仅本轮；`serviceTierForTurn` 仅新起的本轮，不改线程默认。对同一活动轮的实验设置更新不能改写已经开始的模型调用或已发出的审批。
- **查看/写入：** `config/read {cwd?,includeLayers?}` → `{config,origins,layers}`，`configRequirements/read` → `{requirements}`。`config/value/write` 用 `keyPath,value,mergeStrategy,expectedVersion?,filePath?`；`config/batchWrite` 用 `edits,expectedVersion?,filePath?,reloadUserConfig`。批写可热加载支持的运行时设置，但不热改已加载会话的模型、推理强度、Plan 强度、服务档位及旧 personality 默认。工作台阶段一不调用写配置接口，也不记录或返回整份配置。

## 推荐接口边界

- **进程 → 协议适配器（FastAPI 后端）：** 直接启动本机 CLI，三条独立管道，不用 TTY、daemon、浏览器直连或任意 JSON-RPC 代理。UTF-8 一行一帧；按 `id` 匹配响应，有 `method` 无 `id` 是通知，两者都有是服务端请求。RPC 结果和通知异步，不能假设固定到达顺序。按 `(threadId,turnId,itemId)` 归并增量，以完成 item 对齐正文；保留未知通知的兼容路径。断线以已绑定 ID 查询历史重建，不盲重发 `turn/start`。有 `willRetry` 仅更新状态；额度拒绝不自动重发。
- **适配器 → 工作台 UI：** 提供窄接口：模型选项、创建/恢复线程、提交文本、按项目过滤的 Agent 事件流、历史分页。准备支持取消时单列动作，steer/队列/审批不借发送按钮隐式触发。浏览器不持有 CLI 路径之外的执行配置、凭据、`CODEX_HOME` 或原始 stderr；持久化工作台 `projectId` 与原生 `threadId` 绑定，不以任意 thread ID 浏览本机历史。
- **项目目录和权限：** 产品默认线程 cwd 是当前小说项目根，由后端从已打开项目取得；不使用应用源码目录或前端传入的任意绝对路径。沿用已安装 Codex 的原生环境、项目配置、权限与审批，由用户在原生规则允许的范围内选择；临时目录、只读和禁用工具是本次验收条件，不是产品限制。只读也不等于路径隔离或内容不会出机。
- **实际文件变化审阅：** [原生协议](https://github.com/openai/codex/tree/rust-v0.160.1/codex-rs/app-server-protocol/src/protocol/v2) 的 `item/completed.item`（`type:"fileChange"`）含 `status` 和 `changes[]`（`path`、`kind`、`diff`），`turn/diff/updated {threadId,turnId,diff}` 提供该轮已知的聚合差异。UI 区分建议文本、待批操作和已落盘变化；以受控项目路径的前后版本及当前磁盘内容核对差异，不把通知当成所有写入（如 shell 或外部进程）的完整审计，也不把外部改动强归因给 Codex。没有基线时标明无法核实旧内容。原生已落盘的变更只审阅，不再应用一遍。
- **编辑同步：** [`backend/app/main.py`](../backend/app/main.py) 的 `/api/v1`、`X-Project-Id`、项目 SSE 与 [`frontend/src/layouts/workbench/projectData.ts`](../frontend/src/layouts/workbench/projectData.ts) 的缓存失效和草稿冲突保护维持现状。Agent 事件单独传输；项目文件通知触发重读，不能覆盖未保存草稿。由工作台发起的编辑仍走资源 API 的 `id + version` 校验。
