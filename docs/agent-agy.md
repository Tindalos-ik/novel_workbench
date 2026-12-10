# V2：Agy CLI 协议调查

## 结论

**首选 `agy acp`（ACP v1、stdio JSON-RPC）；串行降级用 Headless 双管道 NDJSON；只需一次请求时用 `agy -p --output-format json`。** 本机已验证 ACP 的建会话、双向消息、恢复、历史重放、分叉、关闭和会话级强度设置。**真实模型回显未通过**：ACP 把许可错误 `#3501` 放进 `agent_message_chunk`，随后仍回复 `stopReason:"end_turn"`；Headless 在启动时返回账号资格错误、退出 `1`，未取得会话 ID。进程正常退出、RPC 成功或能重放历史都不代表模型可用。产品将许可或资格失败记为生成失败，不自动重试，也不切换传输重发；降级仅是用户显式选择的另一种运行方式。

V1 仍以小说目录为权威数据源：`backend/app/main.py` 解析项目根、发布 `/api/v1/events?project_id=…`；`backend/app/resources.py` 和 `repository.py` 负责资源写入与版本约束；前端 `frontend/src/layouts/workbench/projectData.ts` 用 SSE 失效对应集合查询。见 [架构](architecture.md)、[HTTP 契约](api.md)、[存储](storage.md)。**产品默认以当前打开的小说根为 Agy 的绝对 `cwd`**，按项目绑定原生会话 ID；探针的无小说临时目录只用于测试。`cwd` 是工作目录，不是文件系统沙箱。Agy 聊天的更新、工具、审批和历史不替代 V1 文件事件或编辑器的草稿冲突处理。

## 版本、出处和调查边界

- Windows x64；`where.exe agy` / `(Get-Command agy.exe -CommandType Application).Source` 指向 `%LOCALAPPDATA%\agy\bin\agy.exe`（省略用户名）。`agy --version` 和 ACP `agentInfo.version` 都是 **`1.5.27`**，`agentInfo.name` 为 `Antigravity ACP Server`。文件 `285342472` 字节，SHA-256 `d9ed57ca40f41b2df6b063c47691c0bad0957f95b1cd8c633be6e463e90f6cd4`（本机指纹，不是签名校验）。
- [Google 1.5.27 发布说明][release]、[官方 GitHub 标签树][tree]、[同标签归档][archive]：归档里只有 README、CHANGELOG、反馈模板、演示与 statusline/title 示例，没有 CLI/ACP 服务端实现源码。[ACP Registry 的 Google 条目][registry] 标注 `proprietary`，提供独立 **1.5.2** 二进制清单，不等价于本机 `agy acp`。可用源码是 [ACP 标准及 v1 JSON Schema][acp-src]、[Python SDK/示例][sdk]；标准允许某事件不等于 1.5.27 会发它。不使用社区代理来替代本机证据。
- 原生 CLI 使用已有登录状态；调查未读取、导出或修改凭据，未访问错误中的账号验证链接，未安装、登录/退出账号、读取小说、使用 TUI 或私有接口。对话使用两个独立临时工作目录、合成标记和无小说的 `AGENTS.md` / `fixture.txt`；没有向 Agy 分派调查。ACP 提示禁用工具或只要求访问这两个测试文件，客户端未宣告 `fs` / `terminal` 能力，传 `mcpServers:[]`，未允许任何审批；ACP 带 `--sandbox`，会话返报 `mode=default`。Headless 使用进程级 `request-review`、禁工作区外访问、禁命令/写入/Web/MCP 的规则；没有用 `--dangerously-skip-permissions`。未实测 OS 沙箱边界，未读用户规则或配置；本机预置 hooks、插件、原生工具不因空 `mcpServers` 或空目录就保证禁用。Agy 可能自行保存这些合成会话，删除临时目录不等于删除原生历史。

## 线上字段与降级合同

### ACP：双向、可审批的主路径

[Google ACP][agy-acp] · [编辑器集成][agy-ide] · [ACP 传输][transport] · [会话][setup] · [回合][turn] · [配置][config] · [工具/审批][tools]

