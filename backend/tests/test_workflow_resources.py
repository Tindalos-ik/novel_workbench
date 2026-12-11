import asyncio

import pytest

from app.errors import WorkbenchError
from app.workflows.context import ExecutionContext
from app.workflows.definition import Node
from app.workflows.nodes import execute
from workflow_fixtures import WorkflowAPI, definition, input_field, node, ref


def test_workflow_reads_project_structure_and_resource_ids(client, book):
    before = book.create("volumes", "volume", "上卷")
    current = book.create("volumes", "volume", "下卷")
    previous_chapter = book.create("chapters", "chapter", "上卷末章", parent_id=before["id"], body="前事。\n")
    chapter = book.create("chapters", "chapter", "本章", parent_id=current["id"], body="当前正文。\n")
    next_chapter = book.create("chapters", "chapter", "下一章", parent_id=current["id"])

    def outline(title, scope, target=None):
        return book.create("outlines", "outline", title, body=f"{title}正文。\n",
                           meta={"scope": scope, "target_id": target and target["id"]})

    book_outline = outline("总纲", "book")
    previous_volume_outline = outline("上卷大纲", "volume", before)
    current_volume_outline = outline("下卷大纲", "volume", current)
    previous_outline = outline("上卷末章细纲", "chapter", previous_chapter)
    current_outline = outline("本章细纲", "chapter", chapter)
    next_outline = outline("下一章细纲", "chapter", next_chapter)
    setting = book.create("worldbuilding", "worldbuilding", "规则", body="必须在日落前回城。\n")
    person = book.create("characters", "character", "岑远", body="人物的完整卡片。\n", meta={"summary": "守夜人"})
    timeline = book.create("timelines", "timeline", "主时间线")
    event = book.create("timelines", "event", "日落", parent_id=timeline["id"], body="钟楼敲钟。\n")
    thread = book.create("foreshadowing", "foreshadowing", "铜钥匙", body="遗失的铜钥匙。\n")
    excerpt = book.create("corpus", "corpus", "城门描写", body="铁门在暮色中合上。\n")
    selected = [ref("worldbuilding", setting), ref("characters", person), ref("timelines", event),
                ref("foreshadowing", thread), ref("corpus", excerpt)]
    chapter_expr = {"chapter": "{{inputs.chapter}}"}
    api = WorkflowAPI(client, book.project["id"])
    readers = [
        dict(id="book", name="总纲", selector="total_outline"),
        dict(id="chapter", name="正文", selector="chapter", **chapter_expr),
        dict(id="chapter_outline", name="细纲", selector="chapter_outline", **chapter_expr),
        dict(id="volume", name="所属分卷", selector="chapter_volume", **chapter_expr),
        dict(id="volume_outline", name="分卷大纲", selector="volume_outline", **chapter_expr),
        dict(id="previous", name="前文", selector="previous_chapters", count=2, **chapter_expr),
        dict(id="previous_volume", name="上一卷", selector="previous_volume", **chapter_expr),
        dict(id="adjacent", name="邻章细纲", selector="adjacent_outlines", **chapter_expr),
        dict(id="selected", name="指定资源", selector="selected", reference=selected),
        dict(id="summaries", name="摘要", selector="selected",
             reference=[ref("characters", person), ref("corpus", excerpt)], summary=True),
    ]
    graph = definition(inputs=[input_field("chapter", "chapter")],
                       outputs={"summary": "{{nodes.start.output.resources.summaries.content}}"})
    graph["nodes"][0]["config"]["resources"] = readers
    saved = api.create(graph)
    run = api.wait(api.start(saved, chapter=ref("chapters", chapter)), "completed")
    output = run["nodes"]["start"]["output"]
    assert output["chapter"] == ref("chapters", chapter)
    assert list(output["resources"]) == [spec["id"] for spec in readers]
    assert set(run["nodes"]) == {"start", "end"}
    results = output["resources"]

    def records(key):
        return results[key]["resources"]

    def ids(key):
        return [item["id"] for item in records(key)]

    assert ids("book") == [book_outline["id"]]
    assert ids("chapter") == [chapter["id"]]
    assert ids("chapter_outline") == [current_outline["id"]]
    assert ids("volume") == [current["id"]]
    assert ids("volume_outline") == [current_volume_outline["id"]]
    assert ids("previous") == [previous_chapter["id"]]
    assert {before["id"], previous_volume_outline["id"]} <= set(ids("previous_volume"))
    assert current["id"] not in ids("previous_volume")
    assert ids("adjacent") == [previous_outline["id"], next_outline["id"]]
    assert [{key: item[key] for key in ("collection", "id")} for item in records("selected")] == selected
    details = records("chapter")[0]
    assert details["content"] == chapter["body"]
    assert details["version"] == chapter["version"]
    assert details["path"] == f"chapters/{current['id']}/{chapter['id']}.md"
    assert "守夜人" in run["result"]["outputs"]["summary"]
    assert excerpt["body"].strip() not in run["result"]["outputs"]["summary"]
    history = {record["id"]: record for record in run["result"]["resources"]}
    assert history[chapter["id"]]["version"] == chapter["version"]
    assert history[event["id"]]["kind"] == "event"

    # Run the actual Start config of every preset against V1 resources without invoking an Agent.
    c, p, w, v, b = (ref("chapters", chapter), ref("characters", person), ref("worldbuilding", setting),
                     ref("volumes", current), ref("outlines", book_outline))
    t, e, s = ref("foreshadowing", thread), ref("timelines", event), ref("corpus", excerpt)
    presets = {
        "chapter-writing": (
            dict(chapter=c, requirements="夜访", characters=[p], settings=[w]),
            dict(book=[book_outline], volume=[current_volume_outline], outline=[current_outline], preceding=[previous_chapter],
                 characters=[person], world=[setting], original=[chapter])),
        "chapter-outline": (
            dict(chapter=c, volume=v, requirements="梳理转折", characters=[p], settings=[w]),
            dict(book=[book_outline], volume=[current_volume_outline], neighbors=[previous_outline, next_outline],
                 characters=[person], world=[setting])),
        "volume-outline": (
            dict(volume=v, theme="暮色", goals="回城", characters=[p], threads=[t]),
            dict(book=[book_outline], previous=[before, previous_volume_outline, previous_chapter],
                 characters=[person], threads=[thread])),
        "worldbuilding": (dict(world=w, settings=[w], questions="为何日落前关门"), dict(original=[setting], related=[setting])),
        "character-design": (
            dict(name="岑远", role="守夜人", requirements="查找铜钥匙", characters=[p], settings=[w], plot=[c], target=p),
            dict(world=[setting], plot=[chapter], characters=[person], target=[person])),
        "consistency-review": (
            dict(chapters=[c], requirements="检查授时", settings=[w], characters=[p], timeline=[e]),
            dict(chapters=[chapter], world=[setting], characters=[person], time=[event])),
        "foreshadowing-analysis": (
            dict(chapters=[c], threads=[t], outlines=[b], requirements="寻找回收时机"),
            dict(threads=[thread], chapters=[chapter], book=[book_outline], outlines=[book_outline])),
        "prose-polishing": (dict(chapter=c, corpus=[s], requirements="润色暮景"), dict(original=[chapter], corpus=[excerpt])),
    }
    for preset in api.call("GET", "/templates"):
        inputs, expected = presets[preset["id"]]
        [start] = [step for step in preset["nodes"] if step["type"] == "start"]
        reader = definition(name=preset["name"], inputs=preset["inputs"],
                            outputs={"bundle": "{{nodes.start.output.resources}}"})
        reader["nodes"][0] = start
        result = api.wait(api.start(api.create(reader), **inputs), "completed")["result"]["outputs"]["bundle"]
        assert list(result) == list(expected), preset["id"]
        assert {key: [(record["id"], record["version"]) for record in group["resources"]] for key, group in result.items()} == {
            key: [(record["id"], record["version"]) for record in group] for key, group in expected.items()}, preset["id"]


