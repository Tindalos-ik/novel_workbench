import pytest
from fastapi.testclient import TestClient

from app.agents import DriverError
from conftest import Book
from workflow_fixtures import WorkflowAPI, definition, edge, input_field, node, ref, scripted_app


@pytest.fixture
def workbench(tmp_path):
    app, provider = scripted_app(tmp_path / "state")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        book = Book(client, tmp_path / "novel")
        yield WorkflowAPI(client, book.project["id"]), book, provider


def submit(api, run, source, decision="approve", *, expected=200, **payload):
    attempt = run["nodes"][source]["attempts"][-1]
    assert attempt["status"] == "waiting_review"
    response = api.control(run["id"], "review", node_id=source, attempt_id=attempt["id"], decision=decision, **payload)
    assert response.status_code == expected, response.text


def feedback_from(turn, *notes):
    prompt = turn["text"]
    assert "作者退回修改意见：" not in prompt
    if not notes:
        assert "作者审阅意见（" not in prompt
        return prompt
    assert prompt.count("作者审阅意见（") == 1
    assert "有冲突时以较新的意见为准" in prompt
    positions = []
    for index, (source, note) in enumerate(notes, 1):
        assert prompt.count(note) == 1, prompt
        positions.append(prompt.index(f"{index}. [来源：{source}]\n{note}"))
    assert positions == sorted(positions)
    return prompt


@pytest.mark.parametrize("shared", [False, True], ids=["independent", "shared"])
def test_approval_and_edit_feedback_reach_every_later_agent_without_changing_output(workbench, shared):
    api, _, provider = workbench
    session = {"session": "shared", "session_key": "production"} if shared else {}
    plan_note = ("plan", "保留红色，变量字面量 {{inputs.requirements}} 原样。")
    draft_note = ("draft", "更正：颜色改为蓝色，保留换行。\n第二句仍属这条意见。")
    graph = api.create(definition(
        node("planner", "agent", provider="omp", prompt="构思 {{inputs.requirements}}", **session),
        node("plan", "review"),
        node("writer", "agent", provider="omp", prompt="起稿 {{nodes.plan.output}}", **session),
        node("draft", "review"),
        node("audit", "agent", provider="omp", prompt="独立检查 {{nodes.draft.output.body}}", format="json",
             schema={"body": "string", "meta": "object"}),
        inputs=[input_field("requirements")], outputs={"accepted": "{{nodes.draft.output}}", "audit": "{{nodes.audit.output}}"},
    ))
    run_id = api.start(graph, requirements="构思输入值")
    first = api.wait(run_id, "waiting_review")
    assert feedback_from(provider.turns[0]) == "构思 构思输入值"
    submit(api, first, "plan", feedback=plan_note[1])
    second = api.wait(run_id, "waiting_review")
    writer_prompt = feedback_from(provider.turns[1], plan_note)
    assert first["nodes"]["plan"]["review"]["content"] in writer_prompt
    assert "构思输入值" not in writer_prompt
    edited = {"body": "## 作者确认的稿件\n\n港外有雾。\n", "meta": {"aliases": ["雾港"]}}
    submit(api, second, "draft", "edit", feedback=draft_note[1], content=edited)
    completed = api.wait(run_id, "completed")
    assert len(provider.turns) == 3
    audit_prompt = feedback_from(provider.turns[2], plan_note, draft_note)
    assert edited["body"] in audit_prompt and '"body": "string"' in audit_prompt
    a, b, c = [turn["native_id"] for turn in provider.turns]
    assert (a == b) is shared and c not in (a, b)
    assert completed["nodes"]["draft"]["output"] == edited
    assert completed["result"]["output"] == {
        "accepted": edited, "audit": {"body": "模型起草的人物正文。", "meta": {"aliases": ["初稿别称"], "summary": "模型摘要"}},
    }


