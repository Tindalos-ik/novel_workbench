import json
import time

import pytest
from fastapi.testclient import TestClient
from httpx2 import Client

from conftest import Book
from workflow_fixtures import (
    WorkflowAPI, definition, edge, input_field, node, ref, running_server, scripted_app,
)


@pytest.fixture
def workbench(tmp_path):
    app, provider = scripted_app(tmp_path / "state")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        book = Book(client, tmp_path / "novel")
        yield WorkflowAPI(client, book.project["id"]), book, provider


def accept(response):
    assert response.status_code in (200, 202, 204), response.text


def attempts(run, node_id):
    return run["nodes"][node_id]["attempts"]


def artifact_for(api, run_id, node_id, *, status="draft"):
    artifacts = api.call("GET", "/artifacts")
    [artifact] = [row for row in artifacts if row["execution_id"] == run_id and row["node_id"] == node_id
                  and row["status"] == status]
    return artifact


@pytest.mark.parametrize("enabled", [True, False])
def test_branch_join_uses_the_live_edge_and_waits_for_the_other_dependency(workbench, enabled):
    api, _, _ = workbench
    yes = node("yes", "prompt", template="入城")
    no = node("no", "prompt", template="离城")
    join = node("join", "prompt", template="{{variables.route}} / {{variables.notes}}")
    join["inputs"] = [{"id": "route", "type": "string", "required": True},
                      {"id": "notes", "type": "string", "required": True}]
    graph = definition(
        node("choose", "condition", conditions=[{"left": "{{inputs.enabled}}", "op": "true"}]),
        yes, no, join, node("notes", "prompt", template="潮水预报"),
        inputs=[input_field("enabled", "boolean")],
        edges=[edge("start", "choose"), edge("choose", "yes", "true"), edge("choose", "no", "false", branch="false"),
               edge("yes", "join", target_port="route"), edge("no", "join", target_port="route"),
               edge("start", "notes"), edge("notes", "join", target_port="notes"), edge("join", "end")],
    )
    run_id = api.start(api.create(graph), enabled=enabled)
    run = api.wait(run_id, "completed")
    selected, skipped = ("yes", "no") if enabled else ("no", "yes")
    assert run["nodes"][selected]["status"] == "completed"
    assert run["nodes"][skipped]["status"] == "skipped"
    assert attempts(run, skipped) == []
    assert len(attempts(run, "join")) == 1
    assert run["nodes"]["join"]["output"] == ("入城" if enabled else "离城") + " / 潮水预报"
    assert run["nodes"]["end"]["output"] == run["nodes"]["join"]["output"]
    events = api.call("GET", f"/runs/{run_id}/events")
    seq = [event["seq"] for event in events]
    assert len(seq) > 2 and seq == sorted(set(seq))
    assert api.call("GET", f"/runs/{run_id}/events?after={seq[-2]}") == events[-1:]


@pytest.mark.parametrize("shared", [False, True], ids=["independent", "shared"])
def test_agent_sessions_follow_run_policy_and_are_visible_in_v2_history(workbench, shared):
    api, _, provider = workbench
    session = {"session": "shared", "session_key": "same-story"} if shared else {}
    graph = api.create(definition(node("writer", "agent", provider="omp", prompt="一：构思", **session),
                                  node("author", "review"),
                                  node("editor", "agent", provider="omp", prompt="二：检查 {{nodes.author.output}}", **session)))
    completed = []
    for _ in range(2):
        run_id = api.start(graph)
        reviewing = api.wait(run_id, "waiting_review")
        assert attempts(reviewing, "editor") == []
        written = provider.turns[-1]["native_id"]
        assert provider.connections[-2:] == [("open", written), ("close", written)]
        assert all(not entry["connected"] for entry in api.agent("GET", "/sessions"))
        accept(api.control(run_id, "review", node_id="author", decision="approve"))
        completed.append(api.wait(run_id, "completed"))
    assert len(provider.turns) == 4
    a, b, c, d = [turn["native_id"] for turn in provider.turns]
    assert (a == b) is shared and (c == d) is shared
    assert {a, b}.isdisjoint({c, d})
    assert provider.connections == [(operation, native) for native in (a, b, c, d) for operation in ("open", "close")]
    assert completed[0]["nodes"]["writer"]["output"] in provider.turns[1]["text"]

    sessions = api.agent("GET", "/sessions")
    assert len(sessions) == (2 if shared else 4)
    assert {entry["source"] for entry in sessions} == {"workflow"}
    assert all(not entry["connected"] for entry in sessions)
    history = [api.agent("GET", f"/sessions/{entry['id']}/history?latest=true") for entry in sessions]
    messages = [event for snapshot in history for event in snapshot["events"] if event["kind"] == "message.user"]
    assert len(messages) == 4
    assert {event["taskId"] for event in messages} == {
        event["taskId"] for snapshot in history for event in snapshot["events"] if event["kind"] == "task.finished"
    }
    api.agent("POST", f"/sessions/{sessions[0]['id']}/messages", {"text": "手工污染共享上下文"}, status=409)
    assert len(provider.turns) == 4


def test_long_workflow_prompt_reaches_driver_unchanged_and_history_is_a_redacted_preview(workbench):
    api, _, provider = workbench
    partial = " password: synthetic"
    lead = "潮" * (24_000 - len(partial))
    prompt = lead + partial + "_PASSWORD\n上游正文结束。"
    graph = api.create(definition(
        node("source", "prompt", template="{{inputs.draft}}"),
        node("writer", "agent", provider="omp", prompt="{{nodes.source.output}}"),
        inputs=[input_field("draft", "long_text")],
    ))

    completed = api.wait(api.start(graph, draft=prompt), "completed")
    [turn] = provider.turns
    assert turn["text"] == prompt
    [attempt] = attempts(completed, "writer")
    history = api.agent("GET", f"/sessions/{attempt['session_id']}/history?latest=true")["events"]
    [record] = [event["data"]["text"] for event in history if event["kind"] == "message.user"]
    assert record == attempt["metadata"]["prompt"] == lead + " \n\n[提示词预览已截断]"