- 产品以当前小说根启动 `agy acp`；复现实验额外使用 `--sandbox --disable-telemetry --log-file <临时日志>`，不是产品默认参数。stdin/stdout 为 UTF-8，每行一个 JSON-RPC `2.0` 对象（无 `Content-Length`，不走 PTY）；stderr 单独排空。先 `initialize`，参数 `{protocolVersion:1,clientCapabilities:{},clientInfo:{name,version}}`，读 `result.protocolVersion/agentCapabilities/agentInfo`。只使用协商出的能力；不要伪装特定编辑器以取得其他模型。
- `session/new` 参数 `{cwd,mcpServers:[]}`，返回 `sessionId`、`configOptions` 和此版本仍提供的 `models`、`modes`。`session/prompt` 参数 `{sessionId,prompt:[{type:"text",text:"…"}]}`。回调是无 `id` 的 `session/update`，通过 `params.sessionId` 和 `params.update.sessionUpdate` 路由。`agent_message_chunk` 用 `content.{type,text}`（`messageId` 如有则用来分组），累加同一消息的增量；`user_message_chunk` 可用于重放。`session/prompt` 的最终 RPC 响应是 `result.stopReason`，不是正文；JSON-RPC `error.{code,message,data?}`、流内错误通知与进程异常退出分别处理。实测同一初始化响应里也有 `load_session`、`session_capabilities` 等兼容字段，新客户端以标准 camelCase 字段为准。
- `session/set_config_option` 参数 `{sessionId,configId,value}`；成功返回 `result.configOptions`，另可收到 `config_option_update`。用返回的 `currentValue`/`options` 刷新整个配置，不猜 slug、不靠 UI 本地改值。模型族配置 `id:"model"` 与旧 `models.availableModels[].modelId` 的含强度后缀 slug **不是**同一组值。强度 `id:"thought_level"`，模式 `id:"mode"`；产品显示 Agy 返报的当前模式，不主动切换到 `accept-edits` / `auto` 来减少审批。
- 工具事件 `tool_call`/`tool_call_update` 按 `toolCallId` 合并；字段有 `title`、`kind`、`status`（`pending/in_progress/completed/failed`），以及可能缺省的 `name/rawInput/rawOutput/locations/content`。文件提示可来自 `locations[].{path,line?}` 或 `content` 的 `diff`（`path,oldText,newText`），不保证每次真实文件变化都有事件；也不授予路径权限。只有宣告客户端能力时才应处理对应的 `fs/read_text_file`、`fs/write_text_file` 或 `terminal/*`，首版不宣告它们。
- `session/request_permission` 是 **Agent→Client 请求**，有独立 `id`、`params.{sessionId,toolCall,options}`；用原 `id` 回 `{result:{outcome:{outcome:"selected",optionId:"<本次 options 中的 ID>"}}}`。`options[].kind` 为 `allow_once/allow_always/reject_once/reject_always`，不把 `kind` 当 `optionId`；取消回 `{result:{outcome:{outcome:"cancelled"}}}`。展示 Agy 返回的原生选项，由用户决定；产品不自动批准或选择持久授权，原生授权的作用域和保存由 Agy 管理。客户端应设审批期限，到期拒绝一次，或发 `session/cancel` 并回 `cancelled`；这些是本地超时处理，不是 Agy 已证实的默认期限。`session/cancel` 是无 `id` 通知 `{sessionId}`，等原 `session/prompt` 的 `cancelled` 或错误，而非等取消 RPC 响应；超过关停期限才终止专属子进程。
- `session/resume` / `session/load` 传 `{sessionId,cwd,mcpServers:[]}`：前者不重放，后者在 RPC 响应前用 `session/update` 重放。`session/close` 只传 `{sessionId}`，正常返回 `{}`；它释放活动会话，不删除历史。最后关闭 stdin 等退出。`session/fork` 参数同 `load`（不送未协商的游标），返回新 `sessionId`，是[公开草案][fork]，只按能力和版本启用。会话 `list` 按需用相同 `cwd` 限定，不全局导入用户历史；本轮未调用 `list`。

### Headless：串行双管道与单次 JSON

[Google Headless][head] · [CLI 命令参考][ref]

