/**
 * Workspace Management UI Controller with Strict Active Project Scope.
 * PATCHED: workspace list is now scoped to the project being EDITED in the
 * Project Settings modal (via setActiveEditingProject), not just the globally
 * active project from localStorage — prevents "all workspaces shown" leaks
 * when editing a project that is not currently active.
 */
import { workspacesApi } from "../core/api_http_client.js";
import { showToast, showConfirm } from "./toast_ui_controller.js";
import { eventBus } from "../core/event_bus.js";
import { escapeHtml } from "../utils/escape.js";

const esc = (value) => escapeHtml(value ?? "");

const INPUT_CLS = "w-full text-xs px-2 py-1.5 rounded bg-[var(--ide-elevated-2)] border border-[var(--ide-border-subtle)] text-[var(--ide-text-primary)] focus:outline-none focus:border-[var(--ide-accent)]";
const LABEL_CLS = "block text-[11px] font-bold uppercase text-[var(--ide-text-muted)] mb-1";

function field(label, inner) {
    return `<label class="block"><span class="${LABEL_CLS}">${label}</span>${inner}</label>`;
}

function renderEditForm(w) {
    const isSsh = (w.type || "local").toLowerCase() === "ssh";
    const auth = (w.auth_type || (w.has_key ? "key" : "password")).toLowerCase();
    const common = `
        ${field("Name", `<input data-f="name" class="${INPUT_CLS}" value="${esc(w.name)}">`)}
        ${field(isSsh ? "Remote path" : "Path", `<input data-f="path" class="${INPUT_CLS} font-mono" value="${esc(w.path || "~")}">`)}`;
    const ssh = !isSsh ? "" : `
        <div class="grid grid-cols-3 gap-2">
            <div class="col-span-2">${field("Host", `<input data-f="host" class="${INPUT_CLS} font-mono" value="${esc(w.host)}">`)}</div>
            ${field("Port", `<input data-f="port" type="number" min="1" max="65535" class="${INPUT_CLS} font-mono" value="${esc(w.port || 22)}">`)}
        </div>
        ${field("Username", `<input data-f="username" class="${INPUT_CLS} font-mono" value="${esc(w.username)}">`)}
        ${field("Authentication", `<select data-f="auth_type" class="ws-edit-auth ${INPUT_CLS}">
            <option value="password" ${auth === "password" ? "selected" : ""}>Password</option>
            <option value="key" ${auth === "key" ? "selected" : ""}>Private key</option>
        </select>`)}
        <div class="ws-edit-password-row ${auth === "password" ? "" : "hidden"}">
            ${field("Password", `<input data-f="password" type="password" autocomplete="new-password" class="${INPUT_CLS}" placeholder="${w.has_password ? "Leave empty to keep current password" : "Not set — enter password"}">`)}
        </div>
        <div class="ws-edit-key-row ${auth === "key" ? "" : "hidden"} space-y-2">
            ${field("Private key", `<textarea data-f="private_key" rows="4" class="${INPUT_CLS} font-mono" placeholder="${w.has_key ? "Leave empty to keep current key" : "-----BEGIN OPENSSH PRIVATE KEY-----"}"></textarea>`)}
            ${field("Passphrase", `<input data-f="passphrase" type="password" autocomplete="new-password" class="${INPUT_CLS}" placeholder="Only if the new key is encrypted">`)}
        </div>`;
    return `
        <div class="ws-edit-form hidden mt-1.5 p-2.5 rounded-lg border border-[var(--ide-accent)]/40 bg-[var(--ide-elevated)] space-y-2" data-id="${esc(w.id)}">
            ${common}
            ${ssh}
            <div class="flex justify-end gap-1.5 pt-1">
                <button class="ws-edit-cancel text-[11px] px-2.5 py-1 rounded bg-[var(--ide-elevated-2)] text-[var(--ide-text-primary)] font-bold cursor-pointer">Cancel</button>
                <button class="ws-edit-save text-[11px] px-2.5 py-1 rounded bg-[var(--ide-accent)] text-black font-bold hover:brightness-110 cursor-pointer">Save</button>
            </div>
        </div>`;
}

