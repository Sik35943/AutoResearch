"""Concurrency proofs use synchronization barriers, never elapsed-time guesses."""

import asyncio
import json
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

from autoresearch.backends.base import BackendError, BackendErrorKind
from autoresearch.backends.mock import MockBackend
from autoresearch.config import MachineConfig, register_project
from autoresearch.engine import progress
from autoresearch.engine.guardrails import checkpoint, get_checkpoint
from autoresearch.engine.runner import Runner
from autoresearch.server.app import create_app
from autoresearch.storage.capsule import (
    create_capsule,
    load_manifest,
    manifest_bytes,
    pack_capsule,
    unpack_capsule,
)
from autoresearch.storage.db import connect, decode_row, state, transaction


def proposal(name):
    return {
        "title": name,
        "epistemic_move": "DEEP_DERIVATION",
        "niche_tag": name,
        "hypothesis": "Test " + name,
    }


def init(names="ABC"):
    return {
        "initial_axioms": [],
        "known_barriers": [],
        "hidden_assumptions": [],
        "branches": [proposal(k) for k in names],
    }


def split(*children):
    return {
        "outcome": "SPAWN_CHILDREN",
        "child_branches": [proposal(k) for k in children],
        "summary_markdown": "parent evidence " + children[0],
    }


def done(label):
    return {
        "outcome": "SUBMIT_CANDIDATE",
        "summary_markdown": label,
        "candidate_cards": [
            {"tier": "L1", "card_type": "idea", "statement": label, "title": label}
        ],
    }


@pytest.fixture
def root(tmp_path, manifest):
    # Legacy V1 orchestration regression test
    manifest.execution.architecture.mode = "v1_legacy"
    manifest.execution.enabled_tools.exa_search = False
    return create_capsule(tmp_path / "tree.arproj", manifest)


def runner(root, backend, count=3):
    return Runner(root, backend, MachineConfig(tools={"max_parallel_workers": count}))


def query(root, sql):
    with closing(connect(root)) as db:
        return [decode_row(row) for row in db.execute(sql)]


async def test_live_parallel_settings_expand_then_drain_without_restart(root):
    register_project(root)
    started = {name: asyncio.Event() for name in "ABCD"}
    release = asyncio.Event()
    active = set()
    arrivals = []

    async def script(spec, req):
        data = json.loads(req.prompt)
        if req.role == "director":
            if data["step"] == "AXIOM_INIT":
                return init("ABCD")
            return {"completed": True, "summary_markdown": "done"}
        name = data["branch"]["title"]
        active.add(name)
        arrivals.append(active.copy())
        started[name].set()
        if name in "AB":
            await release.wait()
        # Give the scheduler a chance to fill any additional slots.
        await asyncio.sleep(0)
        active.remove(name)
        return done(name)

    app = create_app(backend=MockBackend(script))
    project = load_manifest(root).project_id
    path = "/api/system/config"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        settings = (await client.get(path)).json()

        async def resize(count):
            settings["tools"]["max_parallel_workers"] = count
            response = await client.put(path, json=settings)
            assert response.status_code == 200, response.text

        await resize(1)
        assert (await client.post(f"/api/projects/{project}/run")).status_code == 202
        _, task, _ = app.state.jobs[project]
        try:
            await asyncio.wait_for(started["A"].wait(), 5)
            assert active == {"A"}
            await resize(2)
            await asyncio.wait_for(started["B"].wait(), 5)
            assert active == {"A", "B"}
            short = (await client.get(f"/api/projects/{project}/activity?limit=1")).json()
            assert short["items"][0]["branch_id"] == "B-002"
            assert [x["branch_id"] for x in short["active"]] == ["B-001"]
            await resize(1)
            assert (await client.get(path)).json()["tools"]["max_parallel_workers"] == 1
        finally:
            release.set()
            await asyncio.wait_for(task, 5)
    assert arrivals == [{"A"}, {"A", "B"}, {"C"}, {"D"}]
    with closing(connect(root)) as db:
        assert state(db)["status"] == "COMPLETED"
        assert state(db)["iteration"] == 4


