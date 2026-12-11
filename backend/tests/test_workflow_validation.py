import pytest
from fastapi.testclient import TestClient

from conftest import Book
from workflow_fixtures import WorkflowAPI, definition, edge, input_field, node, ref, scripted_app


@pytest.fixture
def workflows(tmp_path):
    app, _ = scripted_app(tmp_path / "state")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        book = Book(client, tmp_path / "novel")
        yield WorkflowAPI(client, book.project["id"]), book


def assert_invalid(api, graph, code, *, node_id=None):
    response = api.request("POST", "/validate", graph)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["valid"] is False, report
    assert report["errors"], report
    assert any(issue["code"] == code and (node_id is None or issue["node_id"] == node_id)
               and issue["message"] for issue in report["errors"]), report

@pytest.mark.parametrize(("problem", "code"), [
    ("missing start", "start"), ("missing end", "end"), ("cycle", "cycle"),
    ("unreachable", "unreachable"), ("dangling", "edge_node"), ("unknown port", "edge_port"),
    ("incompatible ports", "edge_type"), ("missing config", "config"), ("single branch", "branch_paths"),
    ("unknown provider", "agent_config"), ("unsupported thinking", "agent_config"),
])
def test_invalid_graphs_are_rejected(workflows, problem, code):
    api, _ = workflows
    graph = definition(node("first", "prompt", template="甲"), node("later", "prompt", template="乙"))
    first = graph["nodes"][1]
    if problem in {"missing start", "missing end"}:
        removed = problem.split()[1]
        graph["nodes"] = [n for n in graph["nodes"] if n["id"] != removed]
        graph["edges"] = [e for e in graph["edges"] if removed not in (e["source"], e["target"])]
    elif problem == "cycle":
        graph["edges"].append(edge("later", "first"))
    elif problem == "unreachable":
        graph["nodes"].append(node("orphan", "prompt", template="未连线的节点"))
    elif problem == "dangling":
        graph["edges"][1]["target"] = "absent"
    elif problem == "unknown port":
        graph["edges"][1]["source_port"] = "absent"
    elif problem == "incompatible ports":
        first["outputs"] = [{"id": "out", "type": "string"}]
        graph["nodes"][2]["inputs"] = [{"id": "in", "type": "number"}]
    elif problem == "missing config":
        first["config"] = {}
    elif problem == "single branch":
        first.update(node("first", "condition", conditions=[{"left": True, "op": "true"}]))
        graph["edges"][1] = edge("first", "later", "true")
    elif problem == "unknown provider":
        first.update(node("first", "agent", provider="absent", prompt="不会启动模型"))
    else:
        first.update(node("first", "agent", provider="omp", thinking="unsupported", prompt="不会启动模型"))
    assert_invalid(api, graph, code)

@pytest.mark.parametrize(("source", "code"), [
    ("{{inputs.unknown}}", "variable_input"), ("{{inputs.title.upper()}}", "variable_syntax"),
    ("{{inputs.__class__}}", "variable_syntax"), ("{{inputs.title[0]}}", "variable_syntax"),
    ("{{inputs.title + 'x'}}", "variable_syntax"), ("{{nodes.later.output}}", "variable_node"),
])
def test_missing_unsafe_and_forward_variables_are_rejected(workflows, source, code):
    api, _ = workflows
    assert_invalid(api, definition(node("first", "prompt", template=source), node("later", "prompt", template="乙"),
                                   inputs=[input_field("title")]), code, node_id="first")

def test_text_interpolation_is_single_pass_and_whole_expressions_preserve_types(workflows):
    api, _ = workflows
    raw_text = "作者原文 {{inputs.flag}} {{inputs.title.upper()}}"
    graph = definition(node("write", "prompt", template="序：{{inputs.title}}"),
                       inputs=[input_field("title"), input_field("flag", "boolean"), input_field("count", "number")],
                       outputs={"draft": "{{nodes.write.output}}", "flag": "{{inputs.flag}}", "count": "{{inputs.count}}"})
    assert api.call("POST", "/validate", graph)["valid"] is True
    run = api.wait(api.start(api.create(graph), title=raw_text, flag=False, count=0), "completed")
    assert run["nodes"]["write"]["output"] == "序：" + raw_text
    assert run["result"]["output"] == {"draft": "序：" + raw_text, "flag": False, "count": 0}
    assert run["result"]["outputs"] == run["result"]["output"]
    assert run["result"]["output"]["flag"] is False
    assert type(run["result"]["output"]["count"]) is int

