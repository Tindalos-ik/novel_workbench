from .definition import Definition, Edge, InputField, Node, Position


def ref(node: str, path: str = "") -> str:
    return "{{nodes." + node + ".output" + ("." + path if path else "") + "}}"


def read_ref(id: str, path: str) -> str:
    return ref("start", f"resources.{id}.{path}")


def arg(name: str) -> str:
    return "{{inputs." + name + "}}"


def field(id: str, label: str, type: str = "long_text", *, optional=False, multiple=False, default=None) -> InputField:
    return InputField(id=id, label=label, type=type, required=not optional, multiple=multiple, default=default)


def node(id: str, type: str, name: str, /, **config) -> Node:
    return Node(id=id, type=type, name=name, config=config)


def read(id: str, name: str, selector: str = "selected", **config) -> dict:
    return dict(id=id, name=name, selector=selector, **config)


def selected(id: str, name: str, input_id: str) -> dict:
    return read(id, name, reference=arg(input_id))


def start_input(*resources: dict) -> Node:
    return node("start", "start", "运行输入", resources=list(resources))


_AGENT_GUARD = "\n\n只返回结果，不修改小说项目或其他文件。不确定的依据请标明。"


def agent(id: str, name: str, task: str, context: dict[str, str], *, schema=None) -> Node:
    prompt = task + _AGENT_GUARD
    prompt += "".join(f"\n\n## {heading}\n{value}" for heading, value in context.items())
    return node(id, "agent", name, prompt=prompt,
                **({"format": "json", "schema": schema} if schema else {"format": "markdown"}))


def review(id: str, name: str, upstream: str, *, reference=None, resources=None) -> Node:
    return node(id, "review", name, content=ref(upstream), revision_node=upstream, max_revisions=3,
                **({"reference": reference} if reference is not None else {}),
                **({"resources": resources} if resources is not None else {}))


def output(name: str, type: str, source: str, *, mode="artifact", **config) -> Node:
    return node("save", "output", "保存" + name, name=name, type=type, content=ref(source), mode=mode, **config)


def flow(project: str, id: str, name: str, description: str, category: str, fields: list[InputField], *steps: Node) -> Definition:
    nodes = [*steps, node("end", "end", "汇总结果", summary=ref("save"))]
    revisable = {step.config.get("revision_node") for step in steps if step.type == "review"}
    for step in steps:
        if step.type == "agent" and step.id in revisable:
            task, guard, _ = step.config["prompt"].partition(_AGENT_GUARD)
            step.config.update(session="shared", session_key=f"draft:{step.id}", revision_prompt=task + guard)
    # Snake long flows so every row remains legible when the editor fits the graph.
    for i, step in enumerate(nodes):
        row, col = divmod(i, 4)
        step.position = Position(x=250 * (col if row % 2 == 0 else 3 - col), y=150 * row)
    edges = [Edge(id=f"{source.id}-{target.id}", source=source.id, target=target.id) for source, target in zip(nodes, nodes[1:])]
    return Definition(id=id, name=name, description=description, category=category, project_id=project,
                      inputs=fields, nodes=nodes, edges=edges, outputs={"content": ref("save")})