@pytest.mark.parametrize("per_branch", [False, True])
async def test_live_model_change_preserves_active_author_and_switches_new_calls(root, per_branch):
    register_project(root)
    entered = asyncio.Event()
    release = asyncio.Event()
    seen = []

    async def script(spec, req):
        data = json.loads(req.prompt)
        seen.append((req.role, spec.model))
        if req.role == "director":
            if data["step"] == "AXIOM_INIT":
                return init("AB")
            return {"completed": True, "summary_markdown": "done"}
        title = data["branch"]["title"]
        if title == "A":
            entered.set()
            await release.wait()
        return done(title)

    app = create_app(backend=MockBackend(script))
    manifest = load_manifest(root)
    project = manifest.project_id
    base = f"/api/projects/{project}"
    old = manifest.model_policy.model_dump(mode="json")
    pin = {"backend": "agy_cli", "model": "gemini-next", "reasoning_effort": "high"}
    new = {**old, "default": pin}
    if per_branch:
        new = {
            **old,
            "branch_overrides": {
                "B-001": {"explorer": {**pin, "model": "next-a"}},
                "B-002": {"explorer": pin},
            },
        }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        config = (await api.get("/api/system/config")).json()
        config["tools"]["max_parallel_workers"] = 1
        await api.put("/api/system/config", json=config)
        await api.post(base + "/run")
        _, task, _ = app.state.jobs[project]
        try:
            await asyncio.wait_for(entered.wait(), 5)
            payload = {"expected": old, "policy": new}
            response = await api.put(base + "/model-policy", json=payload)
            assert response.status_code == 200, response.text
            assert (await api.put(base + "/model-policy", json=payload)).status_code == 409
            assert not task.done()
            assert (
                load_manifest(root).model_policy.for_role("explorer", "B-002").model
                == "gemini-next"
            )
        finally:
            release.set()
            await asyncio.wait_for(task, 6)
        assert seen == [
            ("director", "pinned-1"),
            ("explorer", "pinned-1"),
            ("explorer", "gemini-next"),
            ("director", "pinned-1" if per_branch else "gemini-next"),
        ]
        assert "已手动切换模型" in (await api.get(base + "/activity")).text
    with closing(connect(root)) as db:
        assert state(db)["status"] == "COMPLETED"
        assert get_checkpoint(db, "policy") == new
        assert dict(db.execute("SELECT title,provenance_model FROM blackboard_cards")) == {
            "A": "pinned-1",
            "B": "gemini-next",
        }
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE event_type='MODEL_POLICY_CHANGED'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize(
    "native,remaining,after_tool", [(True, 95, False), (False, 1, False), (False, 95, True)]
)
async def test_switch_while_branch_quota_check_is_pending(
    root, monkeypatch, native, remaining, after_tool
):
    manifest = load_manifest(root)
    manifest.execution.codex_reserve_percent = 10
    manifest.execution.max_iterations = 1
    manifest.model_policy = {
        "default": manifest.model_policy.default,
        "role_overrides": {"director": {"backend": "http_api", "model": "guide"}},
    }
    (root / "manifest.yaml").write_bytes(manifest_bytes(manifest))
    register_project(root)
    base = f"/api/projects/{manifest.project_id}"
    entered = asyncio.Event()
    release = asyncio.Event()

    async def quota(cfg, pin):
        if after_tool and len(backend.calls) == 1:
            return 95  # Admit the first round before switching during the second preflight.
        entered.set()
        await release.wait()
        return remaining

    monkeypatch.setattr(progress, "subscription_remaining", quota)
    tool = {"tool_call": {"name": "local_references", "input": "example"}}
    backend = MockBackend([init("AB"), tool, done("A")] if after_tool else [init("AB"), done("A")])
    backend.supports_native = native
    app = create_app(backend=backend)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        await api.post(base + "/run")
        _, task, _ = app.state.jobs[manifest.project_id]
        try:
            await asyncio.wait_for(entered.wait(), 5)
            old = manifest.model_policy.model_dump(mode="json")
            new = {
                **old,
                "branch_overrides": {
                    "B-001": {"explorer": {"backend": "http_api", "model": "new"}}
                },
            }
            response = await api.put(base + "/model-policy", json={"expected": old, "policy": new})
            assert response.status_code == 200, response.text
        finally:
            release.set()
            await asyncio.wait_for(task, 5)
    expected = ["pinned-1", "pinned-1"] if after_tool else ["new"]
    assert [s.model for s, req in backend.calls] == ["guide", *expected]
    assert not any(req.native for _, req in backend.calls)
    assert len(query(root, "SELECT seq FROM events WHERE event_type='QUOTA_CHECKED'")) == (
        2 if after_tool else 0
    )
    assert query(root, "SELECT provenance_model FROM blackboard_cards") == [
        {"provenance_model": expected[-1]}
    ]


