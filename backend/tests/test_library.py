from conftest import Book, okay


def test_worldbuilding_and_corpus_tree_move_import_and_delete(book):
    assert [item["title"] for item in book.get("worldbuilding")] == ["世界结构", "力量体系", "势力", "规则"]
    assert [item["title"] for item in book.get("corpus")] == [
        "人物描写", "场景描写", "战斗描写", "心理描写", "对话范例", "氛围描写", "诗词典故", "写作技巧", "参考资料", "其他素材",
    ]
    world = book.get("worldbuilding")[0]
    city = book.create("worldbuilding", "category", "城邦", parent_id=world["id"])
    note = book.create("worldbuilding", "worldbuilding", "青石城", parent_id=city["id"], tags=["地点"], body="## 地貌")
    assert "后代" in book.patch("worldbuilding", world, 422, parent_id=city["id"])["detail"]
    assert "青石城" in book.remove("worldbuilding", city, 409)["detail"]
    assert "类型不匹配" in book.patch("worldbuilding", city, 422, parent_id=note["id"])["detail"]
    moved = book.patch("worldbuilding", note, parent_id=None, tags=["地点", "主线"])
    assert moved["body"] == "## 地貌" and moved["id"] == note["id"] and moved["tags"] == ["地点", "主线"]
    book.remove("worldbuilding", city)

    category = book.create("corpus", "category", "本地导入")
    parent = book.get("corpus")[0]
    for filename, content in (("采录.md", "# 短章\n- 第一句\n"), ("采录.txt", "第一句\r\n第二句")):
        original = book.root.parent / filename
        original.write_bytes(content.encode("utf-8-sig"))
        item = book.create("corpus", "corpus", filename, parent_id=category["id"],
                           body=original.read_bytes().decode("utf-8-sig"), meta={"source": filename}, tags=["采录"])
        assert "依赖" in book.remove("corpus", category, 409)["detail"]
        item = book.patch("corpus", item, parent_id=parent["id"], meta={"source": filename, "notes": "本地资料"})
        persisted = book.get("corpus", item)
        assert persisted["body"] == content
        assert persisted["meta"] == {"source": filename, "notes": "本地资料"}
        assert (book.root / "corpus" / f"{item['id']}.md").read_bytes().endswith(content.encode())
    book.remove("corpus", category)


def test_character_relationships_do_not_create_dangling_refs(book, tmp_path):
    alice = book.create("characters", "character", "阿青", meta={"aliases": ["青儿"], "identity": "剑客"})
    bob = book.create("characters", "character", "阿白", body="## 人物能力\n识路")
    foreign = Book(book.client, tmp_path / "另一本书").create("characters", "character", "外人")
    for target, message in ((alice, "自身"), (foreign, "当前项目")):
        assert message in book.patch("characters", alice, 422,
            meta={"relationships": [{"character_id": target["id"], "type": "盟友"}]})["detail"]
    assert "relationships" in book.patch("characters", alice, 422,
        meta={"relationships": [{"character_id": bob["id"], "type": "  "}]})["detail"]
    relationships = [{"character_id": bob["id"], "type": "盟友"},
                     {"character_id": bob["id"], "type": "同行", "description": "同路人"}]
    alice = book.patch("characters", alice, meta={**alice["meta"], "relationships": relationships})
    bob = book.patch("characters", bob, title="白客")
    persisted = book.get("characters", alice)
    assert persisted["meta"]["relationships"] == [{**relationships[0], "description": ""}, relationships[1]]
    assert book.get("characters", bob)["meta"]["relationships"] == []
    assert "阿青" in book.remove("characters", bob, 409)["detail"]
    book.patch("characters", alice, meta={**alice["meta"], "relationships": []})
    book.remove("characters", bob)


def test_default_event_order_appends_at_unit_step_in_its_own_timeline(book):
    story = book.create("timelines", "timeline", "主线")
    history = book.create("timelines", "timeline", "前史")
    assert [story["order"], history["order"]] == [0, 1024]
    opening = book.create("timelines", "event", "开端", parent_id=story["id"])
    story = book.patch("timelines", story, meta={"current_event_id": opening["id"]})
    following = book.create("timelines", "event", "发展", parent_id=story["id"])
    ending = book.create("timelines", "event", "结局", parent_id=story["id"])
    historic = book.create("timelines", "event", "起源", parent_id=history["id"])
    assert [opening["order"], following["order"], ending["order"], historic["order"]] == [0, 1, 2, 0]

    historic = book.patch("timelines", historic, order=-4.5)
    appended = book.create("timelines", "event", "后来", parent_id=history["id"])
    assert [(row["id"], row["order"]) for row in book.get("timelines") if row["parent_id"] == history["id"]] == [
        (historic["id"], -4.5), (appended["id"], -3.5),
    ]
    assert book.get("timelines", historic) == historic
    assert book.get("timelines", story)["meta"]["current_event_id"] == opening["id"]