def chapter_creation(project: str) -> Definition:
    chapter = arg("chapter")
    start = start_input(
        read("book", "读取总纲", "total_outline"),
        read("volume", "读取分卷大纲", "volume_outline", chapter=chapter),
        read("chapter_volume", "读取所属分卷", "chapter_volume", chapter=chapter),
        read("outline", "读取章节细纲", "chapter_outline", chapter=chapter),
        read("preceding", "读取前三章", "previous_chapters", chapter=chapter, count=3),
        read("original", "读取当前正文", "chapter", chapter=chapter),
        selected("characters", "读取相关人物", "characters"),
        selected("world", "读取相关设定", "settings"),
    )
    start.config["refresh_resources"] = True
    context = {
        "总纲": read_ref("book", "content"), "分卷正文": read_ref("chapter_volume", "content"),
        "分卷大纲": read_ref("volume", "content"), "章节细纲": read_ref("outline", "content"),
        "前文": read_ref("preceding", "content"), "当前正文": read_ref("original", "content"),
        "相关人物": read_ref("characters", "content"), "相关设定": read_ref("world", "content"),
    }
    return flow(project, "chapter-writing", "章节创作", "逐级确认剧情分析、创作方案、章节正文和一致性审查后保存正文草稿。", "正文", [
        field("chapter", "目标章节", "chapter"),
        field("requirements", "创作要求", optional=True, default="遵循大纲与前文，完成目标章节。"),
        field("word_count", "预计字数", "number", optional=True, default=2500),
        field("characters", "相关人物", "character", optional=True, multiple=True),
        field("settings", "相关设定", "worldbuilding", optional=True, multiple=True),
    ],
        start,
        agent("analyze", "分析剧情目标与约束", "分析本章必须达成的剧情目标、转折、承接关系和不得违反的约束。", {
            **context, "要求": arg("requirements"),
        }),
        review("analyze_review", "审阅剧情分析", "analyze", resources=read_ref("outline", "resources")),
        agent("plan", "生成创作方案", "设计本章节的场景、视角、冲突、节奏和章末钩子。", {
            **context, "确认剧情约束": ref("analyze_review"), "要求": arg("requirements"), "预计字数": arg("word_count"),
        }),
        review("plan_review", "审阅创作方案", "plan", resources=read_ref("outline", "resources")),
        agent("writer", "创作正文草稿", "按作者确认的方案撰写章节正文，不附创作说明。", {
            **context, "确认剧情约束": ref("analyze_review"), "确认方案": ref("plan_review"), "预计字数": arg("word_count"),
        }),
        review("writer_review", "审阅章节正文", "writer", reference=read_ref("original", "content"),
               resources=read_ref("original", "resources")),
        agent("audit", "检查剧情、人物与设定一致性", "生成简洁的审查报告，分别列出剧情、人物和世界观问题，引用具体证据。只审查，不重写或替换已确认的正文。", {
            **context, "确认正文": ref("writer_review"), "确认剧情约束": ref("analyze_review"), "确认方案": ref("plan_review"),
        }),
        review("audit_review", "审阅一致性报告", "audit",
               reference={"确认正文": ref("writer_review"), "原正文": read_ref("original", "content")},
               resources=read_ref("original", "resources")),
        output("章节草稿", "chapter_draft", "writer_review", mode="update", target=read_ref("original", "resources.0")),
    )


def chapter_outline(project: str) -> Definition:
    return flow(project, "chapter-outline", "章节细纲设计", "结合上级大纲与邻章设计可审阅的章节细纲。", "大纲", [
        field("chapter", "目标章节", "chapter"), field("volume", "所属分卷", "volume"), field("requirements", "剧情设计要求"),
        field("characters", "相关人物", "character", optional=True, multiple=True),
        field("settings", "相关世界观", "worldbuilding", optional=True, multiple=True),
    ],
        start_input(
            read("book", "读取总纲", "total_outline"), read("volume", "读取分卷大纲", "volume_outline", volume=arg("volume")),
            read("neighbors", "读取相邻章节细纲", "adjacent_outlines", chapter=arg("chapter")),
            selected("characters", "读取相关人物", "characters"), selected("world", "读取相关设定", "settings"),
        ),
        agent("analyze", "分析剧情推进需求", "指出章节的承上启下任务、节奏要求以及人物与世界观约束。", {
            "总纲": read_ref("book", "content"), "分卷大纲": read_ref("volume", "content"), "相邻细纲": read_ref("neighbors", "content"),
            "人物": read_ref("characters", "content"), "世界观": read_ref("world", "content"), "设计要求": arg("requirements"),
        }),
        agent("outline", "生成章节细纲", "为目标章节写细纲：开场、场景顺序、冲突升级、转折、人物状态和章末落点。", {
            "剧情推进需求": ref("analyze"), "目标章节": arg("chapter"), "设计要求": arg("requirements"),
        }),
        review("review", "审阅章节细纲", "outline", reference=read_ref("neighbors", "content")),
        output("细纲草稿", "chapter_outline_draft", "review", mode="draft", target=arg("chapter")),
    )