- `agy --input-format stream-json --output-format stream-json`，不用 `-p`；向 stdin 写 `{"event":"user","message":{"content":"…"}}` 加换行并 flush。内容也可以是 `[{"type":"text","text":"…"}]`。等当前 `result` 再发下一条；关闭 stdin 后完成当前 turn 并退出。官方明确不支持 `control_request`/`control_response`（终止，退出 `2`）、非文本块（终止，退出 `1`）、CLI 自己回答的 `/model` 等命令（终止，退出 `2`）；未知 `event` 跳过并写 stderr。错误行为以资格检查通过为前提；本机几组输入都在资格检查时先失败，不能用其退出码推断解析行为。
- stdout 的信封为 `event:"init"`（一次，顶层 `conversation_id`；`init.cwd/tools/permission_mode/model?/agent?/json_schema?`）、`event:"step_update"`（`step_update.{conversation_id,step_index,state,step_type,text_delta?,tool_name?,tool_info?,usage?,duration_seconds?}`）、`event:"result"`（每轮一次）。`ACTIVE` 和 `DONE` 都可以带差量；只拼 `text_delta`，不要再拼 `result.response`。工具详情为 `tool_info.{name,parameters,output,error?}`，错误对象含 `type/message`；无通用文件变更/审批事件。stderr 可能含软拒绝提示，退出 `0` 不证明工具获准。解析应容许未知输出字段，启动失败可以只有一个 `result` 而没有 `init`。
- `agy -p '<文本>' --output-format json --conversation '<本项目的 ID>'` 起新进程并恢复指定会话；首次省略 `--conversation`。`--continue/-c` 指向最近会话，V2 不使用，避免串项目。JSON stdout 一次一对象：`{conversation_id,status,response,error?,duration_seconds,num_turns,usage,structured_output?,json_schema?}`；`usage` 为 `input_tokens/output_tokens/thinking_tokens/cache_read_tokens/total_tokens`。双管道 `response` 属当前轮，`num_turns/usage/duration_seconds` 是该会话进程累积量，不把每个 `result.usage` 相加。`--json-schema` 是结构化**回答**，不是输入/审批协议。文档终态为 `SUCCESS/ERROR/CANCELED/INTERRUPTED/INVALID/WAITING/RUNNING`，本机仅见 `ERROR`，另有未列在文档字段表里的 `finished_reason:"error"`，不依赖它。无 JSON 的启动错误、非零退出、断管且缺终态均须单独处理。
- 文档支持 `--model <agy models 的 slug>`、按模型 `--effort <级别>` 和 `--print-timeout <时长>`（默认 `0s` 即无限）；`--disable-slash-commands` 适用于作为普通用户文本转交的 Headless 提示，调用官方 `/compact` 时不要带。Headless 不能向客户端发等待审批的原生请求；需要审批时按策略软拒绝，不应模拟终端按键。原生超时错误形状、双管道中超时的作用范围以及信号后的终态本轮均未验证，宿主仍要独立设启动/回合/关闭时限。

## 能力矩阵

**实测**＝本机捕获该具体行为；**支持**＝Google 文档/本机帮助确认，尚不等于模型端到端通过；**未验**＝资格门阻断、只看到协商或未执行；**不可用**＝该入口明确不支持、本机没有对应选项，或没有公开契约（注明范围）。