function collectEditPayload(form, w) {
    const value = (name) => form.querySelector(`[data-f="${name}"]`)?.value ?? "";
    const payload = { name: value("name").trim(), path: value("path").trim() };
    if ((w.type || "local").toLowerCase() === "ssh") {
        payload.host = value("host").trim();
        payload.port = parseInt(value("port"), 10) || 22;
        payload.username = value("username").trim();
        payload.auth_type = value("auth_type") || "password";
        if (payload.auth_type === "password") {
            const pw = value("password");
            if (pw) payload.password = pw;
        } else {
            const key = value("private_key").trim();
            if (key) {
                payload.private_key = key;
                const pp = value("passphrase");
                if (pp) payload.passphrase = pp;
            }
        }
    }
    return payload;
}

let editingProjectId = null;

function resolveScopedProjectId(explicitId) {
    return explicitId || editingProjectId || localStorage.getItem("rf_active_project_id") || "";
}

export const workspaceUIController = {
    setActiveEditingProject(projectId) {
        editingProjectId = projectId || null;
    },

    async loadActiveWorkspace() {
        try {
            const data = await workspacesApi.active();
            const active = data.active;
            const nameEl = document.getElementById("workspace-name");
            const pathEl = document.getElementById("workspace-path");

            if (active) {
                if (nameEl) nameEl.textContent = active.name;
                if (pathEl) pathEl.textContent = active.path || active.host || "~";
            } else {
                if (nameEl) nameEl.textContent = "No Active Workspace";
                if (pathEl) pathEl.textContent = "Click to configure in Settings";
            }
        } catch (e) {
            console.warn("Failed to load active workspace:", e);
        }
    },

    async loadWorkspacesList(projectIdOverride = null) {
        const container = document.getElementById("ws-list");
        if (!container) return;
        const scopedProjectId = resolveScopedProjectId(projectIdOverride);

        if (!scopedProjectId) {
            container.innerHTML = '<div class="text-center text-xs text-[var(--ide-text-muted)] py-4">No project selected</div>';
            return;
        }

        try {
            const data = await workspacesApi.list(scopedProjectId);
            const list = data.workspaces || [];
            if (!list.length) {
                container.innerHTML = '<div class="text-center text-xs text-[var(--ide-text-muted)] py-4">No workspaces configured for this project</div>';
                return;
            }

            const byId = new Map(list.map(w => [String(w.id), w]));
            const multiNote = list.length > 1
                ? `<div class="text-[11px] text-[var(--ide-text-muted)] mb-2 px-0.5">${list.length} workspaces connected. The AI can use all of them in one task; the primary one is the default.</div>`
                : "";
            container.innerHTML = multiNote + list.map(w => `
                <div class="ws-item mb-2" data-id="${esc(w.id)}">
                <div class="ws-card flex items-center justify-between p-2.5 bg-[var(--ide-elevated)] rounded-lg border border-[var(--ide-border-subtle)]" data-id="${esc(w.id)}">
                    <div class="flex items-center gap-2 min-w-0 flex-1">
                        <span class="w-2 h-2 rounded-full ${w.is_active ? 'bg-[var(--ide-success)] animate-pulse' : 'bg-gray-500'}"></span>
                        <div class="min-w-0 flex-1">
                            <div class="flex items-center gap-2">
                                <span class="text-xs font-bold text-[var(--ide-text-primary)] truncate">${esc(w.name)}</span>
                                <span class="text-[11px] font-mono font-bold px-1.5 py-0.2 rounded bg-[var(--ide-accent)]/10 text-[var(--ide-accent)] uppercase">${esc((w.type || 'local').toUpperCase())}</span>
                            </div>
                            <div class="text-[11px] text-[var(--ide-text-muted)] font-mono truncate">${esc(w.type === "ssh" ? `${w.username || ""}@${w.host || ""}:${w.path || "~"}` : (w.path || "~"))}</div>
                        </div>
                    </div>
                    <div class="flex items-center gap-1.5 shrink-0">
                        <button class="test-ws-btn text-[11px] px-2 py-1 rounded bg-[var(--ide-elevated-2)] hover:bg-[var(--ide-accent)] hover:text-black text-[var(--ide-text-primary)] font-bold transition-colors cursor-pointer" data-id="${esc(w.id)}">Test</button>
                        ${!w.is_active ? `<button class="activate-ws-btn text-[11px] px-2.5 py-1 rounded bg-[var(--ide-accent)] text-black font-bold hover:brightness-110 cursor-pointer transition-all" data-id="${esc(w.id)}" title="Default workspace for AI tools, terminal and explorer">Make primary</button>` : '<span class="text-[11px] text-[var(--ide-success)] font-bold px-1.5 py-0.5 rounded bg-[var(--ide-success)]/10" title="Default workspace; all workspaces of this project stay connected">Primary</span>'}
                        <button class="edit-ws-btn text-[var(--ide-text-muted)] hover:text-[var(--ide-accent)] p-1 cursor-pointer" data-id="${esc(w.id)}" title="Edit Workspace"><i data-lucide="pencil" class="w-3.5 h-3.5"></i></button>
                        <button class="delete-ws-btn text-[var(--ide-error)] hover:text-red-400 p-1 cursor-pointer" data-id="${esc(w.id)}" title="Delete Workspace"><i data-lucide="trash-2" class="w-3.5 h-3.5"></i></button>
                    </div>
                </div>
                ${renderEditForm(w)}
                </div>
            `).join("");

            if (window.lucide) window.lucide.createIcons({ root: container });

            container.querySelectorAll(".test-ws-btn").forEach(btn => {
                btn.addEventListener("click", async () => {
                    showToast("Testing workspace connection...", "info");
                    try {
                        const res = await workspacesApi.test(btn.dataset.id);
                        if (res.status === "success") {
                            showToast("Workspace connection verified successfully!", "success");
                        } else {
                            showToast(`Connection failed: ${res.message || "Error"}`, "error");
                        }
                    } catch (e) {
                        showToast(`Test failed: ${e.message}`, "error");
                    }
                });
            });

            container.querySelectorAll(".activate-ws-btn").forEach(btn => {
                btn.addEventListener("click", async () => {
                    try {
                        await workspacesApi.activate(btn.dataset.id);
                        showToast("Primary workspace changed", "success");
                        await this.loadActiveWorkspace();
                        await this.loadWorkspacesList(scopedProjectId);
                        eventBus.emit("workspace:changed");
                    } catch (e) {
                        showToast(`Activation failed: ${e.message}`, "error");
                    }
                });
            });

            container.querySelectorAll(".edit-ws-btn").forEach(btn => {
                btn.addEventListener("click", () => {
                    const form = container.querySelector(`.ws-edit-form[data-id="${CSS.escape(btn.dataset.id)}"]`);
                    if (!form) return;
                    container.querySelectorAll(".ws-edit-form").forEach(f => { if (f !== form) f.classList.add("hidden"); });
                    form.classList.toggle("hidden");
                    if (!form.classList.contains("hidden")) form.querySelector('[data-f="name"]')?.focus();
                });
            });

            container.querySelectorAll(".ws-edit-form").forEach(form => {
                const w = byId.get(form.dataset.id);
                if (!w) return;

                form.querySelector(".ws-edit-auth")?.addEventListener("change", (e) => {
                    form.querySelector(".ws-edit-password-row")?.classList.toggle("hidden", e.target.value !== "password");
                    form.querySelector(".ws-edit-key-row")?.classList.toggle("hidden", e.target.value !== "key");
                });

                form.querySelector(".ws-edit-cancel")?.addEventListener("click", () => form.classList.add("hidden"));

                const saveBtn = form.querySelector(".ws-edit-save");
                saveBtn?.addEventListener("click", async () => {
                    const payload = collectEditPayload(form, w);
                    if (!payload.name) { showToast("Name is required", "warning"); return; }
                    if (w.type === "ssh" && (!payload.host || !payload.username)) {
                        showToast("Host and Username are required for SSH", "warning");
                        return;
                    }
                    if (w.type === "ssh" && payload.auth_type === "key" && payload.private_key && !payload.private_key.includes("PRIVATE KEY")) {
                        showToast("Paste the PRIVATE key, not the public key", "warning");
                        return;
                    }
                    saveBtn.disabled = true;
                    saveBtn.textContent = w.type === "ssh" ? "Testing…" : "Saving…";
                    try {
                        const res = await workspacesApi.update(w.id, payload);
                        showToast(res.status === "unchanged" ? "No changes" : `Workspace "${payload.name}" updated`, "success");
                        await this.loadActiveWorkspace();
                        await this.loadWorkspacesList(scopedProjectId);
                        eventBus.emit("workspace:changed");
                    } catch (e) {
                        showToast(`Update failed: ${e.message}`, "error");
                        saveBtn.disabled = false;
                        saveBtn.textContent = "Save";
                    }
                });
            });

            container.querySelectorAll(".delete-ws-btn").forEach(btn => {
                btn.addEventListener("click", async () => {
                    const confirmed = await showConfirm("Delete Workspace", "Are you sure you want to delete this workspace configuration?", "Delete", "Cancel");
                    if (confirmed) {
                        try {
                            await workspacesApi.delete(btn.dataset.id);
                            showToast("Workspace deleted", "info");
                            await this.loadActiveWorkspace();
                            await this.loadWorkspacesList(scopedProjectId);
                            eventBus.emit("workspace:changed");
                        } catch (e) {
                            showToast(`Delete failed: ${e.message}`, "error");
                        }
                    }
                });
            });

        } catch (e) {
            container.innerHTML = `<div class="text-center text-xs text-[var(--ide-error)] py-4">Failed to load workspaces: ${e.message}</div>`;
        }
    },

    init() {
        document.getElementById("workspace-info-badge")?.addEventListener("click", () => {
            eventBus.emit("settings:open", "workspace");
        });

        document.getElementById("refresh-workspaces-btn")?.addEventListener("click", () => {
            this.loadWorkspacesList();
        });

        document.getElementById("add-local-ws-btn")?.addEventListener("click", async () => {
            const name = document.getElementById("ws-local-name")?.value.trim() || "Local Project";
            const path = document.getElementById("ws-path-input")?.value.trim();
            const scopedProjectId = resolveScopedProjectId();
            if (!path) { showToast("Path is required", "warning"); return; }
            if (!scopedProjectId) { showToast("No project selected to bind this workspace to", "warning"); return; }

            try {
                await workspacesApi.create({ name, type: "local", path, project_id: scopedProjectId, activate: true });
                showToast(`Workspace "${name}" added`, "success");
                if (document.getElementById("ws-local-name")) document.getElementById("ws-local-name").value = "";
                if (document.getElementById("ws-path-input")) document.getElementById("ws-path-input").value = "";
                await this.loadActiveWorkspace();
                await this.loadWorkspacesList(scopedProjectId);
                eventBus.emit("workspace:changed");
            } catch (e) {
                showToast(`Error: ${e.message}`, "error");
            }
        });

        document.getElementById("add-ssh-ws-btn")?.addEventListener("click", async () => {
            const scopedProjectId = resolveScopedProjectId();
            if (!scopedProjectId) { showToast("No project selected to bind this workspace to", "warning"); return; }

            const payload = {
                name: document.getElementById("ssh-name")?.value.trim() || "SSH Server",
                type: "ssh",
                host: document.getElementById("ssh-host")?.value.trim(),
                port: parseInt(document.getElementById("ssh-port")?.value) || 22,
                username: document.getElementById("ssh-user")?.value.trim(),
                auth_type: document.getElementById("ssh-auth-type")?.value || "password",
                password: document.getElementById("ssh-password")?.value || "",
                private_key: document.getElementById("ssh-key")?.value.trim() || "",
                passphrase: document.getElementById("ssh-passphrase")?.value || "",
                path: document.getElementById("ssh-path")?.value.trim() || "~",
                project_id: scopedProjectId,
                activate: true
            };

            if (!payload.host || !payload.username) {
                showToast("Host and Username are required for SSH", "warning");
                return;
            }

            try {
                showToast("Testing and creating SSH connection...", "info");
                await workspacesApi.create(payload);
                showToast(`SSH Workspace "${payload.name}" added`, "success");
                
                if (document.getElementById("ssh-name")) document.getElementById("ssh-name").value = "";
                if (document.getElementById("ssh-host")) document.getElementById("ssh-host").value = "";
                if (document.getElementById("ssh-user")) document.getElementById("ssh-user").value = "";
                if (document.getElementById("ssh-password")) document.getElementById("ssh-password").value = "";
                if (document.getElementById("ssh-key")) document.getElementById("ssh-key").value = "";

                await this.loadActiveWorkspace();
                await this.loadWorkspacesList(scopedProjectId);
                eventBus.emit("workspace:changed");
            } catch (e) {
                showToast(`SSH Error: ${e.message}`, "error");
            }
        });

        document.getElementById("ssh-auth-type")?.addEventListener("change", (e) => {
            const val = e.target.value;
            document.getElementById("ssh-password-row")?.classList.toggle("hidden", val !== "password");
            document.getElementById("ssh-key-row")?.classList.toggle("hidden", val !== "key");
        });
    }
};
