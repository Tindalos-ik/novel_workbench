# Antigravity（Agy）适配器实现

源码：`backend/app/agents/providers/agy.py`，复用 `backend/app/agents/providers/_jsonrpc.py` 与 `_native.py`。

## 发现与启动

- **可执行文件发现**：Windows 优先检查 `%LOCALAPPDATA%\agy\bin\agy.exe`，其次遍历 `PATH`；支持手动路径覆盖。
- **启动方式**：使用原生 ACP（Agent Client Protocol）v1 模式：

```text
agy acp --sandbox --disable-telemetry
```

## 传输协议与会话绑定

- **协议**：标准 JSON-RPC 2.0（`"jsonrpc": "2.0"`），行分隔 stdio 传输（单行上限 `8 MiB`）。
- **握手与能力探测**：发送 `initialize`（`protocolVersion: 1`, `clientCapabilities: {}`），从返回结果读取 `agentCapabilities`（`sessionCapabilities`、`promptCapabilities`、`loadSession`）与 `agentInfo`（当名称为 `Antigravity ACP Server` 时启用原生 `steer`）。
- **会话生命周期与绑定**：
  - 新建会话调用 `session/new`；恢复会话先校验 `state_dir` 下的本地绑定文件 `agy-<sha256(id)>.json`，再调用 `session/resume`（或降级 `session/load`）。
  - 每次 `open()` 都会按配置同步 `mode`、`model`、`thinking`，退出时调用 `session/close` 释放活动会话。

## 能力与配置项

- **已启用能力**：`streaming`、`modelSelection`、`modelSwitch`、`thinkingLevel`、`tools`、`approval`、`contextUsage`、`resume`、`fork`、`interrupt`、`steer`、`fileReferences`、`images`、`cost`。
- **未启用能力**：`reasoningSummary`、`contextContents`、`compact`、`queue`、`usage`、`rateLimits`。
- **可配置字段**（均通过 `session/set_config_option` 立即生效，`apply: "immediate"`）：

| 字段 | ACP `configId` | 类型 | 说明 |
| --- | --- | --- | --- |
| `model` | `model` | `string` | 选项取自 ACP `configOptions`（兼容旧版 `models.availableModels`） |
| `thinking` | `thought_level` | `select` | 思考强度，选项由服务端动态下发 |
| `mode` | `mode` | `select` | 权限模式，工作台限定为 `default` 或 `plan` |

## 协议映射到统一事件

| ACP 原生通知 / 请求 | 统一事件 / 行为 |
| --- | --- |
| `session/update` → `agent_message_chunk` | `message.start`、`text.delta`、`message.end`；跨分块检测许可、鉴权或配额错误文本（如 `#3501`、`eligibility check failed`、`authentication required`、`exceeded your quota`）并转为失败回合 |
| `session/update` → `config_option_update` / `current_mode_update` | 刷新本地配置选项与当前模式（若模式超出 `default`/`plan` 则中断并报错） |
| `session/update` → `tool_call` / `tool_call_update` | 按 `toolCallId` 合并字段输出 `tool.start` / `tool.update` / `tool.end`；工具完成时，对 `read` 直接发 `file.change`，对 `diff` 内容核对磁盘文件与 `newText` 一致后发出 `file.change`（`create`/`edit`） |
| `session/update` → `usage_update` | `context.update`（`used` / `size`）以及 `usage.update`（若含 `cost` 字段） |
| 服务端请求 `session/request_permission` | 转为 `approval.request`（90 秒 TTL，选项限定 `allow_once`/`allow_always`/`reject_once`/`reject_always`），回传 `{outcome: {outcome: "selected", optionId}}` 或 `cancelled` |

## 动作实现

- **`send`**：将文本与图片（`{type: "image", mimeType, data}`）发给 `session/prompt`，若有并发 `steer` 任务则一并等待完成，校验 `stopReason` 并刷新输出缓冲。
- **`cancel`**：发送 `session/cancel` 通知并取消所有挂起审批。
- **`configure`**：依次调用 `session/set_config_option` 更新 `mode`、`model`、`thinking`。
- **`fork`**：调用 `session/fork` 生成新会话 ID，写入本地绑定文件并立即 `session/close` 该新分支，返回 `{"nativeId": new_id}` 交由 Runtime 管理。
- **`steer`**：当前回合已开始且处于活动状态时，并发发起一条 `session/prompt` 注入当前回合（每轮最多一次）。
- **`close`**：取消活动回合，调用 `session/close`（4 秒超时），关闭子进程。
