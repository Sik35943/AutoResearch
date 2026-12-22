import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from autoresearch.backends.agy_cli import _extract_payload
from autoresearch.backends.base import AgentInvocation, BackendError, parse_result
from autoresearch.config import MachineConfig, register_project
from autoresearch.engine.activity import CallTrace, usage_from
from autoresearch.engine.prompts import Context
from autoresearch.engine.runner import Runner
from autoresearch.server.app import create_app
from autoresearch.storage.capsule import create_capsule
from autoresearch.storage.db import connect, emit


@pytest.mark.parametrize(
    ("receipt", "expected"),
    [
        (
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 50,
                    "cached_input_tokens": 20,
                    "output_tokens": 30,
                    "reasoning_output_tokens": 22,
                },
            },
            80,
        ),
        (
            {
                "event": "result",
                "result": {
                    "usage": {
                        "input_tokens": 10,
                        "output_tokens": 8,
                        "thinking_tokens": 4,
                        "total_tokens": 22,
                    }
                },
            },
            22,
        ),
        (
            {
                "usageMetadata": {
                    "promptTokenCount": 70,
                    "candidatesTokenCount": 3,
                    "thoughtsTokenCount": 5,
                    "totalTokenCount": 78,
                }
            },
            78,
        ),
        ({"usage": {"prompt_tokens": 101, "completion_tokens": 8, "total_tokens": 109}}, 109),
        ({"usage": {"total_tokens": 0}}, 0),
        ({"usage": {"total_tokens": -1}}, None),
        ({"usage": {}}, None),
    ],
)
def test_receipts(receipt, expected):
    usage = usage_from(receipt)
    assert (usage["total"] if usage else None) == expected


def test_agy_wrapping_still_validates(tmp_path, manifest):
    spec = manifest.model_policy.default
    req = AgentInvocation(
        role="director",
        workdir=tmp_path,
        system_prompt="",
        prompt="",
        output_schema={"type": "object", "required": ["field"]},
    )
    for item in [
        {"response": "\ufeff" + '```json\n{"field":1}\n```'},
        {"structured_output": '{"field":1}'},
        {"structuredOutput": {"field": 1}},
    ]:
        assert parse_result(spec, req, _extract_payload(item, True), 1).structured_json == {
            "field": 1
        }
    with pytest.raises(BackendError):
        parse_result(spec, req, _extract_payload({"response": 'not valid {"field":1}'}, True), 1)


class Measured:
    async def invoke(self, spec, req, on_stream):
        data = json.loads(req.prompt)
        if data["step"] == "AXIOM_INIT":
            result = {
                "initial_axioms": ["A"],
                "known_barriers": [],
                "hidden_assumptions": [],
                "branches": [
                    {
                        "title": k,
                        "hypothesis": "idea",
                        "epistemic_move": "TOY_PROBE",
                        "niche_tag": k,
                    }
                    for k in "AB"
                ],
            }
        elif data["step"] == "EXPLORE":
            result = {
                "outcome": "SUBMIT_CANDIDATE",
                "summary_markdown": "An explicit result",
                "candidate_cards": [
                    {
                        "tier": "L1",
                        "title": "A bound",
                        "statement": "Test",
                        "card_type": "conjecture",
                    }
                ],
            }
        else:
            result = {"completed": True, "summary_markdown": "Reviewed both branches"}
        await on_stream(
            {"type": "item.updated", "item": {"type": "reasoning", "text": "MUST_NOT_BE_STORED"}}
        )
        event = {"type": "turn.completed", "usage": {"input_tokens": 23, "output_tokens": 7}}
        await on_stream(event)
        return parse_result(spec, req, json.dumps(result), 0.2, [event])


async def test_call_history_survives_restart_and_isolation(tmp_path, manifest):
    manifest.execution.enabled_tools.exa_search = False
    root = create_capsule(tmp_path / "one.arproj", manifest)
    register_project(root)
    report = await Runner(root, Measured()).run()
    assert report["status"] == "COMPLETED", report
    base = "/api/projects/" + manifest.project_id
    with TestClient(create_app()) as client:
        assert client.get("/api/projects").json()[0]["usage"] == {
            "total": 120,
            "reported": 4,
            "calls": 4,
        }
        page = client.get(base + "/activity?role=director&limit=1").json()
        (last,) = page["items"]
        assert last["report"].startswith("Reviewed both branches")
        assert len(last["briefs"]) == 2 and last["briefs"][0]["summary"] == "An explicit result"
        assert last["usage"] == {"input": 23, "output": 7, "total": 30}
        (first,) = client.get(
            base + "/activity?role=director&before=" + str(page["before"])
        ).json()["items"]
        assert "idea" in first["report"] and first["seq"] < last["seq"]
        assert "MUST_NOT_BE_STORED" not in client.get(base + "/events").text
        assert client.get("/api/projects/unknown/activity").status_code == 404


