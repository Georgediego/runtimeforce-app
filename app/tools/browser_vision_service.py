"""Isolated Playwright browser sessions used by the RuntimeForce coding agent."""
import asyncio
import base64
import logging
from typing import Any, Dict

from playwright.async_api import async_playwright

logger = logging.getLogger("runtimeforce.tools.browser")
MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
MAX_INSPECT_CHARS = 16000


class BrowserVisionService:
    """One headless Chromium context per RuntimeForce user session."""

    def __init__(self) -> None:
        self._playwright = None
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _valid_url(url: str) -> bool:
        value = str(url or "").strip().lower()
        return value.startswith("http://") or value.startswith("https://")

    def current_url(self, user_id: str) -> str:
        """Return the active page URL for a user's agent browser, or an empty string."""
        session = self._sessions.get(user_id)
        try:
            return str(session["page"].url) if session else ""
        except Exception:
            return ""

    async def _session(self, user_id: str) -> Dict[str, Any]:
        session = self._sessions.get(user_id)
        if not session:
            raise RuntimeError("Browser is not running. Call browser_launch first.")
        return session

    async def execute(self, name: str, args: dict, user_id: str) -> dict:
        async with self._lock:
            try:
                if name == "browser_launch":
                    if user_id in self._sessions:
                        return {"success": True, "message": "Browser is already running.", "url": self._sessions[user_id]["page"].url}
                    if self._playwright is None:
                        self._playwright = await async_playwright().start()
                    browser = await self._playwright.chromium.launch(headless=True)
                    context = await browser.new_context(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)
                    page = await context.new_page()
                    page.set_default_timeout(10000)
                    page_errors = []
                    page.on("pageerror", lambda error: page_errors.append(str(error)[:500]))
                    page.on("console", lambda message: page_errors.append(message.text[:500]) if message.type == "error" else None)
                    self._sessions[user_id] = {"browser": browser, "context": context, "page": page, "page_errors": page_errors}
                    url = str(args.get("url") or "").strip()
                    if url:
                        if not self._valid_url(url):
                            await self._close_user(user_id)
                            return {"success": False, "error": "Only http:// and https:// URLs are allowed."}
                        response = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                        return {"success": True, "url": page.url, "http_status": response.status if response else None, "title": await page.title()}
                    return {"success": True, "message": "Headless Chromium is ready.", "url": page.url}

                if name == "browser_close":
                    existed = user_id in self._sessions
                    await self._close_user(user_id)
                    return {"success": True, "closed": existed}

                session = await self._session(user_id)
                page = session["page"]

                if name == "browser_navigate":
                    url = str(args.get("url") or "").strip()
                    if not self._valid_url(url):
                        return {"success": False, "error": "Only http:// and https:// URLs are allowed."}
                    response = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    return {"success": True, "url": page.url, "title": await page.title(), "http_status": response.status if response else None}

                if name == "browser_screenshot":
                    image = await page.screenshot(type="jpeg", quality=75, full_page=False)
                    if len(image) > MAX_SCREENSHOT_BYTES:
                        return {"success": False, "error": "Screenshot exceeds the 5 MB limit."}
                    return {
                        "success": True, "url": page.url, "title": await page.title(),
                        "image_data_url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii"),
                    }

                if name == "browser_inspect":
                    details = await page.evaluate("""() => ({
                        title: document.title,
                        url: location.href,
                        readyState: document.readyState,
                        viewport: { width: innerWidth, height: innerHeight },
                        bodyText: (document.body?.innerText || '').slice(0, 12000),
                        headings: [...document.querySelectorAll('h1,h2,h3')].slice(0, 40).map(e => e.innerText.trim()).filter(Boolean),
                        buttons: [...document.querySelectorAll('button,[role=button]')].slice(0, 60).map(e => ({text:(e.innerText || e.getAttribute('aria-label') || '').trim(), disabled: !!e.disabled})),
                        links: [...document.querySelectorAll('a[href]')].slice(0, 60).map(e => ({text:e.innerText.trim(), href:e.href})),
                        inputs: [...document.querySelectorAll('input,textarea,select')].slice(0, 60).map(e => ({tag:e.tagName,type:e.type || '',name:e.name || '',placeholder:e.placeholder || '',ariaLabel:e.getAttribute('aria-label') || ''}))
                    })""")
                    return {"success": True, **details, "page_errors": session["page_errors"][-30:]}

                if name == "browser_click":
                    selector = str(args.get("selector") or "").strip()
                    if not selector:
                        return {"success": False, "error": "selector is required."}
                    await page.locator(selector).first.click()
                    return {"success": True, "url": page.url, "title": await page.title()}

                if name == "browser_fill":
                    selector, value = str(args.get("selector") or "").strip(), str(args.get("value") or "")
                    if not selector:
                        return {"success": False, "error": "selector is required."}
                    await page.locator(selector).first.fill(value)
                    return {"success": True, "selector": selector}

                if name == "browser_type":
                    selector, value = str(args.get("selector") or "").strip(), str(args.get("text") or "")
                    if not selector:
                        return {"success": False, "error": "selector is required."}
                    await page.locator(selector).first.type(value, delay=20)
                    return {"success": True, "selector": selector}

                if name == "browser_press":
                    selector, key = str(args.get("selector") or "").strip(), str(args.get("key") or "").strip()
                    if not selector or not key:
                        return {"success": False, "error": "selector and key are required."}
                    await page.locator(selector).first.press(key)
                    return {"success": True, "selector": selector, "key": key}

                if name == "browser_scroll":
                    amount = max(-3000, min(3000, int(args.get("amount", 600))))
                    await page.evaluate("(amount) => window.scrollBy(0, amount)", amount)
                    return {"success": True, "scroll_y": await page.evaluate("() => window.scrollY")}

                return {"success": False, "error": f"Unknown browser tool: {name}"}
            except Exception as exc:
                logger.exception("Browser tool failed: %s", name)
                return {"success": False, "error": f"{type(exc).__name__}: {str(exc)[:800]}"}


    async def ui_state(self, user_id: str) -> dict:
        """Return the current browser viewport for the embedded IDE browser."""
        async with self._lock:
            session = await self._session(user_id)
            page = session["page"]
            image = await page.screenshot(type="jpeg", quality=72, full_page=False)
            if len(image) > MAX_SCREENSHOT_BYTES:
                return {"success": False, "error": "Screenshot exceeds the 5 MB limit."}
            return {
                "success": True,
                "url": page.url,
                "title": await page.title(),
                "viewport": await page.evaluate("() => ({width: innerWidth, height: innerHeight})"),
                "image_data_url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii"),
                "page_errors": session["page_errors"][-20:],
            }

    async def ui_action(self, user_id: str, action: str, args: dict) -> dict:
        """Forward direct user input from the embedded browser viewport to Playwright."""
        async with self._lock:
            try:
                session = await self._session(user_id)
                page = session["page"]
                if action == "click":
                    viewport = await page.evaluate("() => ({width: innerWidth, height: innerHeight})")
                    x = max(0, min(int(args.get("x", 0)), viewport["width"] - 1))
                    y = max(0, min(int(args.get("y", 0)), viewport["height"] - 1))
                    await page.mouse.click(x, y)
                elif action == "type":
                    value = str(args.get("text") or "")[:10000]
                    await page.keyboard.type(value, delay=5)
                elif action == "press":
                    key = str(args.get("key") or "").strip()
                    if not key or len(key) > 40:
                        return {"success": False, "error": "A valid key is required."}
                    await page.keyboard.press(key)
                elif action == "scroll":
                    delta = max(-2000, min(2000, int(args.get("delta", 0))))
                    await page.mouse.wheel(0, delta)
                elif action == "back":
                    await page.go_back(wait_until="domcontentloaded", timeout=15000)
                elif action == "forward":
                    await page.go_forward(wait_until="domcontentloaded", timeout=15000)
                elif action == "reload":
                    await page.reload(wait_until="domcontentloaded", timeout=30000)
                else:
                    return {"success": False, "error": "Unsupported browser interaction."}
                return {"success": True, "url": page.url, "title": await page.title()}
            except Exception as exc:
                logger.exception("Embedded browser interaction failed: %s", action)
                return {"success": False, "error": f"{type(exc).__name__}: {str(exc)[:500]}"}

    async def _close_user(self, user_id: str) -> None:
        session = self._sessions.pop(user_id, None)
        if session:
            try:
                await session["context"].close()
            finally:
                await session["browser"].close()

    async def close_all(self) -> None:
        async with self._lock:
            for user_id in list(self._sessions):
                await self._close_user(user_id)
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None


browser_vision_service = BrowserVisionService()
