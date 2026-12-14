/**
 * File Tree UI Controller with Chevron Rotation and Folder Toggle Fix.
 */
import { workspacesApi } from "../core/api_http_client.js";
import { eventBus } from "../core/event_bus.js";
import { projectsUIController } from "./projects_ui_controller.js";
import { escapeHtml } from "../utils/escape.js";

const esc = (value) => escapeHtml(value ?? "");

const STALE_BACKEND_MESSAGE = "The RuntimeForce service is running an older version than this page. Restart runtimeforce-app.service and reload.";

function assertWorkspaceTree(data, requestedWorkspaceId) {
    // An outdated backend ignores workspace_id and returns the primary workspace instead.
    if (requestedWorkspaceId && data && data.tree && String(data.workspace_id || "") !== String(requestedWorkspaceId)) {
        throw new Error(STALE_BACKEND_MESSAGE);
    }
    return data;
}

function workspaceTarget(ws) {
    if ((ws.type || "local").toLowerCase() === "ssh") {
        const port = ws.port && Number(ws.port) !== 22 ? `:${ws.port}` : "";
        return `${ws.username || "?"}@${ws.host || "?"}${port}`;
    }
    return ws.path || "~";
}

export const fileTreeUIController = {
    async loadTree() {
        const container = document.getElementById("file-tree");
        if (!container) return;
        this.updateWorkspaceCard();
        container.innerHTML = '<div class="text-center text-xs text-[var(--ide-text-muted)] py-4"><i data-lucide="loader" class="w-4 h-4 inline animate-spin"></i> Loading...</div>';
        if (window.lucide) window.lucide.createIcons({ root: container });
        const activeProjectId = localStorage.getItem("rf_active_project_id") || "";
        let workspaces = [];
        try {
            workspaces = (await workspacesApi.list(activeProjectId)).workspaces || [];
        } catch (e) {
            workspaces = [];
        }
        if (workspaces.length > 1) {
            this.renderMultiRoot(container, workspaces, activeProjectId);
            return;
        }
        try {
            const data = await workspacesApi.tree(activeProjectId, workspaces[0]?.id || null);
            if (!data || !data.tree) {
                this.renderEmptyState(container);
                return;
            }
            this.renderTree(container, data.tree, data.workspace_id || workspaces[0]?.id || "");
        } catch (e) {
            if (workspaces.length) {
                container.innerHTML = `<div class="text-center text-xs text-[var(--ide-error)] py-4 px-2">${esc(e.message)}</div>`;
            } else {
                this.renderEmptyState(container);
            }
        }
    },

    renderMultiRoot(container, workspaces, projectId) {
        container.innerHTML = workspaces.map((ws) => `
            <div class="tree-ws-root mb-1" data-workspace-id="${esc(ws.id)}">
                <div class="tree-ws-toggle flex items-center gap-1.5 py-1 px-2 rounded cursor-pointer hover:bg-[var(--ide-elevated)] select-none" title="${esc(workspaceTarget(ws))}">
                    <i data-lucide="chevron-right" class="w-3 h-3 text-[var(--ide-text-muted)] tree-chevron transition-transform duration-150"></i>
                    <i data-lucide="${(ws.type || "local") === "ssh" ? "server" : "hard-drive"}" class="w-3.5 h-3.5 text-[var(--ide-accent)]"></i>
                    <span class="text-xs font-bold truncate">${esc(ws.name || workspaceTarget(ws))}</span>
                    <span class="text-[11px] font-mono font-bold px-1 rounded bg-[var(--ide-accent)]/10 text-[var(--ide-accent)] uppercase">${esc((ws.type || "local").toUpperCase())}</span>
                    ${ws.is_active ? '<span class="text-[11px] font-bold text-[var(--ide-success)]">PRIMARY</span>' : ""}
                </div>
                <div class="tree-ws-children hidden pl-3"></div>
            </div>`).join("");
        if (window.lucide) window.lucide.createIcons({ root: container });

        container.querySelectorAll(".tree-ws-root").forEach((rootEl) => {
            const toggle = rootEl.querySelector(".tree-ws-toggle");
            const children = rootEl.querySelector(".tree-ws-children");
            const chevron = toggle.querySelector(".tree-chevron");
            const workspaceId = rootEl.dataset.workspaceId;
            const open = async () => {
                if (!children.dataset.loaded) {
                    children.innerHTML = '<div class="text-[11px] text-[var(--ide-text-muted)] py-1 px-2">Connecting…</div>';
                    try {
                        const data = assertWorkspaceTree(await workspacesApi.tree(projectId, workspaceId), workspaceId);
                        this.renderTree(children, data?.tree || { children: [] }, workspaceId);
                        children.dataset.loaded = "true";
                    } catch (err) {
                        children.innerHTML = `<div class="text-[11px] text-[var(--ide-error)] py-1 px-2">${esc(err.message)}</div>`;
                    }
                }
                children.classList.remove("hidden");
                chevron?.classList.add("rotate-90");
            };
            toggle.addEventListener("click", async () => {
                if (children.classList.contains("hidden")) {
                    await open();
                } else {
                    children.classList.add("hidden");
                    chevron?.classList.remove("rotate-90");
                }
            });
            const ws = workspaces.find((w) => String(w.id) === String(workspaceId));
            if (ws?.is_active) open();
        });
    },

    async updateWorkspaceCard() {
        const nameEl = document.getElementById("ws-card-name");
        const typeEl = document.getElementById("ws-card-type");
        const pathEl = document.getElementById("ws-card-path");
        try {
            const activeProjectId = localStorage.getItem("rf_active_project_id") || "";
            const data = await workspacesApi.active(activeProjectId);
            const active = data.active;
            if (active) {
                let count = 1;
                try { count = ((await workspacesApi.list(activeProjectId)).workspaces || []).length || 1; } catch (e) { count = 1; }
                if (nameEl) nameEl.textContent = (active.name || "Active Workspace") + (count > 1 ? ` +${count - 1}` : "");
                if (typeEl) typeEl.textContent = (active.type || "local").toUpperCase();
                if (pathEl) pathEl.textContent = active.path || active.host || "~";
            } else {
                if (nameEl) nameEl.textContent = "No Active Workspace";
                if (typeEl) typeEl.textContent = "NONE";
                if (pathEl) pathEl.textContent = "~";
            }
        } catch (e) {
            if (nameEl) nameEl.textContent = "No Workspace";
        }
    },

    renderEmptyState(container) {
        container.innerHTML = `
            <div class="flex flex-col items-center justify-center py-8 px-4 text-center">
                <i data-lucide="folder-plus" class="w-8 h-8 text-[var(--ide-text-muted)] mb-3"></i>
                <p class="text-xs text-[var(--ide-text-muted)] mb-4">No active workspace configured</p>
                <button id="prompt-configure-ws-btn" class="px-3 py-1.5 bg-[var(--ide-accent)] text-black text-xs font-bold rounded-lg hover:brightness-110 cursor-pointer">
                    + Configure Workspace
                </button>
            </div>`;
        if (window.lucide) window.lucide.createIcons({ root: container });
        document.getElementById("prompt-configure-ws-btn")?.addEventListener("click", () => {
            const activeProjectId = localStorage.getItem("rf_active_project_id");
            if (activeProjectId) {
                projectsUIController.openProjectSettingsModal(activeProjectId).then(() => {
                    projectsUIController.switchProjectSettingsTab("workspace");
                });
            } else {
                eventBus.emit("settings:open", "workspace");
            }
        });
    },

    renderTree(container, tree, workspaceId = "") {
        if (!tree.children || tree.children.length === 0) {
            container.innerHTML = '<div class="text-center text-xs text-[var(--ide-text-muted)] py-4">Empty workspace directory</div>';
            return;
        }
        container.innerHTML = tree.children.map((child) => this.renderNodeHTML(child, workspaceId)).join("");
        if (window.lucide) window.lucide.createIcons({ root: container });
        this.bindTreeEvents(container);
    },

    renderNodeHTML(child, workspaceId = "") {
        const isDir = child.is_dir || child.type === "directory";
        const ws = esc(workspaceId);
        if (isDir) {
            return `
                <div class="tree-folder" data-path="${esc(child.path)}" data-workspace-id="${ws}" title="${esc(child.path)}">
                    <div class="tree-folder-toggle flex items-center gap-1.5 py-1 text-sm cursor-pointer hover:bg-[var(--ide-elevated)] px-2 rounded select-none">
                        <i data-lucide="chevron-right" class="w-3 h-3 text-[var(--ide-text-muted)] tree-chevron transition-transform duration-150"></i>
                        <i data-lucide="folder" class="w-3.5 h-3.5 text-[var(--ide-accent)]"></i>
                        <span class="tree-node-name truncate text-xs">${esc(child.name)}</span>
                    </div>
                    <div class="tree-folder-children hidden pl-4"></div>
                </div>`;
        }
        return `
            <div class="tree-file-item flex items-center gap-1.5 py-1 text-sm cursor-pointer hover:bg-[var(--ide-elevated)] px-2 rounded" data-path="${esc(child.path)}" data-name="${esc(child.name)}" data-workspace-id="${ws}" title="${esc(child.path)}">
                <i data-lucide="file-code" class="w-3.5 h-3.5 text-[var(--ide-text-muted)]"></i>
                <span class="truncate text-xs">${esc(child.name)}</span>
            </div>`;
    },

    bindTreeEvents(container) {
        container.querySelectorAll(".tree-file-item, .tree-folder").forEach((item) => {
            item.addEventListener("contextmenu", async (event) => {
                event.preventDefault();
                event.stopPropagation();
                const path = item.dataset.path || "";
                if (!path) return;
                try {
                    await navigator.clipboard.writeText(path);
                    const previous = item.title;
                    item.title = "Copied: " + path;
                    setTimeout(() => { item.title = previous || path; }, 1200);
                } catch (error) {
                    console.warn("Could not copy workspace path:", error);
                }
            });
        });
        container.querySelectorAll(".tree-file-item").forEach((item) => {
            item.addEventListener("click", () => {
                const detail = { path: item.dataset.path, name: item.dataset.name, workspaceId: item.dataset.workspaceId || null };
                eventBus.emit("file:open", detail);
                eventBus.emit("file.selected", detail);
            });
        });

        container.querySelectorAll(".tree-folder-toggle").forEach((toggle) => {
            toggle.addEventListener("click", async (e) => {
                e.stopPropagation();
                const folder = toggle.parentElement;
                const children = folder.querySelector(".tree-folder-children");
                const folderPath = folder.dataset.path;
                const chevron = toggle.querySelector(".tree-chevron");

                if (!children) return;

                if (children.classList.contains("hidden")) {
                    if (!children.dataset.loaded) {
                        try {
                            const activeProjectId = localStorage.getItem("rf_active_project_id") || "";
                            const workspaceId = folder.dataset.workspaceId || null;
                            const res = await workspacesApi.treeChildren(folderPath, activeProjectId, workspaceId);
                            if (res && res.children) {
                                children.innerHTML = res.children.map((c) => this.renderNodeHTML(c, workspaceId || "")).join("");
                                if (window.lucide) window.lucide.createIcons({ root: children });
                                this.bindTreeEvents(children);
                                children.dataset.loaded = "true";
                            }
                        } catch (err) {
                            console.error("Failed to load folder children:", err);
                        }
                    }
                    children.classList.remove("hidden");
                    folder.classList.add("expanded");
                    if (chevron) chevron.classList.add("rotate-90");
                } else {
                    children.classList.add("hidden");
                    folder.classList.remove("expanded");
                    if (chevron) chevron.classList.remove("rotate-90");
                }
            });
        });
    },
};