async def test_manifest_write_failure_during_initialization_cannot_restore_old_policy(
    root, monkeypatch
):
    from autoresearch.storage import db as storage

    manifest = load_manifest(root)
    register_project(root)
    base = f"/api/projects/{manifest.project_id}"
    entered = asyncio.Event()
    release = asyncio.Event()

    async def seed(spec, req):
        entered.set()
        await release.wait()
        return init("AB")

    def locked(path, data):
        raise PermissionError("manifest temporarily in use")

    old = manifest.model_policy.model_dump(mode="json")
    new = {**old, "default": {**old["default"], "model": "next"}}
    app = create_app(backend=MockBackend(seed))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        await api.post(base + "/run")
        _, task, _ = app.state.jobs[manifest.project_id]
        try:
            await asyncio.wait_for(entered.wait(), 5)
            with monkeypatch.context() as patch:
                patch.setattr(storage, "atomic_write", locked)
                response = await api.put(
                    base + "/model-policy", json={"expected": old, "policy": new}
                )
                assert response.status_code == 503
                assert "已写入检查点" in response.text
        finally:
            release.set()
            await asyncio.wait_for(task, 5)
    assert len(app.state.backend.calls) == 1
    with closing(connect(root)) as db:
        assert state(db)["status"] == "PAUSED"
        assert get_checkpoint(db, "policy") == new
    assert load_manifest(root).model_policy.model_dump(mode="json") == new


