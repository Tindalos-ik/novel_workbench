# 资料库数据模型

本页说明 `worldbuilding`、`characters`、`timelines`、`foreshadowing`、`corpus` 五个集合的资源类型、`parent_id` 与 `meta` 字段约定（后端实现见 `backend/app/modules/` 与 `backend/app/domain.py`，前端实现见 `frontend/src/features/library/`）。

请求提交 `meta` 时按完整对象替换；读取旧文件若缺失以下键则由模型自动补默认值。

## 集合与字段定义

| 集合 / `kind` | `parent_id` 规则 | `meta` 字段及默认值 |
| --- | --- | --- |
| `worldbuilding` / `category` | 本集合 `category` ID 或 `null` | `{}` |
| `worldbuilding` / `worldbuilding` | 本集合 `category` ID 或 `null` | `{}`（设定内容写在 Markdown 正文） |
| `characters` / `character` | 固定 `null` | `aliases: []`、`identity: ""`、`faction: ""`、`summary: ""`、`relationships: []` |
| `timelines` / `timeline` | 固定 `null` | `current_event_id: null`（指向本时间线下的 `event` ID） |
| `timelines` / `event` | 必填，本集合 `timeline` ID | `time: ""`（虚构时间描述）、`location: ""`、`character_ids: []`、`chapter_ids: []`（事件描述写在正文） |
| `foreshadowing` / `foreshadowing` | 固定 `null` | `status: "planned"`、`setup_location: ""`、`setup_chapter_id: null`、`payoff_plan: ""`、`planned_payoff_chapter_id: null`、`actual_payoff_chapter_id: null`、`character_ids: []`、`notes: ""` |
| `corpus` / `category` | 本集合 `category` ID 或 `null` | `{}` |
| `corpus` / `corpus` | 本集合 `category` ID 或 `null` | `source: ""`、`notes: ""`（素材内容写在正文） |

## 细则说明

- **人物关系（`relationships`）**：数组项为 `{character_id, type, description}`，其中 `type` 必填，`description` 默认 `""`。关系为单向（当前人物 → 目标人物），禁止指向自身，允许对同一人物添加多条不同关系。新建人物时，前端自动填充包含「性格、能力、动机、当前状态」分区的 Markdown 正文模板。
- **伏笔状态（`status`）**：枚举值为 `planned`（计划埋设）、`planted`（已埋设）、`partial`（部分回收）、`resolved`（已回收）、`discarded`（已废弃）。
- **时间线事件**：列表按 `order` 数值升序（`time` 仅为展示用的虚构时间文本）。如果事件正被所属时间线的 `current_event_id` 指向，移动到其他时间线会返回 `409`。
- **引用与树校验**：
  - 所有引用 ID 必须存在于同一项目：`character_id`/`character_ids` 指向 `characters/character`；`chapter_ids` 与 `*_chapter_id` 指向 `chapters/chapter`；`current_event_id` 指向同一时间线下的 `timelines/event`。多选 ID 数组不允许重复。
  - `worldbuilding` 与 `corpus` 的分类移动时会检查祖先链，禁止形成循环引用。
  - 删除任意资源前，后端统一遍历依赖表（`domain.py:DEPENDENTS`），存在子项或外部引用时拒绝删除并返回 `409`。
- **元数据并发编辑**：前端 `library/model.ts:editPatch()` 在保存元数据弹窗时按字段做三路合并，仅提交本次修改的字段；若同一字段在弹窗打开期间已被外部改写，则提示冲突。

## 默认根分类

创建小说项目时，后端在 `repository.py:initialize()` 中自动生成以下根分类（按 `1024` 步长排序）：

- **世界观**：世界结构、力量体系、势力、规则。
- **语料库**：人物描写、场景描写、战斗描写、心理描写、对话范例、氛围描写、诗词典故、写作技巧、参考资料、其他素材。