def test_return_chain_survives_restart_rejects_duplicate_submissions_and_does_not_cross_runs(tmp_path):
    state = tmp_path / "state"
    first_note = ("author", "第一版要求：保留无名客。")
    second_note = ("author", "第二版修正：无名客改叫雁汀。")
    accepted_note = ("author", "审阅通过：不要另写附言。")
    app, first_provider = scripted_app(state)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        book = Book(client, tmp_path / "novel")
        project = book.project["id"]
        api = WorkflowAPI(client, project)
        graph = api.create(definition(node("writer", "agent", provider="omp", prompt="正文起草"),
                                      node("author", "review", revision_node="writer"),
                                      node("editor", "agent", provider="omp", prompt="后续检查 {{nodes.author.output}}")))
        run_id = api.start(graph)
        initial = api.wait(run_id, "waiting_review")
        submit(api, initial, "author", "revise", feedback=first_note[1])
        api.wait(run_id, "waiting_review")
        assert len(first_provider.turns) == 2
        feedback_from(first_provider.turns[1], first_note)

    restarted, provider = scripted_app(state)
    with TestClient(restarted, base_url="http://127.0.0.1") as client:
        api = WorkflowAPI(client, project)
        waiting = api.wait(run_id, "waiting_review")
        submit(api, initial, "author", "revise", feedback="不应进入任何提示的重放请求", expected=409)
        submit(api, waiting, "author", "revise", feedback=second_note[1])
        reviewing = api.wait(run_id, "waiting_review")
        assert len(provider.turns) == 1
        assert "不应进入" not in feedback_from(provider.turns[0], first_note, second_note)
        submit(api, waiting, "author", "edit", feedback="不应进入任何提示的过期请求", content="过期稿", expected=409)
        edited = "这是重启后作者确认的正文。"
        submit(api, reviewing, "author", "edit", feedback=accepted_note[1], content=edited)
        done = api.wait(run_id, "completed")
        submit(api, reviewing, "author", "edit", feedback=accepted_note[1], content=edited, expected=409)
        assert done["nodes"]["author"]["output"] == edited
        assert len(provider.turns) == 2
        assert "不应进入" not in feedback_from(provider.turns[1], first_note, second_note, accepted_note)

        new_id = api.start(graph)
        newer = api.wait(new_id, "waiting_review")
        assert feedback_from(provider.turns[2]) == "正文起草"
        submit(api, newer, "author", feedback=" \n\t ")
        api.wait(new_id, "completed")
        assert len(provider.turns) == 4
        assert feedback_from(provider.turns[3]) == "后续检查 " + newer["nodes"]["author"]["review"]["content"]


def test_parallel_reviews_contribute_only_on_their_own_paths_and_deduplicate_at_join(workbench):
    api, _, provider = workbench
    common = ("common", "每段最多三句。")
    left = ("z_left", "只在左路保留西门。")
    right = ("a_right", "右路描述潮位。")
    graph = api.create(definition(
        node("common", "review", content="先审核共同材料"),
        node("z_left", "review"), node("left", "agent", provider="omp", prompt="取左路"),
        node("a_right", "review"), node("right", "agent", provider="omp", prompt="取右路"),
        node("join", "agent", provider="omp", prompt="合并两路"),
        edges=[edge("start", "common"), edge("common", "z_left"), edge("common", "a_right"),
               edge("z_left", "left"), edge("a_right", "right"), edge("left", "join"), edge("right", "join"), edge("join", "end")],
    ))
    run_id = api.start(graph)
    for source, note in (common, left, right):
        waiting = api.wait(run_id, "waiting_review")
        submit(api, waiting, source, feedback=note)
    api.wait(run_id, "completed")
    left_turn, right_turn, joined = provider.turns
    assert right[1] not in feedback_from(left_turn, common, left)
    assert left[1] not in feedback_from(right_turn, common, right)
    feedback_from(joined, common, left, right)