| 能力 | ACP 1.5.27 | Headless / 其他原生入口 |
| --- | --- | --- |
| 事件、增量、回显 | **实测** `available_commands_update`、`usage_update`、`agent_message_chunk`、终态 RPC；许可通知只有一块。模型回显和多块增量**未验**，不能拿错误块算成功。 | **实测** `ERROR` 先于 `init`，退出 `1`；三类事件、每 turn 一条 `result`、文本增量及 EOF 正常退出由文档**支持**，成功路径**未验**。 |
| 原生模型列表、选择、切换 | **实测** 旧 `models` 四个 Hydrogen slug，`configOptions` 只有 `gemini-4-hydrogen` 一个模型族；同进程跨模型族切换本机**不可用**，未验证其他账号。Google 说明客户端/账号决定目录，第三方模型仅给特定集成。 | **实测** `agy models` 有 `gemini-4-hydrogen-high/xhigh/medium/low` 四项。`--model` **支持**启动指定；有效/无效 slug 的生成与拒绝均被资格检查挡住。同一 NDJSON 进程无原生换模型控制消息。 |
| 思考强度、公开摘要 | **实测** `thought_level` 从 `high` 写为 `low` 返回确认并收到 `config_option_update`，重启 `resume` 又报 `high`；推理实际采用**未验**。标准有 `agent_thought_chunk`，Agy 未发；无已证实的独立公开思考摘要合同。不展示或合成私有推理。 | 文档**支持** `--effort low/medium/high/xhigh/max`（视模型）；本机帮助还列 `none`，不表示 Hydrogen 接受。`thinking_tokens` 是用量，不是摘要；无文档承诺的思考摘要事件。 |
| 工具参数、结果、文件事件 | 官方**支持**工具/编辑 diff；`fixture.txt` 单次读取和审批写入尝试都在工具调用前收到 `#3501`，`rawInput/rawOutput/locations/diff` **未验**。非工具文件变化不是 ACP 文件监听。 | `step_update.tool_info` **支持**，成功/拒绝样本**未验**；无文件监听接口，仍用工作台磁盘 SSE。 |
| 原生权限、运行时审批、超时 | **实测** 默认模式及可选 `accept-edits/plan`；审批由 Google **支持**，但未收到审批请求、未真正拒绝或执行写入（目标文件不存在不能证明拒绝策略生效）。原生审批期限、取消与沙箱 OS 强制边界**未验**。 | `request-review`/`strict`、`Deny > Ask > Allow`、软拒绝和 `--print-timeout` **支持**。没有可回复的运行时审批（**不可用**）；`1ms` 测试先走资格错误，超时**未验**。 |
| 上下文窗口、实际内容、手动压缩 | **实测** `usage_update {used:0,size:1048576}`，未带 `cost`；这是报出的窗口上限和当时用量，不是模型实际收到了什么。**不可用**：没有已确认可导出完整有效 prompt 的公共接口；`load` 仅重放会话。ACP 标准压缩事件不是 Agy 实测能力；未验证 ACP 暴露 `/compact`。 | Google 文档**支持** TUI `/context` 查看分项、自动 checkpoint，和 `agy --conversation <id> -p '/compact [指示]'` 手动总结；无 Headless 完整上下文快照。`agy conversations compact --dry-run <本次 ACP ID>` **实测**退出 `0`，近期会话被跳过（10 分钟）；这是闲置历史的磁盘压缩命令，不能当作模型上下文压缩。实际压缩**未验**。 |
| 恢复、fork、关闭 | **实测** 重启后同 ID `resume` 无重放；`load` 重放已保存用户标记和许可错误；`fork` 得到不同 ID，两边可关闭；`close` 幂等测试返回 `{}`，EOF 退出 `0`。历史之外的模型记忆/分支内容继承**未验**。 | 指定 ID 恢复及 stdin EOF 文档**支持**，本机没有成功 Headless ID 因而**未验**。没有文档化的 Headless fork；TUI `/fork` 不是降级协议。 |
| Cancel、Queue、Steer | Google **支持**运行中再发提示进行 **steer**，`session/cancel` 有标准字段，两者**未验**。无确认的原生 ACP 队列合同；V2 自己排队且默认单 in-flight，主动 steer 另作显式功能。 | 文档要求等 `result` 再发；无取消/steer 控制帧或队列管理 API。进程信号不是确定的回合取消；TUI `queuedMessages` 的 `queue/send-immediately` 不是 Headless 合同。 |
| 附件、图片 | **实测**协商 `promptCapabilities:{image:true,audio:true,embeddedContext:true}`。标准块：`image:{type,mimeType,data(base64),uri?}`、`audio:{type,mimeType,data}`、`resource:{type,resource:{uri,mimeType?,text 或 blob}}`；`resource_link` 不是自动授权路径。1.5.27 [发布说明][release] **支持**内嵌音/视频/PDF、无效或超大媒体 `-32602`；附件消费**未验**。 | `stream-json` 文档只收 text，图片块**不可用**，本机该输入先被资格门挡住。不要用把路径塞进提示或上传整个小说目录当作等价降级。 |
| Token、费用、订阅 | **实测**上下文计数，无费用字段。ACP 标准 `usage_update.cost.{amount,currency}` 可选；单轮计费、真实费用或用户订阅档位不从窗口大小或模型名推断，Agy 未确认这些数据。 | **实测**失败信封 token 全零，不代表真实运行免费。`agy usage --json` **支持**查询账号模型配额（非账单；API key 登录不可用），本机资格错误、退出 `1`、stdout 空。无已验证的单轮价格/订阅识别接口；[额度][quota]和[计划][plans]分开展示。 |
| 错误、项目指令 | **实测**未激活同 ID `session/prompt` 返回 `-32002`；许可错误以正文发出而非 RPC `error`。Google 文档还定义缺认证 `-32000`。临时 `AGENTS.md` 标记未返回，项目指令是否进入成功模型请求**未验**。 | **实测**资格错误 `status:ERROR` + exit `1`，`conversation_id:""`。规则文档**支持**从工作区及父目录至仓库根、全局和插件累积加载 `AGENTS.md/GEMINI.md` 等；不是隔离边界，也不会因换临时 cwd 就忽略全局规则。 |
| 配置生效语义 | **实测** `session/set_config_option` 本连接上的强度确认，跨进程未保留；`agy acp --settings <path>` 拒绝未定义 flag，退出 `1`。不要以为 Headless 启动配置会自动作用于 ACP；不要把原生用户配置写作应用配置。 | `agy --help`：`--settings '<JSON 对象或文件路径>'` 只作用本进程，不保存；**实测**非法文件启动即报错、exit `1`、无 JSON。良好文件进入资格检查，未证实合并优先级、权限合并深浅或热加载。普通 CLI flags 只覆盖当前会话；`settings.json` 稀疏持久化，TUI 修改会写盘。应用改启动参数要重启子进程，重建/恢复后重新核对生效值。 |

