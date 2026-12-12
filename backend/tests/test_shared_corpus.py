import json
from uuid import uuid4

import pytest

from app.agents.runtime import Runtime
from app.errors import WorkbenchError
from app.markdown import load
from app.repository import Repository
from app.resources import Resources
from app.workflows.services import WorkflowServices
from conftest import okay
from workflow_fixtures import WorkflowAPI, definition, ref


STAMP = "2026-12-12T04:13:54.603282Z"
BODY = "# 原文\r\n\r\n这份资料保留原始换行。"


def shared_header(ident, **fields):
    return dict(shared_id=ident, title="共享资料", category_path=["写作技巧"], tags=["采录"],
                source="手稿", notes="摘录", contributor=" 采编者甲 ", updated_at=STAMP) | fields


def shared_bytes(header, body=BODY):
    return f"---\r\n{json.dumps(header, ensure_ascii=False)}\r\n---\r\n{body}".encode("utf-8-sig")


def write_shared(book, ident=None, **fields):
    ident = ident or uuid4().hex
    path = book.root / "corpus" / f"{ident}.md"
    path.write_bytes(shared_bytes(shared_header(ident, **fields)))
    return path


def assert_format_error(book, group, path, *, listing=True):
    urls = [f"/api/v1/{group}/{path.stem}"]
    if listing:
        urls.append(f"/api/v1/{group}")
    for url in urls:
        assert f"{group}/{path.name}" in okay(book.client.get(url, headers=book.headers), 409)["detail"]


def test_mixed_shared_and_local_corpus_list_lookup_and_references(book):
    root = next(row for row in book.get("corpus") if row["title"] == "写作技巧")
    nested = book.create("corpus", "category", "笔法", parent_id=root["id"])
    other = book.create("corpus", "category", "其他")
    book.create("corpus", "category", "笔法", parent_id=other["id"])
    local = book.create("corpus", "corpus", "本地资料", parent_id=nested["id"], body="本地正文")
    later_id = write_shared(book, "f" * 32, title="根级资料", category_path=[], updated_at="2025-01-01T00:00:00Z")
    path = write_shared(book, "a" * 32, category_path=["写作技巧", "笔法"])
    original = path.read_bytes()
    rows = book.get("corpus")
    shared = [row for row in rows if row["id"] in {path.stem, later_id.stem}]
    assert [row["id"] for row in shared] == [path.stem, later_id.stem]
    record, at_root = shared
    assert (record["parent_id"], at_root["parent_id"]) == (nested["id"], None)
    assert record["created_at"] == at_root["created_at"]
    assert record["updated_at"] == STAMP
    assert record["meta"] == {"source": "手稿", "notes": "摘录"}
    assert record["tags"] == ["采录"] and record["body"] == BODY
    assert local in rows and nested in rows and book.get("corpus", record) == record

    api = WorkflowAPI(book.client, book.project["id"])
    found = api.agent("GET", "/resources?collection=corpus&q=共享资料")["resources"]
    assert [(row["id"], row["version"]) for row in found] == [(path.stem, record["version"])]
    reference = api.agent("GET", f"/resources/corpus/{path.stem}")
    assert reference["text"] == BODY and reference["version"] == record["version"]
    graph = definition()
    graph["nodes"][0]["config"]["resources"] = [
        dict(id="examples", name="示例", selector="selected", reference=ref("corpus", record)),
    ]
    run = api.wait(api.start(api.create(graph)), "completed")
    [selected] = run["nodes"]["start"]["output"]["resources"]["examples"]["resources"]
    assert selected["content"] == BODY and selected["version"] == record["version"]
    assert path.read_bytes() == original


def test_category_lookup_requires_a_unique_match_at_every_level(book):
    root = book.create("corpus", "category", "唯一根")
    book.create("corpus", "category", "重名", parent_id=root["id"])
    book.create("corpus", "category", "重名", parent_id=root["id"])
    branch = book.create("corpus", "category", "重复根")
    book.create("corpus", "category", "唯一子类", parent_id=branch["id"])
    book.create("corpus", "category", "重复根")
    book.create("corpus", "corpus", "不是分类", parent_id=root["id"])
    paths = [write_shared(book, category_path=names) for names in (
        ["不存在", "重名"], ["唯一根", "不存在"], ["唯一根", "重名"],
        ["重复根", "唯一子类"], ["唯一根", "不是分类"],
    )]
    listed = {row["id"]: row for row in book.get("corpus")}
    for path in paths:
        record = book.get("corpus", {"id": path.stem})
        assert listed[path.stem] == record
        assert record["parent_id"] is None