def volume_outline(project: str) -> Definition:
    return flow(project, "volume-outline", "分卷大纲设计", "从上一卷和未回收伏笔出发，设计并细化分卷结构。", "大纲", [
        field("volume", "目标分卷", "volume"), field("theme", "分卷主题", "text"), field("goals", "主要剧情目标"),
        field("chapters", "预计章节数量", "number", default=12), field("characters", "主要人物", "character", optional=True, multiple=True),
        field("threads", "指定未回收伏笔", "foreshadowing", optional=True, multiple=True),
    ],
        start_input(
            read("book", "读取总纲", "total_outline"), read("previous", "读取前一分卷大纲及剧情", "previous_volume", volume=arg("volume")),
            selected("characters", "读取主要人物状态", "characters"), selected("threads", "读取指定伏笔", "threads"),
        ),
        agent("analyze", "分析分卷剧情结构", "分析分卷的主要矛盾、人物状态迁移、高潮安排和可回收伏笔。区分已收束与未解决问题。", {
            "总纲": read_ref("book", "content"), "前一分卷": read_ref("previous", "content"), "人物": read_ref("characters", "content"),
            "伏笔": read_ref("threads", "content"), "主题": arg("theme"), "剧情目标": arg("goals"),
        }),
        agent("plan", "生成分卷方案", "写出分幕方案、关键节点和主要人物弧线，给出章节数分配。", {
            "结构分析": ref("analyze"), "分卷主题": arg("theme"), "预计章节数": arg("chapters"),
        }),
        review("review", "审阅分卷方案", "plan", reference=read_ref("previous", "content")),
        agent("outline", "细化确认方案", "在不改变作者确认方案的前提下，把各幕扩展成逐章分卷大纲，写明每章冲突、转折与结果。", {
            "确认后的方案": ref("review"), "章节数": arg("chapters"), "目标": arg("goals"),
        }),
        output("分卷大纲草稿", "volume_outline_draft", "outline", mode="draft", target=arg("volume")),
    )


def worldbuilding(project: str) -> Definition:
    return flow(project, "worldbuilding", "世界观完善", "对照正式设定分析缺失和冲突，审阅候选后整理草稿。", "设定", [
        field("world", "目标世界观资源", "worldbuilding"), field("questions", "需要完善的问题"),
        field("settings", "相关正式设定", "worldbuilding", optional=True, multiple=True),
    ],
        start_input(selected("original", "读取目标世界观", "world"), selected("related", "读取相关正式设定", "settings")),
        agent("analyze", "分析缺失与潜在冲突", "基于正文列出设定缺口、矛盾和约束，分别标注证据和推测。", {
            "当前文档": read_ref("original", "content"), "正式设定": read_ref("related", "content"), "待解问题": arg("questions"),
        }),
        agent("proposals", "提出候选设计", "给出可替代的候选方案、相容性和成本，便于作者选择或组合。", {
            "问题分析": ref("analyze"), "原始文档": read_ref("original", "content"),
        }),
        review("review", "选择、修改或拒绝方案", "proposals", reference=read_ref("original", "content"), resources=read_ref("related", "resources")),
        agent("draft", "整理确认后的完整设定", "按作者选择或编辑后的方案整理完整的 Markdown 设定。保留未涉及的现有内容。", {
            "作者确认": ref("review"), "原始文档": read_ref("original", "content"), "正式设定": read_ref("related", "content"),
        }),
        output("世界观设定草稿", "worldbuilding_draft", "draft", mode="update", target=read_ref("original", "resources.0")),
    )