### 权限与指令的落地限制

- [CLI 设置][settings]、[权限][permissions]、[模式][modes]：原生权限为 `action(target)`，冲突 `Deny > Ask > Allow`。1.5.7+ Headless 在可用环境可默认 `auto`；`auto` 可批准工作区 edits 和部分命令，较新版本还可读取工作区外文件，不能把默认值当作只读。`--sandbox` 在不支持的 Windows 环境可能无效；`plan` 也不是访问控制。产品复用 Agy 的有效原生权限配置及审批，不实现独立沙箱、不默认跳过审批或替用户放宽规则；清楚告知当前根目录及权限边界由 Agy 决定。临时目录和额外限制是调查做法，不是产品限制。
- [规则][rules]：普通 `AGENTS.md/GEMINI.md` 无 front matter；`.agents/rules/*.md` 需要 `trigger`（如 `always_on`），还支持其他触发方式。`@[label](path)` 可内联内容，须把规则/附件也当作发送数据。ACP 握手另见厂商 `_meta.antigravity.systemPrompt.append:true` 和 `autoReview:true`，前者不是标准 `sessionCapabilities.systemPrompt` 的实测结果，本轮不发送扩展或覆盖系统 prompt。不要用私有接口获取完整上下文或用户配置。

## 可重复证据

本机只检查自己的临时会话。下述脚本跑 ACP 关键路径和 Headless 首轮/续轮；有资格时检查合成回显，并允许用首个成功 ID 验证 Headless 单次恢复。只输出摘要，stderr 不回显；不要公开原始错误、日志、账号验证链接或全局历史。需使用当前 PATH 上已安装并已登录的 CLI；不登录、不装依赖。保存为系统临时目录的 Python 3 脚本执行（不放小说/仓库）：`py -3 <临时脚本>` 或 `python <临时脚本>`。

