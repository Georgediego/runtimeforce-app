"""Wayland desktop control through XDG Desktop Portal and PipeWire.

The compositor owns the permission prompt. No global input hooks or compositor bypasses
are used. The session is non-persistent and is closed when Desktop Control is disarmed.
"""
import asyncio
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

PORTAL = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
RD_IFACE = "org.freedesktop.portal.RemoteDesktop"
SC_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"

KEYSYMS = {
    "enter": 0xFF0D, "return": 0xFF0D, "escape": 0xFF1B, "esc": 0xFF1B,
    "backspace": 0xFF08, "tab": 0xFF09, "space": 0x20, "delete": 0xFFFF,
    "home": 0xFF50, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53,
    "down": 0xFF54, "pageup": 0xFF55, "pagedown": 0xFF56, "end": 0xFF57,
    "shift": 0xFFE1, "shiftleft": 0xFFE1, "ctrl": 0xFFE3, "control": 0xFFE3,
    "ctrlleft": 0xFFE3, "alt": 0xFFE9, "altleft": 0xFFE9,
    "super": 0xFFEB, "superleft": 0xFFEB, "win": 0xFFEB, "winleft": 0xFFEB, "cmd": 0xFFEB, "meta": 0xFFE7, "capslock": 0xFFE5,
    "f1": 0xFFBE, "f2": 0xFFBF, "f3": 0xFFC0, "f4": 0xFFC1,
    "f5": 0xFFC2, "f6": 0xFFC3, "f7": 0xFFC4, "f8": 0xFFC5,
    "f9": 0xFFC6, "f10": 0xFFC7, "f11": 0xFFC8, "f12": 0xFFC9,
}
BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}


