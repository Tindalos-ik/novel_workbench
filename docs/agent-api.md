# Agent V2 浏览器与 Driver 契约

## HTTP 边界

前缀 `/api/v1/agents`，JSON UTF-8，错误沿用 V1 `{detail}`。除「本机」路由外，JSON/下载请求均传 `X-Project-Id`。所有非 SSE Agent 请求传 `X-Workbench-Agent: 1`；SSE 用 `project_id` 且遵守后端 Host、Origin 与 Fetch Metadata 检查。通过同源 Vite 代理或受信本地服务调用。不能传 cwd、原生会话 ID、环境变量、密钥、任意 RPC 或 shell 参数。小说根由 `Projects.locate` 解析且是产品默认 cwd，不是沙箱。鉴权由 CLI 自取；工作台既不建立 Agent 循环，也不执行独立沙箱。

Agent SQLite 按首次 Agent 请求打开。无法打开、读取或迁移时，Agent API 返回 `503`，保留原文件，修复存储后可再次请求；V1 健康检查和小说接口不依赖 Agent 库。

| 方法与路径 | 请求 | 成功结果 |
| --- | --- | --- |
| `GET /providers`（本机） | — | `Provider[]`；不启动会话或模型。 |
| `POST /providers/{provider}/probe`（本机） | — | `Provider`；有界重测 `--version`，与连接状态分开。 |
| `PUT /providers/{provider}/executable`（本机） | `{path:string|null}` | `Provider`，绝对原生程序手动覆盖，`null` 恢复自动发现；只保存到本机状态，不读项目配置。 |
| `POST /providers/{provider}/connection`（本机） | — | `{status:"ready"\|"unavailable"\|"failed",checkedAt,detail?}`；临时工作区原生握手，关闭后才返回，不发模型提示。 |
| `GET /providers/{provider}/models` | `session_id?` | `{models:[{id,label,provider?,efforts?,modalities?,isDefault?}]}`；已有会话用该 Driver，否则用临时原生连接，目录不等于模型可生成。 |
| `GET/PUT /settings/{provider}` | `scope=global\|project`；PUT `{values:{…}}` | `{values,effective,fields,sources}`；全局调用不传项目头。PUT 替换该层，空对象恢复继承。 |
| `GET/PUT /preferences` | `scope=global\|project`；PUT `{defaultProvider:"omp"\|"codex"\|"agy"\|null}` | `{defaultProvider,effectiveDefaultProvider}`；项目 `null` 继承全局，全局 `null` 无默认。只影响新会话预选，不切换既有会话，不替换不可用 Provider。 |
| `GET /sessions` | `q?`, `group?`, `archived=false`, `limit=100`, `offset=0` | `Session[]`，最近活动优先；搜索标题、分组、已存输入与公开回应。 |
| `GET /groups` | `archived=false` | `{groups:string[]}`，当前项目已有会话的非空分组。 |
| `POST /sessions` | `{provider,title?,group?,config?}` | `201 Session`；仅持久化，不启动。Provider 不可用时返回 `503`，不创建记录。 |
| `GET/PATCH/DELETE /sessions/{sid}` | PATCH `{title?,group?,archived?}` | `Session` / `Session` / `204`；活动任务时归档/删除返回 `409`，删除关闭进程及删除工作台记录，不删除 CLI 全局历史。 |
| `GET/PUT /sessions/{sid}/settings` | PUT `{values:{…}}` | 同配置视图；会话层覆盖，空对象恢复继承。配置变更不影响进行中的回合；按字段使用时机应用或重连。 |
| `POST /sessions/{sid}/messages` | `{text,resourceRefs?:[{collection,id}],attachments?:[Attachment]}` | `202 Task`；已有执行返回 `409`，不隐式排队。 |
| `GET /sessions/{sid}/tasks` | `limit=100`, `offset=0` | `Task[]`（最近优先）。 |
| `GET /sessions/{sid}/tasks/{tid}` | — | `Task`。 |
| `POST /sessions/{sid}/stop` | — | `Session`；请求取消当前任务，等待其结算用 SSE 或任务查询。 |
| `POST /sessions/{sid}/close` | — | `Session`；停止活动任务并关闭实际进程，保留工作台记录与原生映射。 |
| `POST /sessions/{sid}/resume` | — | `Session`；只恢复已知原生 ID，无映射 `409`；不会加载别的项目、静默创建新会话或回灌展示历史。 |
| `POST /sessions/{sid}/approvals/{request_id}` | `{optionId}` | `204`；精确响应当前原生请求，过期/失效 `409`，选项无效 `422`。 |
| `POST /sessions/{sid}/actions/{action}` | `{data:{…}}`（默认空） | `{result:…}`；允许 `state`, `models`, `configure`, `compact`, `fork`, `queue`, `steer`。`configure` 写会话配置（`data.values`）；`compact` 可传 `data.customInstructions`；`fork` 返回新 `Session`；`queue`/`steer` 为显式原生动作（`data.text`），不是新模型任务的完成确认。功能缺失 `409`。 |
| `GET /sessions/{sid}/history` | `after=0` 或 `latest=true` 或 `before=<seq>`，`limit=200` | `{events,nextAfter,hasEarlier}`；有界且均按序升序；`latest` 另返回 `{asOfSeq,sessionState,pendingApprovals}`，原子快照。向上翻采用排他 `before`。 |
| `GET /sessions/{sid}/events` | `project_id`, `after=0`，或 `Last-Event-ID` | `text/event-stream`；有头时优先头，断线后继续。 |
| `GET /sessions/{sid}/export` | — | `text/markdown; charset=utf-8`；所保存的用户文本与公开助手文本（含已收到的部分），不含工具参数、原生凭据、附件字节或审批记录。 |
| `GET /resources` | `collection?`, `q?`, `limit=50` | `{resources:[{collection,id,title,kind,path,version}]}`；只列当前项目受管资源，`path` 是从小说根算的真实相对路径。 |
| `GET /resources/{collection}/{id}` | — | `{collection,id,title,kind,path,version,text}`；`text` 是经显式选择的已保存正文，不是浏览器未保存草稿。 |
| `GET /instructions/{provider}` | — | `{path,text,version}`；固定受信项目指令文件，无文件时 `text:"",version:null`。 |
| `PUT /instructions/{provider}` | `{text,version:string|null}` | 同上；`null` 只允许创建，版本冲突 `409`；不能编辑任意路径。 |