def test_workflow_agent_sends_large_reference_bodies_in_order_without_chat_limits(workbench):
    api, book, provider = workbench
    sizes = [100 * 1024] * 3 + [128 * 1024 + 1] + [32] * 9
    documents = [book.create("corpus", "corpus", f"资料 {i}", body=chr(65 + i) * size)
                 for i, size in enumerate(sizes)]
    refs = [ref("corpus", doc) for doc in documents]
    graph = api.create(definition(node("writer", "agent", provider="omp", prompt="整合资料。", references=refs)))

    completed = api.wait(api.start(graph), "completed")
    [turn] = provider.turns
    assert turn["text"] == "\n\n".join([
        "整合资料。",
        *(f'用户选取的小说资料：{doc["title"]} (corpus/{doc["id"]}.md)\n{doc["body"]}' for doc in documents),
    ])
    [attempt] = attempts(completed, "writer")
    assert [item["id"] for item in attempt["metadata"]["references"]] == [doc["id"] for doc in documents]
    assert attempt["metadata"]["prompt"] == "整合资料。"

    chat = api.agent("POST", "/sessions", {"provider": "omp"}, status=201)
    path = f"/sessions/{chat['id']}/messages"
    for rejected, status in ((refs, 422), (refs[3:4], 413), (refs[:3], 413)):
        api.agent("POST", path, {"text": "整合资料。", "resourceRefs": rejected}, status=status)
    assert provider.turns == [turn]


@pytest.mark.parametrize(("field", "bad", "reason"), [
    ("collection", "invented", "不是有效的小说资源集合"),
    ("id", "not-an-id", "必须是 32 位"),
])
def test_workflow_agent_reference_errors_identify_static_and_rendered_values(workbench, field, bad, reason):
    api, _, provider = workbench
    reference = {"collection": "corpus", "id": "0" * 32}

    def graph(value):
        return definition(node("writer", "agent", provider="omp", prompt="整合资料。",
                               references={**reference, field: value}), inputs=[input_field("bad")])

    expected = f"references[0].{field} = {bad!r}：{reason}"
    [issue] = api.call("POST", "/validate", graph(bad))["errors"]
    assert issue["node_id"] == "writer" and expected in issue["message"]

    failed = api.wait(api.start(api.create(graph("{{inputs.bad}}")), bad=bad), "failed")
    assert expected in failed["nodes"]["writer"]["error"] and provider.turns == []


def test_workflow_agent_duplicate_reference_reports_index_and_value(workbench):
    api, book, provider = workbench
    doc = book.create("corpus", "corpus", "资料", body="正文。")
    reference = ref("corpus", doc)
    graph = api.create(definition(node("writer", "agent", provider="omp", prompt="整合资料。",
                                       references=[reference, reference])))

    failed = api.wait(api.start(graph), "failed")
    assert f"references[1] = corpus/{doc['id']}：同一条小说资料不能重复引用" in failed["nodes"]["writer"]["error"]
    assert provider.turns == []


def test_incompatible_shared_session_configuration_is_flagged_before_any_native_turn(workbench):
    api, _, provider = workbench
    shared = {"provider": "omp", "session": "shared", "session_key": "same-story"}
    graph = definition(node("writer", "agent", prompt="写提纲", model="model-a", **shared),
                       node("editor", "agent", prompt="改写提纲", model="model-b", **shared))
    report = api.call("POST", "/validate", graph)
    assert not report["valid"]
    assert {issue["node_id"] for issue in report["errors"] if issue["code"] == "agent_config"} == {"writer", "editor"}
    saved = api.create(graph)
    assert api.request("POST", f"/{saved['id']}/runs", {"inputs": {}}).status_code == 422
    assert provider.turns == []


def test_native_permission_is_v2_approval_not_workflow_review(workbench):
    api, _, provider = workbench
    graph = api.create(definition(node("writer", "agent", provider="omp", prompt="[approval] 写草稿"),
                                  node("author", "review")))
    run_id = api.start(graph)
    pending = api.wait(run_id, "waiting_approval")
    assert pending["nodes"]["writer"]["status"] == "waiting_approval"
    assert pending["nodes"]["author"]["review"] is None
    [session] = api.agent("GET", "/sessions")
    sid = session["id"]
    history = api.agent("GET", f"/sessions/{sid}/history?latest=true")
    [approval] = history["pendingApprovals"]
    endpoint = f"/sessions/{sid}/approvals/{approval['requestId']}"
    assert api.control(run_id, "review", node_id="author", decision="approve").status_code == 409
    api.agent("POST", endpoint, {"optionId": "approve"}, status=422)
    assert provider.decisions == []
    api.agent("POST", endpoint, {"optionId": "native-yes"}, status=204)
    reviewing = api.wait(run_id, "waiting_review")
    assert reviewing["nodes"]["author"]["review"]["content"] == reviewing["nodes"]["writer"]["output"]
    assert provider.decisions == [("approval-1", "native-yes")]
    assert api.agent("GET", f"/sessions/{sid}/history?latest=true")["pendingApprovals"] == []
    accept(api.control(run_id, "review", node_id="author", decision="approve"))
    api.wait(run_id, "completed")
    workflow_events = api.call("GET", f"/runs/{run_id}/events")
    approval_events = [event["data"] for event in workflow_events if event["kind"] == "agent.event"
                       and event["data"]["kind"] in ("approval.request", "approval.resolved")]
    assert [event["kind"] for event in approval_events] == ["approval.request", "approval.resolved"]
    assert {event["data"]["requestId"] for event in approval_events} == {approval["requestId"]}