```python
import json, queue, secrets, shutil, subprocess, tempfile, threading, time
from pathlib import Path

agy = shutil.which("agy.exe") or shutil.which("agy")
if not agy:
    raise SystemExit("agy not found on PATH")

class Wire:
    def __init__(self, args, cwd):
        self.p = subprocess.Popen([agy, *args], cwd=cwd, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, encoding="utf-8")
        self.q, self.n = queue.Queue(), 0
        def reader():
            try:
                for line in self.p.stdout:
                    self.q.put(line)
            finally:
                self.q.put(None)
        threading.Thread(target=reader, daemon=True).start()

    def send(self, message):
        self.p.stdin.write(json.dumps(message) + "\n")
        self.p.stdin.flush()

    def get(self, deadline):
        line = self.q.get(timeout=max(0, deadline - time.monotonic()))
        if line is None:
            raise EOFError("stdout closed")
        return json.loads(line)

    def rpc(self, method, **params):
        self.n += 1
        self.send(dict(jsonrpc="2.0", id=self.n, method=method, params=params))
        updates = []
        deadline = time.monotonic() + 25
        while True:
            msg = self.get(deadline)
            if "method" not in msg and msg.get("id") == self.n:
                return msg, updates
            if "id" in msg and "method" in msg:
                reply = dict(jsonrpc="2.0", id=msg["id"])
                if msg["method"] == "session/request_permission":
                    reject = next((o for o in msg["params"]["options"]
                                   if o["kind"] == "reject_once"), None)
                    outcome = (dict(outcome="selected", optionId=reject["optionId"])
                               if reject else dict(outcome="cancelled"))
                    reply["result"] = dict(outcome=outcome)
                else:
                    reply["error"] = dict(code=-32601, message="Not supported by probe")
                self.send(reply)
            elif msg.get("method") == "session/update":
                updates.append(msg["params"]["update"])

    def close(self):
        try:
            self.p.stdin.close()
        except BrokenPipeError:
            pass
        try:
            print("EOF exit", self.p.wait(timeout=8))
        except subprocess.TimeoutExpired:
            self.p.kill()
            print("killed after EOF deadline", self.p.wait(timeout=5))


def rpc_result(msg):
    if "error" in msg:
        raise RuntimeError(f'ACP RPC error code {msg["error"]["code"]}')
    return msg["result"]


def txt(updates, kind):
    return "".join(u.get("content", {}).get("text", "") for u in updates
                   if u["sessionUpdate"] == kind)


def prompt(w, sid, text, expected):
    msg, updates = w.rpc("session/prompt", sessionId=sid,
                         prompt=[dict(type="text", text=text)])
    result = rpc_result(msg)
    answer = txt(updates, "agent_message_chunk")
    print("ACP prompt", result["stopReason"], "echo", answer.strip() == expected,
          "license #3501", "#3501" in answer, [u["sessionUpdate"] for u in updates])
    for u in updates:
        if u["sessionUpdate"] == "usage_update":
            print("ACP context", u.get("used"), u.get("size"), "cost present", "cost" in u)


with tempfile.TemporaryDirectory(prefix="workbench-agy-") as tmp:
    root = Path(tmp)
    a, h = root / "acp", root / "headless"
    a.mkdir(); h.mkdir()
    mark = "ACP-" + secrets.token_hex(4)
    recall = "Repeat the marker from my first prompt exactly. No tools."
    setup = dict(cwd=str(a), mcpServers=[])
    acp_args = ["acp", "--sandbox", "--disable-telemetry", "--log-file", str(root / "acp.log")]
    w = Wire(acp_args, a)
    try:
        handshake = rpc_result(w.rpc("initialize", protocolVersion=1, clientCapabilities={})[0])
        caps = handshake["agentCapabilities"]
        session_caps = caps.get("sessionCapabilities", {})
        print("ACP init", handshake["agentInfo"], sorted(session_caps))
        state = rpc_result(w.rpc("session/new", **setup)[0])
        sid = state["sessionId"]
        print("ACP options", {x["id"]: x["currentValue"] for x in state.get("configOptions", [])})
        prompt(w, sid, f"Reply with exactly {mark}. Remember it. No tools.", mark)
        if any(x["id"] == "thought_level" and any(o.get("value") == "low" for o in x.get("options", []))
               for x in state.get("configOptions", [])):
            changed = rpc_result(w.rpc("session/set_config_option", sessionId=sid,
                                       configId="thought_level", value="low")[0])
            print("ACP set", {x["id"]: x["currentValue"] for x in changed["configOptions"]})
        if "close" in session_caps:
            print("ACP close", rpc_result(w.rpc("session/close", sessionId=sid)[0]))
    finally:
        w.close()

    w = Wire(acp_args, a)
    try:
        rpc_result(w.rpc("initialize", protocolVersion=1, clientCapabilities={})[0])
        previous = dict(setup, sessionId=sid)
        if "resume" in session_caps:
            msg, updates = w.rpc("session/resume", **previous)
            resumed = rpc_result(msg)
            print("ACP resume same ID", resumed.get("sessionId") == sid, "updates", len(updates),
                  {x["id"]: x["currentValue"] for x in resumed.get("configOptions", [])})
            prompt(w, sid, recall, mark)
            if "fork" in session_caps:
                forked = rpc_result(w.rpc("session/fork", **previous)[0])["sessionId"]
                print("ACP fork new ID", forked != sid)
                if forked != sid and "close" in session_caps:
                    rpc_result(w.rpc("session/close", sessionId=forked)[0])
            if "close" in session_caps:
                rpc_result(w.rpc("session/close", sessionId=sid)[0])
        if caps.get("loadSession"):
            _, updates = w.rpc("session/load", **previous)
            print("ACP replay marker", mark in txt(updates, "user_message_chunk"))
            if "close" in session_caps:
                rpc_result(w.rpc("session/close", sessionId=sid)[0])
    finally:
        w.close()

    cfg = root / "headless-settings.json"
    cfg.write_text(json.dumps(dict(agentMode="", toolPermission="request-review",
                                   allowNonWorkspaceAccess=False, useG1Credits=False,
                                   permissions=dict(deny=["command(*)", "write_file(*)",
                                                          "read_url(*)", "execute_url(*)", "mcp(*)"]))),
                   encoding="utf-8")
    opts = ["--settings", str(cfg), "--sandbox", "--model", "gemini-4-hydrogen-low",
            "--print-timeout", "18s", "--disable-slash-commands"]
    w = Wire([*opts, "--input-format", "stream-json", "--output-format", "stream-json"], h)
    mark = "HEADLESS-" + secrets.token_hex(4)
    hid = ""
    try:
        for text in (f"Repeat exactly {mark}. Remember it. No tools.", recall):
            w.send(dict(event="user", message=dict(content=text)))
            deadline = time.monotonic() + 25
            while (event := w.get(deadline))["event"] != "result":
                print("headless event", event["event"])
            result = event["result"]
            print("headless result", result["status"], "echo", result["response"].strip() == mark,
                  "eligibility gate", "Eligibility check failed" in result.get("error", ""))
            if result["status"] != "SUCCESS":
                break
            hid = result["conversation_id"]
    finally:
        w.close()
    if hid:
        run = subprocess.run([agy, *opts, "--conversation", hid, "--output-format", "json", "-p", recall],
                             cwd=h, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, encoding="utf-8", timeout=25)
        result = json.loads(run.stdout) if run.stdout.strip() else {}
        print("headless resume", run.returncode, result.get("status"),
              result.get("response", "").strip() == mark)
```

