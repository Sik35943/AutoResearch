"""Use real CLI adapters with offline subprocesses. Never call an installed model."""

import json
import sys
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from autoresearch.backends import cli_utils
from autoresearch.backends.mock import MockBackend
from autoresearch.config import register_project
from autoresearch.engine.guardrails import get_checkpoint
from autoresearch.engine.runner import Runner
from autoresearch.server.app import create_app
from autoresearch.storage.capsule import (
    create_capsule,
    load_manifest,
    manifest_bytes,
    pack_capsule,
    unpack_capsule,
)
from autoresearch.storage.db import connect, decode_row

STAND_IN = r"""
import json, sys, uuid
from pathlib import Path
args=sys.argv[1:]
if '--help' in args:
    print('--model --input-format --output-format --sandbox --effort --disable-slash-commands --json-schema')
    sys.exit(0)
if '--version' in args:
    print('1.6.1')
    sys.exit(0)
agy='--input-format' in args
raw=sys.stdin.buffer.read().decode()
prompt=json.loads(raw)['message']['content'] if agy else raw
data=json.loads(prompt.split('\nReturn exactly one JSON object, without prose')[0].split('\n')[-1])
folder=Path(__file__).parent
schema='--output-schema' in args or '--json-schema' in args
resuming='--conversation' if agy else 'resume'
sid=args[args.index(resuming)+1] if resuming in args else str(uuid.uuid4())
if (folder/'wrong-session').exists() and resuming in args:
    sid=str(uuid.uuid4())
role=('manuscript' if 'compiler' in data else 'organizer' if 'author' in data else 'critic' if 'candidate' in data else
      'director' if data.get('step') in ('AXIOM_INIT','REVIEW') else 'explorer')
with (folder/'calls.jsonl').open('a',encoding='utf8') as log:
    log.write(json.dumps(dict(args=args,role=role,sid=sid,dir=str(Path.cwd()),data=data))+'\n')
if agy:
    print(json.dumps({'event':'init','conversation_id':sid,'init':{'model':'agent'}}),flush=True)
else:
    print(json.dumps({'type':'thread.started','thread_id':sid}),flush=True)
if role=='manuscript':
    assert not schema and resuming not in args
    result=r'\documentclass{article}\begin{document}Test\end{document}'
elif role=='director':
    assert not schema
    result='## Plan\nCompare two representations and test finite cases.'
elif role=='explorer':
    assert not schema and (agy or '--ephemeral' not in args)
    assert '--disable-slash-commands' not in args
    if not agy:
        assert 'agents.default_subagent_model=agent' in args
        assert 'agents.default_subagent_reasoning_effort=medium' in args
    assert 'native subagents' in prompt
    Path('scripts/probe.py').write_text('assert 2 + 2 == 4\nprint(42)',encoding='utf8')
    Path('derivation.tex').write_text('Derivation',encoding='utf8')
    if (folder/'pause').exists():
        import sqlite3
        with sqlite3.connect(Path.cwd().parents[2]/'state.sqlite') as db:
            db.execute("UPDATE run_state SET status='PAUSING'")
    result='## Research '+data['branch']['id']+'\nProof and results in scripts/probe.py.'
    if (folder/'tools').exists():
        if not data['tool_results']:
            result={'tool_call':{'name':'python_sandbox','input':'print(12345)'}}
        else:
            assert '12345' in data['tool_results'][0]['result']
    if (folder/'delegate').exists():
        info={'model':'different-model','type':'agent_spawn'}
        event={'event':'step_update','step_update':{'subagent_info':{'subagents':[info]}}} if agy else {'type':'item.started','item':info}
        print(json.dumps(event),flush=True)
elif role=='critic':
    assert schema and 'report' not in data and not list(Path.cwd().iterdir())
    assert data['sandbox']['stdout'].strip()=='42'
    result={'verdict':'PROMOTE_L2','reason':'Verified finite case'}
else:
    assert schema and (agy or '--ephemeral' in args)
    assert resuming not in args
    if data['author']=='director':
        result={'initial_axioms':['A'],'known_barriers':[],'hidden_assumptions':[],
                'branches':[dict(title=t,epistemic_move='TOY_PROBE',hypothesis=t,niche_tag=t) for t in 'AB']}
    else:
        assert Path('scripts/probe.py').exists()
        if (folder/'bad').exists():
            result='invalid JSON'
        elif (folder/'lineage.json').exists():
            assert data['current_branch_id']=='B-001'
            assert data['existing_branch_ids']==['B-001','B-002']
            sources=json.loads((folder/'lineage.json').read_text())
            result={'outcome':'SPAWN_CHILDREN','summary_markdown':'follow-ups',
                    'child_branches':[dict(title='Follow '+str(i),epistemic_move='SYNTHESIS',
                        hypothesis='preserved',niche_tag='lineage',merged_from=ids)
                        for i,ids in enumerate(sources)]}
        elif (folder/'continue').exists():
            result={'outcome':'CONTINUE','summary_markdown':'partial'}
        else:
            result={'outcome':'SUBMIT_CANDIDATE','summary_markdown':'finite proof',
                    'candidate_cards':[dict(tier='L2',title='Four',card_type='lemma',statement='2+2=4',
                    repro_script_uri=next(x['uri'] for x in data['files'] if x['name']=='scripts/probe.py'))]}
text=result if isinstance(result,str) else json.dumps(result)
if agy:
    print(json.dumps({'event':'result','result':{'response':text,'status':'SUCCESS','conversation_id':sid,'usage':{'total_tokens':13}}}))
else:
    Path(args[args.index('-o')+1]).write_text(text,encoding='utf8')
    print(json.dumps({'type':'turn.completed','usage':{'input_tokens':10,'output_tokens':3}}))
"""


