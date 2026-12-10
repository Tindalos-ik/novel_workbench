# V2 阶段一：OMP CLI 协议调查

**后续双向接入用 OMP JSONL RPC，不解析 TUI，也不把 `-p --mode json` 当成 RPC。** 本机 `omp/19.4.7` 已实测：v2 握手、`openai-codex/gpt-6.2-sol` 真回显、CLI 跨进程恢复及 EOF 正常退出。`ready` 只说明传输就绪，模型出现在目录或 `get_state` 只说明可发现／选中；只有真实 provider 回合成功才证明本次推理可用，不能外推到下一次或其他账号。

V1 的 React 工作台经 `/api/v1` 使用 FastAPI；小说目录是权威数据源，文件通知由 [`backend/app/events.py`](../backend/app/events.py) 发 SSE，编辑草稿和版本冲突仍归工作台处理。OMP 的会话流不是 V1 文件通知。见 [架构](architecture.md)、[HTTP](api.md)、[存储](storage.md)。本轮只用临时工作目录、会话目录和合成夹具；未访问小说或凭据文件、未登录/安装/更新，CLI 自行使用本机已有授权。只向上述模型发送推理请求，不调用其他模型或子代理。

## 本机入口与实测记录

| 检查 | 观察 |
| --- | --- |
| `where.exe omp`，分别以绝对路径运行 `--version` | 首选 `%USERPROFILE%\.omp-bin\omp.exe` → `omp/19.4.7`；另有 `%USERPROFILE%\.bun\bin\omp.exe` → `omp/19.3.0`，未用后者跑协议。适配器应固定解析后的可执行文件，避免 PATH 变化。 |
| 首帧及协议协商 | `{"type":"ready","protocolVersion":1,"supportedProtocolVersions":[1,2],"maxFrameBytes":1048576,"maxReassembledFrameBytes":67108864,"supportsBashExcludeFromContext":true}`；`negotiate_protocol` 回应 `success:true,data:{protocolVersion:2}`。发送坏 JSON `{` 得 `command:"parse",success:false`、无 `id`；未知命令返回其 `id`，随后查询与回显继续正常。 |
| 真回显 | `prompt` 的 `response.success:true` 是接收确认。然后 `agent_start → turn_start → message_start/update/end → turn_end → agent_end`，后者 `isTerminal:true,yielded:true`。`msg-2` 的文本增量 `OMP` / `_RPC` / `_E` / `CHO` / `_` / `672` / `9` 拼成 `OMP_RPC_ECHO_6729`。随后 `prompt_result` 同请求 ID，`agentInvoked:true,status:"completed",sessionSettled:true`，另收到 `session_settled`。`get_last_assistant_text.data.text` 相同。 |
| 保存、恢复、关闭 | 首个进程等待回合结束后关闭 stdin，持续排空输出，退出 `0`（无 stderr）；`sessionFile` 存在。第二个进程以同一临时 cwd、`--session-dir`、`--resume <原 sessionFile>` 启动，再次握手；`sessionId` 相同，`get_messages_page` 恢复两条消息及原 assistant 回显（`provider:"openai-codex",model:"gpt-6.2-sol",stopReason:"stop"`），未重跑推理。第二进程 `fork` 返回 `{cancelled:false}`，`get_state` 显示新 ID；随后 `open_session` 指定原 `sessionDir` 和 `sessionId` 返回 `resumed:true,cancelled:false`。EOF 退出 `0`。 |
| 原生审批与取消 | `--mode rpc-ui --approval-mode always-ask --no-tools --tools read,write`（不加 `--no-ui`）：`read` 返回临时 `fixture.txt` 的标记；`write` 发实际 `extension_ui_request`：`method:"select"`，标题含 `Allow tool: write`、路径和内容，`options:["Approve","Approve write for this session","Deny"]`，未带 `timeout`。按原 UI ID 回复 `value:"Deny"`，工具终止事件 `isError:true`，文本 `Tool call denied by user: write`，目标文件未创建。另一回合在同类真实审批挂起时发送 `abort`，观察 `method:"cancel"` 的 `targetId` 匹配，原 prompt 终态 `aborted`，未写盘。没有发送批准或持久授权。 |
| 排队与短会话压缩 | 审批挂起时送 `prompt`、`streamingBehavior:"followUp"`，`queue_update` 和 `get_state.queuedMessages` 均显示待发文本；`remove_queued_message` 返回 `removed:true` 并清空队列。该排队请求后来仍收到 `status:"completed"`，**不是已交付的证明**。对短会话发送 `compact`，得到 `manual_compaction_start/end`；end `aborted:false,skipped:true`，命令失败 `Nothing to compact (session too small)`。 |
| 一次性 JSON 与图片 | `-p --mode json --no-session --max-time 25s @blue.png <二选一提示>`：合成 64×64 纯蓝 PNG，stdout 首帧 `session`，用户 `message_end` 包含 `text,image`，目标模型输出 `BLUE`，退出 `0`、无 stderr。未把图片传给辅助模型。 |
| 配置与项目指令 | 用独立临时 `PI_CODING_AGENT_DIR`、默认 profile 只查状态、不发 prompt：全局 `steeringMode: all`，项目 `.omp/config.yml` 写 `one-at-a-time`，后者获胜；运行时改项目文件为 `all`，活进程随即读到 `all`。`set_steering_mode` 改回 `one-at-a-time` 未改盘；另一进程的 `--config` 覆盖项目层。临时 `.omp/AGENTS.md` 标记出现在 `get_state.systemPrompt`，`--no-context-files` 下不出现。 |

