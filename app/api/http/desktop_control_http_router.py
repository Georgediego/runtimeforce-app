"""Authenticated local Desktop Control session endpoints."""
from fastapi import APIRouter, Depends, HTTPException

from app.core.security.jwt_auth_service import require_authenticated_user
from app.core.security.entitlements import require_plan_feature
from app.tools.desktop_control_service import desktop_control_service

router = APIRouter(prefix="/api/v1/desktop-control", tags=["desktop-control"])


@router.get("/status")
async def get_desktop_control_status(user_id: str = Depends(require_authenticated_user)):
    return desktop_control_service.status(user_id)


@router.post("/arm")
async def arm_desktop_control(
    user_id: str = Depends(require_plan_feature("desktop_control")),
):
    result = desktop_control_service.arm(user_id)
    if not result.get("success"):
        raise HTTPException(status_code=409, detail=result.get("error", "Desktop Control is unavailable."))
    return result


@router.post("/disarm")
async def disarm_desktop_control(user_id: str = Depends(require_authenticated_user)):
    result = desktop_control_service.disarm(user_id)
    if not result.get("success"):
        raise HTTPException(status_code=409, detail=result.get("error", "Unable to disarm Desktop Control."))
    return result