@pytest.fixture(params=["codex_cli", "agy_cli"])
def native_project(request, tmp_path, monkeypatch, manifest):
    program = tmp_path / "stand in.py"
    program.write_text(STAND_IN, encoding="utf8")
    monkeypatch.setattr(cli_utils, "resolve_command", lambda binary: [sys.executable, str(program)])
    manifest.model_policy = {
        "default": {"backend": request.param, "model": "agent", "reasoning_effort": "medium"}
    }
    # Legacy V1 orchestration regression test
    manifest.execution.architecture.mode = "v1_legacy"
    manifest.execution.enabled_tools.exa_search = False
    manifest.execution.max_iterations = 1
    return create_capsule(tmp_path / "trial.arproj", manifest)


def calls(folder):
    return [
        json.loads(line)
        for line in (folder / "calls.jsonl").read_text(encoding="utf8").splitlines()
    ]


def extend(root, n):
    manifest = load_manifest(root)
    manifest.execution.max_iterations = n
    (root / "manifest.yaml").write_bytes(manifest_bytes(manifest))


async def test_save_first_and_retry_only_organizer(native_project, tmp_path):
    root = native_project
    (tmp_path / "bad").touch()
    report = await Runner(root).run()
    assert (
        report["status"] == "PAUSED_ON_ERROR" and report["last_error_code"] == "schema_violation"
    ), report
    assert [x["role"] for x in calls(tmp_path)] == [
        "director",
        "organizer",
        "explorer",
        "organizer",
    ]
    directory = root / "branches/B-001"
    (draft,) = directory.glob("research/*/report.md")
    assert draft.read_text().startswith("## Research")
    assert (draft.parent / "files/derivation.tex").is_file()
    assert not list((root / "blackboard/L2").iterdir())
    with closing(connect(root)) as db:
        assert get_checkpoint(db, "next_action")["role"] == "organizer"
        assert db.execute("SELECT count(*) FROM blackboard_cards").fetchone()[0] == 0
        events = [decode_row(row) for row in db.execute("SELECT * FROM events ORDER BY seq")]
        write = next(
            e for e in events if e["branch_id"] == "B-001" and e["event_type"] == "RESEARCH_SAVED"
        )
        editor = next(
            e
            for e in events
            if e["branch_id"] == "B-001"
            and e["event_type"] == "AGENT_STARTED"
            and e["actor_role"] == "organizer"
        )
        assert write["seq"] < editor["seq"]
    (tmp_path / "bad").unlink()
    (directory / "draft/scripts/probe.py").write_text("raise SystemExit(1)", encoding="utf8")
    result = await Runner(root).resume()
    assert result["status"] == "PAUSED" and result["iteration"] == 1, result
    assert [x["role"] for x in calls(tmp_path)[4:]] == ["organizer", "critic"]
    assert (root / "blackboard/L2/L2-001.md").exists()
    register_project(root)
    with TestClient(create_app()) as client:
        base = "/api/projects/" + load_manifest(root).project_id
        node = client.get(base + "/branches/B-001").json()
        assert node["reports"][0]["content"] == draft.read_text()
        assert client.get(base + "/activity").json()["usage"]["total"] == 6 * 13


