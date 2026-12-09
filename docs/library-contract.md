# 资料库资源契约（V0.1）

适用 `/api/v1` 的 `worldbuilding`、`characters`、`timelines`、`foreshadowing`、`corpus`。各接口沿用 `Resource`、`X-Project-Id`、版本校验和简中 `detail`。以下键在创建或读取既有文档时缺失则取默认值；数组不使用 `null`，可选单个 ID 使用 `null`。前端提交 `meta` 时发送完整对象，不依赖服务端对嵌套对象或数组做部分合并。`id`、`title`、`kind`、`parent_id`、`order`、`body`、`tags`、时间戳属于 Resource，不重复放进 `meta`。

| 集合 / `kind` | `parent_id` | `meta` 键及默认值 |
| --- | --- | --- |
| `worldbuilding` / `category` | 本集合分类 ID 或 `null`（根） | `{}` |
| `worldbuilding` / `worldbuilding` | 本集合分类 ID 或 `null`（根） | `{}`；设定正文为自由 Markdown |
| `characters` / `character` | `null` | `aliases: []`（`string[]`）、`identity: ""`（身份）、`faction: ""`（所属势力，自由文本）、`summary: ""`（简介）、`relationships: []` |
| `timelines` / `timeline` | `null` | `current_event_id: null`（当前剧情所在事件） |
| `timelines` / `event` | 必填，本集合时间线 ID | `time: ""`（虚构时间描述）、`location: ""`（地点）、`character_ids: []`、`chapter_ids: []`；事件描述用 Markdown 正文 |
| `foreshadowing` / `foreshadowing` | `null` | `status: "planned"`、`setup_location: ""`（埋设位置）、`setup_chapter_id: null`、`payoff_plan: ""`（回收计划）、`planned_payoff_chapter_id: null`、`actual_payoff_chapter_id: null`、`character_ids: []`、`notes: ""`；伏笔内容用 Markdown 正文 |
| `corpus` / `category` | 本集合分类 ID 或 `null`（根） | `{}` |
| `corpus` / `corpus` | 本集合分类 ID 或 `null`（根） | `source: ""`、`notes: ""`；素材正文用 Markdown，导入也按正文保存 |

`relationships` 的元素为 `{character_id: string, type: string, description: string}`，分别为目标人物 ID、非空关系类型、自由描述（默认 `""`）。关系方向为当前人物 → 目标人物，不自动写反向关系；不允许自引用。可以和同一人物建立不同关系。人物性格、能力、动机和状态在 Markdown 正文分区。状态区初始提示「当前身份」「当前境界或能力状态」「当前所在位置」「当前处境」「其他状态描述」。

伏笔状态：`planned` 计划埋设、`planted` 已埋设、`partial` 部分回收、`resolved` 已回收、`discarded` 已废弃。状态不要求已有章节关联；计划与实际回收章节独立。

所有 ID 指向同一项目中存在的资源：`character_id`、`character_ids` 指向 `characters/character`；`chapter_ids` 和三个 `*_chapter_id` 指向 `chapters/chapter`；`current_event_id` 只能指向该时间线下的 `timelines/event`，允许清空。多选 ID 数组不允许重复项。分类不能指向自身或后代，移动不改变资源 ID。事件按 `order` 升序，时间描述不作为排序依据，也不以系统时间计算当前剧情时间。

删除前应由后端检查引用与子项，拒绝会留下悬空引用的删除并在 `detail` 说明受影响的资源。可先去除人物关系、章节关联或当前剧情时间标记再操作；分类或时间线不隐式级联删除。重新命名、排序不改变关联。

创建项目时由后端建立根分类（前端不补建）：

- 世界观：世界结构、力量体系、势力、规则。
- 语料库：人物描写、场景描写、战斗描写、心理描写、对话范例、氛围描写、诗词典故、写作技巧、参考资料、其他素材。