async def test_failed_json_usage_and_no_blackboard(capsule):
    class Broken:
        async def invoke(self, spec, req, on_stream):
            await on_stream({"event": "result", "result": {"usage": {"total_tokens": 95}}})
            return parse_result(spec, req, "", 1)

    register_project(capsule)
    from autoresearch.storage.capsule import load_manifest, manifest_bytes

    m = load_manifest(capsule)
    m.execution.enabled_tools.exa_search = False
    (capsule / "manifest.yaml").write_bytes(manifest_bytes(m))
    assert (await Runner(capsule, Broken()).run())["status"] == "PAUSED_ON_ERROR"
    with TestClient(create_app()) as client:
        base = "/api/projects/" + m.project_id
        hist = client.get(base + "/activity?role=director").json()
        assert hist["usage"]["total"] == 95 and hist["items"][0]["status"] == "failed"
        assert not client.get(base + "/blackboard").json()["cards"]


def test_legacy_unknown_usage(capsule, manifest):
    register_project(capsule)
    with closing(connect(capsule)) as db:
        emit(db, "AGENT_STARTED", {}, None, "director")
        emit(db, "RUN_HALTED_ON_ERROR", {"message": "invalid format"}, None, "director")
    with TestClient(create_app()) as client:
        history = client.get(f"/api/projects/{manifest.project_id}/activity").json()
        assert history["usage"]["reported"] == 0 and history["usage"]["calls"] == 1
        assert history["items"][1]["status"] == "failed"
        assert (
            history["items"][1]["usage"] is None
            and history["items"][1]["report"] == "invalid format"
        )


async def test_live_activity_is_public_and_scoped(capsule, manifest, monkeypatch):
    register_project(capsule)
    monkeypatch.setenv("OPENAI_API_KEY", "PRIVATE_KEY")
    with closing(connect(capsule)) as db:
        ctx = Context(capsule, db, manifest, MachineConfig())

        def begin(bid):
            seq = emit(db, "AGENT_STARTED", {"task": bid}, bid, "explorer")
            return CallTrace(ctx, seq, "explorer", bid)

        first = begin("B-001")
        second = begin("B-002")

        async def send(trace, kind, key, event="item.completed", **data):
            await trace.stream({"type": event, "item": {"type": kind, "id": key, **data}})

        await send(first, "reasoning", "1", text="PRIVATE_REASONING")
        await send(first, "agent_message", "2", phase="commentary", text="正在核对曲线 PRIVATE_KEY")
        await send(
            first,
            "command_execution",
            "3",
            "item.started",
            command="python scripts/test.py --key PRIVATE_ARGUMENT",
        )
        await send(second, "web_search", "3", query="marine cable detection")
        await send(
            first,
            "command_execution",
            "3",
            command="python scripts/test.py",
            aggregated_output="PRIVATE_OUTPUT",
            exit_code=0,
        )
        await send(first, "file_change", "4", changes=[{"path": "C:\\PRIVATE_PATH\\curve.md"}])
        await send(
            first,
            "collab_tool_call",
            "5",
            tool="spawn_agent",
            prompt="PRIVATE_PROMPT",
            receiver_thread_ids=["PRIVATE_ID"],
            agents_states={"PRIVATE_ID": {"status": "running", "message": "PRIVATE_CONTENT"}},
        )
        await send(
            first,
            "collab_tool_call",
            "6",
            tool="wait",
            agents_states={"PRIVATE_ID": {"status": "completed"}},
        )
        await send(
            second,
            "mcp_tool_call",
            "7",
            tool="exa_search",
            arguments={"key": "PRIVATE_ARG"},
            result={"text": "PRIVATE_RESULT"},
        )
        await send(second, "agent_message", "8", phase="final_answer", text="PRIVATE_UNVALIDATED")
        with TestClient(create_app()) as api:
            path = f"/api/projects/{manifest.project_id}"
            assert "PRIVATE_" not in api.get(path + "/events").text
            page = api.get(path + "/activity?role=explorer").json()
            b, a = page["items"]
            assert a["agents"] == {"1": "已完成"}
            assert a["commentary"].startswith("正在核对曲线")
            assert len(a["updates"]) == 5
            assert "test.py" in a["updates"][3]["summary"]
            assert a["updates"][3]["state"] == "done"
            assert "curve.md" in a["updates"][2]["summary"]
            assert "exa_search" in b["updates"][1]["summary"]
            assert "marine cable" in b["updates"][2]["summary"]
            assert "marine cable" not in str(a)
            for number in range(30):
                await send(second, "tool_call", str(number + 50), tool="exec_command")
            second.finish(report="checked")
            last = api.get(path + "/activity?limit=1").json()["items"][0]
            assert last["status"] == "done" and len(last["updates"]) == 24