## 能力矩阵（19.4.7）

**支持**＝版本化文档或源码存在；**实测**＝在所列条件看到结果；**未验证**＝不以声明代替现网结果；**不可用**＝该表面无契约，或明确拒绝。以下 RPC 输入都可附字符串 `id`；命令响应是 `{type:"response",id?,command,success,data?,error?,code?}`。

| 能力 | 支持／实测 | 未验证／不可用 |
| --- | --- | --- |
| 非交互、双向 | `-p` 文本是回合后输出，`-p --mode json` 为单向事件（已实测）；`--mode rpc`/`rpc-ui` 使用 stdin/stdout UTF-8 JSONL 双向（已实测），不是 JSON-RPC 2.0；ACP 是另一协议。 | print 不是长期双向命令通道；ACP、旧版二进制协议未测。 |
| 事件与增量 | 已实测 `set_event_filter {events:null,messageUpdates:"delta"}`。按进程内 `messageId` 和 `assistantMessageEvent.contentIndex` 归并 `text_delta`、`thinking_delta`、`toolcall_delta`；`toolcall_end.toolCall` 才是完整参数，`message_end.message` 是最终快照。 | 未触发大帧和背压故障。不要把 `agent_end.messages` 当完整历史；不要假设 delta 边界等于 token 边界。 |
| 模型目录、选择、切换 | `omp models --no-extensions --json`（本机帮助确认）；RPC `get_available_models → data.models`（实测 12 条，目标在内）；`get_model_picker {query,limit} → {rows,recent,total}`（实测目标行：`provider,id,current,thinkingLevel,thinking` 等，非嵌套 `model`）；`set_model {provider,modelId,thinkingLevel?,role?}` 返回 `data` 直接是 `Model`，同模型选择实测。`cycle_model`/跨模型切换受支持；用 `get_state.model` 回读。 | 未切换到其他模型、未验证换模型后的推理。`set_model` 是当前会话选择，不等于修改全局默认角色；切换及重新路由的会话记录与配置写盘是两件事。 |
| 思考强度、公开摘要 | `get_available_thinking_levels.data.levels` 实测 `off,low,medium,high,xhigh,max`；`get_state.thinkingLevels` 另含 `auto`。`set_thinking_level {level:"medium"}` 已实测，事件 `thinking_level_changed`，回读 `thinkingLevel:"medium"`。Codex 适配器按模型兼容性请求 `reasoning.summary`（默认 `auto`），将 provider 返回的摘要归一成 thinking 内容／增量。 | `low` 回显和 `medium` 工具回合都没收到 thinking 块。公开摘要不是必有字段；不可承诺私有推理、从签名/加密 replay 块解码、或把无事件解释为没有推理。`auto` 实际选择未测。 |
| 工具参数、结果、文件事件 | 实测 `tool_execution_start {toolCallId,toolName,args}`、`tool_execution_end {toolCallId,toolName,isError,result:{content,details?}}`、`toolcall_delta`，以及读取成功和写入拒绝。文档另有 `tool_execution_update`/`tool_stream_update`；`dumpTools` 仅顶层 schema。工具专属 `result.details` 可含路径、diff、`changes` 等，不是统一文件变更日志。 | 未验证成功写入/编辑、持续工具输出、`set_host_tools` 或 `set_host_uri_schemes`。RPC 未提供通用外部文件监听事件；继续使用 V1 SSE。工具开始事件不是执行成功或批准。 |
| 原生权限、运行时审批、超时 | 上游 schema 默认 **`yolo`**，不是接入默认。显式传 `--approval-mode always-ask`（默认放行 read，询问 write/exec）；`always-ask-cached` 另询问无 grant 的文件读取；`write` 放行 read/write、询问 exec。`tools.approval.<tool>` 与工具自身策略在执行时解析；实际参数可被 hook 修订后重新检查。RPC 审批走扩展 UI `select`；`{type:"extension_ui_response",id,value}` 必须使用当次原选项；`cancelled:true` 可取消。`--no-ui` 对需审批的调用 fail-closed，即使 `rpc-ui` 的 `ask` 表单仍可用。 | 未验证批准/缓存授权、受限目录和无 UI 拒绝的端到端。普通审批帧未带 `timeout`；通用 UI 可有 `timeout`（毫秒），客户端等待超时不等于审批超时。宿主应设自己的截止时间，到期只取消/拒绝，处理 `cancel.targetId`；不发送默选批准。`--max-time` 是会话 deadline，不是审批 TTL 或子进程/文件系统沙箱。无通用 RPC `set_approval_mode`；需明确的启动策略，不以直接宿主命令替代用户审批。 |
| 窗口、实际内容、手动压缩 | `get_state.model.contextWindow:500000,maxTokens:128000` 是本机目录元数据；`contextUsage` 初始 `tokens:2711,percent:0.5422`，回显后 `tokens:2803,percent:0.5606`（0–100% 尺度）。`get_state.systemPrompt/dumpTools` 读到 OMP 状态；`get_messages[_page]` 是活跃消息视图；`get_entries {since?}` 返回追加条目与 `leafId`，不等于活跃路径。`compact {customInstructions?}` 手动进度及短会话拒绝实测；成功响应 `data` 是 `CompactionResult`；`set_auto_compaction {enabled}` 可运行时切换。 | `contextUsage` 有 OMP 估算／调整，不是逐请求实测；目录上限不是实测可装载量。没有稳定 RPC 获取 provider 实际完整 wire 请求；`/dump` sidecar 是本地转换边界快照，未调用，可能落盘敏感内容。成功压缩、长上下文阈值和 provider 重放未验证。 |
| 恢复、fork、cancel、queue、steer | CLI `--resume <id或文件>`、`fork {entryId?}` 无 entryId、`open_session {sessionDir?,sessionId?,provider?,modelId?}`、`abort` 在真实挂起审批中、follow-up 排队/移除，均如上实测。另支持 `switch_session {sessionPath? 或 sessionId?,provider?,modelId?}`，`steer`、`follow_up`、`abort_and_restore_queue`、`abort_and_deliver_queue`，队列模式 `all/one-at-a-time`，中断模式 `immediate/wait`。 | 指定 entry fork、steer 到 provider 的实时交付、后续队列交付/恢复未测。steer 是否进当前流取决于 provider，否则在边界交付。RPC `resume` 是继续运行（可能重新发请求），不是加载历史；CLI `--restore` 是交互式崩溃续跑，不等于 `--resume`。不使用 `--continue` 猜哪本书/哪个会话。 |
| 附件、图片 | 一次性 `@path` 图片实测；RPC `prompt/steer/follow_up` 支持 `images:[{type:"image",mimeType:"image/png",data:"<纯 base64>"}]`；目标模型 `input:["text","image"]`。官方说明无视觉时可由 vision 模型生成描述，复现配置明确禁用。 | RPC 图片上传、限制和重开复显未实测；RPC 启动不支持 `@file`，无通用上传任意文件的字段。文本附件用明确选取的文本拼接，不能自动导入小说文件；图片受传输、模型、provider 限制。 |
| Token、费用、订阅 | 回显 `message_end.message.usage` 实返 `input:2803,output:11,cacheRead:0,cacheWrite:0,totalTokens:2814`；`get_session_stats.data.tokens` 聚合为 `total:2814`，`cost:0.005716,premiumRequests:0`。`omp usage --provider openai-codex --json --redact --no-extensions` 是独立的原生配额命令（本机帮助确认）；`--warn-cost`/`--max-cost` 是 OMP 预算阈值。 | 金额为 OMP 按费率计算，不是扣款、账单或订阅剩余；`premiumRequests:0` 不是「剩余额度 0」。未查询账号配额或验证计费规则。RPC `get_state.usageLimit` 是特定 provider/阶段的可选状态（该版文档仅 Claude 产出），不是 Codex 订阅接口。 |
| 错误、项目指令 | 实测可恢复 parse、unknown、工具拒绝、压缩跳过、取消；模型回合错误看 `prompt_result.status:"error"` 及 `error:{message,provider?,model?,httpStatus?,retryable,code?}`，与 `response.success` 分开。项目指令发现和 `--no-context-files` 已在 `systemPrompt` 实测。`.omp/AGENTS.md`、项目惯例文件以及 `.omp/RULES.md` 的覆盖和加载各不相同。 | 未制造 auth/429/额度耗尽，也未验证不可恢复的保存损坏。启动恢复若保存模型不可解析，可在 `ready` 前发 `notice {source:"session-model-restore"}` 并退出 `1`；不自动换模型，不自动重发已接收的 prompt。 |
| 配置生效语义 | 实测项目层、额外 overlay、单个活设置热更新和运行时覆盖不落盘。通常优先级：声明的 env → runtime/CLI → `PI_CONFIG_FILES`、`--config`（后者/后文件赢）→ 项目 → 全局 → 定义默认。RPC 有可被显式配置覆盖的 protocol defaults。`--profile` 是本机 OMP 的独立状态/授权边界。 | 不能从 `steeringMode` 热更新推广到工具库、项目指令、MCP、模型目录和启动参数。MCP 配置变更按文档重启；项目上下文用新会话/进程重新确认。无通用 RPC 配置读写接口；不要拿 `omp config set` 当会话覆盖（它写全局）。 |

