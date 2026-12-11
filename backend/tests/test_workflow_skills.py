import os

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import Book
from workflow_fixtures import BASE, WorkflowAPI, definition, input_field, node


@pytest.fixture
def catalog(tmp_path, workbench_root):
    with TestClient(create_app(tmp_path / "state"), base_url="http://127.0.0.1") as client:
        yield Book(client, tmp_path / "novel"), workbench_root


def make_skill(root, skill_id):
    path = root / ".agents" / "skills" / skill_id / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\x00 not read during discovery")
    return path


def skills(client, project_id):
    response = client.get(f"{BASE}/skills", params={"project_id": project_id})
    assert response.status_code == 200, response.text
    return response.json()


def test_discovers_only_direct_workbench_skills_sorted_by_name(catalog, monkeypatch):
    book, root = catalog
    client = book.client
    other = Book(client, book.root.with_name("other"))
    make_skill(book.root, "novel-only")
    make_skill(other.root, "foreign")
    assert skills(client, book.project["id"]) == []
    for name in ("zeta", "校对", "alpha", "invalid name", ".hidden", "wrapper/nested"):
        make_skill(root, name)
    (root / ".agents/skills/file-entry").write_text("file", encoding="utf8")
    (root / ".agents/skills/folder-marker/SKILL.md").mkdir(parents=True)

    expected = [dict(id=name, name=name) for name in ("alpha", "zeta", "校对")]
    assert skills(client, book.project["id"]) == expected
    monkeypatch.setenv("NOVEL_WORKBENCH_ROOT", str(other.root))
    response = client.get(f"{BASE}/skills", params={"project_id": other.project["id"], "root": str(book.root)})
    assert response.status_code == 200 and response.json() == expected
    assert client.get(f"{BASE}/skills", headers=book.headers).status_code == 422
    assert client.get(f"{BASE}/skills", params={"project_id": "0" * 32}).status_code == 404


def test_default_catalog_uses_source_root_not_process_cwd(tmp_path, monkeypatch):
    monkeypatch.delenv("NOVEL_WORKBENCH_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    make_skill(tmp_path, "cwd-decoy")
    with TestClient(create_app(tmp_path / "state"), base_url="http://127.0.0.1") as client:
        book = Book(client, tmp_path / "novel")
        listed = {row["id"] for row in skills(client, book.project["id"])}
        assert "story" in listed and "cwd-decoy" not in listed


@pytest.mark.parametrize("component", [".agents", ".agents/skills", ".agents/skills/linked", ".agents/skills/linked/SKILL.md"])
def test_excludes_linked_skill_entries_and_ancestors(catalog, tmp_path, component):
    book, root = catalog
    target = tmp_path / "outside"
    marker = make_skill(target, "linked")
    source = root / component
    target_entry = target / component
    source.parent.mkdir(parents=True, exist_ok=True)
    if target_entry.is_dir() and os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target_entry), str(source))
    else:
        try:
            source.symlink_to(target_entry, target_is_directory=target_entry.is_dir())
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("creating a Windows symlink requires Developer Mode or SeCreateSymbolicLinkPrivilege")
            raise

    assert skills(book.client, book.project["id"]) == []
    api = WorkflowAPI(book.client, book.project["id"])
    report = api.call("POST", "/validate", definition(node("writer", "agent", provider="agy", prompt="稿件", skill="linked")))
    assert not report["valid"] and report["errors"][0]["node_id"] == "writer"
    assert str(marker) not in str(report)


@pytest.mark.parametrize(("provider", "skill_id", "message"), [
    ("agy", None, "目录标识"), ("agy", ["editorial"], "目录标识"), ("agy", "", "目录标识"),
    ("agy", "../foreign", "目录标识"), ("agy", "..\\foreign", "目录标识"),
    ("agy", "C:/outside", "目录标识"), ("agy", "/outside", "目录标识"),
    ("agy", "CON", "目录标识"), ("agy", "{{inputs.style}}", "目录标识"),
    ("agy", "foreign", "不存在"), ("agy", "EDITORIAL", "不存在"),
    ("omp", "editorial", "仅 AGY"), ("{{inputs.style}}", "editorial", "仅 AGY"),
])
def test_invalid_skill_selection_is_located_without_exposing_absolute_path(catalog, provider, skill_id, message):
    book, root = catalog
    make_skill(root, "editorial")
    make_skill(book.root, "foreign")
    api = WorkflowAPI(book.client, book.project["id"])
    graph = definition(node("writer", "agent", provider=provider, prompt="稿件", skill=skill_id),
                       inputs=[input_field("style")])
    report = api.call("POST", "/validate", graph)
    assert not report["valid"]
    [issue] = report["errors"]
    assert issue["node_id"] == "writer" and message in issue["message"]
    assert str(book.root) not in issue["message"] and str(root) not in issue["message"]


def test_skill_rejected_on_non_agent_node(client, book):
    api = WorkflowAPI(client, book.project["id"])
    graph = definition(node("brief", "prompt", provider="agy", template="稿件", skill="editorial"))
    report = api.call("POST", "/validate", graph)
    assert not report["valid"]
    [issue] = report["errors"]
    assert issue["node_id"] == "brief" and "仅 AGY" in issue["message"]
