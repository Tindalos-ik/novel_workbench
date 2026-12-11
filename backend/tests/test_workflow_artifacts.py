import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import Book
from workflow_fixtures import WorkflowAPI, definition, node, ref, scripted_app


@pytest.fixture
def workbench(tmp_path):
    app, provider = scripted_app(tmp_path / "state")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        book = Book(client, tmp_path / "novel")
        api = WorkflowAPI(client, book.project["id"])
        api.agent("PUT", "/preferences?scope=project", {"defaultProvider": provider.id})
        yield api, book, provider, app


def artifact(api, run_id, *, status="draft"):
    [entry] = [item for item in api.call("GET", f"/artifacts?execution_id={run_id}") if item["status"] == status]
    return entry


def apply_path(entry):
    return f"/artifacts/{entry['id']}/apply"


def test_update_is_not_applied_by_running_editing_or_unconfirmed_apply(workbench):
    api, book, _, _ = workbench
    volume = book.create("volumes", "volume", "卷一")
    chapter = book.create("chapters", "chapter", "原稿", parent_id=volume["id"], body="正式旧正文。\n")
    graph = api.create(definition(node("draft", "prompt", template="候选正文。\n"),
                                  node("save", "output", mode="update", target=ref("chapters", chapter))))
    run_id = api.start(graph)
    api.wait(run_id, "completed")
    candidate = artifact(api, run_id)
    assert candidate["content"] == "候选正文。\n"
    assert candidate["resources"] == [ref("chapters", chapter)]
    assert book.get("chapters", chapter) == chapter
    path = f"/artifacts/{candidate['id']}"
    revised = api.call("PATCH", path, {"content": "作者选择的正文。\n", "updated_at": candidate["updated_at"]})
    assert revised["status"] == "draft"
    assert api.request("PATCH", path, {"content": "过时的编辑", "updated_at": candidate["updated_at"]}).status_code == 409
    assert api.request("POST", apply_path(candidate), {}).status_code == 422
    assert book.get("chapters", chapter) == chapter

    applied = api.call("POST", apply_path(candidate), {"confirmed": True, "updated_at": revised["updated_at"]})
    assert applied["status"] == "applied"
    saved = book.get("chapters", chapter)
    assert saved["body"] == revised["content"]
    assert saved["version"] != chapter["version"]
    assert api.call("POST", apply_path(candidate), {"confirmed": True}) == applied
    assert book.get("chapters", chapter) == saved
    assert api.request("PATCH", path, {"content": "已应用后不准覆盖"}).status_code == 409


def test_external_edit_conflicts_with_pending_formal_update(workbench):
    api, book, _, _ = workbench
    volume = book.create("volumes", "volume")
    chapter = book.create("chapters", "chapter", parent_id=volume["id"], body="审阅时的正式正文。\n")
    graph = api.create(definition(node("compose", "prompt", template="候选覆盖稿。\n"),
                                  node("save", "output", mode="update", target=ref("chapters", chapter))))
    run_id = api.start(graph)
    api.wait(run_id, "completed")
    candidate = artifact(api, run_id)
    assert book.get("chapters", chapter) == chapter
    path = book.root / "chapters" / volume["id"] / f"{chapter['id']}.md"
    external = path.read_bytes().replace(chapter["body"].encode(), "另一位作者刚改的正式正文。\n".encode())
    path.write_bytes(external)
    changed = book.get("chapters", chapter)
    assert changed["version"] != chapter["version"]
    assert changed["body"] == "另一位作者刚改的正式正文。\n"
    response = api.request("POST", apply_path(candidate), {"confirmed": True})
    assert response.status_code == 409, response.text
    assert "已修改" in response.json()["detail"]
    assert path.read_bytes() == external
    assert book.get("chapters", chapter) == changed
    assert api.call("GET", f"/artifacts/{candidate['id']}")["status"] != "applied"


