import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from autoresearch.backends.agy_cli import _extract_payload
from autoresearch.backends.base import AgentInvocation, BackendError, parse_result
from autoresearch.config import register_project
from autoresearch.engine.activity import usage_from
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
