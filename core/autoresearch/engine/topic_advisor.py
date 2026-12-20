"""Pre-project conversations. This module never opens a research capsule."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import Field, field_validator

from ..backends.base import AgentInvocation
from ..backends.registry import invoke_pinned
from ..models.common import Record, Text
from ..models.manifest import ModelPolicy
from .progress import subscription_remaining
from .prompts import _validate_portability

INSTRUCTIONS = """你是 AutoResearch 的课题提示词助手，只负责澄清用户的科研意图。文献调研子代理负责背景检索，研究指导负责选择路线。
用用户的语言返回符合协议的 JSON。即使只有一句想法也先给可编辑的 draft，reply 用一两句话说明取舍，必要时只问最关键的问题。
title 用简短题名。statement 用一两个短段落写清核心问题、对象及不可缺少的约束，中文通常 100～300 字，简单问题可以更短。
success_criteria 通常列 3～5 条，每条只写一个可核验的结果或停止条件。允许严谨的反例或否定结果。
保留所有用户明确要求和手动修改，不为凑字数补充设定。关键未知量保持未知。用户只想讨论时保留原稿。
删除重复背景、文献综述、候选方法清单和示例。除非用户明确要求，不指定算法、技术路线、分支、精度数字或预期结论。
不要把待确认假设变成事实。不要执行研究、调用工具、访问文件或联网。只交付草稿，不能创建或运行项目。"""


class TopicDraft(Record):
    title: str = Field(max_length=100)
    statement: str = Field(max_length=32000)
    success_criteria: list[str] = Field(max_length=100)


class SuggestedDraft(TopicDraft):
    title: Text = Field(max_length=100)
    statement: Text = Field(max_length=32000)
    success_criteria: list[Text] = Field(min_length=1, max_length=100)

    @field_validator("title")
    @classmethod
    def single_line(cls, value):
        if len(value.splitlines()) != 1:
            raise ValueError("Expected a single title")
        return value.strip()


class Message(Record):
    role: Literal["user", "assistant"]
    text: Text = Field(max_length=8000)


class Consultation(Record):
    model_policy: ModelPolicy
    message: Text = Field(max_length=8000)
    history: list[Message] = Field(default_factory=list, max_length=24)
    draft: TopicDraft | None = None
    reserve_percent: int = Field(default=10, ge=0, le=99)


class Advice(Record):
    reply: Text = Field(max_length=8000)
    draft: SuggestedDraft


class QuotaHold(Exception):
    pass


async def advise(body: Consultation, config, backend=None) -> Advice:
    policy = body.model_policy
    pin = policy.for_role("director")
    cfg = getattr(config.backends, pin.backend)
    if body.reserve_percent and getattr(cfg, "auth_mode", None) == "subscription":
        left = await subscription_remaining(cfg, pin)
        if left is None:
            raise QuotaHold("无法读取研究指导模型的订阅额度，请检查登录或额度预留设置。")
        if left <= body.reserve_percent:
            raise QuotaHold("研究指导模型的剩余额度已达到预留线，本轮未发送。")
    material = body.model_dump(include={"history", "message", "draft"}, mode="json")
    with TemporaryDirectory(prefix="ar-topic-") as tmp:
        work = Path(tmp)
        _validate_portability(material, work, config)
        req = AgentInvocation(
            role="director",
            prompt=json.dumps(material, ensure_ascii=False),
            system_prompt=INSTRUCTIONS,
            workdir=work,
            sandbox_mode="read-only",
            output_schema=Advice.model_json_schema(),
        )
        answer = await invoke_pinned(policy, req, config, backend)
        _validate_portability(answer.structured_json, work, config)
        return Advice.model_validate(answer.structured_json)