def test_update_uses_the_revision_read_before_author_review(client, book):
    volume = book.create("volumes", "volume")
    chapter = book.create("chapters", "chapter", parent_id=volume["id"], body="旧版原文。")
    target = ref("chapters", chapter)
    api = WorkflowAPI(client, book.project["id"])
    reference = "{{nodes.start.output.resources.original.content}}"
    graph = definition(
        node("candidate", "prompt", template=f"工作流候选稿：{reference}"),
        node("review", "review", reference=reference),
        node("save", "output", mode="update", target=target),
    )
    graph["nodes"][0]["config"]["resources"] = [
        {"id": "original", "name": "原文", "selector": "selected", "reference": target}]
    graph = api.create(graph)
    run_id = api.start(graph)
    waiting = api.wait(run_id, "waiting_review")
    assert waiting["nodes"]["review"]["review"]["reference"] == chapter["body"]
    assert waiting["nodes"]["review"]["review"]["content"] == f"工作流候选稿：{chapter['body']}"
    path = book.root / "chapters" / volume["id"] / f"{chapter['id']}.md"
    disk = path.read_bytes().replace("旧版原文。".encode(), "外部新版本。".encode())
    path.write_bytes(disk)
    assert api.control(run_id, "review", decision="approve").status_code == 200
    finished = api.wait(run_id, "completed")
    [artifact_id] = finished["artifacts"]
    assert finished["snapshot"]["nodes"] == graph["nodes"]
    assert not any(spec["type"] == "resource" for spec in finished["snapshot"]["nodes"])
    assert set(finished["nodes"]) == {"start", "candidate", "review", "save", "end"}
    assert finished["nodes"]["start"]["output"]["resources"]["original"]["content"] == chapter["body"]
    [read] = finished["result"]["resources"]
    assert read["version"] == chapter["version"]
    apply = api.request("POST", f"/artifacts/{artifact_id}/apply", {"confirmed": True})
    assert apply.status_code == 409, apply.text
    assert path.read_bytes() == disk


