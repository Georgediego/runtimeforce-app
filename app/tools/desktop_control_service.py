"""
Local desktop automation for the interactive user session.

The bridge is intentionally in-process: it never targets an SSH workspace or VPS.
A user must explicitly arm control from the local IDE before ATM can interact.
"""
import asyncio
import base64
import io
import importlib.util
import logging
import os
import platform
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("runtimeforce.desktop")

class DesktopControlService:
    def __init__(self):
        self._armed_user: Optional[str] = None
        self._lock = threading.RLock()
        self._record_process = None
        self._record_thread = None
        self._record_stop = threading.Event()
        self._record_path: Optional[str] = None
        self._wayland_backend = None
        self._permission_requests: Dict[str, Dict[str, Any]] = {}
        self._permission_events: Dict[str, asyncio.Event] = {}
        self._permission_waiters: Dict[str, int] = {}

    @staticmethod
    def _prepare_wayland_environment() -> None:
        if platform.system().lower() != "linux":
            return
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        if not os.environ.get("XDG_RUNTIME_DIR") and os.path.isdir(runtime_dir):
            os.environ["XDG_RUNTIME_DIR"] = runtime_dir
        bus_path = os.path.join(runtime_dir, "bus")
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS") and os.path.exists(bus_path):
            os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_path}"
        if not os.environ.get("WAYLAND_DISPLAY"):
            try:
                sockets = sorted(
                    entry for entry in os.listdir(runtime_dir)
                    if entry.startswith("wayland-") and os.path.exists(os.path.join(runtime_dir, entry))
                )
                if sockets:
                    os.environ["WAYLAND_DISPLAY"] = sockets[0]
            except OSError:
                pass

    def _platform_status(self) -> Dict[str, Any]:
        system = platform.system().lower()
        if system == "linux":
            self._prepare_wayland_environment()
        if system not in {"windows", "darwin", "linux"}:
            return {"supported": False, "reason": f"Unsupported operating system: {system}"}
        if system == "linux" and os.environ.get("WAYLAND_DISPLAY"):
            from app.tools.wayland_desktop_backend import WaylandDesktopBackend
            missing = WaylandDesktopBackend.dependencies()
            if missing:
                return {"supported": False, "reason": "Missing Wayland desktop dependencies: " + ", ".join(missing), "backend": "wayland-portal"}
            if not shutil.which("gst-inspect-1.0") or subprocess.run(
                ["gst-inspect-1.0", "pipewiresrc"], capture_output=True
            ).returncode != 0:
                return {"supported": False, "reason": "GStreamer PipeWire plugin is missing. Install gstreamer1.0-pipewire.", "backend": "wayland-portal"}
            return {"supported": True, "backend": "XDG Desktop Portal + PipeWire"}
        missing_dependencies = [
            module for module in ("pyautogui", "mss", "PIL")
            if importlib.util.find_spec(module) is None
        ]
        if missing_dependencies:
            return {"supported": False, "reason": "Missing desktop dependencies: " + ", ".join(missing_dependencies)}
        if system == "linux" and not os.environ.get("DISPLAY"):
            return {"supported": False, "reason": "No graphical X11 or Wayland desktop session is attached to RuntimeForce."}
        return {"supported": True, "backend": "PyAutoGUI + MSS"}

    def permission_request(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            request = self._permission_requests.get(str(user_id))
            return dict(request) if request else None

    def deny_permission(self, user_id: str, reason: str = "The user declined Desktop Control.") -> Dict[str, Any]:
        user_id = str(user_id)
        with self._lock:
            request = self._permission_requests.get(user_id)
            event = self._permission_events.get(user_id)
            if request:
                request["decision"] = "denied"
                request["message"] = reason
            if event:
                event.set()
        return {"success": True, "pending": False, "decision": "denied"}

    async def _wait_for_permission(self, user_id: str, tool_name: str) -> None:
        user_id = str(user_id)
        with self._lock:
            if self._armed_user == user_id:
                return
            event = self._permission_events.get(user_id)
            if event is None:
                event = asyncio.Event()
                self._permission_events[user_id] = event
                self._permission_requests[user_id] = {
                    "id": f"{user_id}:{time.time_ns()}",
                    "action": str(tool_name)[:80],
                    "created_at": time.time(),
                    "decision": "pending",
                    "message": "RuntimeForce needs permission to interact with your desktop.",
                }
            else:
                request = self._permission_requests.get(user_id)
                if request and request.get("action") != tool_name:
                    request["additional_actions"] = list(dict.fromkeys(
                        [*request.get("additional_actions", []), str(tool_name)[:80]]
                    ))[:10]
            self._permission_waiters[user_id] = self._permission_waiters.get(user_id, 0) + 1
        try:
            await asyncio.wait_for(event.wait(), timeout=180)
        except asyncio.CancelledError:
            # The task was stopped while waiting: do not leave a pending dialog or a
            # stale event behind for the next task.
            with self._lock:
                self._permission_waiters[user_id] = max(0, self._permission_waiters.get(user_id, 1) - 1)
                if not self._permission_waiters[user_id] and self._permission_events.get(user_id) is event:
                    self._permission_requests.pop(user_id, None)
                    self._permission_events.pop(user_id, None)
            raise
        except asyncio.TimeoutError as exc:
            with self._lock:
                self._permission_waiters[user_id] = max(0, self._permission_waiters.get(user_id, 1) - 1)
                self._permission_requests.pop(user_id, None)
                self._permission_events.pop(user_id, None)
            raise PermissionError("Desktop Control approval timed out. Submit the task again when ready.") from exc
        with self._lock:
            self._permission_waiters[user_id] = max(0, self._permission_waiters.get(user_id, 1) - 1)
            request = self._permission_requests.pop(user_id, {})
            self._permission_events.pop(user_id, None)
            armed = self._armed_user == user_id
        if not armed:
            raise PermissionError(request.get("message") or "Desktop Control permission was declined.")

    async def request_permission(self, user_id: str, action: str = "desktop_task") -> Dict[str, Any]:
        user_id = str(user_id)
        with self._lock:
            already_armed = self._armed_user == user_id
        if not already_armed:
            await self._wait_for_permission(user_id, action)
        self._require_armed(user_id)
        return {"success": True, "armed": True, "message": "Desktop Control approved for this task."}

    def status(self, user_id: Optional[str] = None) -> Dict[str, Any]:
        status = self._platform_status()
        with self._lock:
            armed = bool(self._armed_user and (user_id is None or self._armed_user == str(user_id)))
            permission_request = dict(self._permission_requests.get(str(user_id))) if user_id is not None and self._permission_requests.get(str(user_id)) else None
            return {
                **status,
                "platform": platform.system(),
                "armed": armed,
                "permission_request": permission_request,
                "recording": (getattr(self._wayland_backend, "record_process", None) is not None and getattr(self._wayland_backend, "record_process").poll() is None) if self._wayland_backend else (self._record_process is not None and self._record_process.poll() is None),
            }

    async def arm(self, user_id: str) -> Dict[str, Any]:
        status = self._platform_status()
        if not status.get("supported"):
            return {"success": False, "error": status.get("reason", "Desktop control is unavailable.")}
        with self._lock:
            if self._armed_user and self._armed_user != str(user_id):
                return {"success": False, "error": "Desktop control is already armed by another local user."}
        if status.get("backend") == "XDG Desktop Portal + PipeWire":
            from app.tools.wayland_desktop_backend import WaylandDesktopBackend
            backend = WaylandDesktopBackend()
            try:
                await backend.start()
            except Exception as exc:
                await backend.close()
                return {"success": False, "error": str(exc)}
            self._wayland_backend = backend
        else:
            try:
                import pyautogui  # noqa: F401
                import mss  # noqa: F401
            except Exception as exc:
                return {"success": False, "error": f"Desktop dependencies are unavailable: {exc}"}
        with self._lock:
            self._armed_user = str(user_id)
            pending = self._permission_events.get(str(user_id))
            if pending:
                request = self._permission_requests.get(str(user_id))
                if request:
                    request["decision"] = "approved"
                    request["message"] = "Desktop Control is enabled for this session."
                pending.set()
        return {"success": True, "message": "Desktop control armed for this local session.", **self.status(user_id)}

    async def disarm(self, user_id: str) -> Dict[str, Any]:
        with self._lock:
            if self._armed_user not in (None, str(user_id)):
                return {"success": False, "error": "Desktop control is owned by another user."}
            self._armed_user = None
        if self._wayland_backend:
            await self._wayland_backend.close()
            self._wayland_backend = None
        else:
            self.stop_recording(user_id, allow_disarmed=True)
        return {"success": True, "armed": False}

    def _require_armed(self, user_id: str) -> None:
        with self._lock:
            if self._armed_user != str(user_id):
                raise PermissionError("Desktop Control is not armed. Enable it from the local RuntimeForce desktop controls first.")
        status = self._platform_status()
        if not status.get("supported"):
            raise RuntimeError(status.get("reason", "Desktop control is unavailable."))

    @staticmethod
    def _automation():
        import pyautogui
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.12
        return pyautogui

    async def execute(self, name: str, args: Dict[str, Any], user_id: str) -> Dict[str, Any]:
        if name == "desktop_control_status":
            return self.status(user_id)
        if self.status(user_id).get("armed") is not True:
            await self._wait_for_permission(user_id, name)
        self._require_armed(user_id)
        if self._wayland_backend:
            return await self._execute_wayland(name, args)
        return await asyncio.to_thread(self._execute_sync, name, args)

    async def _execute_wayland(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        backend = self._wayland_backend
        if not backend:
            raise RuntimeError("Wayland portal session is not active.")
        if name == "desktop_screenshot":
            return await backend.screenshot()
        if name == "desktop_click":
            return await backend.click(args["x"], args["y"], args.get("clicks", 1), args.get("button", "left"))
        if name == "desktop_move":
            return await backend.move(args["x"], args["y"])
        if name == "desktop_type":
            return await backend.type_text(str(args.get("text", "")))
        if name == "desktop_keypress":
            return await backend.keypress(args.get("keys", []))
        if name == "desktop_scroll":
            return await backend.scroll(args.get("amount", 0))
        if name == "desktop_windows":
            return {"success": False, "error": "Window enumeration is not exposed by the Wayland portal for privacy reasons."}
        if name == "desktop_launch":
            app = str(args.get("application", "")).strip()
            app_args = args.get("args", [])
            if not app or len(app) > 300 or not isinstance(app_args, list) or len(app_args) > 20:
                raise ValueError("Provide an application and up to 20 argument strings.")
            subprocess.Popen([app, *[str(value)[:500] for value in app_args]],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return {"success": True, "launched": app}
        if name == "desktop_record_status":
            running = backend.record_process is not None and backend.record_process.poll() is None
            return {"success": True, "recording": running, "output": backend.record_path if running else None}
        if name == "desktop_record_start":
            return await backend.start_recording(str(args.get("output", "runtimeforce-desktop-recording.mp4")))
        if name == "desktop_record_stop":
            return await backend.stop_recording()
        raise ValueError(f"Unknown desktop tool: {name}")

    def _execute_sync(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        pyautogui = self._automation()
        if name == "desktop_screenshot":
            import mss
            from PIL import Image
            with mss.mss() as capture:
                monitor_index = int(args.get("monitor", 1))
                monitors = capture.monitors
                if monitor_index < 0 or monitor_index >= len(monitors):
                    raise ValueError(f"Monitor must be between 0 and {len(monitors) - 1}.")
                shot = capture.grab(monitors[monitor_index])
                image = Image.frombytes("RGB", shot.size, shot.rgb)
                image.thumbnail((1600, 1600))
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=82, optimize=True)
                encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
                return {
                    "success": True,
                    "width": image.width,
                    "height": image.height,
                    "image_data_url": f"data:image/jpeg;base64,{encoded}",
                    "message": "Screenshot captured and attached to the ATM vision context.",
                }

        if name == "desktop_click":
            x, y = int(args["x"]), int(args["y"])
            clicks = max(1, min(3, int(args.get("clicks", 1))))
            button = str(args.get("button", "left")).lower()
            if button not in {"left", "right", "middle"}:
                raise ValueError("button must be left, right, or middle")
            pyautogui.click(x=x, y=y, clicks=clicks, button=button)
            return {"success": True, "action": "click", "x": x, "y": y, "clicks": clicks, "button": button}

        if name == "desktop_move":
            x, y = int(args["x"]), int(args["y"])
            pyautogui.moveTo(x, y, duration=min(1.5, max(0, float(args.get("duration", 0.2)))))
            return {"success": True, "action": "move", "x": x, "y": y}

        if name == "desktop_type":
            value = str(args.get("text", ""))
            if len(value) > 10000:
                raise ValueError("Text input is limited to 10,000 characters per action.")
            try:
                import pyperclip
                previous_clipboard = pyperclip.paste()
                try:
                    pyperclip.copy(value)
                    pyautogui.hotkey("command" if platform.system() == "Darwin" else "ctrl", "v")
                    time.sleep(0.15)
                finally:
                    pyperclip.copy(previous_clipboard)
            except Exception as exc:
                if not value.isascii():
                    raise RuntimeError(
                        "Unicode text input needs a working system clipboard (install pyperclip and the OS clipboard helper)."
                    ) from exc
                pyautogui.write(value, interval=min(0.1, max(0, float(args.get("interval", 0.01)))))
            return {"success": True, "action": "type", "characters": len(value)}

        if name == "desktop_keypress":
            keys = args.get("keys", [])
            if isinstance(keys, str):
                keys = [keys]
            if not isinstance(keys, list) or not keys or len(keys) > 4:
                raise ValueError("keys must contain between 1 and 4 key names.")
            pyautogui.hotkey(*[str(key).lower() for key in keys])
            return {"success": True, "action": "keypress", "keys": keys}

        if name == "desktop_scroll":
            amount = max(-20, min(20, int(args.get("amount", 0))))
            x, y = args.get("x"), args.get("y")
            pyautogui.moveTo(int(x), int(y), duration=0.1) if x is not None and y is not None else None
            pyautogui.scroll(amount)
            return {"success": True, "action": "scroll", "amount": amount}

        if name == "desktop_windows":
            try:
                windows = pyautogui.getAllWindows()
                return {"success": True, "windows": [
                    {"title": str(window.title)[:300], "active": bool(window.isActive)}
                    for window in windows if str(window.title).strip()
                ][:100]}
            except Exception as exc:
                return {"success": False, "error": f"Window enumeration is unavailable on this platform: {exc}"}

        if name == "desktop_launch":
            app = str(args.get("application", "")).strip()
            app_args = args.get("args", [])
            if not app or len(app) > 300 or not isinstance(app_args, list) or len(app_args) > 20:
                raise ValueError("Provide an application and up to 20 argument strings.")
            command = [app, *[str(value)[:500] for value in app_args]]
            if platform.system() == "Darwin":
                command = ["open", "-a", app, "--args", *[str(value)[:500] for value in app_args]]
            launch_options = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if os.name == "nt":
                launch_options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                launch_options["start_new_session"] = True
            subprocess.Popen(command, **launch_options)
            return {"success": True, "launched": app}

        if name == "desktop_record_status":
            with self._lock:
                running = self._record_process is not None and self._record_process.poll() is None
                return {"success": True, "recording": running, "output": self._record_path if running else None}

        if name == "desktop_record_start":
            return self._start_recording(str(args.get("output", "runtimeforce-desktop-recording.mp4")))

        if name == "desktop_record_stop":
            return self.stop_recording(self._armed_user or "")

        raise ValueError(f"Unknown desktop tool: {name}")

    def _start_recording(self, output: str) -> Dict[str, Any]:
        import shutil
        import mss
        from pathlib import Path
        if self._record_process is not None and self._record_process.poll() is None:
            return {"success": False, "error": "A screen recording is already running.", "output": self._record_path}
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return {"success": False, "error": "FFmpeg is not installed. Install FFmpeg to enable screen recording."}
        output_path = str(Path(output).expanduser().resolve())
        if not output_path.lower().endswith(".mp4"):
            raise ValueError("Recording output must use the .mp4 extension.")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with mss.mss() as capture:
            monitor = capture.monitors[1]
            width, height = int(monitor["width"]), int(monitor["height"])
        fps = 12
        command = [
            ffmpeg, "-n", "-f", "rawvideo", "-pixel_format", "bgra",
            "-video_size", f"{width}x{height}", "-framerate", str(fps), "-i", "-",
            "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", output_path,
        ]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.25)
        if process.poll() is not None:
            return {
                "success": False,
                "recording": False,
                "error": "FFmpeg could not start screen recording. Check display permissions, codec support, and whether the output file already exists.",
                "exit_code": process.returncode,
            }
        self._record_stop.clear()
        self._record_process = process
        self._record_path = output_path

        def capture_frames():
            try:
                import mss
                with mss.mss() as source:
                    bounds = source.monitors[1]
                    while not self._record_stop.is_set() and process.poll() is None:
                        frame = source.grab(bounds)
                        process.stdin.write(frame.raw)
                        self._record_stop.wait(1 / fps)
            except Exception:
                logger.exception("Desktop recording capture failed")
            finally:
                try:
                    process.stdin.close()
                except Exception:
                    pass

        self._record_thread = threading.Thread(target=capture_frames, name="rf-desktop-recording", daemon=True)
        self._record_thread.start()
        return {"success": True, "recording": True, "output": output_path, "fps": fps, "width": width, "height": height}

    def stop_recording(self, user_id: str, allow_disarmed: bool = False) -> Dict[str, Any]:
        with self._lock:
            if not allow_disarmed and self._armed_user != str(user_id):
                return {"success": False, "error": "Desktop control is not armed for this user."}
            process = self._record_process
            path = self._record_path
            if process is None:
                return {"success": True, "recording": False, "output": path}
            self._record_stop.set()
        if self._record_thread and self._record_thread.is_alive():
            self._record_thread.join(timeout=5)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        with self._lock:
            self._record_process = None
            self._record_thread = None
        from pathlib import Path
        output_ready = bool(path and Path(path).is_file() and Path(path).stat().st_size > 0)
        succeeded = process.returncode == 0 and output_ready
        return {
            "success": succeeded,
            "recording": False,
            "output": path,
            "exit_code": process.returncode,
            **({} if succeeded else {"error": "Screen recording did not produce a valid MP4 file."}),
        }


desktop_control_service = DesktopControlService()