`Provider={id,available,path,version,probeStatus,adapterAvailable,adapterStatus,capabilities,fields,connection}`。`available` 表示可以新建：须能解析原生程序及适配器，且当前路径无失败的版本探测（`failed/timeout`）或连接检查（`failed/unavailable`）。`probeStatus:"unchecked"` 与 `connection:null` 表示尚无对应检查结果，不阻止新建；握手成功不表示账号可生成。两类检查独立，可在失败后复测，成功只清除本类失败；其它路径的检查结果不适用。检查失败不阻止读取已有会话历史或显式尝试恢复。静态注册 `omp/codex/agy`，`adapterStatus` 区分 `ready/missing/invalid`，与 CLI 路径探测独立。Windows 仅使用原生 `.exe`；Codex 从 PATH/已知 npm 包结构定位原生 `codex.exe`，不执行 `.cmd`。不从小说根或相对 PATH 项查找。独立版本探测不输入数据、不调用模型、不回显诊断。

`Session={id,projectId,provider,title,group,archived,cwd,status,connected,hasNativeSession,activeTaskId,createdAt,updatedAt}`。`Session.status` 为 `idle/starting/ready/running/waiting_approval/cancelling/failed/closed`。`Task={id,sessionId,status,createdAt,startedAt,finishedAt,error}`（未知时间和错误为 `null`），任务终态为 `completed/failed/cancelled`。任务终态不代替会话状态。停止不是关闭，关闭不是删除，切换浏览器标签不调用任何一个。审批超时取消，不默许。服务重启将遗留进行中任务结为 `failed`；已知原生 ID 可显式恢复。权限/许可错误不能结为成功或触发自动重发。

