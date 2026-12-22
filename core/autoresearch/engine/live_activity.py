"""Small, public activity summaries. Never persist raw CLI items or tool output."""

import re

from .guardrails import clean

_TOOLS = {
    "exec_command": "执行命令",
    "shell_command": "执行命令",
    "write_stdin": "查看运行中的命令",
    "apply_patch": "编辑工作区文件",
    "web_search": "检索资料",
    "update_plan": "更新计划",
    "spawn_agent": "派发子任务",
    "send_input": "发送补充说明",
    "send_message": "发送消息",
    "wait": "等待子代理",
    "wait_agent": "等待子代理",
    "close_agent": "关闭子代理",
    "interrupt_agent": "中断子代理",
    "list_agents": "查看子代理",
    "followup_task": "追加子任务",
}
_AGENT_STATES = {
    "pending_init": "初始化",
    "running": "运行中",
    "completed": "已完成",
    "interrupted": "已中断",
    "errored": "错误",
    "shutdown": "已关闭",
    "not_found": "未找到",
}


def _text(value):
    return value if isinstance(value, str) else ""


def _public(ctx, value):
    text = _text(value)
    if not text or len(text) > 4096 or "~~~" in text or "\x60\x60\x60" in text:
        return ""
    text = clean(text, ctx.root, ctx.config)
    text = re.sub(r"https?://\S+", "[链接]", text)
    text = re.sub(r"(?i)\b(?:sk-|ghp_|github_pat_)[\w-]+", "[已隐藏]", text)
    text = re.sub(
        r"(?i)\b(?:api[_-]?key|token|password|secret|authorization)\b[\x22']?\s*[:=].*",
        "[已隐藏]",
        text,
    )
    text = " ".join(text.split())
    return text[:200] + ("…" if len(text) > 200 else "")


def _command(command):
    # Match only common operations. Arguments, shell fragments and stdout stay private.
    command = _text(command)[:2048]
    if re.search(r"(?i)\b(?:pytest|unittest)\b", command):
        return "运行测试"
    if re.search(r"(?i)\bpython(?:3(?:\.\d+)?|\.exe)?\b", command):
        script = re.search(r"(?i)\bpython(?:3|\.exe)?\s+[\w./\\-]*?([\w.-]+\.py)\b", command)
        return "运行 Python" + (" · " + script[1] if script else "")
    for pattern, label in (
        (r"get-content|cat|head|tail", "读取文件"),
        (r"rg|grep|select-string", "搜索文件内容"),
        (r"get-childitem|ls|dir", "查看目录"),
        (r"git", "检查 Git 工作区"),
        (r"latexmk|pdflatex|xelatex|tectonic", "编译 LaTeX"),
    ):
        if re.search(r"(?i)\b(?:" + pattern + r")\b", command):
            return label
    return "执行工作区命令"


class LiveActivity:
    def __init__(self):
        self.steps = {}
        self.agents = {}
        self.count = 0
        self.previous = None

    def _agents(self, item):
        states = item.get("agents_states")
        states = states if isinstance(states, dict) else {}
        ids = item.get("receiver_thread_ids")
        ids = ids if isinstance(ids, list) else []
        group = item.get("subagent_info")
        children = group.get("subagents") if isinstance(group, dict) else None
        if isinstance(children, list):
            states = {
                _text(child.get("id") or child.get("agent_id")): child
                for child in children
                if isinstance(child, dict)
            }
        updates = {}
        for key in [*ids, *states]:
            if not isinstance(key, str) or not key:
                continue
            number = self.agents.setdefault(key, len(self.agents) + 1)
            data = states.get(key)
            status = data.get("status") if isinstance(data, dict) else data
            updates[str(number)] = _AGENT_STATES.get(_text(status).lower(), "已关联")
        return updates

    def describe(self, ctx, event, kind, item):
        event_type = event.get("type")
        status = _text(item.get("status") or item.get("state")).lower()
        state = "running"
        if status in ("failed", "error", "interrupted", "declined") or item.get("error"):
            state = "failed"
        elif event_type == "item.completed" or status in ("completed", "done", "success"):
            state = "done"
        agents = {}
        if kind == "agent_message" and item.get("phase") == "commentary":
            summary = _public(ctx, item.get("text"))
            state = "note"
        elif kind == "command_execution":
            summary = _public(ctx, _command(item.get("command")))
            if type(code := item.get("exit_code")) is int:
                summary += f" · 退出码 {code}"
                if code:
                    state = "failed"
        elif kind == "file_change":
            changes = item.get("changes")
            changes = changes if isinstance(changes, list) else []
            names = [
                re.split(r"[/\\]", _text(c.get("path")))[-1]
                for c in changes[:3]
                if isinstance(c, dict)
            ]
            summary = "变更文件"
            if changes:
                summary = f"变更 {len(changes)} 个文件 · " + _public(ctx, "、".join(names))
        elif kind == "web_search":
            query = _public(ctx, item.get("query"))
            summary = "检索资料" + (" · " + query if query else "")
        elif kind == "todo_list" and isinstance(item.get("items"), list):
            steps = [s for s in item["items"] if isinstance(s, dict)]
            todo = [s for s in steps if not s.get("completed")]
            summary = f"计划 {len(steps) - len(todo)}/{len(steps)}"
            if todo:
                summary += " · " + _public(ctx, todo[0].get("text"))
            state = "note"
        elif kind in ("tool_call", "mcp_tool_call", "collab_tool_call", "agent_spawn"):
            tool = _text(item.get("tool") or item.get("name"))
            if kind in ("collab_tool_call", "agent_spawn") or item.get("subagent_info"):
                agents = self._agents(item)
                summary = _TOOLS.get(tool, "子代理协作")
            else:
                label = "MCP 工具" if kind == "mcp_tool_call" else "调用工具"
                name = _public(ctx, tool) if re.fullmatch(r"[\w.-]{1,96}", tool) else ""
                summary = _TOOLS.get(tool, label + (" · " + name if name else ""))
        elif kind == "sub_agent_activity":
            summary = {"completed": "子代理已完成", "interrupted": "子代理已中断"}.get(
                _text(item.get("kind")), "子代理交互"
            )
            state = "note"
        else:
            return None
        if not summary:
            return None
        key = _text(item.get("id") or item.get("call_id"))
        if not key or key not in self.steps:
            self.count += 1
            if key:
                self.steps[key] = self.count
        entry = {
            "step": self.steps.get(key, self.count),
            "kind": kind,
            "state": state,
            "summary": summary,
            "agents": agents,
        }
        if entry == self.previous:
            return None
        self.previous = entry
        return entry
