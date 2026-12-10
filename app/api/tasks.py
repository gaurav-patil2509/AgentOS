from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import Container, get_container
from app.schemas.agent import AgentResponse, ApprovalDecision, PendingApprovalInfo

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


@router.get("/pending", response_model=list[PendingApprovalInfo], summary="Actions waiting for your approval")
def pending(c: Container = Depends(get_container)) -> list[PendingApprovalInfo]:
    return [PendingApprovalInfo(task_id=p.task_id, conversation_id=p.conversation_id, approval=p.payload)
            for p in c.agent.pending_approvals()]


@router.post("/{task_id}/approve", response_model=AgentResponse, summary="Approve the waiting action and continue")
async def approve(task_id: str, body: ApprovalDecision, c: Container = Depends(get_container)) -> AgentResponse:
    result = await c.agent.resolve_approval(task_id, body.approval_id, True, body.reason)
    return AgentResponse(**result.__dict__)


@router.post("/{task_id}/reject", response_model=AgentResponse, summary="Reject the waiting action")
async def reject(task_id: str, body: ApprovalDecision, c: Container = Depends(get_container)) -> AgentResponse:
    result = await c.agent.resolve_approval(task_id, body.approval_id, False, body.reason)
    return AgentResponse(**result.__dict__)