async def test_batch_agent_pins_route_parallel_branches_and_their_reviews(root, monkeypatch):
    # Start with a pre-branch-policy checkpoint, then configure two siblings differently.
    manifest = load_manifest(root)
    manifest.execution.agy_reserve_percent = 5
    (root / "manifest.yaml").write_bytes(manifest_bytes(manifest))
    old = manifest.model_policy.model_dump(mode="json")
    old.pop("branch_overrides")
    with closing(connect(root)) as db:
        checkpoint(db, "policy", old)

    def seed(spec, req):
        Runner(root).pause()
        return init()

    assert (await runner(root, MockBackend(seed)).run())["status"] == "PAUSED"
    register_project(root)
    base = f"/api/projects/{manifest.project_id}"
    common = {"backend": "http_api", "model": "shared", "reasoning_effort": "medium"}
    author = {"backend": "agy_cli", "model": "agent-a", "reasoning_effort": "high"}
    policy = {
        **old,
        "role_overrides": {"explorer": common, "director": {**common, "model": "guide"}},
        "branch_overrides": {
            "B-001": {"explorer": author, "critic": {**common, "model": "review-a"}},
            "B-002": {
                "explorer": {**common, "model": "agent-b"},
                "harvester": {**common, "model": "salvage-b"},
            },
        },
    }
    with TestClient(create_app()) as api:
        url = base + "/model-policy"
        response = api.put(url, json={"expected": old, "policy": policy})
        assert response.status_code == 200, response.text
        saved = response.json()
        assert api.put(url, json={"expected": old, "policy": old}).status_code == 409
        event = api.get(base + "/activity").json()["items"][0]
        assert "B-001 · 探索" in event["report"] and "review-a" in event["report"]
        assert "B-002 · 成果回收" in event["report"]
    with closing(connect(root)) as db:
        assert get_checkpoint(db, "policy") == saved
    assert load_manifest(root).model_policy.model_dump(mode="json") == saved

    checks = []
    started = set()
    ready = asyncio.Event()
    proof = "assert 2 + 2 == 4"

    async def quota(cfg, pin):
        checks.append(pin.model_dump())
        return 90

    async def script(spec, req):
        if req.role == "explorer":
            started.add(req.branch_id)
            if len(started) == 3:
                ready.set()
            await ready.wait()
            if req.branch_id == "B-001":
                assert req.native
                return "A finite identity.\n" + proof
            assert not req.native
            if req.branch_id == "B-002":
                return {"outcome": "DEAD_END", "summary_markdown": "blocked"}
            return done("C")
        if req.role == "organizer":
            answer = done("A")
            answer["candidate_cards"][0].update(tier="L2", repro_script=proof)
            return answer
        if req.role == "critic":
            return {"verdict": "PROMOTE_L2", "reason": "exact"}
        if req.role == "harvester":
            return {"candidate_cards": done("B")["candidate_cards"]}
        assert req.role == "director"
        return {"completed": True, "summary_markdown": "done"}

    monkeypatch.setattr(progress, "subscription_remaining", quota)
    backend = MockBackend(script)
    backend.supports_native = True
    result = await asyncio.wait_for(runner(root, backend).resume(), 12)
    assert result["status"] == "COMPLETED", result
    assert checks == [author, author]
    assert {(req.branch_id, req.role): pin.model for pin, req in backend.calls} == {
        ("B-001", "explorer"): "agent-a",
        ("B-001", "organizer"): "agent-a",
        ("B-001", "critic"): "review-a",
        ("B-002", "explorer"): "agent-b",
        ("B-002", "harvester"): "salvage-b",
        ("B-003", "explorer"): "shared",
        (None, "director"): "guide",
    }
    cards = {c["title"]: c for c in query(root, "SELECT * FROM blackboard_cards")}
    assert cards["A"]["verification_evidence"]["critic"]["model"] == "review-a"
    assert {key: c["provenance_model"] for key, c in cards.items()} == {
        "A": "agent-a",
        "B": "salvage-b",
        "C": "shared",
    }
    with TestClient(create_app()) as api:
        cleared = {**saved, "branch_overrides": {}}
        assert api.put(url, json={"expected": saved, "policy": cleared}).status_code == 200
        assert "继承角色设置" in api.get(base + "/activity").json()["items"][0]["report"]
    assert load_manifest(root).model_policy.for_role("explorer", "B-001").model == "shared"


async def test_horizontal_and_vertical_work_while_siblings_are_still_running(root):
    arrivals = set()
    all_started = asyncio.Event()
    deep = asyncio.Event()
    release = asyncio.Event()

    async def script(spec, req):
        data = json.loads(req.prompt)
        if req.role == "director":
            return (
                init()
                if data["step"] == "AXIOM_INIT"
                else {
                    "completed": not any(b["status"] == "PENDING" for b in data["branches"]),
                    "summary_markdown": "review remaining children",
                }
            )
        name = data["branch"]["title"]
        arrivals.add(name)
        if {"A", "B", "C"} <= arrivals:
            all_started.set()
        if name == "A":
            await all_started.wait()
            return split("A.1")
        if name == "A.1":
            assert data["parents"][0]["summary"] == "parent evidence A.1"
            return split("A.1.1", "A.1.2")
        if name == "A.1.1":
            assert data["parents"][0]["id"] == "B-001.1"
            deep.set()
        await release.wait()
        return done(name)

    run = runner(root, MockBackend(script))
    task = asyncio.create_task(run.run())
    try:
        await asyncio.wait_for(deep.wait(), 6)
        assert not task.done()
        with closing(connect(root)) as db:
            assert set(state(db)["active_branch_ids"]) == {"B-002", "B-003", "B-001.1.1"}
            assert state(db)["iteration"] == 2
        register_project(root)
        with TestClient(create_app()) as api:
            base = "/api/projects/" + load_manifest(root).project_id
            tree = api.get(base + "/tree").json()
            assert {"source": "B-001.1", "target": "B-001.1.2"} in tree["edges"]
            items = api.get(base + "/activity?role=explorer").json()["items"]
            assert {x["branch_id"] for x in items if x["status"] == "active"} == {
                "B-002",
                "B-003",
                "B-001.1.1",
            }
    finally:
        release.set()
        result = await asyncio.wait_for(task, 8)
    assert result["status"] == "COMPLETED", result
    assert result["iteration"] == 6 and len(arrivals) == 6
    cards = query(root, "SELECT * FROM blackboard_cards")
    assert len({c["id"] for c in cards}) == len(cards) == 4
    assert not result["active_branch_ids"]
    with TestClient(create_app()) as api:
        items = api.get(base + "/activity?role=explorer").json()["items"]
        assert all(item["status"] == "done" for item in items)
        assert all(
            next(n["title"] for n in tree["nodes"] if n["id"] == item["branch_id"])
            in item["report"]
            for item in items
            if item["branch_id"] in ("B-002", "B-003")
        )