def test_create_is_only_explicit_and_repeated_apply_does_not_duplicate_resource(workbench):
    api, book, _, _ = workbench
    graph = api.create(definition(node("draft", "prompt", template="一位能听见潮水的守夜人。\n"),
                                  node("save", "output", name="角色候选", mode="create",
                                       resource={"collection": "characters", "kind": "character", "title": "阿潮"})))
    run_id = api.start(graph)
    api.wait(run_id, "completed")
    candidate = artifact(api, run_id)
    assert book.get("characters") == []
    assert api.request("POST", apply_path(candidate), {}).status_code == 422
    assert book.get("characters") == []
    applied = api.call("POST", apply_path(candidate), {"confirmed": True})
    [character] = book.get("characters")
    assert character["title"] == "阿潮" and character["body"] == candidate["content"]
    assert applied["status"] == "applied"
    assert api.call("POST", apply_path(candidate), {"confirmed": True}) == applied
    assert book.get("characters") == [character]


def test_return_to_agent_replaces_stale_artifacts_and_preserves_attempts(workbench):
    api, book, provider, _ = workbench
    volume = book.create("volumes", "volume")
    chapter = book.create("chapters", "chapter", parent_id=volume["id"], body="正式旧正文。\n")
    graph = api.create(definition(node("writer", "agent", provider="omp", prompt="章正文起稿"),
                                  node("save", "output", mode="update", target=ref("chapters", chapter)),
                                  node("author", "review", revision_node="writer", max_revisions=1)))
    run_id = api.start(graph)
    first = api.wait(run_id, "waiting_review")
    old = artifact(api, run_id)
    first_review = first["nodes"]["author"]["attempts"][0]
    feedback = "不要透露失踪者来自哪一卷。"
    response = api.control(run_id, "review", node_id="author", attempt_id=first_review["id"],
                           decision="revise", feedback=feedback)
    assert response.status_code == 200, response.text
    # The next review must be a different attempt, not the previous waiting snapshot.
    new_review = api.wait(run_id, "waiting_review")
    [previous, current] = new_review["nodes"]["author"]["attempts"]
    assert previous["id"] == first_review["id"] and previous["review"]["content"] == old["content"]
    assert previous["reviewer_feedback"] == feedback and current["id"] != previous["id"]
    initial, revised = new_review["nodes"]["writer"]["attempts"]
    assert initial["id"] != revised["id"] and initial["output"] != revised["output"]
    assert initial["output"] == old["content"]
    assert len(provider.turns) == 2 and feedback in provider.turns[1]["text"]
    assert api.call("GET", f"/artifacts/{old['id']}")["status"] == "outdated"
    current_artifact = artifact(api, run_id)
    assert current_artifact["id"] != old["id"] and current_artifact["content"] == revised["output"]
    assert api.request("POST", apply_path(old), {"confirmed": True}).status_code == 409
    assert book.get("chapters", chapter) == chapter
    assert api.control(run_id, "review", node_id="author", attempt_id=previous["id"], decision="approve").status_code == 409
    assert api.control(run_id, "review", node_id="author", attempt_id=current["id"],
                       decision="revise", feedback="二次退回").status_code == 409
    approved = api.control(run_id, "review", node_id="author", attempt_id=current["id"], decision="approve")
    assert approved.status_code == 200, approved.text
    complete = api.wait(run_id, "completed")
    assert complete["result"]["artifacts"] == [current_artifact["id"]]
    assert book.get("chapters", chapter) == chapter


def test_registry_and_eight_editable_novel_workflow_templates(workbench):
    api, book, _, _ = workbench
    registry = {entry["type"]: entry for entry in api.call("GET", "/registry")}
    assert {"start", "prompt", "agent", "condition", "review", "output", "end"} == registry.keys()
    assert {port["id"] for port in registry["condition"]["outputs"]} == {"true", "false"}
    templates = api.call("GET", "/templates")
    assert len({entry["id"] for entry in templates}) == len(templates)
    for label in ("章节创作", "章节细纲", "分卷大纲", "世界观", "人物设计", "一致性审查", "伏笔分析", "正文润色"):
        assert sum(label in entry["name"] for entry in templates) == 1, (label, [entry["name"] for entry in templates])
    for template in templates:
        assert template["project_id"] == book.project["id"]
        report = api.call("POST", "/validate", template)
        assert report["valid"], (template["name"], report)
        assert {"start", "end", "review"} <= {node["type"] for node in template["nodes"]}
        [start] = [item for item in template["nodes"] if item["type"] == "start"]
        assert not any(item["type"] == "resource" for item in template["nodes"]), template["name"]
        reads = start["config"]["resources"]
        assert reads and len({entry["id"] for entry in reads}) == len(reads)
        assert all(entry["name"] and entry["selector"] for entry in reads)
    source = next(entry for entry in templates if "正文润色" in entry["name"])
    copy = api.create({**source, "name": "作者的润色流程"})
    assert copy["id"] != source["id"]
    assert copy["nodes"] == source["nodes"] and copy["edges"] == source["edges"]
    assert [entry["name"] for entry in api.call("GET")] == ["作者的润色流程"]
    assert next(entry for entry in api.call("GET", "/templates") if entry["id"] == source["id"])["name"] == source["name"]