## 最小复现：握手、真回显、跨进程恢复

在 PowerShell 核对 `where.exe omp` 与 `& "$env:USERPROFILE\.omp-bin\omp.exe" --version`。将下段存到**仓库外**（如 `%TEMP%\omp-v2-probe.py`），运行 `python "$env:TEMP\omp-v2-probe.py"`。无需依赖；只创建临时 cwd、overlay、session。用已有原生授权，不要传 `--api-key` 或读取授权存储。定时报错应保留阶段和脱敏诊断，不轮询额度、不换模型、不重发 prompt。下例为实测流程的最小复现，未实现生产用 chunk 解码（预期为短帧）。

```python
import json, os, queue, subprocess, tempfile, threading, time
from pathlib import Path

exe = Path(os.environ['USERPROFILE']) / '.omp-bin' / 'omp.exe'
provider, model = 'openai-codex', 'gpt-6.2-sol'
echo = 'OMP_RPC_ECHO_6729'

with tempfile.TemporaryDirectory(prefix='omp-v2-probe-') as tmp:
    base = Path(tmp)
    cwd, sessions, config = base / 'work', base / 'sessions', base / 'probe.yml'
    cwd.mkdir()
    sessions.mkdir()
    config.write_text('retry:\n  enabled: false\ncompaction:\n  enabled: false\n'
                      'providers:\n  cacheWarming: off\nprewalk:\n  auto: off\n'
                      'images:\n  describeForTextModels: false\n', encoding='utf-8')
    args = [str(exe), '--mode', 'rpc', '--no-ui', '--session-dir', str(sessions),
            '--model', f'{provider}/{model}', '--thinking', 'low',
            '--approval-mode', 'always-ask', '--offline', '--no-title', '--no-prewalk',
            '--no-tools', '--no-lsp', '--no-pty', '--no-extensions', '--no-skills',
            '--no-rules', '--no-context-files', '--config', str(config)]

    def probe(resume=None):
        p = subprocess.Popen(args + (['--resume', resume] if resume else []), cwd=cwd,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        frames, stderr = queue.Queue(), []

        def drain():
            for line in p.stdout:
                try:
                    frames.put(json.loads(line))
                except ValueError:
                    frames.put({'type': 'non_json'})
            frames.put({'type': 'eof'})

        def drain_err():
            for _ in p.stderr:
                stderr.append(1)  # Do not print diagnostics that may contain private data.

        readers = [threading.Thread(target=f, daemon=True) for f in (drain, drain_err)]
        for t in readers:
            t.start()

        def wait(kind, rid=None):
            deadline = time.monotonic() + 30
            while True:
                try:
                    frame = frames.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty:
                    raise TimeoutError((kind, rid)) from None
                if time.monotonic() >= deadline or frame['type'] in ('eof', 'non_json'):
                    raise RuntimeError((kind, rid, frame['type']))
                if frame['type'] == 'notice':
                    print('notice', frame.get('source'), frame.get('level'))
                if frame['type'] == kind and (rid is None or frame.get('id') == rid):
                    return frame

        def cmd(kind, rid, **fields):
            p.stdin.write(json.dumps(dict(type=kind, id=rid, **fields)).encode() + b'\n')
            p.stdin.flush()
            f = wait('response', rid)
            assert f['command'] == kind and f['success'], (kind, f.get('code'))
            return f.get('data')

        try:
            ready = wait('ready')
            assert ready['protocolVersion'] == 1 and 2 in ready['supportedProtocolVersions']
            assert cmd('negotiate_protocol', 'n', protocolVersion=2)['protocolVersion'] == 2
            print('RPC ready / protocol 2')
            state = cmd('get_state', 's')
            assert (state['model']['provider'], state['model']['id']) == (provider, model)
            assert not state['dumpTools']
            if not resume:
                cmd('set_auto_retry', 'retry', enabled=False)
                cmd('set_auto_compaction', 'auto-compact', enabled=False)
                cmd('set_cache_warming', 'warm', mode='off')
                cmd('set_event_filter', 'event-mode', events=None, messageUpdates='delta')
                cmd('prompt', 'echo', message=f'Reply with exactly this text and nothing else: {echo}. '
                    'Omit the sentence punctuation. Do not use tools.')
                result = wait('prompt_result', 'echo')
                print('prompt outcome', result['status'], result.get('error', {}).get('httpStatus'))
                assert result['status'] == 'completed' and result['agentInvoked']
                if not result['sessionSettled']:
                    wait('session_settled')
            messages = cmd('get_messages_page', 'page', limit=10)['messages']
            user, assistant = messages
            assert user['role'] == 'user' and assistant['role'] == 'assistant'
            assert (assistant['provider'], assistant['model'], assistant['stopReason']) == (provider, model, 'stop')
            assert ''.join(b['text'] for b in assistant['content'] if b['type'] == 'text') == echo
            print('restored identical text' if resume else 'real provider echo', echo)
            return state['sessionId'], cmd('get_state', 'after')['sessionFile']
        finally:
            p.stdin.close()
            try:
                rc = p.wait(timeout=12)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=5)
                raise TimeoutError('OMP did not exit after stdin EOF') from None
            for t in readers:
                t.join(timeout=2)
            print('EOF exit', rc, 'stderr lines', len(stderr))
            assert rc == 0

    sid, saved = probe()
    assert Path(saved).is_file()
    restored, _ = probe(saved)
    assert restored == sid
```