async def test_synthesis_sources_on_organizer_resume(native_project, tmp_path):
    root = native_project
    path = tmp_path / "lineage.json"
    path.write_text(json.dumps([["B-999"]]))
    failed = await Runner(root).run()
    assert failed["status"] == "PAUSED_ON_ERROR"
    assert failed["last_error_code"] == "schema_violation"
    assert "Unknown synthesis parent" in failed["last_error_message"]
    assert len(calls(tmp_path)) == 4
    with closing(connect(root)) as db:
        assert get_checkpoint(db, "inflight:B-001")["calls"] == []
        assert db.execute("SELECT count(*) FROM branches").fetchone()[0] == 2

    path.write_text(
        json.dumps(
            [
                [],
                ["B-001"],
                ["B-001", "B-001"],
                ["B-002"],
                ["B-002", "B-002"],
                ["B-001", "B-002"],
                ["B-002", "B-001", "B-002"],
            ]
        )
    )
    result = await Runner(root).resume()
    assert result["status"] == "PAUSED" and result["iteration"] == 1, result
    assert [c["role"] for c in calls(tmp_path)[4:]] == ["organizer"]
    with closing(connect(root)) as db:
        rows = [
            decode_row(row)
            for row in db.execute("SELECT * FROM branches WHERE parent_id='B-001' ORDER BY id")
        ]
        assert len(rows) == 7
        assert all(r["hypothesis"] == "preserved" for r in rows)
        assert all(
            r["epistemic_move"] == "DEEP_DERIVATION" and not r["merged_from"] for r in rows[:3]
        )
        assert all(
            r["epistemic_move"] == "SYNTHESIS" and sorted(r["merged_from"]) == ["B-001", "B-002"]
            for r in rows[3:]
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE event_type='BRANCH_LINEAGE_RESOLVED'"
            ).fetchone()[0]
            == 6
        )
        assert not get_checkpoint(db, "inflight:B-001")
    register_project(root)
    with TestClient(create_app()) as api:
        base = "/api/projects/" + load_manifest(root).project_id
        edges = api.get(base + "/tree").json()["edges"]
        assert len(edges) == 11
        assert len({(edge["source"], edge["target"]) for edge in edges}) == 11
        assert "已核对分支来源" in api.get(base + "/activity").text


async def test_resume_by_id_isolated_and_portable(native_project, tmp_path):
    root = native_project
    (tmp_path / "continue").touch()
    extend(root, 2)
    report = await Runner(root).run()
    assert report["iteration"] == 2, report
    extend(root, 3)
    assert (await Runner(root).resume())["iteration"] == 3
    a, b, c = [x for x in calls(tmp_path) if x["role"] == "explorer"]
    # Independent CLI processes may start in either order.
    if a["data"]["branch"]["id"] != c["data"]["branch"]["id"]:
        a, b = b, a
    assert a["sid"] != b["sid"] and a["sid"] == c["sid"]
    assert a["dir"] == c["dir"] and a["dir"] != b["dir"]
    assert a["sid"] in c["args"] and "--last" not in c["args"] and "--continue" not in c["args"]
    other = unpack_capsule(pack_capsule(root, tmp_path / "project.zip"), tmp_path / "elsewhere")
    extend(other, 4)
    result = await Runner(other).resume()
    assert result["iteration"] == 4, result
    last = [x for x in calls(tmp_path) if x["role"] == "explorer"][-1]
    assert last["sid"] not in {a["sid"], b["sid"]}
    assert "previous_report" in last["data"]
    assert not (other / "session-binding.key").exists()


async def test_session_switch_is_fatal(native_project, tmp_path):
    root = native_project
    (tmp_path / "continue").touch()
    (tmp_path / "wrong-session").touch()
    extend(root, 3)
    result = await Runner(root).run()
    assert result["status"] == "PAUSED_ON_ERROR" and result["iteration"] == 2, result
    assert result["last_error_code"] == "model_unavailable"


async def test_pause_does_not_start_organizer(native_project, tmp_path):
    (tmp_path / "pause").touch()
    root = native_project
    result = await Runner(root).run()
    assert result["status"] == "PAUSED" and result["iteration"] == 0, result
    assert [c["role"] for c in calls(tmp_path)] == ["director", "organizer", "explorer"]
    assert list((root / "branches/B-001/research").glob("*/report.md"))
    assert not list((root / "blackboard/L2").glob("*"))
    (tmp_path / "pause").unlink()
    assert (await Runner(root).resume())["iteration"] == 1
    assert [c["role"] for c in calls(tmp_path)[3:]] == ["organizer", "critic"]