def test_scoped_workflow_defaults_are_pinned_even_when_unavailable(client, book, tmp_path, monkeypatch):
    registry = client.app.state.agents.registry
    monkeypatch.setattr(registry, "resolve", lambda provider: Path(sys.executable) if provider == "omp" else None)
    api = WorkflowAPI(client, book.project["id"])
    other = WorkflowAPI(client, Book(client, tmp_path / "另一部小说").project["id"])

    def assert_defaults(context, expected):
        [descriptor] = [item for item in context.call("GET", "/registry") if item["type"] == "agent"]
        [field] = [item for item in descriptor["fields"] if item["id"] == "provider"]
        assert field["default"] == expected
        presets = context.call("GET", "/templates")
        assert len(presets) == 8
        for preset in presets:
            assert {step["config"]["provider"] for step in preset["nodes"] if step["type"] == "agent"} == {expected}
        return next(item for item in presets if item["id"] == "prose-polishing")

    copied_template = api.create(assert_defaults(api, "agy"))
    existing = api.create(definition(node("writer", "agent", provider="omp", prompt="保留作者选择")))
    api.agent("PUT", "/preferences?scope=global", {"defaultProvider": "omp"})
    assert_defaults(api, "omp")
    api.agent("PUT", "/preferences?scope=project", {"defaultProvider": "codex"})
    assert_defaults(api, "codex")
    assert_defaults(other, "omp")
    copied_existing = api.create({**existing, "name": "复制已有工作流"})
    assert copied_existing["nodes"] == existing["nodes"]
    assert api.call("GET", f"/{existing['id']}") == existing
    assert api.call("GET", f"/{copied_template['id']}") == copied_template
    errors = api.call("POST", "/validate", copied_template)["errors"]
    assert [(item["code"], item["node_id"]) for item in errors] == [("agent_config", "polish")]
    assert "agy" in errors[0]["message"] and "请选择" in errors[0]["message"]
    assert api.call("POST", f"/{copied_template['id']}/runs", {"inputs": {}}, status=422)["errors"] == errors
    assert api.call("GET", "/runs") == []
    api.agent("PUT", "/preferences?scope=project", {"defaultProvider": None})
    assert_defaults(api, "omp")
    api.agent("PUT", "/preferences?scope=global", {"defaultProvider": None})
    assert_defaults(api, "agy")


@pytest.mark.parametrize("update", (False, True), ids=("create", "update"))
def test_character_template_applies_edited_body_and_metadata_not_model_original(workbench, update):
    api, book, _, _ = workbench
    template = next(item for item in api.call("GET", "/templates") if item["name"] == "人物设计")
    graph = api.create(template)
    original = book.create("characters", "character", "雁汀", body="旧人物卡片。\n") if update else None
    existing = [original] if original else []
    inputs = {"target": ref("characters", original)} if original else {}
    run_id = api.start(graph, name="雁汀", role="向导", requirements="熟悉水路", **inputs)
    waiting = api.wait(run_id, "waiting_review")
    if original:
        assert waiting["nodes"]["review"]["review"]["reference"] == original["body"]
    assert book.get("characters") == existing
    accepted = api.control(run_id, "review", decision="approve")
    assert accepted.status_code == 200, accepted.text
    done = api.wait(run_id, "completed")
    candidate = artifact(api, run_id)
    assert candidate["resources"] == ([ref("characters", original)] if original else [])
    assert candidate["content"]["meta"]["aliases"] == ["初稿别称"]
    assert done["result"]["output"] == {"content": candidate["content"]}
    assert done["result"]["outputs"] == done["result"]["output"]
    assert book.get("characters") == existing

    edited = {"body": "作者修订后的新版正文。\n", "meta": {"aliases": ["渡口的守夜人"], "summary": "作者摘要"}}
    api.call("PATCH", f"/artifacts/{candidate['id']}", {"content": edited, "updated_at": candidate["updated_at"]})
    assert api.request("POST", apply_path(candidate), {}).status_code == 422
    assert book.get("characters") == existing
    api.call("POST", apply_path(candidate), {"confirmed": True})
    [character] = book.get("characters")
    if original:
        assert character["id"] == original["id"]
    assert character["title"] == "雁汀" and character["kind"] == "character"
    assert character["body"] == edited["body"]
    assert {key: character["meta"][key] for key in edited["meta"]} == edited["meta"]


