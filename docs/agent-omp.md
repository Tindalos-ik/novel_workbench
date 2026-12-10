# OMP 适配器实现

源码：`backend/app/agents/providers/omp.py`、`backend/app/agents/providers/_omp_wire.py`。

## 发现与启动

- **可执行文件发现**：Windows 优先检查 `%USERPROFILE%\.omp-bin\omp.exe`，其次遍历 `PATH` 中的绝对路径；支持在设置中手动覆盖。
- **启动方式**：在会话私有目录 `state_dir` 下写入临时 YAML 配置文件（`.omp-workbench-*.yml`，关闭 `advisor`、`providers.cacheWarming`、`retry`、`images.describeForTextModels` 和额外工作目录），然后以如下参数启动：

```text
omp --mode rpc-ui \
    --approval-mode <always-ask|always-ask-cached> \
    --offline --no-title --no-prewalk \
    --no-extensions --no-skills --no-tools --no-lsp --no-pty \
    --tools edit,read,write \
    --config <临时YAML> --session-dir <state_dir>
```

- 按需附加 `--max-cost <值>`；恢复已有会话时附加 `--resume <会话文件>`（先校验会话文件头中的 `id` 与 `cwd`），新建时附加 `--model <provider/model>` 与 `--thinking <level>`。

## 传输协议（`_omp_wire.py`）

使用 stdin/stdout 的 UTF-8 JSONL RPC v2 协议：

1. 启动后等待 OMP 首帧 `ready`（`protocolVersion: 1`，支持版本含 `2`）。
2. 发送 `negotiate_protocol`（`protocolVersion: 2`）启用 v2 分帧。
3. 物理单行上限 `1 MiB`；stdout 超大帧通过 `rpc_chunk`（每片 256 KiB Base64）重组，逻辑上限 `64 MiB`。
4. 握手后发送 `set_event_filter`（`messageUpdates: "delta"`）开启增量流，并调 `get_state` 同步初始状态。

## 能力与配置项

- **已启用能力**：全部 20 项中除 `contextContents`、`rateLimits` 外均为 `true`。
- **可配置字段**：

| 字段 | 类型 | 生效时机 | 说明 |
| --- | --- | --- | --- |
| `model` | `string`（允许自定义） | `nextTurn` | 格式 `provider/model-id`，从 `get_available_models` 获取候选 |
| `thinking` | `select` | `nextTurn` | `off / minimal / low / medium / high / xhigh / max / auto`，动态按当前模型过滤 |
| `autoCompaction` | `boolean`（默认 `false`） | `immediate` | 是否开启 OMP 自动压缩 |
| `approvalMode` | `select`（默认 `always-ask`） | `restart` | `always-ask`（询问 write/edit）或 `always-ask-cached`（含 read 询问并缓存） |
| `maxCost` | `number`（`0.01–100`） | `restart` | OMP 预算上限（`--max-cost`） |

## 协议映射到统一事件

| OMP 原生事件 / 请求 | 统一事件 / 行为 |
| --- | --- |
| `message_start`、`message_update`（`text_delta`/`text_end`）、`message_end` | `message.start`、`text.delta`、`message.end`；若 `thinking` 块带 `summary: true` 且未脱敏，则输出 `reasoning.summary` |
| `tool_execution_start/update/end`、`tool_stream_update`（`read`/`write`/`edit`） | `tool.start`、`tool.update`、`tool.end`；从 `details.resolvedPath` 或 `perFileResults` 提取受管路径发出 `file.change` |
| `extension_ui_request`（`method: "select"`，标题匹配 `Allow tool: read\|write\|edit`） | 转为 `approval.request`（90 秒 TTL），用户选择后回传 `extension_ui_response`（`value` 或超时 `cancelled: true`） |
| `queue_update` | `queue.update` |
| `manual_compaction_*` / `auto_compaction_*` | `compaction.start` / `compaction.end` |
| `get_state` / `get_session_stats`（回合或压缩结束后拉取） | `context.update`（窗口与占用）和 `usage.update`（单轮/会话 token 及估算费用） |

## 动作实现

- **`send`**：发 `prompt` 命令（支持最多 4 张 inline Base64 图片，总编码体积 < 1 MiB），等待 `prompt_result` 和 `session_settled`，随后刷新上下文和费用统计。
- **`cancel`**：发 `abort_and_restore_queue` 并清空挂起审批。
- **`configure`**：在线执行 `set_model`、`set_thinking_level`、`set_auto_compaction`；修改 `approvalMode` 或 `maxCost` 需要重启进程。
- **`compact`**：发 `compact`（支持可选 `customInstructions`，最长 8192 字符，超时 180 秒）。
- **`fork`**：执行整会话 `fork` 后重读 `get_state` 获取新的 `sessionId`。
- **`queue` / `steer`**：回合进行中分别调用 `follow_up` 与 `steer` RPC 命令。
- **`close`**：关闭 stdin 等待进程正常退出，删除临时 YAML 覆盖文件。
