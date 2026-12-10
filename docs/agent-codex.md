# Codex 适配器实现

源码：`backend/app/agents/providers/codex.py`，复用 `backend/app/agents/providers/_jsonrpc.py` 与 `_native.py`。

## 发现与启动

- **可执行文件发现**：除 `PATH` 直接查找外，Windows 上会自动检索 `PATH` 目录下 npm 全局包内嵌的原生二进制（`node_modules/@openai/codex-win32-{x64,arm64}/vendor/.../codex.exe`）。
- **启动方式**：运行 Codex 内置的 stdio App Server：

```text
codex app-server --listen stdio:// \
    --disable hooks --disable apps --disable remote_plugin \
    --disable multi_agent --disable multi_agent_v2 \
    --disable memories --disable goals --disable shell_snapshot \
    -c web_search="disabled" -c analytics.enabled=false
```

## 传输协议与会话绑定

- **协议**：无 `"jsonrpc"` 字段的 stdio 行分隔 JSON-RPC（单行上限 `8 MiB`）。
- **握手**：发送 `initialize`（开启 `experimentalApi: true`），收到结果后发送 `initialized` 通知。
- **本地绑定**：使用 `_native.binding()` 在会话 `state_dir` 写入 `codex-<sha256(id)>.json`，记录原生线程 ID、`cwd`、可执行路径和模型，恢复时校验归属。
- **恢复与建线程**：
  - 恢复已有会话时，在 `open()` 中依次调用 `thread/read`（`includeTurns: false`）与 `thread/resume`（`excludeTurns: true`），传入权限策略并核对返回的 `cwd`、模型和权限。
  - 新建会话采用懒创建，在首轮 `send()` 时调用 `thread/start`（`ephemeral: false`）。

## 能力与配置项

- **已启用能力**：除 `contextContents` 外，其余 19 项均为 `true`。
- **可配置字段**：

| 字段 | 类型 | 生效时机 | 说明 |
| --- | --- | --- | --- |
| `model` | `string` | `nextTurn` | 来自 `model/list` 分页目录 |
| `thinking` | `select` | `nextTurn` | 动态取所选模型的 `supportedReasoningEfforts`（排除 `ultra`） |
| `summary` | `select`（默认 `auto`） | `nextTurn` | 思考摘要详略：`auto / concise / detailed / none` |
| `sandbox` | `select`（默认 `read-only`） | `restart` | `read-only` 或 `workspace-write`（禁用网络与额外可写根目录） |
| `approvalPolicy` | `select`（默认 `on-request`） | `restart` | `on-request` 或 `never`（`never` 仅允许配合 `read-only`） |

## 协议映射到统一事件

| Codex 原生事件 / 服务端请求 | 统一事件 / 行为 |
| --- | --- |
| `item/agentMessage/delta`、`item/started` / `item/completed`（`agentMessage`） | `message.start`、`text.delta`、`message.end` |
| `item/completed`（`reasoning`） | `reasoning.summary` |
| `item/started` / `item/completed`（`commandExecution`、`fileChange`、`mcpToolCall`、`webSearch`、`dynamicToolCall`）及 `outputDelta` | `tool.start`、`tool.update`、`tool.end`；`fileChange` 完成后为项目内路径发出 `file.change`（`create`/`delete`/`edit`/`move`） |
| 服务端请求 `item/commandExecution/requestApproval`、`item/fileChange/requestApproval` | 转为 `approval.request`（90 秒 TTL，选项限定 `accept`/`acceptForSession`/`decline`/`cancel`），回复原 JSON-RPC `id`；收到 `serverRequest/resolved` 自动清理。`item/permissions/requestApproval` 直接回复空权限集 |
| `thread/tokenUsage/updated` | `context.update`（窗口与最近用量）和 `usage.update`（单轮差值与会话累计） |
| `account/rateLimits/updated` | `usage.update`（`rateLimits`） |
| `thread/queue/changed` | 调用 `thread/queue/list` 刷新 `queue.update` |

## 动作实现

- **`send`**：将文本与图片（`data:<mime>;base64,...`）提交给 `turn/start`，等待 `turn/completed`；回合结束后可选调用 `account/usage/read` 获取会话估算美元费用。
- **`cancel`**：清空挂起审批（回复 `cancel`），调用 `turn/interrupt`。
- **`models`**：分页请求 `model/list`（最多 40 页，每页 100 条）。
- **`configure`**：在线暂存 `model`、`thinking`、`summary`，于下一轮 `turn/start` 生效；`sandbox` 与 `approvalPolicy` 变更通过重启进程生效。
- **`compact`**：发送 `thread/compact/start` 作为独立回合运行（175 秒超时），发出 `compaction.start` / `compaction.end`。
- **`fork`**：调用 `thread/fork`（`excludeTurns: true`, `ephemeral: false`），写入新线程绑定文件并返回 `{"nativeId": new_id}`。
- **`steer` / `queue`**：回合进行中调用 `turn/steer`（携带 `expectedTurnId`）或 `thread/queue/add`（按 `thread/queue/list` 探测结果启用）。