async def test_explicit_interrupt_preserves_parallel_steps_for_resume(root):
    register_project(root)
    entered = asyncio.Event()
    calls = []
    cancelled = []

    async def slow(spec, req):
        assert req.cli_timeout_mode == "unlimited"
        if req.role == "director":
            return init("AB")
        name = json.loads(req.prompt)["branch"]["title"]
        calls.append(name)
        if len(calls) == 2:
            entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(name)

    app = create_app(backend=MockBackend(slow))
    base = "/api/projects/" + load_manifest(root).project_id
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        config = (await client.get("/api/system/config")).json()
        config["tools"]["max_parallel_workers"] = 2
        await client.put("/api/system/config", json=config)
        assert (await client.post(base + "/run")).status_code == 202
        await asyncio.wait_for(entered.wait(), 5)
        assert (await client.post(base + "/interrupt")).status_code == 409
        assert (await client.post(base + "/pause")).json()["status"] == "PAUSING"
        response = await asyncio.wait_for(client.post(base + "/interrupt"), 5)
        assert response.json()["status"] == "PAUSED"
        assert sorted(cancelled) == ["A", "B"]
        assert len(query(root, "SELECT key FROM checkpoints WHERE key GLOB 'inflight:*'")) == 2
        assert not query(root, "SELECT * FROM branches WHERE status='ACTIVE'")
    backend = MockBackend([done("A"), done("B"), {"completed": True, "summary_markdown": "ok"}])
    assert (await runner(root, backend).resume())["status"] == "COMPLETED"


async def test_concurrent_pause_saves_independent_steps_and_resume_after_move(root, tmp_path):
    gate = asyncio.Event()
    release = asyncio.Event()
    seen = []

    async def script(spec, req):
        if req.role == "director":
            return init()
        name = json.loads(req.prompt)["branch"]["title"]
        seen.append(name)
        if len(seen) == 3:
            gate.set()
        await release.wait()
        return {"outcome": "DEAD_END", "summary_markdown": "notes " + name}

    run = runner(root, MockBackend(script))
    task = asyncio.create_task(run.run())
    await asyncio.wait_for(gate.wait(), 5)
    assert run.pause()["status"] == "PAUSING"
    release.set()
    result = await asyncio.wait_for(task, 6)
    assert result["status"] == "PAUSED" and result["iteration"] == 0
    assert len(query(root, "SELECT key FROM checkpoints WHERE key GLOB 'inflight:*'")) == 3
    assert len(query(root, "SELECT key FROM checkpoints WHERE key GLOB 'next_action:*'")) == 3
    assert not query(root, "SELECT id FROM blackboard_cards")
    other = unpack_capsule(pack_capsule(root, tmp_path / "tree.zip"), tmp_path / "copy")
    visited = []

    async def recover(spec, req):
        if req.role == "director":
            return {"completed": True, "summary_markdown": "done"}
        assert req.role == "harvester"
        data = json.loads(req.prompt)
        assert data["private_notes"] == "notes " + data["branch"]["title"]
        visited.append(data["branch"]["id"])
        return {"candidate_cards": []}

    result = await runner(other, MockBackend(recover), 2).resume()
    assert result["status"] == "COMPLETED" and result["iteration"] == 3, result
    assert len(set(visited)) == 3
    assert not query(
        other, "SELECT key FROM checkpoints WHERE key GLOB 'inflight:*' OR key GLOB 'next_action:*'"
    )


