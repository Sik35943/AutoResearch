"""A scripted, dependency-injected backend. Never selected via a manifest."""

import inspect
import json
from collections import deque

from .base import AgentResult, parse_result


class MockBackend:
    def __init__(self, replies):
        self.calls = []
        self.replies = replies if callable(replies) else deque(replies)

    async def check_health(self):
        return {"available": True}

    async def invoke(self, spec, req, on_stream=None):
        self.calls.append((spec, req))
        value = self.replies(spec, req) if callable(self.replies) else self.replies.popleft()
        if inspect.isawaitable(value):
            value = await value
        if isinstance(value, Exception):
            raise value
        if isinstance(value, AgentResult):
            return value
        if hasattr(value, "model_dump"):
            value = value.model_dump(mode="json")
        if on_stream:
            await on_stream({"type": "mock.completed", "role": req.role})
        return parse_result(spec, req, value if isinstance(value, str) else json.dumps(value), 0.0)