def test_pause_does_not_interrupt_current_native_turn_and_does_hold_next_node(workbench):
    api, _, provider = workbench
    graph = api.create(definition(node("writer", "agent", provider="omp", prompt="[approval] 等我确认"),
                                  node("save", "output")))
    run_id = api.start(graph)
    api.wait(run_id, "waiting_approval")
    accept(api.control(run_id, "pause"))
    [session] = api.agent("GET", "/sessions")
    [approval] = api.agent("GET", f"/sessions/{session['id']}/history?latest=true")["pendingApprovals"]
    api.agent("POST", f"/sessions/{session['id']}/approvals/{approval['requestId']}",
              {"optionId": "native-yes"}, status=204)
    paused = api.wait(run_id, "paused")
    assert paused["nodes"]["writer"]["status"] == "completed"
    assert attempts(paused, "save") == []
    assert api.call("GET", "/artifacts") == []
    accept(api.control(run_id, "resume"))
    finished = api.wait(run_id, "completed")
    assert finished["nodes"]["writer"] == paused["nodes"]["writer"]
    assert len(provider.turns) == 1
    assert artifact_for(api, run_id, "save")["content"] == finished["nodes"]["writer"]["output"]


def test_bad_structured_output_does_not_auto_retry_agent_or_produce_artifact(workbench):
    api, _, provider = workbench
    analysis = node("analysis", "agent", provider="omp", prompt="[json-retry]", format="json", schema={"passed": "boolean"})
    analysis["strategy"] = {"max_retries": 2}
    graph = api.create(definition(analysis, node("save", "output")))
    run_id = api.start(graph)
    run = api.wait(run_id, "failed")
    assert run["nodes"]["analysis"]["status"] == "failed"
    assert "passed" in str(run["nodes"]["analysis"]["error"])
    assert attempts(run, "save") == [] and len(provider.turns) == 1
    assert api.call("GET", "/artifacts") == []
    [old] = attempts(run, "analysis")
    assert api.control(run_id, "retry", node_id="analysis", attempt_id=old["id"]).status_code == 409
    accept(api.control(run_id, "retry", node_id="analysis", attempt_id=old["id"], confirm_side_effects=True))
    retried = api.wait(run_id, "completed")
    assert attempts(retried, "analysis")[0] == old
    assert len(attempts(retried, "analysis")) == 2 and len(provider.turns) == 2
    assert artifact_for(api, run_id, "save")["content"] == {"passed": False, "count": 0}


def test_waiting_review_survives_app_restart_and_edited_draft_flows_to_output(tmp_path):
    state = tmp_path / "state"
    app, provider = scripted_app(state)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        book = Book(client, tmp_path / "novel")
        project_id = book.project["id"]
        api = WorkflowAPI(client, project_id)
        graph = api.create(definition(node("writer", "agent", provider="omp", prompt="写潮声"),
                                      node("author", "review"), node("save", "output", name="潮声续稿")))
        run_id = api.start(graph)
        wait = api.wait(run_id, "waiting_review")
        assert len(provider.turns) == 1
        assert attempts(wait, "save") == []
    restarted, after = scripted_app(state)
    with TestClient(restarted, base_url="http://127.0.0.1") as client:
        api = WorkflowAPI(client, project_id)
        resumed = api.wait(run_id, "waiting_review")
        assert resumed["nodes"]["author"]["review"] == wait["nodes"]["author"]["review"]
        assert resumed["nodes"]["writer"] == wait["nodes"]["writer"]
        final = "## 作者修订\n\n潮汐正在退去。"
        accept(api.control(run_id, "review", node_id="author", decision="edit", content=final))
        done = api.wait(run_id, "completed")
        assert done["nodes"]["author"]["output"] == final
        assert artifact_for(api, run_id, "save")["content"] == final
        assert after.turns == []


def test_hard_restart_marks_agent_interrupted_without_replaying_side_effecting_attempt(tmp_path):
    state, audit = tmp_path / "state", tmp_path / "turns.jsonl"
    with running_server(state, audit) as url, Client(base_url=url, timeout=5, trust_env=False) as client:
        book = Book(client, tmp_path / "novel")
        project_id = book.project["id"]
        api = WorkflowAPI(client, project_id)
        graph = api.create(definition(node("before", "prompt", template="已完成的前置结果"),
                                      node("writer", "agent", provider="omp", prompt="[hold] 原生任务进行中"),
                                      node("later", "output")))
        run_id = api.start(graph)
        deadline = time.monotonic() + 5
        while not (audit.exists() and audit.stat().st_size):
            assert time.monotonic() < deadline, api.run(run_id)
            time.sleep(0.02)
        live = api.run(run_id)
        assert live["nodes"]["writer"]["status"] == "running"
        assert live["nodes"]["before"]["output"] == "已完成的前置结果"

    with running_server(state, audit) as url, Client(base_url=url, timeout=5, trust_env=False) as client:
        api = WorkflowAPI(client, project_id)
        interrupted = api.wait(run_id, "interrupted")
        assert interrupted["nodes"]["writer"]["status"] == "interrupted"
        assert attempts(interrupted, "writer")[0]["status"] == "interrupted"
        assert len(attempts(interrupted, "writer")) == 1
        assert api.control(run_id, "retry", node_id="writer").status_code == 409
        assert interrupted["nodes"]["before"] == live["nodes"]["before"]
        assert attempts(interrupted, "later") == []
        assert api.call("GET", "/artifacts") == []
        # A different run proves the recovered service is executing work, not just exposing stored history.
        barrier = api.create(definition(node("check", "agent", provider="omp", prompt="恢复后的独立请求")))
        api.wait(api.start(barrier), "completed")
        assert [json.loads(line)["text"] for line in audit.read_text(encoding="utf-8").splitlines()] == [
            "[hold] 原生任务进行中", "恢复后的独立请求",
        ]
        assert api.run(run_id)["status"] == "interrupted"