async def test_first_error_fences_all_workers_and_preserves_resumption(root):
    blocked = asyncio.Event()
    cancelled = asyncio.Event()

    async def script(spec, req):
        if req.role == "director":
            return init("AB")
        data = json.loads(req.prompt)
        if data["branch"]["title"] == "A":
            blocked.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        await blocked.wait()
        raise BackendError(BackendErrorKind.RATE_LIMITED, "HTTP 429", spec.backend, spec.model)

    result = await asyncio.wait_for(runner(root, MockBackend(script)).run(), 5)
    assert result["status"] == "PAUSED_ON_ERROR" and cancelled.is_set()
    assert not result["active_branch_ids"] and result["iteration"] == 0
    assert {x["status"] for x in query(root, "SELECT status FROM branches")} == {"INTERRUPTED"}
    assert not query(root, "SELECT id FROM blackboard_cards")
    assert query(root, "SELECT branch_id FROM events WHERE event_type='RUN_HALTED_ON_ERROR'") == [
        {"branch_id": "B-002"}
    ]
    recovered = await runner(
        root, MockBackend([done("A"), done("B"), {"completed": True, "summary_markdown": "done"}])
    ).resume()
    assert recovered["status"] == "COMPLETED" and recovered["iteration"] == 2, recovered


async def test_quota_drains_other_live_call_and_never_starts_c(root, monkeypatch):
    m = load_manifest(root)
    m.execution.codex_reserve_percent = 10
    (root / "manifest.yaml").write_bytes(manifest_bytes(m))
    seen = []
    waiting = asyncio.Event()
    low = asyncio.Event()
    release = asyncio.Event()

    async def quota(cfg, spec):
        if waiting.is_set():
            low.set()
            return 5
        return 90

    monkeypatch.setattr(progress, "subscription_remaining", quota)

    async def respond(spec, req):
        if req.role == "director":
            return init()
        name = json.loads(req.prompt)["branch"]["title"]
        seen.append(name)
        waiting.set()
        await release.wait()
        return done(name)

    task = asyncio.create_task(runner(root, MockBackend(respond), 2).run())
    await asyncio.wait_for(low.wait(), 4)
    assert not task.done()
    release.set()
    result = await task
    assert result["status"] == "PAUSED" and result["iteration"] == 1, result
    assert seen == ["A"]
    with closing(connect(root)) as db:
        assert get_checkpoint(db, "pause_reason") == "quota_reserve"
        assert get_checkpoint(db, "inflight:B-002")["branch_id"] == "B-002"


async def test_director_can_add_a_deeper_child_and_a_new_root(root):
    reviews = 0

    async def script(spec, req):
        nonlocal reviews
        data = json.loads(req.prompt)
        if data["step"] == "AXIOM_INIT":
            return init("AB")
        if req.role == "director":
            reviews += 1
            if reviews == 1:
                return {
                    "branches": [
                        {**proposal("follow"), "parent_id": "B-002"},
                        proposal("independent"),
                    ],
                    "summary_markdown": "extend",
                }
            return {"completed": True, "summary_markdown": "end"}
        return done(data["branch"]["title"])

    result = await runner(root, MockBackend(script)).run()
    assert result["status"] == "COMPLETED", result
    assert query(root, "SELECT id,parent_id FROM branches WHERE title='follow'") == [
        {"id": "B-002.1", "parent_id": "B-002"}
    ]
    assert query(root, "SELECT parent_id FROM branches WHERE title='independent'") == [
        {"parent_id": None}
    ]