配置为 `field.default < 全局 < 项目 < 会话`，来源逐字段。`fields` 描述 `id,label,type,options?,default?,apply?,description?`；`type` 为 `string/select/boolean/integer/number`，`options` 是 `{value:string,label:string}[]`。`apply` 为 `immediate/nextTurn/restart/newSession`（默认 `restart`），含义分别是立即、下一轮、重启 CLI、新建会话。未知/不适用值拒绝；自定义模型 ID 仅当字段声明 `allowCustom`。按原生组合验证权限，不接受凭据、任意配置键和可执行参数。`state` 可返回原生有效配置的公开字段及动态 `fields`/`actions`（目标值不等于已生效值）。底层完整配置、系统 prompt、stderr 不转发；全局变更不改写用户 CLI 设置。

当覆盖清空且没有上层或字段声明默认值时，不再由工作台指定该项，CLI 可能保留会话自身的原生默认或已保存值。读取 `state` 核对原生生效值；不将清除工作台覆盖视为重置原生账号偏好。

`Provider.capabilities` 是布尔映射：`streaming,modelSelection,modelSwitch,thinkingLevel,reasoningSummary,tools,approval,contextUsage,contextContents,compact,resume,fork,interrupt,queue,steer,fileReferences,images,usage,cost,rateLimits`。`state.actions` 是 `{compact?,fork?,queue?,steer?,forkBefore?}` 的布尔映射；动态限制和当前模型输入类型优先，缺少证据不启用。普通 `fork` 从当前位置创建新会话。只有支持原生锚点、工作台能验证归属且 `forkBefore` 为真，才接受 `fork` 的 `{beforeTaskId}`；否则拒绝，绝不当成普通分叉或文件回滚。

`Attachment={name,mimeType,data}`：`data` 为纯 Base64，接受魔数与 MIME 一致的 PNG/JPEG/WebP/GIF 和 UTF-8 plain/Markdown，最多 4 项，每项 2 MiB、合计 4 MiB，HTTP 消息体限 6 MiB；不接 URL 或文件路径，不持久化字节。图片仍受原生协议单帧及所选模型限制（如 OMP 1 MiB 物理帧），不静默丢弃。显式资源引用最多 12 项，单项正文限 128 KiB、合计限 256 KiB，只在发出本轮时解析稳定 ID，持久记录引用元数据而非附加正文。固定项目指令文件：OMP `.omp/AGENTS.md`，Codex `AGENTS.md`，Agy `AGENTS.md`，限 24,000 UTF-8 字节；修改有版本保护，实际加载时机由原生 CLI 决定。原生文件轨迹如能映射到项目内受管资源，附 `resource:{collection,id,path,line?}` 供跳转；找不到、越界、链接或删除后的文件不生成跳转。Agent 文件轨迹不是磁盘写入归因；V1 `/events` 继续刷新文件、处理编辑冲突。

## 事件和游标

每条 `{seq,sessionId,taskId,time,kind,data}`：`seq` 由 SQLite 分配且严格递增，跨会话可能有空洞；`taskId` 可为 `null`。SSE 以 `id: <seq>` 和 `data: <完整 JSON>` 发默认 `message`，空闲注释心跳；没有 JSON 合成增量，断线恢复以最后实际处理的序号去重。状态与对应事件同事务；任务终态 `task.finished` 恰好一次。待审批在重放后以最后状态为准（过期/退出/取消产生 `approval.resolved`）。事件、Markdown、模型描述都是非可信文本；浏览器不执行其中 HTML/命令。