def chapter_preset(api, book):
    api.agent("PUT", "/preferences?scope=project", {"defaultProvider": "omp"})
    template = next(item for item in api.call("GET", "/templates") if item["id"] == "chapter-writing")
    volume = book.create("volumes", "volume", "潮汐卷")
    chapter = book.create("chapters", "chapter", "入港", parent_id=volume["id"], body="档案正文：第三次钟响。")
    inputs = dict(chapter=ref("chapters", chapter), requirements="原始创作资料：不得在章末解释灯塔。" * 40)
    return template, chapter, inputs


def current_review(api, run_id, node_id):
    run = api.wait(run_id, "waiting_review")
    assert run["nodes"][node_id]["status"] == "waiting_review"
    return run


def approve(api, run_id, *node_ids):
    for node_id in node_ids:
        review_action(api, current_review(api, run_id, node_id), node_id, "approve")


def read_versions(run, node_id):
    return {item["id"]: item["version"] for item in attempts(run, node_id)[-1]["metadata"]["resources"]}


def review_action(api, run, node_id, decision, **payload):
    active = run["nodes"][node_id]
    assert active["status"] == "waiting_review"
    accept(api.control(run["id"], "review", node_id=node_id, decision=decision,
                       attempt_id=active["attempts"][-1]["id"], **payload))


def test_copied_chapter_template_revises_only_the_reviewed_draft_threads(workbench):
    api, book, provider = workbench
    for preset in api.call("GET", "/templates"):
        revisable = {item["config"]["revision_node"] for item in preset["nodes"]
                     if item["type"] == "review" and item["config"].get("revision_node")}
        shared = {item["id"]: item["config"]["session_key"] for item in preset["nodes"]
                  if item["type"] == "agent" and item["config"].get("session") == "shared"}
        assert shared.keys() == revisable and len(set(shared.values())) == len(shared), preset["name"]
        start = next(item for item in preset["nodes"] if item["type"] == "start")
        assert (start["config"].get("refresh_resources") is True) == (preset["id"] == "chapter-writing")

    template, chapter, inputs = chapter_preset(api, book)
    graph = api.create({**template, "name": "入港创作·作者副本"})
    run_id = api.start(graph, **inputs)

    def waiting(id_):
        result = api.wait(id_, "waiting_review")
        assert not any(row["connected"] for row in api.agent("GET", "/sessions"))
        assert provider.connections == [(action, turn["native_id"]) for turn in provider.turns
                                        for action in ("open", "close")]
        return result
    review_action(api, waiting(run_id), "analyze_review", "approve")

    plans = waiting(run_id)
    plan_orig = provider.turns[-1]["text"]
    assert inputs["requirements"] in plan_orig
    for feedback in ("把第一次相遇放在栈桥。", "再把告别推迟到第三幕。"):
        review_action(api, plans, "plan_review", "revise", feedback=feedback)
        plans = waiting(run_id)
        revised_prompt = provider.turns[-1]["text"]
        assert feedback in revised_prompt and "不修改小说项目或其他文件" in revised_prompt
        assert "原始创作资料：" not in revised_prompt and len(revised_prompt) < len(plan_orig)
        assert attempts(plans, "plan")[-1]["feedback"] == feedback
    review_action(api, plans, "plan_review", "approve")
    drafts = waiting(run_id)
    assert chapter["body"] in provider.turns[-1]["text"]
    for feedback in ("把灯光写成角色看到的反射。", "结尾只保留一句对白。"):
        review_action(api, drafts, "writer_review", "revise", feedback=feedback)
        drafts = waiting(run_id)
        assert feedback in provider.turns[-1]["text"] and chapter["body"] not in provider.turns[-1]["text"]
        assert attempts(drafts, "writer")[-1]["feedback"] == feedback
    review_action(api, drafts, "writer_review", "approve")
    audited = waiting(run_id)
    assert attempts(audited, "writer")[-1]["output"] in provider.turns[-1]["text"]
    review_action(api, audited, "audit_review", "approve")
    done = api.wait(run_id, "completed")

    groups = {name: attempts(done, name) for name in ("analyze", "plan", "writer", "audit")}
    assert [len(group) for group in groups.values()] == [1, 3, 3, 1]
    all_attempts = [item for group in groups.values() for item in group]
    for key in ("id", "task_id"):
        assert len({item[key] for item in all_attempts}) == len(all_attempts)
    first_native = {item["metadata"]["native_session_id"] for item in all_attempts}
    first_sid = {item["session_id"] for item in all_attempts}
    assert len(first_native) == len(first_sid) == 4
    for group in (groups["plan"], groups["writer"]):
        assert len({item["metadata"]["native_session_id"] for item in group}) == 1
        [sid] = {item["session_id"] for item in group}
        events = api.agent("GET", f"/sessions/{sid}/history?latest=true")["events"]
        messages = [event for event in events if event["kind"] == "message.user"]
        assert [(event["taskId"], event["data"]["workflow"]["attempt_id"]) for event in messages] == [
            (item["task_id"], item["id"]) for item in group]

    second_id = api.start(graph, **inputs)
    for stage in ("analyze", "plan", "writer", "audit"):
        review_action(api, waiting(second_id), f"{stage}_review", "approve")
    second = api.wait(second_id, "completed")
    fresh = [attempts(second, name)[0] for name in groups]
    assert first_sid.isdisjoint(item["session_id"] for item in fresh)
    assert first_native.isdisjoint(item["metadata"]["native_session_id"] for item in fresh)
    assert book.get("chapters", chapter)["body"] == chapter["body"]


