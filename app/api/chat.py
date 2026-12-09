from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import Container, get_container
from app.schemas.agent import AgentRequest, AgentResponse

router = APIRouter(prefix="/api", tags=["chat"])


@router.post("/chat", response_model=AgentResponse, summary="Conversational endpoint (keeps context)")
async def chat(req: AgentRequest, c: Container = Depends(get_container)) -> AgentResponse:
    """Same engine as /api/agent/execute, but defaults to one persistent conversation ('default') so follow-ups
    like 'now open it in VS Code' work without passing a conversation_id."""
    result = await c.agent.run(req.message, req.conversation_id or "default")
    return AgentResponse(**result.__dict__)