def character_design(project: str) -> Definition:
    plan = flow(project, "character-design", "人物设计", "将人物定位和剧情需求变为经审阅的结构化人物卡片。", "设定", [
        field("name", "人物名称", "text"), field("role", "人物定位", "text"), field("requirements", "剧情需求"),
        field("faction", "所属势力", "text", optional=True), field("characters", "相关人物", "character", optional=True, multiple=True),
        field("settings", "相关世界观", "worldbuilding", optional=True, multiple=True),
        field("plot", "相关剧情资源", "resource", optional=True, multiple=True),
        field("target", "要更新的人物（不选则创建新人物）", "character", optional=True),
    ],
        start_input(
            selected("world", "读取世界观", "settings"), selected("plot", "读取剧情资源", "plot"),
            selected("characters", "读取相关人物", "characters"), selected("target", "读取待更新的原人物卡片", "target"),
        ),
        agent("base", "设计基础方案", "生成人物基础方案，包含身份、经历、阵营和定位。", {
            "名称": arg("name"), "定位": arg("role"), "剧情需求": arg("requirements"), "势力": arg("faction"),
            "世界观": read_ref("world", "content"), "剧情": read_ref("plot", "content"), "相关人物": read_ref("characters", "content"),
            "当前人物卡片（新建时为空）": read_ref("target", "content"),
        }),
        agent("details", "完善人物细节", "完善性格、能力及其限制、动机、关系和人物矛盾，避免突破已有设定。", {
            "基础方案": ref("base"), "世界观": read_ref("world", "content"), "相关人物": read_ref("characters", "content"),
        }),
        agent("role", "分析剧情功能", "补全人物卡片草稿，说明如何介入剧情、影响其他人物，以及能承载的成长弧线。", {
            "人物方案": ref("details"), "剧情": read_ref("plot", "content"), "剧情需求": arg("requirements"),
        }),
        review("review", "审阅人物方案", "role", reference=read_ref("target", "content"), resources=read_ref("target", "resources")),
        agent("card", "整理结构化人物卡片", "从已确认内容提取 body（Markdown 人物卡片正文）和 meta（只允许 aliases、identity、faction、summary、relationships）。"
              "relationships 元素包含 character_id、type、description，只有已给出真实 ID 的人物才可加入。不得新增创作信息。", {
                  "确认内容": ref("review"), "已有人物": read_ref("characters", "resources"), "势力": arg("faction"),
              }, schema={"body": "string", "meta": "object"}),
        node("destination", "condition", "是否更新已有角色", conditions=[{"left": arg("target"), "op": "not_empty"}]),
        output("人物卡片草稿", "character_draft", "card", mode="create",
               resource={"collection": "characters", "kind": "character", "title": arg("name")}),
    )
    create, end = plan.nodes[-2:]
    update = output("人物卡片草稿", "character_draft", "card", mode="update", target=read_ref("target", "resources.0"))
    update.id = "update"
    update.name = "保存现有人物的更新草稿"
    create.name = "保存新人物草稿"
    decision = plan.nodes[-3]
    create.position = Position(x=decision.position.x + 250, y=decision.position.y - 40)
    update.position = Position(x=create.position.x, y=create.position.y + 110)
    end.position = Position(x=create.position.x + 250, y=decision.position.y)
    plan.nodes.insert(-1, update)
    plan.edges[-2].source_port = "false"
    plan.edges.extend([
        Edge(id="destination-update", source="destination", source_port="true", target="update"),
        Edge(id="update-end", source="update", target="end"),
    ])
    end.config["summary"] = ref("card")
    plan.outputs["content"] = ref("card")
    return plan


def consistency(project: str) -> Definition:
    classification = "区分已确认冲突、潜在风险和主观建议；缺乏依据时不得标记为确认冲突。"
    return flow(project, "consistency-review", "剧情一致性审查", "检查剧情、人物与正式设定，只生成审查报告。", "审查", [
        field("chapters", "目标章节或章节范围", "chapter", multiple=True), field("requirements", "审查要求"),
        field("settings", "相关世界观", "worldbuilding", optional=True, multiple=True), field("characters", "相关人物", "character", optional=True, multiple=True),
        field("timeline", "相关时间线事件", "timeline", optional=True, multiple=True),
    ],
        start_input(
            selected("chapters", "读取目标正文", "chapters"), selected("world", "读取正式设定", "settings"),
            selected("characters", "读取人物卡片", "characters"), selected("time", "读取时间线事件", "timeline"),
        ),
        agent("plot", "检查剧情逻辑", "检查事件因果、时间先后、信息传递和章节衔接。" + classification, {
            "正文": read_ref("chapters", "content"), "时间线": read_ref("time", "content"), "审查要求": arg("requirements"),
        }),
        agent("character", "检查人物行为与能力", "检查人物动机、能力、言行和已知信息是否一致。" + classification, {
            "正文": read_ref("chapters", "content"), "人物卡片": read_ref("characters", "content"), "审查要求": arg("requirements"),
        }),
        agent("setting", "检查世界观规则", "对照正式设定检查地理、组织、制度、能力和世界规则。" + classification, {
            "正文": read_ref("chapters", "content"), "正式世界观": read_ref("world", "content"), "审查要求": arg("requirements"),
        }),
        agent("issues", "归并结构化问题列表", "去重归并三类检查。issues 每项包括 type、classification、location、quote、evidence、severity、suggestion；"
              "只有存在明确证据的冲突才标为确认冲突，passed 表示没有确认冲突。", {
                  "剧情": ref("plot"), "人物": ref("character"), "世界观": ref("setting"),
              }, schema={"passed": "boolean", "issues": "array"}),
        agent("report", "生成一致性审查报告", "将结构化问题转成中文 Markdown 报告；分别列出确认问题、潜在风险和创作建议。不要修改正文。", {
            "问题列表": ref("issues"), "审查要求": arg("requirements"),
        }),
        review("review", "审阅一致性报告", "report", reference=read_ref("chapters", "content"), resources=read_ref("chapters", "resources")),
        output("一致性审查报告", "consistency_report", "review"),
    )


