"""Project-local activity from provider receipts and public, validated role outputs."""

from time import monotonic

from ..storage.db import emit
from .guardrails import clean
from .live_activity import LiveActivity

TOOLS = {
    "python_sandbox": "运行数值或符号实验",
    "exa_search": "检索相关文献",
    "local_references": "查阅项目参考资料",
    "lean4": "检查形式化证明",
    "z3": "搜索约束反例",
    "latex_compile": "编译论文",
}


def usage_from(event):
    """Normalize a single provider receipt. Cached and reasoning tokens may overlap totals."""
    if not isinstance(event, dict):
        return None
    result = event.get("result")
    if isinstance(result, dict):
        event = result
    usage = event.get("usage") or event.get("usageMetadata")
    if not isinstance(usage, dict):
        return None

    def count(*keys):
        for key in keys:
            number = usage.get(key)
            if type(number) is int and number >= 0:
                return number
        return None

    inputs = count("input_tokens", "prompt_tokens", "promptTokenCount")
    outputs = count("output_tokens", "completion_tokens", "candidatesTokenCount")
    total = count("total_tokens", "totalTokenCount")
    if total is None and inputs is not None and outputs is not None:
        total = inputs + outputs
        # Gemini reports thoughts separately from candidate tokens.
        total += count("thoughtsTokenCount", "thinking_tokens") or 0
    if total is None:
        return None
    return {"input": inputs, "output": outputs, "total": total}


def assignment(role, data, turn):
    if role == "literature":
        return "制定文献检索词" if data["step"] == "PLAN" else "核对来源并提炼已知结果与障碍"
    if role == "organizer":
        return "整理已落盘的研究报告 · " + str(data.get("author", ""))
    target = data.get("branch") or {}
    title = target.get("title", "") if isinstance(target, dict) else ""
    if role == "director":
        task = (
            "梳理问题、已知障碍和初始探索方向"
            if data.get("step") == "AXIOM_INIT"
            else "复审分支进展，决定下一轮方向"
        )
    elif role == "critic":
        task = "独立核验候选成果 · " + str(data.get("candidate", {}).get("title", ""))
    elif role == "manuscript":
        task = "根据编译反馈修订论文" if "compiler_feedback" in data else "根据已验证成果撰写论文"
    else:
        task = {
            "harvester": "回收失败路线中的成果",
            "synthesizer": "综合多条路线",
            "explorer": "探索假设",
            "scope_lead": "方向负责人决策",
        }.get(role, role)
        if title:
            task += " · " + title
    return ("结合工具结果继续 · " if turn else "") + task


def public_report(value):
    """Never include tool arguments, raw prompts, hidden reasoning or generated code."""
    if value.get("tool_call"):
        return "请求" + TOOLS.get(value["tool_call"]["name"], "执行验证")
    sections = []
    if "queries" in value:
        sections.append("检索词 · " + " / ".join(value["queries"]))
    if "findings" in value:
        sections.append(f"整理了 {len(value['findings'])} 条有原文出处的文献线索。")
        sections.extend(f"- {entry['note']} [{entry['source_id']}]" for entry in value["findings"])
    if value.get("summary_markdown"):
        sections.append(value["summary_markdown"])
    if value.get("verdict"):
        verdict = {
            "PROMOTE_L2": "建议晋级 L2",
            "DOWNGRADE_L1": "建议降至 L1",
            "REJECT_TO_L_NEG": "建议驳回",
        }[value["verdict"]]
        sections.append(verdict + " · " + value["reason"])
    if "main_tex" in value:
        sections.append("已返回论文草稿，等待文件检查。")
    for key, label in (
        ("initial_axioms", "起始假设"),
        ("known_barriers", "已知障碍"),
        ("hidden_assumptions", "隐含条件"),
        ("branches", "提议分支"),
        ("child_branches", "提议子分支"),
        ("candidate_cards", "候选成果"),
        ("want_items", "请求协助"),
        ("prune", "提议剪枝"),
        ("priorities", "方向优先级"),
    ):
        lines = []
        for entry in value.get(key) or []:
            if isinstance(entry, str):
                lines.append(entry)
            elif "niche_tag" in entry and "priority_score" in entry and "title" not in entry:
                lines.append(f"{entry['niche_tag']} · {entry['priority_score']}")
            else:
                detail = (
                    entry.get("hypothesis") or entry.get("formal_gap") or entry.get("statement")
                )
                lines.append(entry["title"] + (" — " + detail if detail else ""))
        if lines:
            sections.append("**" + label + "**\n\n" + "\n".join("- " + line for line in lines))
    if value.get("completed"):
        sections.append("研究指导建议结束本次研究。")
    return "\n\n".join(sections) or "本次未提出新的成果。"


class CallTrace:
    def __init__(self, ctx, call_id, role, branch_id):
        self.ctx = ctx
        self.call_id = call_id
        self.role = role
        self.branch_id = branch_id
        self.usage = None
        self.phase = None
        self.delegated = False
        self.live = LiveActivity()
        self.start = monotonic()
        self.done = False

    def record(self, kind, data):
        emit(self.ctx.db, kind, {"call_id": self.call_id, **data}, self.branch_id, self.role)

    async def stream(self, event):
        self.usage = usage_from(event) or self.usage
        item = event.get("item") or event.get("step_update") or {}
        kind = event.get("event") or event.get("type")
        if not isinstance(item, dict):
            item = {}
        kind = str(item.get("step_type") or item.get("type") or kind).lower()
        if item.get("subagent_info"):
            kind = "collab_tool_call"
        if kind in {"collab_tool_call", "agent_spawn", "sub_agent_activity"}:
            self.delegated = True
        detail = self.live.describe(self.ctx, event, kind, item)
        phase = {
            "init": "会话已建立",
            "thread.started": "会话已建立",
            "turn.started": "模型正在处理",
            "agent_response": "正在组织回复",
            "agent_message": None if item.get("phase") == "commentary" else "正在组织回复",
            "turn.completed": "正在检查返回结果",
            "result": "正在检查返回结果",
            "response.completed": "正在检查返回结果",
        }.get(kind)
        if detail:
            phase = detail["summary"]
            if detail["state"] == "done":
                phase = "已完成 · " + phase
            elif detail["state"] == "failed":
                phase = "操作未成功 · " + phase
        if phase and (detail or phase != self.phase):
            self.phase = phase
            self.record("AGENT_PROGRESS", {"phase": phase, "activity": detail})

    def finish(self, value=None, error=None, report=None):
        if self.done:
            return
        self.done = True
        if report is None:
            report = public_report(value) if value is not None else ""
        self.record(
            "AGENT_FINISHED",
            {
                "usage": self.usage,
                "delegated": self.delegated,
                "duration": round(monotonic() - self.start, 3),
                "report": clean(report, self.ctx.root, self.ctx.config),
                "error": error,
            },
        )


def usage_summary(db):
    counts = db.execute("""
        SELECT count(*) FILTER (WHERE event_type='AGENT_STARTED'),
               count(json_extract(payload_json,'$.usage.total')) FILTER (WHERE event_type='AGENT_FINISHED'),
               coalesce(sum(json_extract(payload_json,'$.usage.total')) FILTER (WHERE event_type='AGENT_FINISHED'),0)
        FROM events WHERE event_type IN ('AGENT_STARTED','AGENT_FINISHED')
    """).fetchone()
    return {"calls": counts[0], "reported": counts[1], "total": counts[2]}
