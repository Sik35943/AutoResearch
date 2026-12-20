from fastapi import APIRouter, HTTPException, Request, Response

from ..backends.base import BackendError
from ..config import load_config
from ..engine.topic_advisor import Advice, Consultation, QuotaHold, advise

router = APIRouter()


@router.post("/api/topic-advisor/chat")
async def chat(body: Consultation, request: Request, response: Response) -> Advice:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await advise(body, load_config(), request.app.state.backend)
    except QuotaHold as exc:
        raise HTTPException(429, str(exc)) from None
    except BackendError as exc:
        raise HTTPException(
            502, f"研究指导模型调用失败（{exc.kind.value}），未切换模型。请检查配置或重试。"
        ) from None
    except (ValueError, OSError, TimeoutError):
        raise HTTPException(502, "无法安全生成完整草稿，请检查输入或重试。") from None
