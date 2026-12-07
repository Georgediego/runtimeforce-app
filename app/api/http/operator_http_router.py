"""Authenticated local Operator endpoints."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from app.container import container
from app.core.security.jwt_auth_service import require_authenticated_user
from app.operator.operator_service import OperatorError, OperatorService

router=APIRouter(prefix="/api/v1/operator",tags=["operator"])
service=OperatorService(container.db_manager)

class OrganizePayload(BaseModel):
    folder_path: str = Field(min_length=1,max_length=2048)
class ApprovePayload(BaseModel):
    plan_hash: str = Field(min_length=64,max_length=64)

def fail(exc):
    raise HTTPException(status_code=404 if str(exc)=="Operator task not found." else 409,detail=str(exc))

@router.get("/tasks")
async def tasks(user=Depends(require_authenticated_user)):
    return {"tasks":service.list_tasks(user)}

@router.post("/tasks/organize")
async def create_task(payload:OrganizePayload,user=Depends(require_authenticated_user)):
    try: return service.create_task(user,payload.folder_path)
    except OperatorError as exc: fail(exc)

@router.get("/tasks/{task_id}")
async def get_task(task_id:str,user=Depends(require_authenticated_user)):
    try: return service.get_task(task_id,user)
    except OperatorError as exc: fail(exc)

@router.post("/tasks/{task_id}/approve")
async def approve(task_id:str,payload:ApprovePayload,user=Depends(require_authenticated_user)):
    try: return service.approve(task_id,user,payload.plan_hash)
    except OperatorError as exc: fail(exc)

@router.post("/tasks/{task_id}/cancel")
async def cancel(task_id:str,user=Depends(require_authenticated_user)):
    try: return service.cancel(task_id,user)
    except OperatorError as exc: fail(exc)

@router.get("/capabilities")
async def capabilities(user=Depends(require_authenticated_user)):
    import os,platform
    return {"platform":platform.system().lower(),"session":os.getenv("XDG_SESSION_TYPE","unknown"),
            "file_organizer":True,"browser":"existing Playwright service",
            "desktop_control":"separate permission-gated legacy capability","remote_gui":False}