def test_short_draft_revision_preserves_structured_constraints(workbench):
    api, book, provider = workbench
    template, _, inputs = chapter_preset(api, book)
    plan = next(item for item in template["nodes"] if item["id"] == "plan")
    plan["config"].update(format="json", schema={"body": "string", "meta": "object"})
    run_id = api.start(api.create(template), **inputs)
    approve(api, run_id, "analyze_review")
    first = api.wait(run_id, "waiting_review")
    review_action(api, first, "plan_review", "revise", feedback="改用新人物身份。")
    revised = api.wait(run_id, "waiting_review")
    old, new = attempts(revised, "plan")
    assert old["session_id"] == new["session_id"]
    assert old["metadata"]["native_session_id"] == new["metadata"]["native_session_id"]
    prompt = provider.turns[-1]["text"]
    assert "改用新人物身份。" in prompt and inputs["requirements"] not in prompt
    assert all(part in prompt for part in ('"body": "string"', '"meta": "object"', "不修改小说项目或其他文件"))
    assert revised["nodes"]["plan_review"]["review"]["content"]["meta"]["aliases"] == ["初稿别称"]


def test_rewinding_a_different_draft_keeps_full_prompt_and_restarts_downstream_threads(workbench):
    api, book, provider = workbench
    template, chapter, inputs = chapter_preset(api, book)
    # The author views the writer's output but sends the plan node back, not its own reviewed output.
    next(item for item in template["nodes"] if item["id"] == "writer_review")["config"]["revision_node"] = "plan"
    run_id = api.start(api.create(template), **inputs)
    approve(api, run_id, "analyze_review", "plan_review")
    first = api.wait(run_id, "waiting_review")
    plan = attempts(first, "plan")[0]
    review_action(api, first, "writer_review", "revise", feedback="重排方案的高潮。")
    replanned = api.wait(run_id, "waiting_review")
    assert attempts(replanned, "plan")[-1]["session_id"] == plan["session_id"]
    assert provider.turns[-1]["native_id"] == plan["metadata"]["native_session_id"]
    assert all(part in provider.turns[-1]["text"] for part in (inputs["requirements"], plan["output"], "重排方案的高潮。"))
    review_action(api, replanned, "plan_review", "approve")
    rerun = api.wait(run_id, "waiting_review")
    old, new = attempts(rerun, "writer")
    assert old["session_id"] != new["session_id"]
    assert old["metadata"]["native_session_id"] != new["metadata"]["native_session_id"]
    assert chapter["body"] in provider.turns[-1]["text"]


def test_draft_revision_refuses_a_different_native_resume_without_replaying(workbench, monkeypatch):
    api, book, provider = workbench
    template, _, inputs = chapter_preset(api, book)
    next(item for item in template["nodes"] if item["id"] == "plan")["strategy"] = {"max_retries": 2}
    run_id = api.start(api.create(template), **inputs)
    approve(api, run_id, "analyze_review")
    reviewing = api.wait(run_id, "waiting_review")
    initial = attempts(reviewing, "plan")[0]
    native = initial["metadata"]["native_session_id"]
    original_open = provider.open

    async def wrong_session(executable, cwd, state_dir, native_id, config, emit):
        assert native_id == native
        return await original_open(executable, cwd, state_dir, None, config, emit)

    monkeypatch.setattr(provider, "open", wrong_session)
    turn_count = len(provider.turns)
    review_action(api, reviewing, "plan_review", "revise", feedback="不能发到其他会话。")
    failed = api.wait(run_id, "failed")
    [old, attempt] = attempts(failed, "plan")
    assert old == initial and attempt["session_id"] == initial["session_id"]
    assert "未恢复已绑定的会话" in attempt["error"] and len(provider.turns) == turn_count
    assert not any(session["connected"] for session in api.agent("GET", "/sessions"))
    assert api.control(run_id, "retry", node_id="plan").status_code == 409


@pytest.mark.parametrize("shared", [False, True], ids=["independent", "shared"])
def test_existing_custom_review_preserves_original_full_prompt_and_session_policy(workbench, shared):
    api, _, provider = workbench
    # Using the same key spelling isn't an opt-in to preset draft behavior.
    session = {"session": "shared", "session_key": "draft:writer"} if shared else {}
    original = "保留原始约束：船上没有第三个人。"
    graph = api.create(definition(node("writer", "agent", provider="omp", prompt=original, **session),
                                  node("author", "review", revision_node="writer"),
                                  node("editor", "agent", provider="omp", prompt="检查修订稿。", **session)))
    run_id = api.start(graph)
    reviewing = api.wait(run_id, "waiting_review")
    review_action(api, reviewing, "author", "revise", feedback="增加雾气。")
    revised = api.wait(run_id, "waiting_review")
    assert original in provider.turns[-1]["text"] and "增加雾气。" in provider.turns[-1]["text"]
    review_action(api, revised, "author", "approve")
    done = api.wait(run_id, "completed")
    assert done["snapshot"]["nodes"] == graph["nodes"]
    sids = {item["session_id"] for item in [*attempts(done, "writer"), *attempts(done, "editor")]}
    assert len(sids) == len({item["native_id"] for item in provider.turns}) == (1 if shared else 3)


