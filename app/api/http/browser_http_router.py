"""Authenticated endpoints for the shared embedded Playwright browser."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.security.jwt_auth_service import require_authenticated_user
from app.tools.browser_vision_service import browser_vision_service

router = APIRouter(prefix="/api/v1/browser", tags=["browser"])


class BrowserNavigatePayload(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class BrowserActionPayload(BaseModel):
    action: str
    x: int | None = None
    y: int | None = None
    text: str | None = None
    key: str | None = None
    delta: int | None = None


@router.post("/launch")
async def launch_browser(payload: BrowserNavigatePayload, user_id: str = Depends(require_authenticated_user)):
    result = await browser_vision_service.execute("browser_launch", {"url": payload.url}, user_id)
    if not result.get("success"):
        raise HTTPException(status_code=409, detail=result.get("error", "Unable to launch browser."))
    return result


@router.post("/navigate")
async def navigate_browser(payload: BrowserNavigatePayload, user_id: str = Depends(require_authenticated_user)):
    result = await browser_vision_service.execute("browser_navigate", {"url": payload.url}, user_id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Navigation failed."))
    return result


@router.get("/state")
async def get_browser_state(user_id: str = Depends(require_authenticated_user)):
    try:
        return await browser_vision_service.ui_state(user_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/action")
async def browser_action(payload: BrowserActionPayload, user_id: str = Depends(require_authenticated_user)):
    result = await browser_vision_service.ui_action(user_id, payload.action, payload.model_dump(exclude={"action"}))
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Browser action failed."))
    return result


@router.post("/close")
async def close_browser(user_id: str = Depends(require_authenticated_user)):
    result = await browser_vision_service.execute("browser_close", {}, user_id)
    return result