@pytest.mark.parametrize("per_branch", [False, True])
async def test_switch_after_archiving_reuses_report_and_preserves_author(
    native_project, tmp_path, per_branch
):
    (tmp_path / "pause").touch()
    root = native_project
    register_project(root)
    assert (await Runner(root).run())["status"] == "PAUSED"
    manifest = load_manifest(root)
    old = manifest.model_policy.model_dump(mode="json")
    pin = {"backend": "http_api", "model": "new-editor"}
    new = (
        {**old, "branch_overrides": {"B-001": {"explorer": pin}}}
        if per_branch
        else {**old, "default": pin}
    )
    with TestClient(create_app()) as client:
        response = client.put(
            f"/api/projects/{manifest.project_id}/model-policy",
            json={"expected": old, "policy": new},
        )
        assert response.status_code == 200, response.text
    # An unsuccessful editor retry cannot transfer authorship to the new pin.
    failed = MockBackend(["not JSON"])
    assert (await Runner(root, failed).resume())["status"] == "PAUSED_ON_ERROR"
    assert [(s.model, r.role) for s, r in failed.calls] == [("new-editor", "organizer")]
    with closing(connect(root)) as db:
        assert (
            db.execute("SELECT provenance_model FROM branches WHERE id='B-001'").fetchone()[0]
            == "agent"
        )
    backend = MockBackend(
        [
            {
                "outcome": "SUBMIT_CANDIDATE",
                "summary_markdown": "archived findings",
                "candidate_cards": [
                    {"tier": "L1", "title": "Idea", "card_type": "idea", "statement": "idea"}
                ],
            }
        ]
    )
    result = await Runner(root, backend).resume()
    assert result["iteration"] == 1, result
    assert [(s.model, r.role) for s, r in backend.calls] == [("new-editor", "organizer")]
    assert "## Research B-001" in json.loads(backend.calls[0][1].prompt)["report"]
    with closing(connect(root)) as db:
        for table in ("branches", "blackboard_cards"):
            row = db.execute(
                f"SELECT provenance_backend,provenance_model FROM {table} WHERE provenance_model IS NOT NULL"
            ).fetchone()
            assert tuple(row) == (old["default"]["backend"], "agent")


async def test_quota_holds_after_report_then_detect_tampering(
    native_project, tmp_path, monkeypatch
):
    from autoresearch.engine import progress

    root = native_project
    m = load_manifest(root)
    m.execution.codex_reserve_percent = m.execution.agy_reserve_percent = 10
    (root / "manifest.yaml").write_bytes(manifest_bytes(m))
    quota = iter([90, 85, 75, 10, 60, 50])

    async def sample(cfg, pin):
        return next(quota)

    monkeypatch.setattr(progress, "subscription_remaining", sample)
    report = await Runner(root).run()
    assert report["status"] == "PAUSED" and report["iteration"] == 0, report
    with closing(connect(root)) as db:
        assert get_checkpoint(db, "pause_reason") == "quota_reserve"
        assert get_checkpoint(db, "next_action")["role"] == "organizer"
    (draft,) = (root / "branches/B-001/research").glob("*/report.md")
    content = draft.read_bytes()
    draft.write_bytes(b"unauthorized alteration")
    assert (await Runner(root).resume())["status"] == "PAUSED_ON_ERROR"
    assert len(calls(tmp_path)) == 3
    draft.write_bytes(content)
    assert (await Runner(root).resume())["iteration"] == 1
    assert [x["role"] for x in calls(tmp_path)[3:]] == ["organizer", "critic"]


async def test_harness_probe_preserves_native_session(native_project, tmp_path):
    (tmp_path / "tools").touch()
    report = await Runner(native_project).run()
    assert report["iteration"] == 1, report
    turns = [c for c in calls(tmp_path) if c["role"] == "explorer"]
    assert len(turns) == 2 and turns[0]["sid"] == turns[1]["sid"]
    assert turns[0]["sid"] in turns[1]["args"]


async def test_reported_delegate_model_mismatch_stops(native_project, tmp_path):
    (tmp_path / "delegate").touch()
    report = await Runner(native_project).run()
    assert (
        report["status"] == "PAUSED_ON_ERROR" and report["last_error_code"] == "model_unavailable"
    )
    assert report["iteration"] == 0 and not list((native_project / "blackboard/L2").glob("*"))


async def test_native_tex_needs_no_json(native_project, tmp_path):
    root = native_project
    manifest = load_manifest(root)
    manifest.execution.enabled_tools.latex_compile = False
    (root / "manifest.yaml").write_bytes(manifest_bytes(manifest))
    result = await Runner(root).manuscript()
    assert result.get("tex_uri", "").endswith("main.tex"), result
    assert [c["role"] for c in calls(tmp_path)] == ["manuscript"]