def test_shared_updates_keep_format_and_reject_stale_disk_version(book):
    path = write_shared(book)
    before = book.get("corpus", {"id": path.stem})
    original = path.read_bytes()
    assert book.patch("corpus", before) == before
    assert path.read_bytes() == original
    saved = book.patch("corpus", before, title="作者修订", tags=["新版"], meta={"source": "新出处", "notes": "保留"})
    header, body = load(path.read_bytes())
    assert header == shared_header(path.stem, title="作者修订", tags=["新版"], source="新出处", notes="保留",
                                   updated_at=saved["updated_at"])
    assert body == BODY
    assert saved["created_at"] == before["created_at"] and saved["order"] == before["order"]
    assert saved["version"] != before["version"] and book.get("corpus", saved) == saved

    external = shared_bytes({**header, "contributor": "另一位作者"}, "磁盘上的新正文。")
    path.write_bytes(external)
    assert "磁盘" in book.patch("corpus", saved, 409, body="过期正文")["detail"]
    assert path.read_bytes() == external
    latest = book.get("corpus", saved)
    updated = book.patch("corpus", latest, body="核对后保存。\r\n")
    after_header, after_body = load(path.read_bytes())
    assert after_header == {**header, "contributor": "另一位作者", "updated_at": updated["updated_at"]}
    assert after_body == "核对后保存。\r\n"
    assert updated == book.get("corpus", updated)


def test_category_moves_and_renames_do_not_rewrite_shared_paths(book):
    root = book.create("corpus", "category", "原分类")
    child = book.create("corpus", "category", "子类", parent_id=root["id"])
    target = book.create("corpus", "category", "新位置")
    path = write_shared(book, category_path=["原分类", "子类"])
    original = path.read_bytes()
    item = book.get("corpus", {"id": path.stem})
    assert item["parent_id"] == child["id"]
    root = book.patch("corpus", root, title="改名")
    assert path.read_bytes() == original
    assert book.get("corpus", item)["parent_id"] is None
    root = book.patch("corpus", root, title="原分类")
    assert book.get("corpus", item) == item
    child = book.patch("corpus", child, parent_id=target["id"])
    assert path.read_bytes() == original
    book.patch("corpus", item, 409, body="分类变动前的编辑")
    orphan = book.get("corpus", item)
    assert orphan["parent_id"] is None and orphan["version"] != item["version"]
    orphan = book.patch("corpus", orphan, title="仍保留找不到的路径")
    assert load(path.read_bytes())[0]["category_path"] == ["原分类", "子类"]

    book.create("corpus", "category", "原分类")
    before = path.read_bytes()
    assert "不唯一" in book.patch("corpus", orphan, 422, parent_id=root["id"])["detail"]
    assert "顺序" in book.patch("corpus", orphan, 422, order=10)["detail"]
    assert path.read_bytes() == before
    moved = book.patch("corpus", orphan, parent_id=child["id"])
    assert book.get("corpus", moved) == moved
    assert load(path.read_bytes())[0]["category_path"] == ["新位置", "子类"]
    at_root = book.patch("corpus", moved, parent_id=None)
    assert at_root["parent_id"] is None and book.get("corpus", at_root) == at_root
    assert load(path.read_bytes())[0]["category_path"] == []