def foreshadowing(project: str) -> Definition:
    return flow(project, "foreshadowing-analysis", "伏笔分析", "检查伏笔埋设、回收时机与备选方案，不自动更新伏笔状态。", "审查", [
        field("chapters", "目标章节范围", "chapter", multiple=True), field("threads", "指定伏笔", "foreshadowing", multiple=True),
        field("requirements", "分析要求"), field("outlines", "当前剧情大纲", "outline", optional=True, multiple=True),
    ],
        start_input(
            selected("threads", "读取指定伏笔", "threads"), selected("chapters", "读取相关章节", "chapters"),
            read("book", "读取总纲", "total_outline"), selected("outlines", "读取指定剧情大纲", "outlines"),
        ),
        agent("planting", "分析伏笔埋设情况", "分析伏笔在正文中的实际出现、强调程度和读者可见线索，引用章节与原文。", {
            "伏笔记录": read_ref("threads", "content"), "章节": read_ref("chapters", "content"), "要求": arg("requirements"),
        }),
        agent("opportunities", "分析潜在回收机会", "结合剧情大纲列出自然的回收时机与前提，明确区分推测和已回收证据。", {
            "埋设分析": ref("planting"), "总纲": read_ref("book", "content"), "剧情大纲": read_ref("outlines", "content"),
        }),
        agent("report", "生成伏笔处理建议", "给出伏笔处理建议、预计节点、备选方案和风险。不要修改任何伏笔状态。", {
            "回收机会": ref("opportunities"), "埋设依据": ref("planting"), "分析要求": arg("requirements"),
        }),
        review("review", "审阅伏笔建议", "report", reference=read_ref("threads", "content"), resources=read_ref("threads", "resources")),
        output("伏笔分析报告", "foreshadowing_report", "review"),
    )


def polishing(project: str) -> Definition:
    return flow(project, "prose-polishing", "正文润色", "读取正文和参考语料，按作者要求润色并保存草稿，不覆盖正文。", "正文", [
        field("chapter", "目标章节", "chapter"), field("requirements", "润色要求"),
        field("corpus", "参考语料", "corpus", optional=True, multiple=True), field("preserve", "需要保留的内容", optional=True),
    ],
        start_input(read("original", "读取目标正文", "chapter", chapter=arg("chapter")),
                    selected("corpus", "读取参考语料", "corpus")),
        agent("polish", "按要求润色正文", "只返回润色后的完整正文。保留指定情节、事实和措辞，参考语料只用于了解风格。", {
            "原正文": read_ref("original", "content"), "参考语料": read_ref("corpus", "content"),
            "润色要求": arg("requirements"), "必须保留": arg("preserve"),
        }),
        review("review", "对照审阅润色正文", "polish", reference=read_ref("original", "content"), resources=read_ref("original", "resources")),
        output("润色正文草稿", "polished_chapter_draft", "review", mode="draft", target=arg("chapter")),
    )


FACTORIES = (chapter_creation, chapter_outline, volume_outline, worldbuilding, character_design, consistency, foreshadowing, polishing)


def templates(project_id: str, default_provider: str) -> list[Definition]:
    definitions = [factory(project_id) for factory in FACTORIES]
    for definition in definitions:
        for step in definition.nodes:
            if step.type == "agent":
                step.config["provider"] = default_provider
    return definitions
