"""Project history derived from append-only events. Older capsules need no migration."""

from datetime import datetime

from ..engine.activity import assignment, public_report, usage_summary
from ..storage.db import decode_row

MILESTONES = {
    "BRANCH_SAVED": "已保存分支检查点",
    "LITERATURE_SEARCHED": "已检索文献",
    "LITERATURE_UPDATED": "文献调研已归档",
    "SESSION_ARCHIVE_ONLY": "CLI 未返回会话 ID，后续将从分支归档恢复",
    "RESEARCH_SAVED": "研究报告已落盘，等待独立整理",
    "PROJECT_CREATED": "已创建课题",
    "RUN_STARTED": "研究开始",
    "RUN_RESUMED": "已从检查点恢复",
    "RUN_HALTED_ON_ERROR": "异常暂停",
    "RUN_PAUSED": "已保存检查点并暂停",
    "RUN_COMPLETED": "研究结束",
    "CARD_PROMOTED": "验证通过，已收入 L2",
    "CARD_ADDED": "已记录研究卡片",
    "BRANCH_WOKEN": "需求已满足，重新调度分支",
    "MANUSCRIPT_READY": "论文草稿已保存",
    "WANT_CREATED": "已登记待解决的问题",
    "BRANCH_CREATED": "已建立探索分支",
    "STEP_COMMITTED": "分支步骤已提交",
    "TASK_FAILED": "任务未能启动",
}


def _milestone(event):
    kind = event["event_type"]
    info = event["payload"]
    text = (
        info.get("message") or info.get("title") or info.get("card_id") or info.get("want_id") or ""
    )
    if kind == "STEP_COMMITTED":
        text = f"第 {info.get('iteration', '')} 步"
    if kind == "LITERATURE_SEARCHED":
        text = f"{info['query']} · {info['hits']} 条结果"
    if kind == "LITERATURE_UPDATED":
        text = f"{info['source_count']} 条来源 · {info['finding_count']} 条线索"
    if kind == "RUN_PAUSED":
        text = {
            "quota_reserve": "剩余额度达到预留线",
            "quota_unknown": "无法读取额度",
            "requested": "手动收尾",
            "no_pending_branches": "暂无待执行分支",
            "iterations": "已达到迭代上限",
            "time": "已达到时长上限",
        }.get(info.get("reason"), "")
    return {
        "seq": event["seq"],
        "timestamp": event["timestamp"],
        "kind": "milestone",
        "branch_id": event["branch_id"],
        "task": MILESTONES[kind],
        "report": text,
        "error": kind in ("RUN_HALTED_ON_ERROR", "TASK_FAILED"),
    }


def history(db, manifest, limit, before, role):
    # Page by stable start sequence, so a new reply cannot shift older pages.
    kinds = ["AGENT_STARTED"] if role else ["AGENT_STARTED", *MILESTONES]
    args = [*kinds, before or 2**63 - 1]
    query = f"SELECT * FROM events WHERE event_type IN ({','.join('?' for _ in kinds)}) AND seq<?"
    if role:
        query += " AND actor_role=?"
        args.append(role)
    rows = db.execute(query + " ORDER BY seq DESC LIMIT ?", (*args, limit + 1)).fetchall()
    calls = {}
    entries = []
    for row in rows[:limit]:
        event = decode_row(row)
        if event["event_type"] != "AGENT_STARTED":
            entries.append(_milestone(event))
            continue
        info = event["payload"]
        actor = event["actor_role"]
        if not info.get("model"):
            try:
                info.update(manifest.model_policy.for_role(actor).model_dump())
            except ValueError:
                pass
        call = {
            "seq": event["seq"],
            "timestamp": event["timestamp"],
            "role": actor,
            "kind": "call",
            "briefs": info.get("briefs", []),
            "branch_id": event["branch_id"],
            "task": info.get("task")
            or (
                "研究指导 · 课题初始化或阶段复审"
                if actor == "director"
                else assignment(actor, {}, 0)
            ),
            "model": info.get("model"),
            "backend": info.get("backend"),
            "effort": info.get("reasoning_effort"),
            "status": "active",
            "phase": "等待模型返回",
            "usage": None,
            "report": "",
            "error": False,
        }
        calls[event["seq"]] = call
        entries.append(call)
    if calls:
        # Calls on different branches overlap. A later start is not the
        # boundary of an earlier call, even if it falls outside this page.
        opened = {}
        for row in db.execute(
            """SELECT * FROM events WHERE seq>=? AND event_type IN
                ('AGENT_STARTED','AGENT_PROGRESS','AGENT_FINISHED','RUN_HALTED_ON_ERROR',
                'RUN_PAUSED','AGENT_CHECKPOINT','AXIOM_INIT','DIRECTOR_REVIEW','CRITIC_VERDICT',
                'RUN_RESUMED','RUN_STARTED','STEP_COMMITTED','MANUSCRIPT_READY','TOOL_USED')
                ORDER BY seq""",
            (min(calls),),
        ):
            event = decode_row(row)
            kind = event["event_type"]
            info = event["payload"]
            bid = event["branch_id"]
            if kind == "AGENT_STARTED":
                if bid in opened:
                    opened.pop(bid)["status"] = "interrupted"
                if event["seq"] in calls:
                    opened[bid] = calls[event["seq"]]
                continue
            if kind in ("RUN_RESUMED", "RUN_STARTED", "RUN_PAUSED", "RUN_HALTED_ON_ERROR"):
                for key in list(opened):
                    if kind == "RUN_HALTED_ON_ERROR" and key == bid:
                        continue
                    opened.pop(key)["status"] = "interrupted"
            current = opened.get(bid)
            if not current or info.get("call_id", current["seq"]) != current["seq"]:
                if event["seq"] > max(calls) and not opened:
                    break
                continue
            if kind == "AGENT_PROGRESS":
                current["phase"] = info["phase"]
                continue
            if kind == "AGENT_CHECKPOINT":
                current["status"] = "done"
                continue
            if kind == "AGENT_FINISHED":
                current.update(
                    usage=info.get("usage"),
                    report=info.get("report", ""),
                    delegated=info.get("delegated", False),
                )
            elif kind == "RUN_HALTED_ON_ERROR":
                current["report"] = info.get("message", "")
            elif kind in ("AXIOM_INIT", "DIRECTOR_REVIEW", "CRITIC_VERDICT"):
                current["report"] = public_report(info)
            current["error"] = bool(info.get("error")) or kind == "RUN_HALTED_ON_ERROR"
            current["status"] = "failed" if current["error"] else "done"
            current["duration"] = info.get(
                "duration",
                (
                    datetime.fromisoformat(event["timestamp"])
                    - datetime.fromisoformat(current["timestamp"])
                ).total_seconds(),
            )
            opened.pop(bid)
    return {
        "items": entries,
        "before": entries[-1]["seq"] if len(rows) > limit else None,
        "usage": usage_summary(db),
    }