def test_timeline_event_order_links_and_current_marker(book):
    person = book.create("characters", "character", "山客")
    volume = book.create("volumes", "volume")
    chapter = book.create("chapters", "chapter", "开篇", parent_id=volume["id"])
    story = book.create("timelines", "timeline", "主线")
    history = book.create("timelines", "timeline", "前史")
    later = book.create("timelines", "event", "后来", parent_id=story["id"], order=12,
                        meta={"time": "开天之前", "location": "王城", "character_ids": [person["id"]],
                              "chapter_ids": [chapter["id"]]})
    earlier = book.create("timelines", "event", "此前", parent_id=story["id"], order=5, meta={"time": "三万年"})
    assert [x["id"] for x in book.get("timelines") if x["kind"] == "event"] == [earlier["id"], later["id"]]
    assert "本时间线" in book.patch("timelines", history, 422, meta={"current_event_id": earlier["id"]})["detail"]
    story = book.patch("timelines", story, meta={"current_event_id": later["id"]})
    assert book.get("timelines", story)["meta"]["current_event_id"] == later["id"]
    assert "当前剧情位置" in book.patch("timelines", later, 409, parent_id=history["id"])["detail"]
    assert "主线" in book.remove("timelines", later, 409)["detail"]
    assert "后来" in book.remove("characters", person, 409)["detail"]
    assert "后来" in book.remove("chapters", chapter, 409)["detail"]
    assert "依赖" in book.remove("timelines", story, 409)["detail"]
    assert "character_ids" in book.patch("timelines", later, 422,
        meta={**later["meta"], "character_ids": [person["id"], person["id"]]})["detail"]
    book.patch("timelines", story, meta={"current_event_id": None})
    later = book.patch("timelines", later, parent_id=history["id"], order=-5)
    assert [x["id"] for x in book.get("timelines") if x["kind"] == "event"] == [later["id"], earlier["id"]]
    book.remove("timelines", later)
    book.remove("timelines", history)


def test_foreshadowing_accepts_free_text_and_all_states_without_chapter(book):
    volume = book.create("volumes", "volume")
    chapter = book.create("chapters", "chapter", "结局", parent_id=volume["id"])
    person = book.create("characters", "character", "布线人")
    note = book.create("foreshadowing", "foreshadowing", "古镜", meta={
        "setup_location": "村里", "payoff_plan": "落幕前", "character_ids": [person["id"]],
    }, body="镜中影")
    assert note["meta"]["status"] == "planned" and note["meta"]["setup_chapter_id"] is None
    for status in ("planted", "partial", "resolved", "discarded"):
        note = book.patch("foreshadowing", note, meta={**note["meta"], "status": status})
        assert book.get("foreshadowing", note)["meta"]["status"] == status
    assert "status" in book.patch("foreshadowing", note, 422, meta={**note["meta"], "status": "other"})["detail"]
    note = book.patch("foreshadowing", note, meta={**note["meta"], "planned_payoff_chapter_id": chapter["id"]})
    assert note["meta"]["actual_payoff_chapter_id"] is None
    assert "古镜" in book.remove("chapters", chapter, 409)["detail"]
    assert "古镜" in book.remove("characters", person, 409)["detail"]
    book.remove("foreshadowing", note)
    book.remove("chapters", chapter)
    book.remove("characters", person)


def test_invalid_payloads_leave_stored_resource_unchanged(book):
    chapter_request = {"title": "没选卷", "kind": "chapter"}
    assert "分卷" in okay(book.client.post("/api/v1/chapters", headers=book.headers, json=chapter_request), 422)["detail"]
    assert "资源类型" in okay(book.client.post("/api/v1/corpus", headers=book.headers, json=chapter_request), 422)["detail"]
    corpus = book.create("corpus", "corpus", "保留内容", body="原稿")
    for fields in ({"body": None}, {"order": "1"}, {"kind": "category"}, {"tags": None}, {"title": "  "}):
        assert okay(book.client.patch(f"/api/v1/corpus/{corpus['id']}", headers=book.headers,
                    json={"version": corpus["version"], **fields}), 422)["detail"]
    assert book.get("corpus", corpus) == corpus
