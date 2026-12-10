# 核心 HTTP API

所有接口挂载在 `/api/v1` 下，使用 UTF-8 JSON。`GET /api/v1/health` 返回 `{"status": "ok"}`。

后端中间件（`backend/app/main.py`）仅放行回环 `Host`（`localhost`、`127.0.0.1`、`[::1]`）及本机允许的 `Origin`。

## 项目接口

项目接口无需 `X-Project-Id` 请求头，返回结构为：

```json
{
  "id": "32位十六进制ID",
  "path": "D:/novels/my-book",
  "title": "作品标题",
  "author": "作者",
  "description": "简介",
  "created_at": "2026-12-09T12:00:00Z",
  "updated_at": "2026-12-09T12:00:00Z",
  "version": "sha256..."
}
```

| 方法 | 路径 | 请求体 | 成功响应 |
| --- | --- | --- | --- |
| `POST` | `/projects` | `{path, title, author?, description?}`（路径须为不存在或空的本地绝对目录） | `201 Project` |
| `POST` | `/projects/open` | `{path}`（包含 `project.json` 的目录） | `200 Project` |
| `GET` | `/projects/recent` | — | `200 Project[]`（按最近打开排序，跳过失效路径） |
| `PATCH` | `/projects/{id}` | `{version, title?, author?, description?}` | `200 Project` |

## 业务资源接口

以下 8 个集合共用同一套 CRUD 路由，所有请求须携带 `X-Project-Id: <project_id>`：

`volumes` · `chapters` · `outlines` · `worldbuilding` · `characters` · `timelines` · `foreshadowing` · `corpus`

| 方法 | 路径 | 请求体 / 参数 | 成功响应 |
| --- | --- | --- | --- |
| `GET` | `/{collection}` | — | `200 Resource[]`（按 `order` 升序，同值按 `id`） |
| `GET` | `/{collection}/{id}` | — | `200 Resource` |
| `POST` | `/{collection}` | `{title, kind, parent_id?, order?, body?, meta?, tags?}` | `201 Resource` |
| `PATCH` | `/{collection}/{id}` | `{version, title?, parent_id?, order?, body?, meta?, tags?}`（`kind` 不可改） | `200 Resource` |
| `DELETE` | `/{collection}/{id}?version=<ver>` | 查询参数传入 `version` | `204 No Content` |

`Resource` 结构：

```json
{
  "id": "32位十六进制ID",
  "title": "第一章",
  "kind": "chapter",
  "parent_id": "所属卷或分类ID，根节点为 null",
  "order": 1024,
  "body": "Markdown 正文（不含 YAML Front Matter）",
  "meta": {},
  "tags": ["开篇"],
  "version": "sha256...",
  "created_at": "2026-12-09T12:00:00Z",
  "updated_at": "2026-12-09T12:00:00Z",
  "words": 1280
}
```

### 关键行为

- **默认排序**：`POST` 省略 `order` 时，按同集合、同 `parent_id` 分组；空组首项为 `0`，非空组取当前最大值加步长（时间线事件步长为 `1`，其余为 `1024`）。排序与跨卷移动均通过 `PATCH` 更新 `order` / `parent_id` 完成。
- **卷章关系**：`volume` 无父级，`chapter` 的 `parent_id` 必须指向本项目下的 `volume`。卷的 `words` 为下属章节字数总和。
- **三级大纲**：`outline` 的 `parent_id` 为 `null`，通过 `meta.scope`（`book` / `volume` / `chapter`）与 `meta.target_id` 关联对应卷或章；全书总纲（`book`）的 `target_id` 为 `null` 且每项目最多一份。
- **五类资料库**：字段定义、默认分类和引用规则见 [资料库数据模型](library-contract.md)。语料导入由前端读取本地 `.md`/`.txt` 文件后直接调用 `POST /corpus` 提交正文。
- **删除保护**：如果目标资源仍有子项或被其他资源引用（例如人物关系、大纲目标、伏笔/时间线关联），`DELETE` 会返回 `409` 并在 `detail` 中指出受影响的资源。

## 文件变化 SSE

`GET /api/v1/events?project_id=<id>` 返回 `text/event-stream`：

- 监听小说项目目录及卷目录（`backend/app/events.py`），文件增删改时发送默认 `message` 事件：
  ```json
  {"collections": ["chapters", "volumes"], "project": false}
  ```
- 章节目录变化会同时通知 `chapters` 和 `volumes`（以便刷新卷字数）；`project.json` 变化时 `project` 为 `true`。
- 目录拓扑变化（如新增分卷目录）会自动重建监听器；空闲超过 15 秒发送 `: 心跳` 注释保活。

## 错误响应

所有错误统一返回 `{"detail": "中文错误说明"}`：

| 状态码 | 含义 |
| --- | --- |
| `403` | 非本地回环访问、非法 `Origin`、文件系统权限不足或符号/硬链接 |
| `404` | 项目或资源不存在 |
| `409` | 版本冲突、目录非空、文件格式损坏、重复总纲、仍存在引用/子项 |
| `422` | 参数格式错误、字段不合法、无效 `kind`/`parent_id` 或分类循环引用 |
| `500` | 磁盘读写错误 |
| `503` | Agent SQLite 存储异常 |