def test_return_changes_condition_branch_without_forwarding_old_branch_approval(workbench):
    api, _, provider = workbench
    common = ("common", "先保留第三声钟。")
    old = ("old_review", "旧路线用弃置的红门。")
    redirect = ("switch_review", "换路：去新城门。")
    new = ("new_review", "新路线用蓝门。")
    finish = ("switch_review", "最终采用新路线。")
    # The double returns string 'false' then boolean false; both are admitted by the router's declared schema.
    graph = api.create(definition(
        node("common", "review", content="审核路线的共同背景"),
        node("router", "agent", provider="omp", prompt="[json-retry] 策划路线", format="json", schema={"passed": "any"}),
        node("route", "condition", conditions=[{"left": "{{nodes.router.output.passed}}", "op": "eq", "right": "false"}]),
        node("old_review", "review"), node("old_agent", "agent", provider="omp", prompt="旧路线草稿"),
        node("new_review", "review"), node("new_agent", "agent", provider="omp", prompt="新路线草稿"),
        node("switch_review", "review", revision_node="router"),
        node("final", "agent", provider="omp", prompt="独立评审选中的路线"),
        edges=[edge("start", "common"), edge("common", "router"), edge("router", "route"),
               edge("route", "old_review", "true"), edge("old_review", "old_agent"), edge("old_agent", "switch_review"),
               edge("route", "new_review", "false"), edge("new_review", "new_agent"), edge("new_agent", "switch_review"),
               edge("switch_review", "final"), edge("final", "end")],
    ))
    run_id = api.start(graph)
    for source, note, decision in ((*common, "approve"), (*old, "approve"), (*redirect, "revise"),
                                   (*new, "approve"), (*finish, "approve")):
        submit(api, api.wait(run_id, "waiting_review"), source, decision, feedback=note)
    done = api.wait(run_id, "completed")
    router, old_agent, revised_router, new_agent, final = provider.turns
    assert "策划路线" in feedback_from(router, common)
    assert "旧路线草稿" in feedback_from(old_agent, common, old)
    assert old[1] not in feedback_from(revised_router, common, redirect)
    assert old[1] not in feedback_from(new_agent, common, redirect, new)
    assert old[1] not in feedback_from(final, common, redirect, new, finish)
    assert done["nodes"]["old_review"]["status"] == done["nodes"]["old_agent"]["status"] == "skipped"
    assert done["nodes"]["old_review"]["attempts"][0]["reviewer_feedback"] == old[1]


@pytest.mark.parametrize(("decision", "terminal"), [("reject", "failed"), ("cancel", "cancelled")])
def test_rejecting_or_terminating_review_never_dispatches_following_agents(workbench, decision, terminal):
    api, _, provider = workbench
    graph = api.create(definition(node("author", "review", content="待审正文"),
                                  node("editor", "agent", provider="omp", prompt="不得发送")))
    run_id = api.start(graph)
    submit(api, api.wait(run_id, "waiting_review"), "author", decision, feedback="不再继续正文。")
    assert api.wait(run_id, terminal)["nodes"]["editor"]["attempts"] == []
    assert provider.turns == []


def test_retry_of_returned_agent_keeps_both_feedback_sources(workbench, monkeypatch):
    api, _, provider = workbench
    approved = ("plan", "围绕雾港写作。")
    revise = ("draft", "用第一人称重写。")
    graph = api.create(definition(node("plan", "review", content="确认方案"),
                                  node("writer", "agent", provider="omp", prompt="开始写作"),
                                  node("draft", "review", revision_node="writer"),
                                  node("audit", "agent", provider="omp", prompt="最终独立审查")))
    run_id = api.start(graph)
    submit(api, api.wait(run_id, "waiting_review"), "plan", feedback=approved[1])
    waiting = api.wait(run_id, "waiting_review")
    open_driver = provider.open
    failed_prompts = []

    async def failing_open(*args):
        driver = await open_driver(*args)

        async def fail_turn(text, attachments):
            failed_prompts.append({"text": text})
            raise DriverError("test_failure")

        driver.send = fail_turn
        return driver

    with monkeypatch.context() as patch:
        patch.setattr(provider, "open", failing_open)
        submit(api, waiting, "draft", "revise", feedback=revise[1])
        failed = api.wait(run_id, "failed")
    [failed_turn] = failed_prompts
    feedback_from(failed_turn, approved, revise)
    previous = failed["nodes"]["writer"]["attempts"][-1]
    response = api.control(run_id, "retry", node_id="writer", attempt_id=previous["id"], confirm_side_effects=True)
    assert response.status_code == 200, response.text
    next_review = api.wait(run_id, "waiting_review")
    assert feedback_from(provider.turns[-1], approved, revise) == failed_turn["text"]
    submit(api, next_review, "draft")
    api.wait(run_id, "completed")
    assert "最终独立审查" in feedback_from(provider.turns[-1], approved, revise)