def _unwrap(value):
    if hasattr(value, "value"):
        return _unwrap(value.value)
    if isinstance(value, dict):
        return {key: _unwrap(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_unwrap(item) for item in value]
    return value


class WaylandDesktopBackend:
    def __init__(self):
        self.bus = None
        self.session_path: Optional[str] = None
        self.pipewire_fd: Optional[int] = None
        self.record_pipewire_fd: Optional[int] = None
        self.stream_id: Optional[int] = None
        self.stream_target: Optional[str] = None
        self.width = 0
        self.height = 0
        self._image_width = 0
        self._image_height = 0
        self.record_process = None
        self.record_path: Optional[str] = None
        self._message_handler = None

    @staticmethod
    def dependencies():
        missing = []
        try:
            import dbus_next  # noqa: F401
        except Exception:
            missing.append("Python package dbus-next")
        if not shutil.which("gst-launch-1.0"):
            missing.append("GStreamer (gst-launch-1.0)")
        try:
            import PIL  # noqa: F401
        except Exception:
            missing.append("Pillow")
        if not shutil.which("wl-copy") or not shutil.which("wl-paste"):
            missing.append("wl-clipboard (wl-copy/wl-paste)")
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            missing.append("D-Bus user session")
        if not os.environ.get("WAYLAND_DISPLAY"):
            missing.append("WAYLAND_DISPLAY")
        return missing

    async def _call(self, path, interface, member, signature="", body=None, unix_fds=None):
        from dbus_next import Message, MessageType
        reply = await self.bus.call(Message(
            destination=PORTAL, path=path, interface=interface, member=member,
            signature=signature, body=body or [], unix_fds=unix_fds or [],
        ))
        if reply.message_type == MessageType.ERROR:
            detail = str(reply.body[0]) if reply.body else f"Portal call failed: {member}"
            raise RuntimeError(f"{interface}.{member}: {detail}")
        return reply

    async def _portal_request(self, interface, method, signature, body):
        from dbus_next import Message, MessageType
        import uuid
        token = "rf_" + uuid.uuid4().hex
        if body and isinstance(body[-1], dict):
            from dbus_next import Variant
            body[-1]["handle_token"] = Variant("s", token)
        sender = self.bus.unique_name.lstrip(":").replace(".", "_")
        expected_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        request_path = [expected_path]
        rule = (
            "type='signal',sender='org.freedesktop.portal.Desktop',"
            f"path='{expected_path}',interface='{REQUEST_IFACE}',member='Response'"
        )
        await self.bus.call(Message(
            destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus", member="AddMatch",
            signature="s", body=[rule],
        ))
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def on_message(message):
            if (message.message_type == MessageType.SIGNAL
                    and message.path == request_path[0]
                    and message.interface == REQUEST_IFACE
                    and message.member == "Response"
                    and not future.done()):
                future.set_result((message.body[0], _unwrap(message.body[1])))
            return False

        self.bus.add_message_handler(on_message)
        try:
            reply = await self._call(PORTAL_PATH, interface, method, signature, body)
            actual_path = str(reply.body[0])
            if actual_path != expected_path:
                # Older portal versions may not implement predictable request paths.
                old_rule = rule
                new_rule = old_rule.replace(expected_path, actual_path)
                request_path[0] = actual_path
                await self.bus.call(Message(
                    destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus", member="RemoveMatch",
                    signature="s", body=[old_rule],
                ))
                await self.bus.call(Message(
                    destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus", member="AddMatch",
                    signature="s", body=[new_rule],
                ))
            response, results = await asyncio.wait_for(future, timeout=180)
            if response != 0:
                raise RuntimeError("Desktop permission request was cancelled or denied.")
            return results
        finally:
            self.bus.remove_message_handler(on_message)
            try:
                await self.bus.call(Message(
                    destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus", member="RemoveMatch",
                    signature="s", body=[rule.replace(expected_path, request_path[0])],
                ))
            except Exception:
                pass

    async def start(self):
        missing = self.dependencies()
        if missing:
            raise RuntimeError("Wayland Desktop Control dependencies missing: " + ", ".join(missing))
        from dbus_next.aio import MessageBus
        from dbus_next import Variant
        self.bus = await MessageBus().connect()

        created = await self._portal_request(
            RD_IFACE, "CreateSession", "a{sv}",
            [{"handle_token": Variant("s", "rf_create_" + os.urandom(6).hex()),
              "session_handle_token": Variant("s", "rf_session_" + os.urandom(6).hex())}],
        )
        self.session_path = str(created["session_handle"])

        await self._portal_request(
            RD_IFACE, "SelectDevices", "oa{sv}",
            [self.session_path, {"types": Variant("u", 3), "persist_mode": Variant("u", 0),
                                 "handle_token": Variant("s", "rf_devices_" + os.urandom(6).hex())}],
        )
        await self._portal_request(
            SC_IFACE, "SelectSources", "oa{sv}",
            [self.session_path, {"types": Variant("u", 1), "multiple": Variant("b", False),
                                 "handle_token": Variant("s", "rf_sources_" + os.urandom(6).hex())}],
        )
        started = await self._portal_request(
            RD_IFACE, "Start", "osa{sv}",
            [self.session_path, "", {"handle_token": Variant("s", "rf_start_" + os.urandom(6).hex())}],
        )
        streams = started.get("streams") or []
        if not streams:
            await self.close()
            raise RuntimeError("The desktop portal did not provide a screen stream.")
        self.stream_id = int(streams[0][0])
        props = _unwrap(streams[0][1])
        self.stream_target = str(props.get("pipewire-serial", self.stream_id))
        logical_size = props.get("logical_size") or props.get("size")
        if logical_size and len(logical_size) == 2:
            self.width, self.height = int(logical_size[0]), int(logical_size[1])

        return {"success": True, "backend": "xdg-desktop-portal", "armed": True,
                "message": "Wayland screen and input permissions granted by the system portal."}

    async def _open_pipewire_fd(self):
        try:
            return await self._open_pipewire_fd_once()
        except RuntimeError as exc:
            # Some portal/compositor combinations invalidate a RemoteDesktop
            # session between Start() and the first PipeWire connection. Recover
            # once by creating a fresh combined session instead of leaving ATM
            # with a permanently stale backend.
            if "invalid session" not in str(exc).lower():
                raise
            await self.close()
            await self.start()
            return await self._open_pipewire_fd_once()

    async def _open_pipewire_fd_once(self):
        if not self.bus or not self.session_path:
            raise RuntimeError("Wayland portal session is not active; re-arm Desktop Control.")
        opened = await self._call(
            PORTAL_PATH, SC_IFACE, "OpenPipeWireRemote", "oa{sv}",
            [self.session_path, {}],
        )
        if not opened.unix_fds:
            raise RuntimeError("The desktop portal did not return a PipeWire file descriptor.")
        return os.dup(opened.unix_fds[int(opened.body[0])])

    async def _notify(self, member, signature, body):
        if not self.bus or not self.session_path:
            raise RuntimeError("Wayland desktop portal session is not active.")
        await self._call(PORTAL_PATH, RD_IFACE, member, signature, [self.session_path, {}, *body])

    async def screenshot(self):
        if not self.session_path or not self.stream_target:
            raise RuntimeError("Wayland screen capture is not active.")
        fd = await self._open_pipewire_fd()
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as output:
            path = output.name
        try:
            command = [
                "gst-launch-1.0", "-q", "pipewiresrc", f"fd={fd}",
                f"target-object={self.stream_target}", "num-buffers=1", "!",
                "videoconvert", "!", "jpegenc", "!", "filesink", f"location={path}",
            ]
            result = await asyncio.to_thread(
                subprocess.run, command, pass_fds=(fd,), capture_output=True, text=True, timeout=15
            )
            if result.returncode != 0 or not os.path.isfile(path) or os.path.getsize(path) == 0:
                raise RuntimeError((result.stderr or "PipeWire screenshot capture failed.")[-1200:])
            from PIL import Image
            import base64
            import io
            with Image.open(path) as source:
                image = source.convert("RGB")
                original_width, original_height = image.size
                if not self.width or not self.height:
                    self.width, self.height = original_width, original_height
                image.thumbnail((1600, 1600))
                self._image_width, self._image_height = image.size
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=82, optimize=True)
            return {"success": True, "width": self._image_width, "height": self._image_height,
                    "image_data_url": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"),
                    "message": "Screenshot captured through the Wayland screen portal."}
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass

    async def click(self, x, y, clicks=1, button="left"):
        if button not in BUTTONS:
            raise ValueError("button must be left, right, or middle")
        x, y = self._scale_coordinates(x, y)
        await self._notify("NotifyPointerMotionAbsolute", "udd", [int(self.stream_id), x, y])
        for _ in range(max(1, min(3, int(clicks)))):
            await self._notify("NotifyPointerButton", "iu", [BUTTONS[button], 1])
            await self._notify("NotifyPointerButton", "iu", [BUTTONS[button], 0])
        return {"success": True, "action": "click", "x": int(x), "y": int(y), "button": button}

    def _scale_coordinates(self, x, y):
        scale_x = self.width / self._image_width if self.width and self._image_width else 1.0
        scale_y = self.height / self._image_height if self.height and self._image_height else 1.0
        return float(x) * scale_x, float(y) * scale_y

    async def move(self, x, y):
        x, y = self._scale_coordinates(x, y)
        await self._notify("NotifyPointerMotionAbsolute", "udd", [int(self.stream_id), x, y])
        return {"success": True, "action": "move", "x": int(x), "y": int(y)}

    async def keypress(self, keys):
        if isinstance(keys, str):
            keys = [keys]
        if not isinstance(keys, list) or not keys or len(keys) > 4:
            raise ValueError("keys must contain between 1 and 4 key names.")
        resolved = []
        for key in keys:
            name = str(key).lower().replace("_", "")
            if name in KEYSYMS:
                resolved.append(KEYSYMS[name])
            elif len(name) == 1 and name.isascii():
                resolved.append(ord(name))
            else:
                raise ValueError(f"Unsupported Wayland key name: {key}")
        for keysym in resolved:
            await self._notify("NotifyKeyboardKeysym", "iu", [keysym, 1])
        for keysym in reversed(resolved):
            await self._notify("NotifyKeyboardKeysym", "iu", [keysym, 0])
        return {"success": True, "action": "keypress", "keys": keys}

    async def type_text(self, value):
        if len(value) > 10000:
            raise ValueError("Text input is limited to 10,000 characters per action.")
        try:
            previous = await asyncio.to_thread(
                subprocess.run, ["wl-paste", "--no-newline"], capture_output=True,
                text=True, timeout=3, check=True
            )
            await asyncio.to_thread(
                subprocess.run, ["wl-copy"], input=value, text=True, timeout=3, check=True
            )
            await self.keypress(["ctrl", "v"])
            await asyncio.sleep(0.15)
        except Exception as exc:
            raise RuntimeError(
                "Wayland text input needs a working wl-clipboard session (wl-copy/wl-paste)."
            ) from exc
        finally:
            if "previous" in locals():
                try:
                    await asyncio.to_thread(
                        subprocess.run, ["wl-copy"], input=previous.stdout, text=True,
                        timeout=3, check=True
                    )
                except Exception:
                    pass
        return {"success": True, "action": "type", "characters": len(value)}

    async def scroll(self, amount):
        steps = max(-20, min(20, int(amount)))
        await self._notify("NotifyPointerAxisDiscrete", "ui", [0, -steps])
        return {"success": True, "action": "scroll", "amount": steps}

    async def start_recording(self, output):
        if self.record_process and self.record_process.poll() is None:
            return {"success": False, "error": "A screen recording is already running.", "output": self.record_path}
        path = str(Path(output).expanduser().resolve())
        if not path.lower().endswith(".mp4"):
            raise ValueError("Recording output must use the .mp4 extension.")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        if os.path.exists(path):
            raise FileExistsError(f"Recording already exists: {path}")
        if subprocess.run(["gst-inspect-1.0", "x264enc"], capture_output=True).returncode != 0:
            raise RuntimeError("MP4 recording needs the GStreamer x264 encoder. Install gstreamer1.0-plugins-ugly.")
        fd = await self._open_pipewire_fd()
        self.record_pipewire_fd = fd
        command = [
            "gst-launch-1.0", "-q", "pipewiresrc", f"fd={fd}",
            f"target-object={self.stream_target}", "!", "videoconvert", "!",
            "x264enc", "tune=zerolatency", "speed-preset=ultrafast", "!",
            "h264parse", "!", "mp4mux", "!", "filesink", f"location={path}",
        ]
        try:
            self.record_process = subprocess.Popen(command, pass_fds=(fd,), stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except Exception:
            os.close(fd)
            self.record_pipewire_fd = None
            raise
        await asyncio.sleep(0.5)
        if self.record_process.poll() is not None:
            error = self.record_process.stderr.read().decode("utf-8", "replace")[-1000:]
            self.record_process = None
            os.close(fd)
            self.record_pipewire_fd = None
            raise RuntimeError("GStreamer could not start recording: " + error)
        self.record_path = path
        return {"success": True, "recording": True, "output": path}

    async def stop_recording(self):
        process = self.record_process
        if not process:
            return {"success": True, "recording": False, "output": self.record_path}
        process.send_signal(signal.SIGINT)
        try:
            await asyncio.to_thread(process.wait, 15)
        except subprocess.TimeoutExpired:
            process.terminate()
            await asyncio.to_thread(process.wait, 3)
        self.record_process = None
        if self.record_pipewire_fd is not None:
            try:
                os.close(self.record_pipewire_fd)
            except OSError:
                pass
            self.record_pipewire_fd = None
        valid = bool(self.record_path and os.path.isfile(self.record_path)
                     and os.path.getsize(self.record_path) > 0 and process.returncode == 0)
        return {"success": valid, "recording": False, "output": self.record_path,
                **({} if valid else {"error": "GStreamer did not finalize a valid MP4 recording."})}

    async def close(self):
        if self.record_process and self.record_process.poll() is None:
            await self.stop_recording()
        if self.session_path and self.bus:
            try:
                await self._call(self.session_path, SESSION_IFACE, "Close")
            except Exception:
                pass
        if self.pipewire_fd is not None:
            try:
                os.close(self.pipewire_fd)
            except OSError:
                pass
        if self.record_pipewire_fd is not None:
            try:
                os.close(self.record_pipewire_fd)
            except OSError:
                pass
        self.pipewire_fd = None
        self.record_pipewire_fd = None
        self.session_path = None
        self.stream_id = None
        self.stream_target = None
        if self.bus:
            self.bus.disconnect()
            self.bus = None
