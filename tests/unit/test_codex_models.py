import sys

import pytest

from autoresearch.backends import codex_models
from autoresearch.backends.codex_cli import CodexCLI
from autoresearch.backends.codex_models import CatalogError, list_codex_models


def test_quota_details_only_expose_standard_windows():
    result = {
        "rateLimits": {
            "primary": {"usedPercent": 33, "windowDurationMins": 10080, "resetsAt": 1798322351},
            "secondary": {"usedPercent": 6, "windowDurationMins": 300, "resetsAt": "invalid"},
            "credits": {"balance": "private"},
        },
        "account": "private",
    }
    assert codex_models._quota_details(result) == {
        "remaining": 67,
        "windows": [
            {"name": "primary", "minutes": 10080, "remaining": 67, "resets_at": 1798322351},
            {"name": "secondary", "minutes": 300, "remaining": 94, "resets_at": None},
        ],
    }
    result["rateLimits"]["secondary"]["usedPercent"] = 101
    assert codex_models._quota_details(result)["remaining"] is None
    result["ordinaryUsageAllowed"] = False
    assert codex_models._quota_details(result)["remaining"] == 0


async def test_quota_unavailable_and_api_key(monkeypatch):
    calls = []

    async def fail(*args, **kwargs):
        calls.append(kwargs["quota"])
        raise CatalogError("private")

    monkeypatch.setattr(codex_models, "_query", fail)
    assert await codex_models.remaining_quota(CodexCLI(auth_mode="api_key")) is None
    assert not calls
    assert await codex_models.codex_quota_details(CodexCLI()) == {"remaining": None, "windows": []}
    assert calls == [True]


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    path = tmp_path / "catalog.py"
    monkeypatch.setenv("OPENAI_API_KEY", "fake-credential")
    monkeypatch.setenv("CODEX_API_KEY", "fake-credential")
    monkeypatch.setattr(codex_models, "_command", lambda binary: [sys.executable, str(path)])

    def write(program):
        path.write_text(
            """
import os, json, sys, time
assert 'OPENAI_API_KEY' not in os.environ and 'CODEX_API_KEY' not in os.environ
def expect(method):
    msg=json.loads(input())
    assert msg["method"]==method
    return msg
def respond(obj):
    print(json.dumps(obj), flush=True)
start = expect('initialize')
respond({'method':'notification','params':{'sensitive':'ignore'}})
respond({'id':start['id'],'result':{}})
expect('initialized')
req=expect('model/list')
assert req['params']['includeHidden'] is False
"""
            + program,
            encoding="utf8",
        )

    return write


async def test_catalog_pages(stand_in):
    stand_in("""
respond({'id':req['id'],'result':{'data':[
  {'id':'ui-name','model':'exact-id','displayName':'Exact','isDefault':True,
   'supportedReasoningEfforts':[{'reasoningEffort':'medium'},{'reasoningEffort':'high'},{'reasoningEffort':'unknown'}]},
  {'model':'private','hidden':True},
  {'model':'--not-an-id'}], 'nextCursor':'next'}})
req=expect('model/list')
assert req['params']['cursor']=='next'
respond({'id':req['id'],'result':{'data':[{'model':'exact-id'},{'id':'another'}]}})
assert not sys.stdin.read()
""")
    items = await list_codex_models(CodexCLI())
    assert [m.model for m in items] == ["exact-id", "another"]
    assert items[0].is_default and items[0].efforts == ["medium", "high"]
    assert items[1].display_name == "another"


@pytest.mark.parametrize(
    "program",
    [
        "respond({'id':req['id'],'error':{'message':'do-not-expose'}})",
        "print('do-not-expose',flush=True)",
        "raise SystemExit(1)",
        "time.sleep(8)",
    ],
)
async def test_catalog_failures(stand_in, program):
    stand_in(program)
    with pytest.raises(CatalogError) as exc:
        await list_codex_models(CodexCLI(), timeout=1.0)
    assert "do-not-expose" not in str(exc.value)
