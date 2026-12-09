import json
import socket
from threading import Thread
from time import monotonic, sleep

import httpx2 as httpx
import uvicorn

from app.main import create_app
from conftest import Book, okay


def test_watchfiles_over_http_reports_only_affected_project_data(tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(tmp_path / "state"), log_level="error", timeout_graceful_shutdown=3))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 4
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.01)
            assert server.started
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as client:
                assert okay(client.get("/api/v1/health")) == {"status": "ok"}
                book = Book(client, tmp_path / "松林")
                volume = book.create("volumes", "volume")
                chapter = book.create("chapters", "chapter", parent_id=volume["id"], body="旧正文")
                path = book.root / "chapters" / volume["id"] / f"{chapter['id']}.md"
                corpus = book.create("corpus", "corpus", body="旧素材")
                material = book.root / "corpus" / f"{corpus['id']}.md"
                marker = book.root / "project.json"
                with client.stream("GET", "/api/v1/events", params={"project_id": book.project["id"]}) as response:
                    assert response.status_code == 200
                    assert response.headers["content-type"].startswith("text/event-stream")
                    lines = response.iter_lines()
                    assert next(lines) == ": 已连接"
                    path.write_bytes(path.read_bytes().replace("旧正文".encode(), "磁盘已更新".encode()))
                    event = next(line for line in lines if line)
                    assert json.loads(event.removeprefix("data: ")) == {
                        "collections": ["volumes", "chapters"], "project": False,
                    }
                    assert book.get("chapters", chapter)["body"] == "磁盘已更新"
                    assert book.get("volumes", volume)["words"] == 5
                    assert "磁盘" in book.patch("chapters", chapter, 409, body="草稿")["detail"]

                    material.write_bytes(material.read_bytes().replace("旧素材".encode(), "新素材".encode()))
                    event = next(line for line in lines if line)
                    assert json.loads(event.removeprefix("data: ")) == {"collections": ["corpus"], "project": False}
                    assert book.get("corpus", corpus)["body"] == "新素材"

                    contents = json.loads(marker.read_text(encoding="utf-8"))
                    contents["title"] = "新项目名"
                    marker.write_text(json.dumps(contents, ensure_ascii=False), encoding="utf-8")
                    event = next(line for line in lines if line)
                    assert json.loads(event.removeprefix("data: ")) == {"collections": [], "project": True}
                    assert okay(client.get("/api/v1/projects/recent"))[0]["title"] == "新项目名"
        finally:
            server.should_exit = True
            thread.join(timeout=6)
            assert not thread.is_alive()