def test_copied_chapter_preset_keeps_compact_revision_and_sends_notes_to_independent_audit(workbench):
    api, book, provider = workbench
    api.agent("PUT", "/preferences?scope=project", {"defaultProvider": provider.id})
    volume = book.create("volumes", "volume", "潮汐卷")
    original = "旧稿全文：潮水先拍打北岸。\n" * 16
    chapter = book.create("chapters", "chapter", parent_id=volume["id"], body=original)
    preset = next(item for item in api.call("GET", "/templates") if item["id"] == "chapter-writing")
    graph = api.create({**preset, "name": "作者复制的章节创作"})
    plan_revision = ("plan_review", "把主角第一次见面放在栈桥。")
    plan_approval = ("plan_review", "方案通过，但必须保留北风。")
    draft_revision = ("draft_review", "用退潮取代涨潮。")
    original_requirements = "长篇要求：章节末尾不揭穿向导。\n" * 35
    run_id = api.start(graph, chapter=ref("chapters", chapter), requirements=original_requirements)
    initial = api.wait(run_id, "waiting_review")
    initial_plan = feedback_from(provider.turns[-1])
    assert original_requirements.strip() in initial_plan
    plan_sid = provider.turns[-1]["native_id"]
    submit(api, initial, "plan_review", "revise", feedback=plan_revision[1])
    plan = api.wait(run_id, "waiting_review")
    compact = feedback_from(provider.turns[-1], plan_revision)
    assert plan_sid == provider.turns[-1]["native_id"]
    assert "修订本会话上一轮交付的同一稿件" in compact
    assert "长篇要求：" not in compact and "稳定草稿" not in compact
    submit(api, plan, "plan_review", feedback=plan_approval[1])
    drafts = api.wait(run_id, "waiting_review")
    writer, audit = provider.turns[-2:]
    assert original.strip() in feedback_from(writer, plan_revision, plan_approval)
    assert drafts["nodes"]["writer"]["output"] in feedback_from(audit, plan_revision, plan_approval)
    submit(api, drafts, "draft_review", "revise", feedback=draft_revision[1])
    revised = api.wait(run_id, "waiting_review")
    new_writer, new_audit = provider.turns[-2:]
    writer_prompt = feedback_from(new_writer, plan_revision, plan_approval, draft_revision)
    assert "修订本会话上一轮交付的同一稿件" in writer_prompt
    assert "旧稿全文：" not in writer_prompt and "稳定草稿" not in writer_prompt
    assert new_writer["native_id"] == writer["native_id"]
    assert new_audit["native_id"] not in {writer["native_id"], audit["native_id"], plan_sid}
    assert revised["nodes"]["writer"]["output"] in feedback_from(new_audit, plan_revision, plan_approval, draft_revision)
    edited = "作者最后改定的正版候选。\n"
    submit(api, revised, "draft_review", "edit", feedback="批准后只保留作者填写的正文。", content=edited)
    done = api.wait(run_id, "completed")
    assert done["result"]["output"] == {"content": edited}
    [artifact] = api.call("GET", f"/artifacts?execution_id={run_id}")
    assert artifact["content"] == edited and book.get("chapters", chapter)["body"] == original