def test_start_rejects_missing_bad_type_and_wrong_collection_inputs(workflows):
    api, book = workflows
    character = book.create("characters", "character", "阿芦")
    volume = book.create("volumes", "volume")
    chapter = book.create("chapters", "chapter", parent_id=volume["id"])
    graph = api.create(definition(inputs=[input_field("chapter", "chapter"), input_field("count", "number"),
                                          input_field("choice", "select", options=["a", "b"])]))
    correct = {"chapter": ref("chapters", chapter), "count": 0, "choice": "a"}
    for bad in [{"count": False}, {"choice": "outside"}, {"chapter": ref("characters", character)}, {"chapter": None}]:
        response = api.request("POST", f"/{graph['id']}/runs", {"inputs": {**correct, **bad}})
        assert response.status_code == 422, (bad, response.text)
    response = api.request("POST", f"/{graph['id']}/runs", {"inputs": {"chapter": correct["chapter"], "count": 0}})
    assert response.status_code == 422, response.text
    assert api.wait(api.start(graph, **correct), "completed")["inputs"] == correct


def test_definitions_are_project_scoped_and_snapshots_do_not_change(workflows):
    api, book = workflows
    other = Book(book.client, book.root.with_name("other"))
    foreign = WorkflowAPI(book.client, other.project["id"])

    saved = api.create(definition(node("compose", "prompt", template="甲版正文")))
    run_id = api.start(saved)
    before = api.wait(run_id, "completed")
    assert [row["id"] for row in api.call("GET")] == [saved["id"]]
    assert foreign.call("GET") == []
    assert foreign.request("GET", f"/runs/{run_id}").status_code == 404
    assert foreign.request("POST", f"/{saved['id']}/runs", {"inputs": {}}).status_code == 404

    edited = {**saved, "name": "改名的定义"}
    edited["nodes"][1].update(name="改名的节点", config={"template": "乙版正文"})
    updated = api.call("PUT", f"/{saved['id']}", edited)
    assert updated["id"] == saved["id"]
    assert updated["nodes"][1]["id"] == "compose"
    after = api.wait(api.start(updated), "completed")
    assert after["nodes"]["compose"]["output"] == "乙版正文"
    assert api.run(run_id)["snapshot"] == before["snapshot"]
    assert before["nodes"]["compose"]["output"] == "甲版正文"
    api.call("DELETE", f"/{saved['id']}", status=204)
    assert api.call("GET") == []
    assert api.run(run_id)["snapshot"]["name"] == "潮声工作流"

def test_cannot_start_invalid_workflow_and_cannot_use_an_unscoped_route(workflows):
    api, _ = workflows
    assert api.client.get("/api/workflows").status_code == 422
    graph = api.create(definition(node("draft", "prompt", template="{{inputs.undeclared}}")))
    response = api.request("POST", f"/{graph['id']}/runs", {"inputs": {}})
    assert response.status_code == 422, response.text
    assert any(error["node_id"] == "draft" and error["code"] == "variable_input"
               for error in response.json()["errors"])
    assert api.call("GET", "/runs") == []


def test_update_cannot_target_a_resource_in_another_project(workflows):
    api, book = workflows
    other = Book(book.client, book.root.with_name("other"))
    character = other.create("characters", "character")
    assert_invalid(api, definition(node("write", "prompt", template="候选设定"),
                                   node("save", "output", mode="update", target=ref("characters", character))),
                   "output_target", node_id="save")


@pytest.mark.parametrize("resources", [
    {"id": "outline", "name": "总纲", "selector": "total_outline"},
    [{"id": "outline", "name": "总纲", "selector": "total_outline"}] * 2,
    [{"id": "__reserved", "name": "总纲", "selector": "total_outline"}],
    [{"id": "outline", "selector": "total_outline"}],
    [{"id": "outline", "name": "总纲", "selector": "unknown"}],
])
def test_start_validates_ordered_resource_config(workflows, resources):
    api, _ = workflows
    graph = definition()
    graph["nodes"][0]["config"]["resources"] = resources
    assert_invalid(api, graph, "config", node_id="start")


