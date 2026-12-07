import { desktopControlApi } from "../core/api_http_client.js";

let activeRequestId = null;
let busy = false;
let modal = null;

const actionLabels = {
  desktop_task: "use your desktop to complete this task",
  desktop_screenshot: "capture a screenshot", desktop_click: "click on the screen",
  desktop_move: "move the pointer", desktop_type: "type text",
  desktop_keypress: "press keyboard keys", desktop_scroll: "scroll a window",
  desktop_windows: "inspect open window titles", desktop_launch: "launch an application",
  desktop_record_start: "record the screen", desktop_record_stop: "stop screen recording",
  desktop_record_status: "check screen recording"
};

function ensureModal() {
  if (modal) return modal;
  modal = document.createElement("div");
  modal.id = "rf-desktop-permission-modal";
  modal.setAttribute("role", "dialog");
  modal.setAttribute("aria-modal", "true");
  modal.style.cssText = "position:fixed;inset:0;z-index:50000;display:none;align-items:center;justify-content:center;padding:20px;background:rgba(0,0,0,.78);backdrop-filter:blur(8px);font:14px Inter,system-ui,sans-serif;color:#e8f0f5";
  modal.innerHTML = '<section style="width:min(460px,100%);padding:24px;border:1px solid rgba(155,225,93,.45);border-radius:18px;background:#101820;box-shadow:0 24px 90px #000a"><div style="display:flex;gap:14px;align-items:center;margin-bottom:18px"><div style="width:42px;height:42px;border-radius:12px;background:#9be15d1a;color:#9be15d;display:grid;place-items:center;font-size:22px">⌖</div><div><div style="font-size:10px;letter-spacing:.16em;color:#9be15d;font-weight:800">RUNTIMEFORCE PERMISSION</div><h2 style="margin:4px 0 0;font-size:20px">Desktop Control needed</h2></div></div><p id="rf-desktop-permission-copy" style="line-height:1.6;color:#c2cdd5;margin:0 0 12px"></p><p style="font-size:12px;line-height:1.6;color:#91a3b0;margin:0 0 20px">RuntimeForce will only control this signed-in desktop session. Ubuntu may show an additional system permission dialog. You can deny access at any time.</p><div id="rf-desktop-permission-error" style="display:none;color:#ff9b9b;font-size:12px;margin-bottom:12px"></div><div style="display:flex;justify-content:flex-end;gap:10px"><button id="rf-desktop-permission-deny" type="button" style="padding:10px 15px;border:1px solid #34434f;border-radius:9px;background:#1a2731;color:#dbe5eb;cursor:pointer">Deny</button><button id="rf-desktop-permission-allow" type="button" style="padding:10px 15px;border:0;border-radius:9px;background:#9be15d;color:#10160b;font-weight:800;cursor:pointer">Allow Desktop Control</button></div></section>';
  document.body.appendChild(modal);
  modal.querySelector("#rf-desktop-permission-allow").addEventListener("click", approve);
  modal.querySelector("#rf-desktop-permission-deny").addEventListener("click", deny);
  return modal;
}

function show(request) {
  const root = ensureModal();
  activeRequestId = request.id;
  const action = actionLabels[request.action] || "interact with your desktop";
  root.querySelector("#rf-desktop-permission-copy").textContent = "This task needs RuntimeForce to " + action + ". The task is paused until you allow or deny access.";
  root.querySelector("#rf-desktop-permission-error").style.display = "none";
  root.style.display = "flex";
}

function close() { if (modal) modal.style.display = "none"; activeRequestId = null; }

async function approve() {
  if (busy) return;
  busy = true;
  const root = ensureModal();
  const allow = root.querySelector("#rf-desktop-permission-allow");
  const denyButton = root.querySelector("#rf-desktop-permission-deny");
  allow.disabled = denyButton.disabled = true;
  allow.textContent = "Requesting OS access…";
  try { await desktopControlApi.arm(); close(); }
  catch (error) { const box = root.querySelector("#rf-desktop-permission-error"); box.textContent = error.message || "Desktop Control could not be enabled."; box.style.display = "block"; allow.textContent = "Try again"; }
  finally { busy = false; allow.disabled = denyButton.disabled = false; }
}

async function deny() {
  if (busy) return;
  busy = true;
  try { await desktopControlApi.deny(); close(); }
  catch (error) { const box = ensureModal().querySelector("#rf-desktop-permission-error"); box.textContent = error.message || "Unable to decline the request."; box.style.display = "block"; }
  finally { busy = false; }
}

async function poll() {
  if (busy || !document.body || (!localStorage.getItem("rf_jwt_token") && !localStorage.getItem("access_token"))) return;
  try { const data = await desktopControlApi.permissionRequest(); const request = data.request; if (request && request.decision === "pending") { if (request.id !== activeRequestId) show(request); } else if (activeRequestId) close(); }
  catch (_) { /* Shared API client handles session recovery. */ }
}

function start() { poll(); window.setInterval(poll, 900); }
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true }); else start();