补充实测命令（均在独立临时目录运行；`<自有ID>` 只用当前探针生成的 ID）：

| 执行 | 观察 |
| --- | --- |
| `agy acp --help`、`agy --help`、`agy models`、`agy usage --help`、`agy conversations compact --help` | 原生入口和配置参数存在；`models` 返回上述四条账号可见项。 |
| `agy -p 'Reply X; no tools.' --output-format json --settings <仅含左花括号的临时文件>` | stderr `--settings must be a JSON object of settings.json keys: unexpected end of JSON input`，stdout 空，退出 `1`。 |
| `agy acp --settings <安全配置文件>` | stderr `flags provided but not defined: -settings`，退出 `1`。 |
| `agy conversations compact --dry-run <自有ID>` | 不改磁盘；`No conversations to compact.` / `Skipping 1 conversation(s) modified in the last 10m0s.` |
| `agy usage --json`；单次 `agy -p 'Reply X. No tools.' --output-format json` 分别指定 `--model fictional-probe-only-invalid` 或 `--print-timeout 1ms` | 均先触发相同资格错误；usage stdout 空，单次 `-p` 有 JSON `ERROR`，均退出 `1`；拒绝无效模型/原生超时机制尚不能据此验收。 |
| 双管道参数下分别发送 `{"event":"control_request"}`、`{"event":"user","message":{"content":[{"type":"image"}]}}`、`{"event":"probe_unknown"}` | 三次都是同一资格错误，均没有 `init`；不是对消息类型规则的本机验证。 |