@pytest.mark.parametrize("bindings", ["missing", "stale"])
def test_copied_chapter_preset_validates_and_reads_automatic_targets(workbench, bindings):
    api, book, provider = workbench
    template, chapter, inputs = chapter_preset(api, book)
    saved = api.create({**template, "name": "已有的章节创作副本"})
    parent = book.get("volumes", {"id": chapter["parent_id"]})
    stale_volume = book.create("volumes", "volume", "另一卷", body="不得自动读取其他卷正文。")
    stale_chapter = book.create("chapters", "chapter", "另一章", parent_id=stale_volume["id"], body="不得自动读取另一章。")
    previous = book.create("chapters", "chapter", "前一章", parent_id=parent["id"],
                           order=chapter["order"] - 1, body="前一章的正文。")

    def outline(scope, body, target=None):
        return book.create("outlines", "outline", body=body, meta={"scope": scope, "target_id": target})

    total = outline("book", "项目总纲")
    chapter_outline = outline("chapter", "目标章节细纲", chapter["id"])
    volume_outline = outline("volume", "当前归属分卷纲", parent["id"])
    other_outline = outline("volume", "其他分卷纲", stale_volume["id"])

    saved["inputs"].append(input_field("volume", "volume"))
    start = next(item for item in saved["nodes"] if item["type"] == "start")
    entries = start["config"]["resources"]
    for entry in entries:
        if entry["selector"] == "selected":
            continue
        entry.pop("chapter", None)
        entry.pop("volume", None)
        if bindings == "stale":
            entry.update(chapter=ref("chapters", stale_chapter), volume=ref("volumes", stale_volume))
    if bindings == "stale":
        entries[0]["chapter"] = "{{inputs.removed_chapter}}"
        entries[0]["volume"] = {"collection": "volumes", "id": "0" * 32}
    entries.append(dict(id="manual", name="明确另选的资料", selector="selected",
                        reference=ref("chapters", stale_chapter)))
    saved = api.call("PUT", f"/{saved['id']}", saved)
    assert api.call("POST", "/validate", saved) == {"valid": True, "errors": []}
    assert api.call("POST", f"/{saved['id']}/runs", {"inputs": {"volume": ref("volumes", stale_volume)}},
                    status=422)["detail"] == "工作流输入缺失或格式不正确：目标章节。"

    run_id = api.start(saved, **inputs, volume=ref("volumes", stale_volume))
    waiting = current_review(api, run_id, "analyze_review")
    expected = dict(book=[total], volume=[volume_outline], chapter_volume=[parent], outline=[chapter_outline],
                    preceding=[previous], original=[chapter], characters=[], world=[], manual=[stale_chapter])
    bundle = waiting["nodes"]["start"]["output"]["resources"]
    assert {key: [(row["id"], row["version"]) for row in item["resources"]] for key, item in bundle.items()} == {
        key: [(doc["id"], doc["version"]) for doc in docs] for key, docs in expected.items()
    }
    assert waiting["snapshot"]["nodes"] == saved["nodes"]
    assert volume_outline["body"] in provider.turns[-1]["text"] and chapter["body"] in provider.turns[-1]["text"]
    assert other_outline["body"] not in provider.turns[-1]["text"] and stale_chapter["body"] not in provider.turns[-1]["text"]
    approve(api, run_id, "analyze_review", "plan_review", "writer_review", "audit_review")
    completed = api.wait(run_id, "completed")
    assert artifact_for(api, run_id, "save")["effect"]["target"]["version"] == chapter["version"]
    assert completed["nodes"]["start"] == waiting["nodes"]["start"]
    assert api.call("GET", f"/{saved['id']}") == saved