def test_copied_polishing_template_uses_corpus_and_keeps_edited_draft_separate(workbench):
    api, book, provider, _ = workbench
    volume = book.create("volumes", "volume", "潮汐卷")
    original = "雁汀在第三次钟响前停船。\n"
    chapter = book.create("chapters", "chapter", "入港", parent_id=volume["id"], body=original)
    corpus = book.create("corpus", "corpus", "节奏语料", body="风擦过栈桥，灯随后亮起。\n")
    preserve = "保留第三次钟响这个时间点。"
    requirement = "减少形容词，保留短停顿。"
    template = next(item for item in api.call("GET", "/templates") if item["name"] == "正文润色")
    copy = api.create({**template, "name": "入港·作者润色"})
    assert copy["id"] != template["id"]
    run_id = api.start(copy, chapter=ref("chapters", chapter), corpus=[ref("corpus", corpus)],
                       requirements=requirement, preserve=preserve)
    waiting = api.wait(run_id, "waiting_review")
    [turn] = provider.turns
    for expected in (original.strip(), corpus["body"].strip(), requirement, preserve):
        assert expected in turn["text"]
    [(node_id, review)] = [(id_, state["review"]) for id_, state in waiting["nodes"].items() if state["review"] is not None]
    assert original.strip() in review["reference"]
    assert "稳定草稿" in review["content"]
    assert api.call("GET", f"/artifacts?execution_id={run_id}") == []
    assert book.get("chapters", chapter) == chapter

    edited = "第三次钟响前，雁汀停船。\n"
    response = api.control(run_id, "review", node_id=node_id, attempt_id=review["attempt_id"],
                           decision="edit", content=edited)
    assert response.status_code == 200, response.text
    done = api.wait(run_id, "completed")
    candidate = artifact(api, run_id)
    assert candidate["effect"]["mode"] == "draft" and candidate["content"] == edited
    assert done["result"]["output"] == {"content": edited}
    assert book.get("chapters", chapter) == chapter
    applied = api.call("POST", apply_path(candidate), {"confirmed": True})
    draft = book.root / applied["application"]["path"]
    assert draft.read_text(encoding="utf-8") == edited
    assert book.get("chapters", chapter) == chapter


def test_create_receipt_survives_lost_confirmation_after_durable_write(workbench, monkeypatch):
    api, book, _, app = workbench
    graph = api.create(definition(node("draft", "prompt", template="失联前已写入。"),
                                  node("save", "output", name="只创建一次", mode="create",
                                       resource={"collection": "characters", "kind": "character"})))
    run_id = api.start(graph)
    api.wait(run_id, "completed")
    candidate = artifact(api, run_id)
    services = app.state.workflows.services
    apply = services.apply_effect

    def lose_receipt_after_write(*args):
        apply(*args)
        raise OSError("模拟写入之后、成功回执之前发生故障")

    with monkeypatch.context() as patch:
        patch.setattr(services, "apply_effect", lose_receipt_after_write)
        response = api.request("POST", apply_path(candidate), {"confirmed": True})
    assert response.status_code == 500, response.text
    assert api.call("GET", f"/artifacts/{candidate['id']}")["status"] == "apply_uncertain"
    [written] = book.get("characters")
    retried = api.call("POST", apply_path(candidate), {"confirmed": True})
    assert retried["status"] == "applied"
    assert book.get("characters") == [written]