其他探针均沿用临时目录和同一模型：审批时用 `rpc-ui` 去掉 `--no-ui`，`--no-tools --tools read,write`；先建 `fixture.txt` 内容 `OMP_LOCAL_FIXTURE_6729`，请模型先 `read` 再对 `not-approved.txt` 调用一次 `write`。只对匹配该路径的原生 `select` 回复 `Deny`，或发 `abort` 观察真实关闭，确认文件不存在。待审批时可按顺序发 `prompt {streamingBehavior:"followUp",message:"OMP_QUEUE_NEVER_DELIVER_6729"}` → `get_state` → `remove_queued_message {queue:"followUp",message:"OMP_QUEUE_NEVER_DELIVER_6729"}`。会话空闲后 `compact` 可验证短会话拒绝。图片模式把同一组安全 flags 的 `--mode rpc --no-ui --session-dir …` 替换为 `-p --mode json --no-session --max-time 25s`，在合成 PNG 所在 cwd 追加 `@blue.png "The attached image is a single solid color. Choose one of RED or BLUE based on the image. Output only that word."`。

## 实现交接与证据源

1. **传输／进程**：独立 drain stderr；stdout 自 `ready` 检测能力并协商 v2。物理帧 1 MiB，v2 仅对 stdout 的超大逻辑帧用 `rpc_chunk {chunkId,index,count,byteLength,data}`；输入仍是单条 JSONL。校验顺序、同一 chunk ID、累计字节与 64 MiB 上限、UTF-8 和 JSON；stdout 必须持续读取。按 `id` 关联响应与 prompt 终态，分别处理 turn yield、session settled；本地 slash 可由 `data.agentInvoked:false` 直接结束。关闭 stdin 后继续 drain；区分启动、命令、provider、工具、持久化错误。上游关闭时的 30 秒是 **stdout 无写进展** 的超时，不是运行/审批总时限。
2. **会话／UI**：按项目与工作台会话显式绑定独立 session dir、保存 `sessionId` 和有效 cwd，不接收浏览器提交的任意宿主文件路径；恢复后查 `get_state` 和分页消息，避免把进程局部 `messageId` 当持久键。不要对一个已有进行中回合的会话无条件发 `open_session`（即使底层不重开，官方文档仍说明可能结清 RPC prompt tickets）。区分模型可发现、已选中、最近一次推理成功。审批只渲染真实请求，不执行未知 UI 方法、不默认同意。`--offline` 不是断网；cwd、工具列表、`restrictedFolders` 和原生审批也不是 OS 沙箱。以 `--no-tools` 起步，纳入工具前再确定工作区、OS 权限、路径/链接检查和原文外发边界。
3. **内容／计量**：使用 V1 的 SSE、缓存失效、草稿与版本冲突保护；OMP 的工具卡用于解释操作，不作权威文件账本。界面分别标「目录窗口」「OMP 上下文用量（估计）」「provider 返回的 token」「OMP 估算费用」「订阅配额（若该 provider 可查）」。消息、审批内容和系统提示可能含用户正文，不应写入通用日志。