@pytest.mark.parametrize("concurrent_edit", [False, True], ids=["apply-once", "reject-after-review"])
def test_chapter_refresh_follows_live_relationships_and_pins_reviewed_write(workbench, concurrent_edit):
    api, book, provider = workbench
    template, chapter, inputs = chapter_preset(api, book)
    source_volume = book.get("volumes", {"id": chapter["parent_id"]})
    source_volume = book.patch("volumes", source_volume, body="启动时的卷正文")
    destination = book.create("volumes", "volume", "雾港卷", body="目的卷旧正文")
    source_prior = book.create("chapters", "chapter", "源卷前文", parent_id=source_volume["id"],
                               order=chapter["order"] - 1, body="启动时的前章正文")
    destination_prior = [
        book.create("chapters", "chapter", f"目的卷前文{index}", parent_id=destination["id"], body=f"新前文{index}")
        for index in range(3)
    ]

    def outline(title, scope, target=None):
        return book.create("outlines", "outline", title, body=f"{title}原文",
                           meta={"scope": scope, "target_id": target and target["id"]})

    total = outline("总纲", "book")
    source_outline = outline("源卷大纲", "volume", source_volume)
    destination_outline = outline("目的卷大纲", "volume", destination)
    detail = outline("细纲", "chapter", chapter)
    template["nodes"][1]["config"]["prompt"] += "\n\n[approval]"
    graph = api.create(template)
    run_id = api.start(graph, **inputs)
    native = api.wait(run_id, "waiting_approval")
    assert read_versions(native, "analyze") == {
        item["id"]: item["version"] for item in (total, source_volume, source_outline, detail, source_prior, chapter)
    }
    accept(api.control(run_id, "pause"))
    destination = book.patch("volumes", destination, body="目的卷修订正文")
    total = book.patch("outlines", total, body="总纲修订正文")
    destination_outline = book.patch("outlines", destination_outline, body="目的卷修订大纲")
    new_detail = book.patch("outlines", detail, body="移动后修订细纲")
    chapter = book.patch("chapters", chapter, parent_id=destination["id"],
                         order=destination_prior[-1]["order"] + 1, body="移动后修订正文")
    sid = attempts(native, "analyze")[-1]["session_id"]
    [approval] = api.agent("GET", f"/sessions/{sid}/history?latest=true")["pendingApprovals"]
    api.agent("POST", f"/sessions/{sid}/approvals/{approval['requestId']}", {"optionId": "native-yes"}, status=204)
    paused = api.wait(run_id, "paused")
    assert attempts(paused, "analyze_review") == [] and len(provider.turns) == 1
    accept(api.control(run_id, "resume"))

    analysis = current_review(api, run_id, "analyze_review")
    review = analysis["nodes"]["analyze_review"]["review"]
    assert [(row["version"], row["content"]) for row in review["resources"]] == [(detail["version"], detail["body"])]
    note1, note2, note3, note4 = "保留旧港口约束。", "采用新分卷方案。", "正文只保留对白。", "通过报告，不把报告写进正文。"
    review_action(api, analysis, "analyze_review", "approve", feedback=note1)

    plan = current_review(api, run_id, "plan_review")
    newest = (total, destination, destination_outline, new_detail, *destination_prior, chapter)
    assert read_versions(plan, "plan") == {item["id"]: item["version"] for item in newest}
    prompt = provider.turns[-1]["text"]
    assert all(item["body"] in prompt for item in newest) and note1 in prompt
    assert all(item["body"] not in prompt for item in (source_volume, source_outline, source_prior, detail))
    assert plan["nodes"]["start"] == paused["nodes"]["start"]
    assert attempts(plan, "analyze") == attempts(analysis, "analyze")

    chapter = book.patch("chapters", chapter, body="方案审阅期间另存的正文")
    approved_plan = "作者改定的创作方案"
    review_action(api, plan, "plan_review", "edit", feedback=note2, content=approved_plan)
    writer = current_review(api, run_id, "writer_review")
    writer_review = writer["nodes"]["writer_review"]["review"]
    assert writer_review["reference"] == chapter["body"]
    assert writer_review["resources"][0]["version"] == read_versions(writer, "writer")[chapter["id"]] == chapter["version"]
    assert all(part in provider.turns[-1]["text"] for part in (chapter["body"], approved_plan, note1, note2))

    chapter = book.patch("chapters", chapter, body="正文审阅后、审查前另存的正文")
    approved_body = "作者审定的章节正文。\n"
    review_action(api, writer, "writer_review", "edit", feedback=note3, content=approved_body)
    audit = current_review(api, run_id, "audit_review")
    prompt = provider.turns[-1]["text"]
    assert all(part in prompt for part in (chapter["body"], approved_body, approved_plan))
    assert prompt.index(note1) < prompt.index(note2) < prompt.index(note3) and note4 not in prompt
    audit_review = audit["nodes"]["audit_review"]["review"]
    assert audit_review["reference"] == {"确认正文": approved_body, "原正文": chapter["body"]}
    assert audit_review["resources"][0]["version"] == read_versions(audit, "audit")[chapter["id"]] == chapter["version"]
    assert audit_review["content"] == attempts(audit, "audit")[-1]["output"] != approved_body
    assert attempts(audit, "plan") == attempts(plan, "plan")
    assert attempts(audit, "writer") == attempts(writer, "writer")

    unseen = book.patch("chapters", chapter, body="最后一次审阅未曾看到的并发编辑") if concurrent_edit else chapter
    review_action(api, audit, "audit_review", "edit", content="作者改定的审查报告，不是正文。", feedback=note4)
    done = api.wait(run_id, "completed")
    candidate = artifact_for(api, run_id, "save")
    assert candidate["content"] == done["result"]["outputs"]["content"] == approved_body
    assert attempts(done, "audit_review")[-1]["reviewer_feedback"] == note4
    assert attempts(done, "audit_review")[-1]["review"] == audit_review
    assert candidate["effect"]["target"] == {**ref("chapters", chapter), "version": chapter["version"]}
    assert read_versions(done, "save")[chapter["id"]] == chapter["version"]
    assert book.get("chapters", chapter) == unseen

    path = f"/artifacts/{candidate['id']}/apply"
    if concurrent_edit:
        for _ in range(2):
            denied = api.call("POST", path, {"confirmed": True}, status=409)
            assert "已修改" in denied["detail"]
        assert book.get("chapters", chapter) == unseen
        assert artifact_for(api, run_id, "save") == candidate
    else:
        applied = api.call("POST", path, {"confirmed": True})
        written = book.get("chapters", chapter)
        assert written["body"] == approved_body and written["parent_id"] == destination["id"]
        assert api.call("POST", path, {"confirmed": True}) == applied
        assert book.get("chapters", chapter) == written
    assert api.run(run_id) == done


