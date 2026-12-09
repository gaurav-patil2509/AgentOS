from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import Container, get_container
from app.schemas.agent import AgentRequest, AgentResponse

router = APIRouter(prefix="/api/agent", tags=["agent"])


@router.post("/execute", response_model=AgentResponse, summary="Run a natural-language instruction on this PC")
async def execute(req: AgentRequest, c: Container = Depends(get_container)) -> AgentResponse:
    """Example body: `{"message": "Open VS Code"}`. The LLM chooses tools; every action is verified and reported."""
    result = await c.agent.run(req.message, req.conversation_id)
    return AgentResponse(**result.__dict__)
