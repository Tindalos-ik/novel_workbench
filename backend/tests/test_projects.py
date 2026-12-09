import json
import os
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from conftest import Book, okay


PREFIX = "/api/v1"


def test_projects_create_open_edit_and_restart(client, book, tmp_path):
    initial = book.project
    assert Path(initial["path"]) == book.root
    marker = book.root / "project.json"
    assert json.loads(marker.read_text(encoding="utf-8"))["id"] == initial["id"]
    assert okay(client.get(PREFIX + "/projects/recent")) == [initial]
    revision = okay(client.patch(f"{PREFIX}/projects/{initial['id']}", json={
        "title": "青山之外", "author": "某人", "description": "简介", "version": initial["version"],
    }))
    assert {k: revision[k] for k in ("title", "author", "description")} == {
        "title": "青山之外", "author": "某人", "description": "简介",
    }
    assert revision["version"] != initial["version"]
    assert revision["created_at"] == initial["created_at"]
    character = book.create("characters", "character", "林雾", body="永久保存")
    other = Book(client, tmp_path / "海边")
    assert other.get("characters") == []
    assert okay(client.get(PREFIX + "/projects/recent")) == [other.project, revision]
    with TestClient(create_app(tmp_path / "state"), base_url="http://127.0.0.1") as restarted:
        assert okay(restarted.get(PREFIX + "/projects/recent")) == [other.project, revision]
        assert okay(restarted.post(PREFIX + "/projects/open", json={"path": str(book.root)})) == revision
        assert okay(restarted.get(f"{PREFIX}/characters/{character['id']}", headers=book.headers)) == character
        assert okay(restarted.get(PREFIX + "/projects/recent")) == [revision, other.project]
        assert okay(restarted.get(f"{PREFIX}/characters/{character['id']}", headers=other.headers), 404)["detail"]


def test_cannot_overwrite_nonempty_or_create_nested_project(client, book, tmp_path):
    occupied = tmp_path / "已有内容"
    occupied.mkdir()
    text = occupied / "书稿.txt"
    text.write_text("禁止覆盖", encoding="utf-8")
    payload = {"path": str(occupied), "title": "不能创建"}
    assert "非空" in okay(client.post(PREFIX + "/projects", json=payload), 409)["detail"]
    assert "不是有效" in okay(client.post(PREFIX + "/projects/open", json={"path": str(occupied)}), 404)["detail"]
    assert text.read_text(encoding="utf-8") == "禁止覆盖"
    assert not (occupied / "project.json").exists()
    assert "不能在已有" in okay(client.post(PREFIX + "/projects", json={
        "path": str(book.root / "nested"), "title": "嵌套项目",
    }), 422)["detail"]
    assert not (book.root / "nested").exists()
    for path in ("relative/folder", str(tmp_path / "sub" / ".." / "escape"), str(tmp_path.anchor),
                 str(tmp_path / "trailing:stream")):
        assert isinstance(okay(client.post(PREFIX + "/projects", json={"path": path, "title": "非法"}), 422)["detail"], str)


def test_host_origin_header_and_identifier_guards(client, book):
    assert "回环" in okay(client.get(PREFIX + "/health", headers={"Host": "example.org"}), 403)["detail"]
    assert "来源" in okay(client.post(PREFIX + "/projects/open", headers={"Origin": "https://example.org"},
                                        json={"path": str(book.root)}), 403)["detail"]
    assert "来源" in okay(client.get(PREFIX + "/projects/recent", headers={"Sec-Fetch-Site": "cross-site"}), 403)["detail"]
    preflight = client.options(PREFIX + "/chapters", headers={"Origin": "http://127.0.0.1:5173",
                               "Access-Control-Request-Method": "PATCH", "Access-Control-Request-Headers": "X-Project-Id"})
    assert preflight.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"
    assert "X-Project-Id" in okay(client.get(PREFIX + "/chapters"), 422)["detail"]
    assert okay(client.get(PREFIX + "/chapters/%252e%252e", headers=book.headers), 422)["detail"]
    assert okay(client.get(PREFIX + "/chapters", headers={"X-Project-Id": "a" * 32}), 404)["detail"]


def test_rejects_managed_directory_symlink(client, book, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    characters = book.root / "characters"
    characters.rmdir()
    try:
        characters.symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("环境不能创建符号链接")
        import subprocess
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(characters), str(outside)], capture_output=True)
        if result.returncode:
            pytest.skip("环境不能创建目录联接")
    assert "链接" in okay(client.get(PREFIX + "/characters", headers=book.headers), 403)["detail"]
    assert "链接" in okay(client.post(PREFIX + "/characters", headers=book.headers,
                   json={"title": "不能写入", "kind": "character"}), 403)["detail"]
    assert list(outside.iterdir()) == []


def test_rejects_hardlinked_project_resource(client, book, tmp_path):
    character = book.create("characters", "character")
    path = book.root / "characters" / f"{character['id']}.md"
    external = tmp_path / "external.md"
    path.rename(external)
    try:
        os.link(external, path)
    except OSError:
        pytest.skip("环境不能创建硬链接")
    assert "硬链接" in okay(client.get(f"{PREFIX}/characters/{character['id']}", headers=book.headers), 403)["detail"]


def test_project_config_outside_change_is_not_overwritten(client, book):
    path = book.root / "project.json"
    external = json.loads(path.read_text(encoding="utf-8"))
    external["author"] = "外部作者"
    path.write_text(json.dumps(external, ensure_ascii=False), encoding="utf-8")
    missing = client.patch(f"{PREFIX}/projects/{book.project['id']}", json={"title": "无版本"})
    assert "version" in okay(missing, 422)["detail"]
    response = client.patch(f"{PREFIX}/projects/{book.project['id']}",
                            json={"title": "过期项目", "version": book.project["version"]})
    assert "更改" in okay(response, 409)["detail"]
    assert json.loads(path.read_text(encoding="utf-8"))["author"] == "外部作者"
    current = okay(client.post(PREFIX + "/projects/open", json={"path": str(book.root)}))
    assert current["author"] == "外部作者"
    assert current["version"] != book.project["version"]


def test_invalid_recent_registry_cannot_leave_a_partially_created_project(client, book, tmp_path):
    registry = tmp_path / "state" / "recent.json"
    registry.write_text("不是 JSON", encoding="utf-8")
    target = tmp_path / "待创建"
    response = client.post(PREFIX + "/projects", json={"title": "不能留下半个项目", "path": str(target)})
    assert "最近项目记录" in okay(response, 409)["detail"]
    assert not target.exists()