初次以 `latest=true` 建立快照：`asOfSeq` 是该会话事件高水位（无事件为 `0`）；`sessionState` 与 `session.state` 同结构；`pendingApprovals` 是同一 SQLite 快照内仍有效的 `{taskId,requestId,description,options,expiresAt,resource?}[]`，不受历史页大小影响。先用它初始化审批，再从 `asOfSeq` 连接 SSE；旧页不得重新激活按钮。重连时收到的 `approval.resolved` 以序号顺序清理审批。公开 `requestId` 由工作台为每次审批生成，避免重新连接或原生 ID 复用时错批；`optionId` 仍是当次原生选项。

流式正文在识别到可能被拆开的凭据或带查询串 URL 时，先保留候选，完成脱敏后才持久化；中断时丢弃未决候选。公开输出上限为每轮 4 MiB（最终快照替换相应正文，不重复计入同一内容）；超过上限停止并标记失败，不能把截断结果当作生成成功。

| `kind` | `data` 公共内容 |
| --- | --- |
| `session.state` | `{status,connected,activeTaskId}` |
| `task.started`, `task.finished` | `Task` |
| `message.user` | `{text,resourceRefs,attachments}`；仅记录可见输入与引用/附件元数据。 |
| `message.start`, `text.delta`, `message.end` | `{messageId?,role?,text?}`；每轮独立，最终 `text` 若有为快照而非再追加。 |
| `reasoning.delta`, `reasoning.summary` | `{messageId?,text}`；仅 Provider 已区分的公开摘要。 |
| `tool.start`, `tool.update`, `tool.end` | `{toolCallId,name?,title?,status?,arguments?,result?,isError?,resource?}` |
| `approval.request` / `approval.resolved` | `{requestId,description,options:[{id,label}],expiresAt,resource?}` / `{requestId,outcome}` |
| `file.change` | `{path,operation?,resource?}`，仅原生通知，不能取代 V1 文件监听。 |
| `context.update` | `{usedTokens?,maxTokens?,estimated?}`；仅上下文窗口，不是累计消耗。 |
| `usage.update` | `{turn?,session?,cost?,rateLimits?}`；turn/session 分别为 `{input?,output?,cacheRead?,cacheWrite?,total?}`，cost 为 `{amount,currency,estimated,scope:"turn"或"session"}`，rateLimits 为 `{label?,usedPercent?,resetsAt?}[]`，重置时间 ISO 8601。缺失不代表 0。 |
| `queue.update` | `{items:[{id?,text}]}`，队列变化不证明输入已被模型处理。 |
| `notice`, `compaction.start`, `compaction.end` | Provider 的公开归一化字段；不得输出隐藏上下文、原始诊断或私有推理。 |

## 后端 Driver 接入

沿用 [计划](agent-v2-plan.md) 的 `PROVIDER` 和异步 `open(executable,cwd,state_dir,native_id,config,emit)`，参数均是后端校验所得。`send(text,attachments)` 只接完成验证后的图片列表（`type:"image",name,mimeType,data`），显式选取的文本由后端合并进 `text`。`send` 等真实原生终态；失败/认证错误抛异常，Runtime 不重发。`emit(kind,data)` 先白名单和脱敏再持久化；不要给它原始 RPC、请求头、原始 stderr、隐藏推理或整份设置。原生审批选项 ID 原样用于 Driver，应答由 `approve` 再校验。进程退出请 emit `process.exit`（内部信号，不透传原始诊断），或者 Driver 提供 `wait_closed()`；`close()` 确保停止并回收子进程，`open` 在异常或取消后同样清理。`action` 按计划命名；`fork` 返回 `{nativeId}` 或更新 Driver 的 `native_id`，Runtime 取新映射并关闭当前 Driver，来源和分支各自用显式 ID 重新加载。

若 Driver 能确定当前任务的原生「此前分叉」锚点，可以发内部 `task.anchor {anchor}` 并在原生 `state.actions` 返回 `forkBefore:true`。Runtime 只为当前项目、当前会话的直接任务映射公开 `beforeTaskId`，调用原生 `action("fork", {"beforeAnchor":…})`；不向浏览器公开锚点。没有这两个条件便拒绝，不把定点请求退化为普通分叉。