def test_shared_move_accepts_order_hint_only_when_parent_changes(book):
    source = book.create("corpus", "category", "起始分类")
    target = book.create("corpus", "category", "目标分类")
    local = book.create("corpus", "corpus", parent_id=target["id"], order=5)
    path = write_shared(book, category_path=["起始分类"])
    before = book.get("corpus", {"id": path.stem})
    original = path.read_bytes()
    hint = local["order"] + 1
    assert "顺序" in book.patch("corpus", before, 422, order=hint)["detail"]
    assert "顺序" in book.patch("corpus", before, 422, parent_id=source["id"], order=hint)["detail"]
    assert path.read_bytes() == original

    moved = book.patch("corpus", before, parent_id=target["id"], order=hint)
    assert moved["parent_id"] == target["id"] and moved["order"] == before["order"] != hint
    assert book.get("corpus", moved) == moved
    assert load(path.read_bytes()) == (
        shared_header(path.stem, category_path=["目标分类"], updated_at=moved["updated_at"]), BODY,
    )
    book.patch("corpus", before, 409, parent_id=None, order=hint)
    at_root = book.patch("corpus", moved, parent_id=None, order=hint)
    assert at_root["parent_id"] is None and at_root["order"] == moved["order"]
    assert load(path.read_bytes()) == (
        shared_header(path.stem, category_path=[], updated_at=at_root["updated_at"]), BODY,
    )
    moved_local = book.patch("corpus", local, parent_id=source["id"], order=hint)
    assert moved_local["order"] == hint and book.get("corpus", moved_local) == moved_local


@pytest.mark.parametrize("broken", [
    lambda h: {**h, "shared_id": "0" * 32},
    lambda h: {**h, "id": h["shared_id"]},
    lambda h: {**h, "category_path": "写作技巧"},
    lambda h: {**h, "category_path": ["  "]},
    lambda h: {**h, "category_path": [1]},
    lambda h: {**h, "source": 42},
    lambda h: {**h, "updated_at": 1797048834},
    lambda h: {**h, "updated_at": "2026-12-12T04:13:54"},
    lambda h: {k: v for k, v in h.items() if k != "contributor"},
], ids=["mismatched-id", "mixed-header", "scalar-path", "blank-name", "numeric-name", "numeric-source",
        "epoch-number", "naive-timestamp", "missing-contributor"])
def test_invalid_shared_metadata_is_not_ignored(book, broken):
    path = write_shared(book)
    raw = shared_bytes(broken(shared_header(path.stem)))
    path.write_bytes(raw)
    assert_format_error(book, "corpus", path)
    assert path.read_bytes() == raw


def test_shared_compatibility_does_not_weaken_other_file_validation(book):
    shared = write_shared(book)
    outside = book.root / "characters" / shared.name
    outside.write_bytes(shared.read_bytes())
    assert_format_error(book, "characters", outside)

    local = book.create("corpus", "corpus", "本地资料")
    path = book.root / local["path"]
    duplicate = path.read_bytes().replace(b"title:", b"title: duplicate\ntitle:", 1)
    path.write_bytes(duplicate)
    assert_format_error(book, "corpus", path)
    response = book.client.get(f"/api/v1/corpus/{shared.stem}", headers=book.headers)
    assert f"corpus/{path.name}" in okay(response, 409)["detail"]
    assert path.read_bytes() == duplicate


def test_workflow_shared_receipt_matches_saved_version_and_detects_remapping(book, tmp_path):
    path = write_shared(book)
    item = book.get("corpus", {"id": path.stem})
    services = WorkflowServices(Resources(Repository(book.root)), Runtime(tmp_path / "agents"), skill_root=tmp_path)
    artifact = dict(id=uuid4().hex, project_id=book.project["id"], name="候选", type="corpus", format="text",
                    content="工作流候选正文。", effect=dict(mode="update", target=ref("corpus", item)))
    receipt = services.prepare_effect(artifact, services.capture_effect(artifact))
    written = services.apply_effect(artifact, receipt)
    saved = book.get("corpus", item)
    assert receipt["version"] == written["resource"]["version"] == saved["version"]
    assert load(path.read_bytes()) == (shared_header(path.stem, updated_at=saved["updated_at"]), artifact["content"])
    assert services.apply_effect(artifact, receipt) == written

    pending = {**artifact, "id": uuid4().hex, "content": "不该写入。"}
    receipt = services.prepare_effect(pending, services.capture_effect(pending))
    category = book.get("corpus", {"id": item["parent_id"]})
    book.patch("corpus", category, title="改写作技巧")
    disk = path.read_bytes()
    with pytest.raises(WorkbenchError, match="准备写入后") as exc:
        services.apply_effect(pending, receipt)
    assert exc.value.status == 409 and path.read_bytes() == disk
