from fastapi.testclient import TestClient
import pytest

from app.main import create_app


@pytest.fixture
def workbench_root(tmp_path, monkeypatch):
    root = tmp_path / "workbench-code"
    root.mkdir()
    monkeypatch.setenv("NOVEL_WORKBENCH_ROOT", str(root))
    return root


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "state"), base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def book(client, tmp_path):
    return Book(client, tmp_path / "青山")


def okay(response, status=200):
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


class Book:
    def __init__(self, client, root):
        self.client = client
        self.root = root
        self.project = okay(client.post("/api/v1/projects", json={"path": str(root), "title": root.name}), 201)
        self.headers = {"X-Project-Id": self.project["id"]}

    def create(self, group, kind, title=None, **fields):
        return okay(self.client.post(f"/api/v1/{group}", headers=self.headers,
                                     json={"title": title or kind, "kind": kind, **fields}), 201)

    def get(self, group, item=None):
        path = f"/api/v1/{group}" + ("/" + item["id"] if item is not None else "")
        return okay(self.client.get(path, headers=self.headers))

    def patch(self, group, item, status=200, **fields):
        return okay(self.client.patch(f"/api/v1/{group}/{item['id']}", headers=self.headers,
                                      json={"version": item["version"], **fields}), status)

    def remove(self, group, item, status=204):
        return okay(self.client.delete(f"/api/v1/{group}/{item['id']}", headers=self.headers,
                                        params={"version": item["version"]}), status)