@pytest.mark.parametrize("comparison", ["removed", "links-only", "different-chapter", "no-proof"])
def test_chapter_apply_does_not_promote_an_unshown_audit_revision(workbench, comparison):
    api, book, provider = workbench
    template, chapter, inputs = chapter_preset(api, book)
    configs = {item["id"]: item["config"] for item in template["nodes"]}
    audit_config = configs["audit_review"]
    del audit_config["reference"]["原正文"]
    if comparison == "removed":
        del audit_config["resources"]
    new_body = "正文审阅期间另存、仅供审查 Agent 读取的新版本。"
    if comparison == "different-chapter":
        book.create("chapters", "chapter", "同文前章", parent_id=chapter["parent_id"],
                    order=chapter["order"] - 1, body=new_body)
        audit_config["reference"]["别章正文"] = "{{nodes.start.output.resources.preceding.resources.0.content}}"
    if comparison == "no-proof":
        del configs["writer_review"]["reference"]

    run_id = api.start(api.create({**template, "name": "不展示原稿的审查副本"}), **inputs)
    approve(api, run_id, "analyze_review", "plan_review")
    writer = current_review(api, run_id, "writer_review")
    writer_review = writer["nodes"]["writer_review"]["review"]
    assert writer_review["reference"] == (None if comparison == "no-proof" else chapter["body"])
    edited = book.patch("chapters", chapter, body=new_body)
    review_action(api, writer, "writer_review", "approve")
    audit = current_review(api, run_id, "audit_review")
    assert new_body in provider.turns[-1]["text"]
    assert read_versions(audit, "audit")[chapter["id"]] == edited["version"]
    report = audit["nodes"]["audit_review"]["review"]
    expected = {"确认正文": writer_review["content"]}
    if comparison == "different-chapter":
        expected["别章正文"] = new_body
    assert report["reference"] == expected
    review_action(api, audit, "audit_review", "approve")
    api.wait(run_id, "completed")

    candidate = artifact_for(api, run_id, "save")
    path = f"/artifacts/{candidate['id']}/apply"
    denied = api.call("POST", path, {"confirmed": True}, status=409)
    target = ref("chapters", chapter)
    if comparison == "no-proof":
        assert "未记录目标资源版本" in denied["detail"]
    else:
        assert "已修改" in denied["detail"]
        target["version"] = chapter["version"]
    assert candidate["effect"]["target"] == target
    assert candidate["content"] == writer_review["content"]
    assert book.get("chapters", chapter) == edited


def test_chapter_rewind_and_confirmed_retry_read_again_without_rewriting_history(workbench, monkeypatch):
    api, book, provider = workbench
    template, chapter, inputs = chapter_preset(api, book)
    original_open = provider.open
    failure_marker = "退回方案：保留雾钟。"
    fail_turn = True

    async def open_with_failed_revision(*args):
        driver = await original_open(*args)
        send = driver.send

        async def fail_one_revision(prompt, attachments):
            nonlocal fail_turn
            await send(prompt, attachments)
            if fail_turn and failure_marker in prompt:
                fail_turn = False
                raise RuntimeError("修改消息发送后连接中断")

        driver.send = fail_one_revision
        return driver

    monkeypatch.setattr(provider, "open", open_with_failed_revision)
    run_id = api.start(api.create(template), **inputs)
    analysis = current_review(api, run_id, "analyze_review")
    approved = "分析通过：保持海雾。"
    review_action(api, analysis, "analyze_review", "approve", feedback=approved)
    initial = current_review(api, run_id, "plan_review")
    original = attempts(initial, "plan")[-1]
    revised_chapter = book.patch("chapters", chapter, tags=["正文未改，仅版本变动"])
    review_action(api, initial, "plan_review", "revise", feedback=failure_marker)
    failed = api.wait(run_id, "failed")
    [old, failed_attempt] = attempts(failed, "plan")
    assert old == original
    assert read_versions(failed, "plan")[chapter["id"]] == revised_chapter["version"]
    assert old["metadata"]["resources"] != failed_attempt["metadata"]["resources"]
    prompt = provider.turns[-1]["text"]
    assert all(part in prompt for part in (revised_chapter["body"], original["output"], approved, failure_marker))
    assert "修订本会话上一轮交付的同一稿件" not in prompt
    assert api.control(run_id, "retry", node_id="plan").status_code == 409

    latest = book.patch("chapters", revised_chapter, body="确认重试前又保存的新原文")
    accept(api.control(run_id, "retry", node_id="plan", attempt_id=failed_attempt["id"], confirm_side_effects=True))
    retried = current_review(api, run_id, "plan_review")
    [old, preserved_failure, retried_attempt] = attempts(retried, "plan")
    assert old == original and preserved_failure == failed_attempt
    assert retried_attempt["session_id"] == original["session_id"]
    assert read_versions(retried, "plan")[chapter["id"]] == latest["version"]
    prompt = provider.turns[-1]["text"]
    assert all(part in prompt for part in (latest["body"], original["output"], approved, failure_marker))
    assert revised_chapter["body"] not in prompt
    assert attempts(retried, "plan_review")[0] == attempts(failed, "plan_review")[0]
    approve(api, run_id, "plan_review", "writer_review", "audit_review")
    done = api.wait(run_id, "completed")
    assert artifact_for(api, run_id, "save")["effect"]["target"]["version"] == latest["version"]
    assert done["nodes"]["start"] == initial["nodes"]["start"]


@pytest.mark.parametrize("flag", [None, False, 1], ids=["absent", "false", "not-boolean"])
def test_chapter_without_explicit_refresh_keeps_start_baseline(workbench, flag):
    api, book, provider = workbench
    template, chapter, inputs = chapter_preset(api, book)
    config = template["nodes"][0]["config"]
    if flag is None:
        del config["refresh_resources"]
    else:
        config["refresh_resources"] = flag
    run_id = api.start(api.create(template), **inputs)
    waiting = current_review(api, run_id, "analyze_review")
    changed = book.patch("chapters", chapter, body="未开启刷新时另存的新原文")
    review_action(api, waiting, "analyze_review", "approve")
    approve(api, run_id, "plan_review", "writer_review", "audit_review")
    done = api.wait(run_id, "completed")
    assert all(chapter["body"] in turn["text"] and changed["body"] not in turn["text"] for turn in provider.turns)
    target = artifact_for(api, run_id, "save")["effect"]["target"]
    assert target["version"] == chapter["version"]
    assert done["nodes"]["start"] == waiting["nodes"]["start"]