async def test_director_synthesis_requires_real_sources_and_can_resume(root):
    child = {**proposal("combined"), "epistemic_move": "SYNTHESIS", "merged_from": ["B-002"]}
    review = {"summary_markdown": "review", "branches": [child]}
    backend = MockBackend([init("AB"), done("A"), done("B"), review])
    result = await runner(root, backend, 1).run()
    assert result["last_error_code"] == "schema_violation"
    assert not query(root, "SELECT id FROM branches WHERE title='combined'")
    fixed = {**review, "branches": [{**child, "parent_id": "B-001"}]}
    backend = MockBackend([fixed, done("combined"), {"completed": True, "summary_markdown": "ok"}])
    result = await runner(root, backend, 1).resume()
    assert result["status"] == "COMPLETED", result
    assert backend.calls[1][1].role == "synthesizer"
    assert [p["id"] for p in json.loads(backend.calls[1][1].prompt)["parents"]] == [
        "B-001",
        "B-002",
    ]


async def test_old_checkpoint_migrates_without_calling_author_again(root):
    async def respond(spec, req):
        if req.role == "director":
            return init("AB")
        Runner(root).pause()
        return {"outcome": "DEAD_END", "summary_markdown": "old draft"}

    result = await runner(root, MockBackend(respond), 1).run()
    assert result["status"] == "PAUSED"
    with closing(connect(root)) as db, transaction(db):
        checkpoint(db, "inflight", get_checkpoint(db, "inflight:B-001"))
        db.execute(
            "DELETE FROM checkpoints WHERE key GLOB 'inflight:*' OR key GLOB 'next_action:*'"
        )
    calls = MockBackend(
        [{"candidate_cards": []}, done("B"), {"completed": True, "summary_markdown": "done"}]
    )
    result = await runner(root, calls, 1).resume()
    assert result["status"] == "COMPLETED", result
    assert calls.calls[0][1].role == "harvester"


async def test_parallel_critics_and_child_citations(root):
    critics = set()
    both = asyncio.Event()
    first_done = asyncio.Event()

    async def answer(spec, req):
        data = json.loads(req.prompt)
        if req.role == "director":
            if data["step"] == "AXIOM_INIT":
                return init("AB")
            return {"completed": True, "summary_markdown": "all checked"}
        if req.role == "critic":
            name = data["candidate"]["title"]
            assert "previous_notes" not in data and data["sandbox"]["exit_code"] == 0
            critics.add(req.workdir)
            if len(critics) == 2:
                both.set()
            await both.wait()
            if name == "A":
                await first_done.wait()
            else:
                first_done.set()
            return {"verdict": "PROMOTE_L2", "reason": "checked " + name}
        name = data["branch"]["title"]
        if name == "child":
            assert data["parents"][0]["id"] == "B-001"
            assert "A" in [card["title"] for card in data["cards"]]
            return done("child")
        output = done(name)
        output["candidate_cards"][0].update(tier="L2", repro_script=f"assert len('{name}') == 1")
        if name == "A":
            output["child_branches"] = [proposal("child")]
        return output

    result = await asyncio.wait_for(runner(root, MockBackend(answer), 2).run(), 12)
    assert result["status"] == "COMPLETED" and result["iteration"] == 3, result
    assert len(critics) == 2
    cards = query(
        root, "SELECT id,title,verification_evidence_json FROM blackboard_cards WHERE tier='L2'"
    )
    assert len(cards) == 2 and len({c["id"] for c in cards}) == 2
    for c in cards:
        assert c["verification_evidence"]["critic"]["reason"] == "checked " + c["title"]
    assert query(root, "SELECT card_id FROM branch_cards WHERE branch_id='B-001.1'") == [
        {"card_id": next(c["id"] for c in cards if c["title"] == "A")}
    ]


async def test_iteration_budget_reserved_across_parallel_slots(root):
    m = load_manifest(root)
    m.execution.max_iterations = 2
    (root / "manifest.yaml").write_bytes(manifest_bytes(m))
    barrier = asyncio.Barrier(2)

    async def reply(spec, req):
        if req.role == "director":
            return init("ABC")
        await barrier.wait()
        return done(json.loads(req.prompt)["branch"]["title"])

    result = await asyncio.wait_for(runner(root, MockBackend(reply), 3).run(), 5)
    assert result["status"] == "PAUSED" and result["iteration"] == 2, result
    assert query(root, "SELECT id FROM branches WHERE status='PENDING'") == [{"id": "B-003"}]
