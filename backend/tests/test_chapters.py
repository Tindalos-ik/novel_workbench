import pytest


def test_default_volume_and_chapter_order_appends_within_siblings(book):
    first = book.create("volumes", "volume", "一卷")
    second = book.create("volumes", "volume", "二卷")
    assert [first["order"], second["order"]] == [0, 1024]
    one = book.create("chapters", "chapter", "开篇", parent_id=first["id"])
    two = book.create("chapters", "chapter", "次章", parent_id=first["id"])
    other = book.create("chapters", "chapter", "另一卷开篇", parent_id=second["id"])
    assert [one["order"], two["order"], other["order"]] == [0, 1024, 0]

    earlier = book.create("chapters", "chapter", "前言", parent_id=first["id"], order=-0.5)
    legacy = book.create("chapters", "chapter", "旧章", parent_id=first["id"], order=3072.5)
    outline = book.create("outlines", "outline", "旧章细纲", meta={"scope": "chapter", "target_id": legacy["id"]})
    appended = book.create("chapters", "chapter", "新章", parent_id=first["id"])
    assert [(row["id"], row["order"]) for row in book.get("chapters") if row["parent_id"] == first["id"]] == [
        (earlier["id"], -0.5), (one["id"], 0), (two["id"], 1024), (legacy["id"], 3072.5), (appended["id"], 4096.5),
    ]
    assert book.get("chapters", legacy) == legacy
    assert book.get("outlines", outline)["meta"]["target_id"] == legacy["id"]


def test_chapter_volume_order_move_words_and_outline_links(book):
    first = book.create("volumes", "volume", "一卷", order=2048)
    second = book.create("volumes", "volume", "二卷", order=1024)
    assert [item["id"] for item in book.get("volumes")] == [second["id"], first["id"]]
    first = book.patch("volumes", first, order=512)
    assert book.get("volumes")[0]["id"] == first["id"]
    a = book.create("chapters", "chapter", "初见", parent_id=first["id"], order=512,
                    body="# 春日\n汉𠀀字 **Hello** world 12、３４！[引文](https://site.test/path8) ![封面](cover3.png)\n"
                         "```python\nprint(123)\n```\n")
    b = book.create("chapters", "chapter", "余音", parent_id=second["id"], order=3, body="余音")
    c = book.create("chapters", "chapter", "重逢", parent_id=second["id"], order=4, body="重逢")
    assert a["words"] == 15
    assert book.get("volumes", first)["words"] == 15
    assert sum(item["words"] for item in book.get("volumes")) == 19
    assert "初见" in book.remove("volumes", first, 409)["detail"]
    outline = book.create("outlines", "outline", "初见细纲", meta={"scope": "chapter", "target_id": a["id"]})
    path = book.root / "chapters" / first["id"] / f"{a['id']}.md"
    assert path.read_text(encoding="utf-8").endswith(a["body"])
    moved = book.patch("chapters", a, parent_id=second["id"], order=3.5, title="暮春")
    assert not path.exists()
    new_path = book.root / "chapters" / second["id"] / path.name
    assert new_path.read_text(encoding="utf-8").endswith(a["body"])
    assert moved["id"] == a["id"] and moved["version"] != a["version"]
    assert [item["id"] for item in book.get("chapters")] == [b["id"], moved["id"], c["id"]]
    assert book.get("volumes", first)["words"] == 0
    assert book.get("volumes", second)["words"] == 19
    assert book.get("outlines", outline)["meta"]["target_id"] == moved["id"]
    assert "初见细纲" in book.remove("chapters", moved, 409)["detail"]
    book.remove("outlines", outline)
    book.remove("chapters", moved)
    book.remove("volumes", first)
    assert not new_path.exists()
    assert not (book.root / "chapters" / first["id"]).exists()


def test_unique_book_outline_and_valid_scope_targets(book):
    volume = book.create("volumes", "volume", "卷一")
    overall = book.create("outlines", "outline", "全书", meta={"scope": "book"})
    assert overall["meta"] == {"scope": "book", "target_id": None}
    assert (book.root / "outlines" / "book" / f"{overall['id']}.md").exists()
    per_volume = book.create("outlines", "outline", "卷一大纲", meta={"scope": "volume", "target_id": volume["id"]})
    assert "只能有一份" in book.patch("outlines", per_volume, 409, meta={"scope": "book"})["detail"]
    assert "目标" in book.patch("outlines", per_volume, 422, meta={"scope": "volume"})["detail"]
    assert "类型不匹配" in book.patch("outlines", per_volume, 422, meta={"scope": "chapter", "target_id": volume["id"]})["detail"]
    assert "卷一大纲" in book.remove("volumes", volume, 409)["detail"]
    book.remove("outlines", overall)
    converted = book.patch("outlines", per_volume, meta={"scope": "book"})
    assert converted["id"] == per_volume["id"]
    assert (book.root / "outlines" / "book" / f"{converted['id']}.md").exists()
    assert not (book.root / "outlines" / "volume" / f"{converted['id']}.md").exists()
    book.remove("volumes", volume)


def test_external_edit_move_and_delete_invalidate_revision(book):
    first = book.create("volumes", "volume")
    second = book.create("volumes", "volume")
    chapter = book.create("chapters", "chapter", parent_id=first["id"], body="初始。")
    source = book.root / "chapters" / first["id"] / f"{chapter['id']}.md"
    source.write_bytes(source.read_bytes().replace("初始。".encode(), "外部编辑\r\n".encode()))
    assert "磁盘" in book.patch("chapters", chapter, 409, body="过期草稿")["detail"]
    assert "磁盘" in book.remove("chapters", chapter, 409)["detail"]
    current = book.get("chapters", chapter)
    assert current["body"] == "外部编辑\r\n"
    target = book.root / "chapters" / second["id"] / source.name
    source.rename(target)
    assert "磁盘" in book.patch("chapters", current, 409, body="另一份过期草稿")["detail"]
    moved = book.get("chapters", chapter)
    assert moved["parent_id"] == second["id"] and moved["version"] != current["version"]
    saved = book.patch("chapters", moved, body="重新保存")
    assert target.read_bytes().endswith(saved["body"].encode())
    target.unlink()
    assert "磁盘" in book.patch("chapters", saved, 409, body="未保存草稿")["detail"]
    assert book.get("chapters") == []


@pytest.mark.parametrize("corruption", ["duplicate", "alias", "schema", "front_boundary"])
def test_invalid_front_matter_is_rejected(book, corruption):
    person = book.create("characters", "character", "阿蓝", body="正文")
    path = book.root / "characters" / f"{person['id']}.md"
    raw = path.read_text(encoding="utf-8")
    broken = {
        "duplicate": lambda: raw.replace("title:", "title: 重复\ntitle:", 1),
        "alias": lambda: raw.replace("aliases: []", "aliases: *no_alias", 1),
        "schema": lambda: raw.replace("relationships: []", "relationships: 错误字段", 1),
        "front_boundary": lambda: raw.removeprefix("---\n"),
    }[corruption]()
    assert broken != raw
    path.write_text(broken, encoding="utf-8")
    response = book.client.get(f"/api/v1/characters/{person['id']}", headers=book.headers)
    assert response.status_code == 409
    assert path.name in response.json()["detail"]
    assert path.read_text(encoding="utf-8") == broken
