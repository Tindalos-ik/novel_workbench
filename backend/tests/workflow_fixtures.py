"""V3 acceptance helpers; the production Runtime talks to a scripted V2 adapter."""

import asyncio
import json
import multiprocessing
import socket
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import uvicorn

from app.main import create_app


BASE = "/api/workflows"


def node(id_, kind, **config):
    return {"id": id_, "type": kind, "name": id_, "config": config}


def edge(source, target, source_port="out", target_port="in", *, branch=None):
    return {"id": f"{source}-{source_port}-{target}-{target_port}", "source": source, "source_port": source_port,
            "target": target, "target_port": target_port, "branch": branch}


def definition(*steps, edges=None, name="潮声工作流", inputs=(), outputs=None):
    nodes = [node("start", "start"), *steps, node("end", "end")]
    return {"name": name, "nodes": nodes, "inputs": list(inputs), "outputs": outputs or {},
            "edges": edges if edges is not None else [edge(a["id"], b["id"]) for a, b in zip(nodes, nodes[1:])]}


def input_field(id_, kind="text", **options):
    return {"id": id_, "label": id_, "type": kind, "required": True, **options}


def ref(collection, resource):
    return {"collection": collection, "id": resource["id"]}


class WorkflowAPI:
    def __init__(self, client, project_id):
        self.client = client
        self.headers = {"X-Project-Id": project_id}

    def request(self, method, path="", body=None):
        return self.client.request(method, BASE + path, headers=self.headers, json=body)

    def call(self, method, path="", body=None, *, status=200):
        r = self.request(method, path, body)
        assert r.status_code == status, f"{method} {path}: {r.status_code} {r.text}"
        return r.json() if status != 204 else None

    def create(self, graph):
        return self.call("POST", body=graph, status=201)

    def start(self, graph, **inputs):
        r = self.request("POST", f"/{graph['id']}/runs", {"inputs": inputs})
        assert r.status_code in (201, 202), r.text  # Both are valid acceptance semantics for this async operation.
        return r.json()["id"]

    def run(self, run_id):
        return self.call("GET", f"/runs/{run_id}")

    def wait(self, run_id, state):
        deadline = time.monotonic() + 5
        while True:
            run = self.run(run_id)
            if run["status"] == state:
                return run
            assert run["status"] not in {"failed", "cancelled", "interrupted", "completed"}, run
            assert time.monotonic() < deadline, run
            time.sleep(0.02)

    def control(self, run_id, action, **payload):
        return self.request("POST", f"/runs/{run_id}/control", {"action": action, "payload": payload})

    def agent(self, method, path, body=None, *, status=200):
        response = self.client.request(method, "/api/v1/agents" + path, json=body,
                                       headers={**self.headers, "X-Workbench-Agent": "1"})
        assert response.status_code == status, response.text
        return response.json() if status != 204 else None


class ScriptedProvider:
    id = "omp"
    commands = ("omp",)
    capabilities = dict(streaming=True, resume=True, interrupt=True, approval=True, modelSelection=True)
    fields = [dict(id="model", label="模型", type="string", allowCustom=True),
              dict(id="effort", label="思考强度", type="select", options=["low", "high"]),
              dict(id="approvalMode", label="原生审批", type="select", options=["always-ask", "always-ask-cached"],
                   apply="restart")]

    def __init__(self, audit=None):
        self.audit = audit
        self.turns = []
        self.decisions = []
        self.connections = []

    async def open(self, executable, cwd, state_dir, native_id, config, emit):
        driver = ScriptedDriver(self, native_id or uuid4().hex, emit)
        self.connections.append(("open", driver.native_id))
        return driver


class ScriptedDriver:
    def __init__(self, provider, native_id, emit):
        self.provider = provider
        self.native_id = native_id
        self.emit = emit
        self.gate = asyncio.Event()
        self.stopped = False

    async def action(self, name, data):
        if name != "state":
            raise NotImplementedError
        return {}

    async def send(self, text, attachments):
        turn = {"text": text, "native_id": self.native_id}
        self.provider.turns.append(turn)
        if self.provider.audit is not None:
            with self.provider.audit.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(turn) + "\n")

        request_id = f"approval-{len(self.provider.turns)}"
        if "[hold]" in text or "[approval]" in text:
            self.gate.clear()
            if "[approval]" in text:
                self.request_id = request_id
                await self.emit("approval.request", {"requestId": request_id, "description": "测试原生权限",
                                "options": [{"id": "native-yes", "label": "允许"}, {"id": "native-no", "label": "拒绝"}]})
            await self.gate.wait()
            if self.stopped:
                return

        if "[json-retry]" in text:
            answer = '{"passed":"false"}' if len(self.provider.turns) == 1 else '{"passed":false,"count":0}'
        elif '"body": "string"' in text and '"meta": "object"' in text:
            answer = json.dumps({"body": "模型起草的人物正文。", "meta": {"aliases": ["初稿别称"], "summary": "模型摘要"}})
        else:
            answer = f"## 稳定草稿 {len(self.provider.turns)}\n\n潮声从城外传来。"
        common = {"messageId": f"reply-{request_id}", "role": "assistant"}
        await self.emit("message.start", common)
        await self.emit("text.delta", {**common, "text": answer})
        await self.emit("message.end", {**common, "text": answer})

    async def approve(self, request_id, option_id):
        assert request_id == self.request_id and option_id in {"native-yes", "native-no"}
        self.provider.decisions.append((request_id, option_id))
        await self.emit("approval.resolved", {"requestId": request_id,
                        "outcome": "approved" if option_id == "native-yes" else "denied"})
        self.gate.set()

    async def cancel(self):
        self.stopped = True
        self.gate.set()

    async def close(self):
        await self.cancel()
        self.provider.connections.append(("close", self.native_id))


def scripted_app(state, *, audit=None):
    app = create_app(state)
    registry = app.state.agents.registry
    provider = registry.adapters["omp"] = ScriptedProvider(audit)
    registry.resolve = lambda name: Path(sys.executable) if name == "omp" else None
    return app, provider


def scripted_asgi_app():
    return scripted_app(None)[0]


def _serve(state, audit, ready):
    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if not self.should_exit:
                ready.send(sockets[0].getsockname()[1])

    try:
        app, _ = scripted_app(state, audit=audit)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            Server(uvicorn.Config(app, lifespan="on", log_level="warning")).run(sockets=[listener])
    finally:
        ready.close()


@contextmanager
def running_server(state, audit):
    """Kill the actual server process on exit, without calling workflow shutdown."""
    ctx = multiprocessing.get_context("spawn")
    receive, send = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_serve, args=(state, audit, send))
    process.start()
    send.close()
    try:
        assert receive.poll(10), f"Workflow test server failed to start (exit={process.exitcode})"
        try:
            port = receive.recv()
        except EOFError:
            raise AssertionError(f"Workflow test server died during startup (exit={process.exitcode})") from None
        yield f"http://127.0.0.1:{port}"
    finally:
        receive.close()
        if process.is_alive():
            process.kill()
        process.join(5)
        assert not process.is_alive(), "Workflow test server survived teardown"
        process.close()