主路径摘录（ID、路径、账号验证信息省略）：

```text
initialize: protocolVersion=1, loadSession=true, sessionCapabilities=resume,close,load,list,additionalDirectories,fork
session/new: currentModelId=gemini-4-hydrogen-high; thought_level=high; mode=default
session/prompt: usage_update used=0 size=1048576; agent_message_chunk "You do not have a valid license of this product. … (#3501)"; end_turn
session/set_config_option thought_level=low: result.configOptions 中为 low，另有 config_option_update
session/close: {}; stdin EOF → 0
新进程 session/resume: 相同会话 ID，返回时 0 条重放，thought_level=high；回忆标记仍返回 #3501
session/load: 历史中有 5 条 user_message_chunk（含标记）、5 条 agent_message_chunk（许可通知）
session/fork: 新 ID；分支和来源各自 close → {}
Headless: 唯一 result，status=ERROR，conversation_id=""，num_turns=0，finished_reason=error，usage 全零
          error="Eligibility check failed: Your current account is not eligible for Antigravity. Verify your account to continue."；exit=1
```

## 后续实现分派与验收顺序

1. **传输与会话**：做 ACP v1 版本协商、能力快照、双向请求 ID、流式正文、关闭/恢复、进程超时和安全脱敏。按项目持久化 native ID 和工作区绑定；`load` 重放不重复追加，`resume` 不应误作载入空历史。启动诊断显示 CLI 版本、协议版本和账号可用状态；`#3501` 即使伴随 `end_turn` 也是生成失败，不回退重发。
2. **权限与文件**：Agy 可按其原生权限直接操作当前小说根；原生请求需审批时由用户选择并回传，等待或拒绝不得触发 Headless 重发或权限放宽。Agy 的落盘变化由 V1 文件 SSE 驱动刷新；diff 不是已写入的证明，遇外部更新保留未保存草稿并提示冲突。V1 自身的写入仍走原有版本校验，不要求 Agy 写入经 V1 API 转发。
3. **功能验收**：由已有合资格环境执行上述回显、独立进程恢复和 EOF，再依次采样多增量、工具读/拒绝/允许一次、超时与取消、模型/强度切换后的实际回合、图片/附件、上下文压缩、额度。缺证据项明确禁用或标未知，不做伪成本、伪摘要、伪上下文；应用内排队与原生 steer 分开。Headless 仅作为显式选择的纯文本有限模式；没 ID、不会话迁移，ID 互通也不从 UUID 外形推断。

[release]: https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.27
[tree]: https://github.com/google-antigravity/antigravity-cli/tree/1.5.27
[archive]: https://codeload.github.com/google-antigravity/antigravity-cli/zip/refs/tags/1.5.27
[registry]: https://github.com/agentclientprotocol/registry/blob/main/antigravity-acp/agent.json
[acp-src]: https://github.com/agentclientprotocol/agent-client-protocol/tree/main/schema/v1
[sdk]: https://github.com/agentclientprotocol/python-sdk
[agy-acp]: https://antigravity.google/docs/cli/acp/
[agy-ide]: https://antigravity.google/docs/ide/extensions/acp/
[head]: https://antigravity.google/docs/cli/headless/
[ref]: https://antigravity.google/docs/cli/reference/
[transport]: https://agentclientprotocol.com/protocol/v1/transports
[setup]: https://agentclientprotocol.com/protocol/v1/session-setup
[turn]: https://agentclientprotocol.com/protocol/v1/prompt-turn
[config]: https://agentclientprotocol.com/protocol/v1/session-config-options
[tools]: https://agentclientprotocol.com/protocol/v1/tool-calls
[fork]: https://agentclientprotocol.com/rfds/session-fork
[settings]: https://antigravity.google/docs/settings?tab=cli
[permissions]: https://antigravity.google/docs/cli/permissions/
[modes]: https://antigravity.google/docs/cli/modes/
[rules]: https://antigravity.google/docs/rules/?tab=cli
[quota]: https://antigravity.google/docs/cli/commands/usage/
[plans]: https://antigravity.google/docs/plans