@pytest.mark.parametrize("op,left,right,expected", [
    ("eq", True, 1, False), ("eq", {"score": 2}, {"score": 2.0}, True),
    ("ne", "潮", "雪", True), ("gt", 4, 3, True), ("lt", 4, 3, False),
    ("gte", 3, 3, True), ("lte", 3, 3, True), ("contains", "潮水", "水", True),
    ("contains", [False, 1], True, False), ("contains", {"地点": "城门"}, "地点", True),
    ("not_contains", ["潮"], "雪", True), ("empty", {}, None, True), ("empty", 0, None, False),
    ("not_empty", "有内容", None, True), ("true", True, None, True), ("false", False, None, True),
    ("false", 0, None, False),
])
def test_condition_uses_deterministic_json_types(op, left, right, expected):
    context = ExecutionContext("workflow", "run", "book", {"left": left, "right": right})
    check = Node(id="check", type="condition", config={"conditions": [
        {"left": "{{inputs.left}}", "op": op, "right": "{{inputs.right}}"}
    ]})
    result = asyncio.run(execute(check, context, None))
    assert result.output is expected
    assert result.branch == ("true" if expected else "false")


def test_condition_composition_short_circuits_but_rejects_invalid_comparison_when_used():
    context = ExecutionContext("workflow", "run", "book", {"published": True})
    rules = [{"left": "{{inputs.published}}", "op": "true"}, {"left": "4", "op": "gt", "right": 2}]
    check = Node(id="check", type="condition", config={"operator": "or", "conditions": rules})
    assert asyncio.run(execute(check, context, None)).branch == "true"
    check.config["operator"] = "and"
    with pytest.raises(WorkbenchError, match="仅支持数字"):
        asyncio.run(execute(check, context, None))