版本化主证据：[CLI](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/cli-reference.md) · [RPC 帧、命令与关闭](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/rpc.md) · [审批](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/approval-mode.md) · [配置](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/config-usage.md) · [项目指令](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/context-files.md) · [恢复与 dump](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/session-operations-export-share-fork-resume.md) · [压缩](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/compaction.md) · [模型配置](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/models.md) · [流式归一化](https://github.com/can1357/oh-my-pi/blob/v19.4.7/docs/provider-streaming-internals.md)；[官方站点：provider 与订阅/API 区别](https://omp.sh/docs/providers)。

核对源码：[命令 dispatch/EOF](https://github.com/can1357/oh-my-pi/blob/v19.4.7/packages/coding-agent/src/modes/rpc/rpc-mode.ts) · [wire types](https://github.com/can1357/oh-my-pi/blob/v19.4.7/packages/coding-agent/src/modes/rpc/rpc-types.ts) · [事件转发](https://github.com/can1357/oh-my-pi/blob/v19.4.7/packages/coding-agent/src/modes/rpc/rpc-session-events.ts) · [审批包装](https://github.com/can1357/oh-my-pi/blob/v19.4.7/packages/coding-agent/src/extensibility/extensions/wrapper.ts) · [文件变动元数据](https://github.com/can1357/oh-my-pi/blob/v19.4.7/packages/coding-agent/src/tools/file-changes.ts) · [启动配置和 deadline](https://github.com/can1357/oh-my-pi/blob/v19.4.7/packages/coding-agent/src/main.ts) · [会话状态和 dump](https://github.com/can1357/oh-my-pi/blob/v19.4.7/packages/coding-agent/src/session/agent-session.ts) · [Codex 摘要请求](https://github.com/can1357/oh-my-pi/blob/v19.4.7/packages/ai/src/providers/openai-codex/request-transformer.ts)。
