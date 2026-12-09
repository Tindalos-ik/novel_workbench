# 本地 HTTP API

前缀 `/api/v1`。JSON 请求、响应均为 UTF-8。`GET /health` 返回 `{"status":"ok"}`。运行服务时可用 `/openapi.json` 获取机器可读的契约。

## 项目

| 方法 | 路径 | 请求 | 成功响应 |
| --- | --- | --- | --- |
| POST | `/projects` | `{path,title,author,description}`；路径必须是本机绝对路径，目录须不存在或为空 | `201 Project` |
| POST | `/projects/open` | `{path}`；打开包含有效 `project.json` 的目录 | `200 Project` |
| GET | `/projects/recent` | 无 | `200 Project[]`，最近打开优先，跳过失效路径 |
| PATCH | `/projects/{id}` | `{version,...需更新的字段}`；支持 `title`、`author`、`description`，必须传版本 | `200 Project` |

`Project={id,path,title,author,description,created_at,updated_at,version}`。项目请求不需要 `X-Project-Id`。`author`、`description` 可置为空字符串。编辑项目信息不更改项目路径或 ID。

## 业务资源

所有集合请求使用 `X-Project-Id: <id>`。集合为 `volumes`、`chapters`、`outlines`、`worldbuilding`、`characters`、`timelines`、`foreshadowing`、`corpus`。

| 方法 | 路径 | 请求 | 成功响应 |
| --- | --- | --- | --- |
| GET | `/{collection}` | 无 | `200 Resource[]`，按 `order` 升序，同值按 ID |
| GET | `/{collection}/{id}` | 无 | `200 Resource` |
| POST | `/{collection}` | `{title,kind,parent_id?,order?,body?,meta?,tags?}` | `201 Resource` |
| PATCH | `/{collection}/{id}` | `{version,...需替换的字段}`；`kind` 不可变 | `200 Resource` |
| DELETE | `/{collection}/{id}?version=...` | 无正文 | `204` 无正文 |

`Resource={id,title,kind,parent_id,order,body,meta,tags,version,created_at,updated_at,words}`。ID 不透明、不随重命名、排序或移动改变。`body` 为 Markdown 正文，不含 YAML；`meta` 为对象，若提交则整体替换，省略时不修改；`tags` 为字符串数组。标题必填且非空。时间戳以 UTC 保存；`version` 是不透明的文件版本，不是编号。

- POST 未传 `order` 时，按同集合、同 `parent_id`（含 `null`）分组。空组第一项为 `0`；非空组取当前最大值加步长。时间线事件步长为 `1`（`0、1、2…`），其余资源步长为 `1024`（`0、1024、2048…`）。已有排序值和显式传入的值不改写。
- 卷 `volume` 无父级，章 `chapter` 的 `parent_id` 是卷 ID。按数值插入时 PATCH `order`，移动章节另传目标 `parent_id`；支持有限小数、零和负值，无需单独的排序端点。`words` 对卷为全部子章的合计；全书可直接合计各卷 `words`。
- 大纲 `outline` 无父级，`meta.scope` 为 `book`、`volume` 或 `chapter`；总纲的 `target_id` 为空且每项目最多一份；另两类 `target_id` 分别指向本项目卷或章。
- 其余类型及 `meta` 见 [资料库资源契约](library-contract.md)。导入 Markdown/TXT 时由客户端读本地文件、解码并用语料创建接口提交正文；服务不接收任意待导入文件的路径。
- 有子项或引用时不能删除；响应说明至少一个受影响资源。应先移动子项、删除关联对象或解除引用。资源移除后，持有旧版本的写入或删除也是冲突，详情读取则返回 `404`。

## 磁盘变化事件

`GET /events?project_id=<id>` 返回 `text/event-stream`。默认 `message` 事件数据为 `{"collections":["chapters","volumes"],"project":false}` 这类对象。只重新获取 `collections` 中的集合；`project: true` 表示 `project.json` 有变化，需要刷新项目信息。章节正文或卷目录变化会同时刷新 `chapters` 和 `volumes`（卷字数）。事件不含变更路径、历史重放或跨项目数据；本服务写入同样会产生事件。空闲时发送 SSE 注释心跳。存在未保存草稿时，客户端应保留草稿并处理新版本，不应静默替换。

## 错误

应用错误形如 `{"detail":"简体中文说明"}`。`403` 不允许的来源、路径或权限；`404` 项目/资源不存在；`409` 非空目录、版本冲突、引用保护、磁盘格式错误等；`422` 字段、资源类型、父级或关联不合法；`500` 无法读写磁盘。遇到版本冲突应重新读取，而不是自动重试旧内容。