@pytest.mark.parametrize(("opt_in", "chapter_input"), [
    (True, None),
    (True, input_field("target", "chapter")),
    (True, input_field("chapter", "resource")),
    (True, input_field("chapter", "chapter", multiple=True)),
    (True, input_field("chapter", "chapter", required=False)),
    (None, input_field("chapter", "chapter")),
    (False, input_field("chapter", "chapter")),
    (1, input_field("chapter", "chapter")),
], ids=["undeclared", "other-id", "wrong-type", "multiple", "optional", "legacy", "disabled", "not-boolean"])
def test_start_rejects_omitted_targets_without_automatic_chapter_scope(workflows, opt_in, chapter_input):
    api, _ = workflows
    graph = definition(inputs=[] if chapter_input is None else [chapter_input])
    config = graph["nodes"][0]["config"]
    if opt_in is not None:
        config["refresh_resources"] = opt_in
    config["resources"] = [
        dict(id="body", name="读取正文", selector="chapter"),
        dict(id="outline", name="读取分卷大纲", selector="volume_outline"),
    ]
    report = api.call("POST", "/validate", graph)
    assert not report["valid"]
    assert {item["message"] for item in report["errors"] if item["code"] == "config"} == {
        "资源读取「读取正文」：此资源选择方式需要目标章节。",
        "资源读取「读取分卷大纲」：此资源选择方式需要目标分卷或章节。",
    }
    saved = api.create(graph)
    assert api.call("POST", f"/{saved['id']}/runs", {"inputs": {}}, status=422)["errors"] == report["errors"]


def test_automatic_chapter_scope_does_not_fill_other_selectors(workflows):
    api, _ = workflows
    graph = definition(inputs=[input_field("chapter", "chapter")])
    graph["nodes"][0]["config"].update(refresh_resources=True, resources=[
        dict(id="manual", name="指定文档", selector="selected"),
        dict(id="neighbors", name="相邻细纲", selector="adjacent_outlines"),
        dict(id="prior", name="前一卷", selector="previous_volume"),
    ])
    report = api.call("POST", "/validate", graph)
    assert not report["valid"]
    assert {item["message"] for item in report["errors"] if item["code"] == "config"} == {
        "资源读取「指定文档」：读取指定资源时需要资源引用。",
        "资源读取「相邻细纲」：此资源选择方式需要目标章节。",
        "资源读取「前一卷」：此资源选择方式需要目标分卷或章节。",
    }


@pytest.mark.parametrize("path", ["missing.content", "outline.body", "outline.content.0", "outline.resources.title"])
def test_start_rejects_unknown_resource_output_paths(workflows, path):
    api, _ = workflows
    graph = definition(node("show", "prompt", template=f"{{{{nodes.start.output.resources.{path}}}}}"))
    graph["nodes"][0]["config"]["resources"] = [{"id": "outline", "name": "总纲", "selector": "total_outline"}]
    assert_invalid(api, graph, "variable_field", node_id="show")


def test_start_checks_resource_values_and_ignores_markup_in_display_names(workflows):
    api, book = workflows
    other = Book(book.client, book.root.with_name("foreign"))
    character = other.create("characters", "character")
    graph = definition()
    entry = {"id": "outline", "name": "显示名称 {{inputs.not_an_expression}}", "selector": "total_outline"}
    graph["nodes"][0]["config"]["resources"] = [entry]
    assert api.call("POST", "/validate", graph)["valid"]
    entry.update(selector="selected", reference=ref("characters", character))
    assert_invalid(api, graph, "resource_config", node_id="start")
    entry["reference"] = "{{inputs.missing}}"
    assert_invalid(api, graph, "variable_input", node_id="start")
    entry["reference"] = "{{nodes.start.output.resources.outline.resources.0}}"
    assert_invalid(api, graph, "variable_node", node_id="start")


def test_start_only_reserves_resources_input_when_configured(workflows):
    api, _ = workflows
    graph = definition(node("show", "prompt", template="{{nodes.start.output.resources}}"),
                       inputs=[input_field("resources")])
    saved = api.create(graph)
    run = api.wait(api.start(saved, resources="作者输入"), "completed")
    assert run["nodes"]["show"]["output"] == "作者输入"
    graph["nodes"][0]["config"]["resources"] = []
    assert_invalid(api, graph, "start_resource_input", node_id="start")
    empty = definition(outputs={"bundle": "{{nodes.start.output.resources}}"})
    empty["nodes"][0]["config"]["resources"] = []
    assert api.wait(api.start(api.create(empty)), "completed")["result"]["outputs"] == {"bundle": {}}
