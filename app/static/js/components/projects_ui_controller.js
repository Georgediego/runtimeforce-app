/**
 * Projects UI Controller with Central GitHub OAuth Bridge.
 */
import { projectsApi, billingApi, workspacesApi, gitApi } from "../core/api_http_client.js";
import { showToast, showPrompt, showConfirm, showFeatureUpgrade } from "./toast_ui_controller.js";
import { eventBus } from "../core/event_bus.js";
import { workspaceUIController } from "./workspace_ui_controller.js";
import { fileTreeUIController } from "./file_tree_ui_controller.js";
import { chatUIController } from "./chat_ui_controller.js";

const SAAS_URL = "https://runtimeforce.dev";
let activeSettingsProjectId = null;
let projectAttachedContextFiles = [];

function setVal(id, val) {
    const el = document.getElementById(id);
    if (el) el.value = val || "";
}

function getVal(id) {
    const el = document.getElementById(id);
    return el ? el.value.trim() : "";
}

export const projectsUIController = {
    init() {
        document.getElementById("refresh-projects-btn")?.addEventListener("click", () => this.loadProjectsList());
        document.getElementById("add-project-btn")?.addEventListener("click", () => this.openCreateProjectModal());
        document.getElementById("close-project-settings-btn")?.addEventListener("click", () => this.closeProjectSettingsModal());
        document.getElementById("save-project-settings-btn")?.addEventListener("click", () => this.saveProjectSettings());
        
        const attachBtn = document.getElementById("ps-attach-files-btn");
        const fileInput = document.getElementById("ps-context-files-input");
        attachBtn?.addEventListener("click", () => fileInput?.click());
        fileInput?.addEventListener("change", (e) => this.handleProjectContextFiles(e));

        document.querySelectorAll(".proj-settings-tab-btn").forEach((btn) => {
            btn.addEventListener("click", (e) => {
                this.switchProjectSettingsTab(e.currentTarget.dataset.tab);
            });
        });

        document.getElementById("ps-checkout-btn")?.addEventListener("click", () => this.checkoutRepository());

        // Gear icons in panel headers (Explorer, Git) open just that panel's settings.
        document.querySelectorAll(".panel-settings-btn").forEach((btn) => {
            btn.addEventListener("click", () => this.openPanelSettings(btn.dataset.settingsTab));
        });

        document.getElementById("connect-github-oauth-btn")?.addEventListener("click", () => this.connectOAuth("github"));
        document.getElementById("disconnect-github-btn")?.addEventListener("click", () => this.disconnectOAuth("github"));

    },

    async initActiveProject() {
        try {
            const data = await projectsApi.list();
            const projects = Array.isArray(data) ? data : data.projects || [];
            if (projects.length > 0) {
                const savedId = localStorage.getItem("rf_active_project_id");
                let activeProj = projects.find((p) => p.id === savedId) || projects.find((p) => p.is_active) || projects[0];
                
                localStorage.setItem("rf_active_project_id", activeProj.id);
                this.updateActiveHeader(activeProj);

                await Promise.all([
                    fileTreeUIController.loadTree(),
                    workspaceUIController.loadActiveWorkspace(),
                    chatUIController.loadSessionsList()
                ]);
            }
        } catch (e) {
            console.warn("Failed to initialize active project on boot:", e);
        }
    },

    handleProjectContextFiles(e) {
        const files = Array.from(e.target.files || []);
        files.forEach((file) => {
            const reader = new FileReader();
            reader.onload = (event) => {
                projectAttachedContextFiles.push({ name: file.name, content: event.target.result });
                this.renderProjectAttachedFiles();
            };
            reader.readAsText(file);
        });
        e.target.value = "";
    },

    renderProjectAttachedFiles() {
        const listEl = document.getElementById("ps-attached-files-list");
        if (!listEl) return;
        if (!projectAttachedContextFiles.length) {
            listEl.innerHTML = '<span class="text-[10px] text-[var(--ide-text-muted)] italic">No attached context files</span>';
            return;
        }
        listEl.innerHTML = projectAttachedContextFiles
            .map(
                (f, idx) => `
            <div class="flex items-center gap-1.5 px-2 py-1 rounded bg-[var(--ide-elevated)] border border-[var(--ide-border-subtle)] text-[10px] font-mono text-[var(--ide-accent)]">
                <i data-lucide="file-text" class="w-3 h-3"></i>
                <span class="truncate max-w-[120px]">${f.name}</span>
                <button type="button" class="remove-proj-file-btn text-red-400 hover:text-red-300 ml-1 cursor-pointer" data-index="${idx}">&times;</button>
            </div>`
            )
            .join("");
        listEl.querySelectorAll(".remove-proj-file-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                projectAttachedContextFiles.splice(parseInt(btn.dataset.index, 10), 1);
                this.renderProjectAttachedFiles();
            });
        });
    },

    async loadProjectsList() {
        const container = document.getElementById("projects-list");
        if (!container) return;
        try {
            const data = await projectsApi.list();
            const projects = Array.isArray(data) ? data : data.projects || [];
            if (!projects.length) {
                localStorage.removeItem("rf_active_project_id");
                container.innerHTML = '<div class="text-center text-xs text-[var(--ide-text-muted)] py-6">No projects configured</div>';
                this.updateActiveHeader(null);
                return;
            }
            const savedId = localStorage.getItem("rf_active_project_id");
            const activeProj = projects.find((p) => p.id === savedId) || projects.find((p) => p.is_active) || projects[0];
            localStorage.setItem("rf_active_project_id", activeProj.id);
            this.updateActiveHeader(activeProj);

            container.innerHTML = projects
                .map(
                    (p) => `
                <div class="p-3 mb-2.5 rounded-xl bg-[var(--ide-elevated)] border ${p.id === activeProj.id ? "border-[var(--ide-accent)] bg-[var(--ide-accent)]/5" : "border-[var(--ide-border-subtle)]"} flex flex-col gap-2 glass-cover" data-id="${p.id}">
                    <div class="flex items-center justify-between">
                        <div class="flex items-center gap-2 min-w-0">
                            <span class="w-2 h-2 rounded-full ${p.id === activeProj.id ? "bg-[var(--ide-success)] animate-pulse" : "bg-gray-500"}"></span>
                            <span class="text-xs font-bold text-[var(--ide-text-primary)] truncate">${p.name}</span>
                        </div>
                        <span class="text-[10px] font-mono px-2 py-0.5 rounded bg-[var(--ide-accent)]/10 text-[var(--ide-accent)] font-bold">${p.current_version || "v1.0.0"}</span>
                    </div>
                    <div class="flex items-center justify-between pt-2 border-t border-[var(--ide-border-subtle)] gap-1">
                        ${p.id !== activeProj.id ? `<button class="activate-proj-btn text-[10px] px-2 py-1 rounded bg-[var(--ide-accent)]/10 text-[var(--ide-accent)] hover:bg-[var(--ide-accent)]/20 cursor-pointer font-bold" data-id="${p.id}">Activate</button>` : '<span class="text-[10px] text-[var(--ide-success)] font-bold">Active</span>'}
                        <div class="flex items-center gap-1">
                            <button class="bump-ver-btn text-[10px] px-2 py-1 rounded bg-[var(--ide-surface)] hover:text-[var(--ide-accent)] cursor-pointer transition-colors" data-id="${p.id}" title="Release Version & Publish">+ Bump</button>
                            <button class="edit-proj-btn text-[10px] text-[var(--ide-text-secondary)] hover:text-[var(--ide-text-primary)] p-1 cursor-pointer" data-id="${p.id}" title="Project Settings">
                                <i data-lucide="settings" class="w-3.5 h-3.5"></i>
                            </button>
                            <button class="delete-proj-btn text-[10px] text-[var(--ide-error)] hover:text-red-400 p-1 cursor-pointer" data-id="${p.id}" title="Delete Project">
                                <i data-lucide="trash-2" class="w-3.5 h-3.5"></i>
                            </button>
                        </div>
                    </div>
                </div>`
                )
                .join("");

            if (window.lucide) window.lucide.createIcons({ root: container });

            container.querySelectorAll(".activate-proj-btn").forEach((btn) => {
                btn.addEventListener("click", async () => {
                    await projectsApi.activate(btn.dataset.id);
                    localStorage.setItem("rf_active_project_id", btn.dataset.id);
                    showToast("Project activated", "success");
                    eventBus.emit("project.activated", btn.dataset.id);
                    eventBus.emit("workspace:changed");
                    this.loadProjectsList();
                });
            });
            container.querySelectorAll(".bump-ver-btn").forEach((btn) => {
                btn.addEventListener("click", async () => {
                    const changelog = await showPrompt("Release Version Bump", "Enter changelog summary:", "", "Release & Bump", "Cancel");
                    if (changelog && changelog.trim()) {
                        try {
                            const res = await projectsApi.bumpVersion(btn.dataset.id, changelog.trim(), "patch");
                            showToast(`Project bumped to ${res.new_version}`, "success");
                            this.loadProjectsList();
                        } catch (e) {
                            showToast(`Failed to bump version: ${e.message}`, "error");
                        }
                    }
                });
            });
            container.querySelectorAll(".edit-proj-btn").forEach((btn) => {
                btn.addEventListener("click", (e) => {
                    e.stopPropagation();
                    this.openProjectSettingsModal(btn.dataset.id);
                });
            });
            container.querySelectorAll(".delete-proj-btn").forEach((btn) => {
                btn.addEventListener("click", async () => {
                    const confirmed = await showConfirm("Delete Project", "Are you sure?", "Delete", "Cancel");
                    if (confirmed) {
                        try {
                            const wasActiveProject = localStorage.getItem("rf_active_project_id") === btn.dataset.id;
                            await projectsApi.delete(btn.dataset.id);
                            if (wasActiveProject) localStorage.removeItem("rf_active_project_id");
                            showToast("Project deleted", "info");
                            await this.loadProjectsList();
                            if (wasActiveProject) {
                                const nextProjectId = localStorage.getItem("rf_active_project_id");
                                eventBus.emit("project.activated", nextProjectId || null);
                                eventBus.emit("workspace:changed");
                            }
                        } catch (e) {
                            showToast(`Delete failed: ${e.message}`, "error");
                        }
                    }
                });
            });
        } catch (e) {
            container.innerHTML = `<div class="text-center text-xs text-[var(--ide-error)] py-4">Failed to load projects: ${e.message}</div>`;
        }
    },

    updateActiveHeader(proj) {
        const nameEl = document.getElementById("active-project-name-display");
        const verEl = document.getElementById("active-project-ver-display");
        if (nameEl) nameEl.textContent = proj ? proj.name : "No Active Project";
        if (verEl) verEl.textContent = proj ? proj.current_version || "v1.0.0" : "v1.0.0";
    },

    async openCreateProjectModal() {
        const name = await showPrompt("New Project", "Enter project name:", "", "Next", "Cancel");
        if (!name || !name.trim()) return;
        try {
            const res = await projectsApi.create({
                name: name.trim(),
                project_context: "",
                rules_of_engagement: "",
                git_mode: "manual",
                git_branch_main: "main",
                git_branch_dev: "dev",
                version_scheme: "semver",
                prerelease_tag: "",
                current_version: "v1.0.0",
                activate: true,
            });
            if (res && res.id) {
                localStorage.setItem("rf_active_project_id", res.id);
                eventBus.emit("project.activated", res.id);
                eventBus.emit("workspace:changed");
                // Workspace is configured later in Project Settings.
            }
            showToast(`Project "${name}" created. Configure its Workspace in Project Settings.`, "success");
            this.loadProjectsList();
        } catch (e) {
            const message = String(e?.message || e);
            if (/Project limit reached|Project creation is not enabled/i.test(message)) {
                showToast(message, "warning", 0);
                const toast = document.querySelector("#rf-toast-container .rf-toast-notification:last-child");
                const messageEl = toast?.querySelector(".rf-toast-message");
                if (messageEl) {
                    messageEl.append(document.createElement("br"));
                    const link = document.createElement("a");
                    link.href = "https://runtimeforce.dev/account";
                    link.target = "_blank";
                    link.rel = "noopener noreferrer";
                    link.textContent = "Upgrade your plan";
                    link.className = "inline-flex mt-2 font-bold text-[var(--ide-accent)] underline underline-offset-2";
                    messageEl.append(link);
                }
                return;
            }
            showToast(`Failed to create project: ${message}`, "error");
        }
    },

    async openPanelSettings(tab) {
        const projectId = localStorage.getItem("rf_active_project_id") || "";
        if (!projectId) {
            showToast("Open or create a project first.", "warning");
            return;
        }
        await this.openProjectSettingsModal(projectId, { tab, focused: true });
    },

    async openProjectSettingsModal(projectId, options = {}) {
        const { tab = "general", focused = false } = options;
        activeSettingsProjectId = projectId;
        projectAttachedContextFiles = [];
        this.renderProjectAttachedFiles();
        const modal = document.getElementById("project-settings-modal");
        try {
            const proj = await projectsApi.get(projectId);
            if (!proj) return;

            const headerTitle = document.getElementById("project-settings-header-title");
            const focusedTitles = { workspace: "Workspaces & SSH", git: "Git & GitHub" };
            if (headerTitle) {
                headerTitle.textContent = focused && focusedTitles[tab]
                    ? `${proj.name || "Project"} · ${focusedTitles[tab]}`
                    : `${proj.name || "Project"} Settings`;
            }
            document.getElementById("project-settings-tabbar")?.classList.toggle("hidden", Boolean(focused));

            setVal("ps-name-input", proj.name);
            setVal("ps-context-input", proj.project_context);
            setVal("ps-rules-input", proj.rules_of_engagement);

            setVal("ps-path-input", proj.workspace_path);
            setVal("ps-ssh-host", proj.ssh_host);
            setVal("ps-ssh-port", proj.ssh_port || 22);
            setVal("ps-ssh-user", proj.ssh_username);

            setVal("ps-github-url", proj.github_remote_url);
            setVal("ps-git-mode", proj.git_mode || "manual");
            setVal("ps-branch-main", proj.git_branch_main || "main");
            setVal("ps-branch-dev", proj.git_branch_dev || "dev");
            setVal("ps-version-scheme", proj.version_scheme || "semver");
            setVal("ps-prerelease-tag", proj.prerelease_tag);
            setVal("ps-current-version", proj.current_version || "v1.0.0");

            const opened = await this.switchProjectSettingsTab(tab);
            if (opened === false) {
                // Tab not available (plan): a focused modal has nothing else to show.
                if (focused) {
                    document.getElementById("project-settings-tabbar")?.classList.remove("hidden");
                    activeSettingsProjectId = null;
                    return;
                }
                await this.switchProjectSettingsTab("general");
            }
            await this.loadGitHubStatus();
            await this.loadGitHubRepositories(proj.github_remote_url || "");
            await this.renderCheckoutTargets(projectId);
            await this.renderLinkedRepositories(projectId);

            workspaceUIController.setActiveEditingProject(projectId);
            await workspaceUIController.loadWorkspacesList(projectId);

            if (modal) {
                modal.classList.remove("hidden");
                modal.style.display = "flex";
            }
        } catch (e) {
            showToast(`Failed to fetch project details: ${e.message}`, "error");
        }
    },

    async loadGitHubStatus() {
        const token = localStorage.getItem("rf_jwt_token") || localStorage.getItem("access_token") || "";
        const statusEl = document.getElementById("github-connected-status");
        const connectBtn = document.getElementById("connect-github-oauth-btn");
        const disconnectBtn = document.getElementById("disconnect-github-btn");
        try {
            const response = await fetch(`${SAAS_URL}/api/v1/social/accounts`, { headers: { Authorization: `Bearer ${token}` } });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const payload = await response.json();
            const github = (payload.accounts || []).find((account) => account.platform === "github") || {};
            if (github.connected) {
                if (statusEl) statusEl.innerHTML = `<span class="px-2 py-0.5 rounded bg-emerald-500/10 text-emerald-400 font-bold font-mono text-[10px]">✓ Connected${github.username ? ` · ${github.username}` : ""}</span>`;
                if (connectBtn) connectBtn.classList.add("hidden");
                if (disconnectBtn) disconnectBtn.classList.remove("hidden");
            } else {
                if (statusEl) statusEl.innerHTML = '<span class="text-[10px] text-[var(--ide-text-muted)]">Not connected</span>';
                if (connectBtn) connectBtn.classList.remove("hidden");
                if (disconnectBtn) disconnectBtn.classList.add("hidden");
            }
        } catch (error) {
            if (statusEl) statusEl.textContent = "Unable to check GitHub connection";
        }
    },

    selectedRepositoryName() {
        const url = document.getElementById("ps-github-url")?.value || "";
        return url.match(/github\.com[:/][^/]+\/([^/]+?)(?:\.git)?\/?$/i)?.[1] || "";
    },

    defaultCheckoutPath(ws) {
        const name = this.selectedRepositoryName() || "repository";
        if ((ws.type || "local").toLowerCase() === "ssh") return `~/${name}`;
        return ws.path || `~/${name}`;
    },

    updateCheckoutDefaults() {
        document.querySelectorAll("#ps-checkout-targets .ps-checkout-row").forEach((row) => {
            const input = row.querySelector(".ps-checkout-path");
            if (input && !input.dataset.edited) {
                input.value = this.defaultCheckoutPath(JSON.parse(row.dataset.workspace || "{}"));
            }
        });
    },

    async renderCheckoutTargets(projectId) {
        const container = document.getElementById("ps-checkout-targets");
        if (!container) return;
        let workspaces = [];
        try {
            workspaces = (await workspacesApi.list(projectId)).workspaces || [];
        } catch (e) {
            workspaces = [];
        }
        container.replaceChildren();
        if (!workspaces.length) {
            container.textContent = "Add a workspace to this project to check the repository out.";
            return;
        }
        const inputClass = "p-1.5 bg-[var(--ide-bg)] border border-[var(--ide-border-subtle)] rounded text-white font-mono text-[11px]";
        workspaces.forEach((ws) => {
            const isSsh = (ws.type || "local").toLowerCase() === "ssh";
            const row = document.createElement("div");
            row.className = "ps-checkout-row flex flex-wrap items-center gap-2 rounded-lg border border-[var(--ide-border-subtle)] p-2";
            row.dataset.workspaceId = ws.id;
            row.dataset.workspace = JSON.stringify({ type: ws.type, path: ws.path });

            const checkbox = document.createElement("input");
            checkbox.type = "checkbox";
            checkbox.className = "ps-checkout-enabled accent-[var(--ide-accent)]";

            const label = document.createElement("span");
            label.className = "min-w-[8rem] flex-1 truncate text-[var(--ide-text-primary)]";
            const target = isSsh ? `${ws.username || "?"}@${ws.host || "?"}` : "this computer";
            label.textContent = `${ws.name || target} · ${isSsh ? "SSH" : "LOCAL"} · ${target}`;
            label.title = label.textContent;

            const path = document.createElement("input");
            path.type = "text";
            path.className = `ps-checkout-path flex-1 min-w-[10rem] ${inputClass}`;
            path.value = this.defaultCheckoutPath(ws);
            path.setAttribute("aria-label", "Folder");
            path.addEventListener("input", () => { path.dataset.edited = "true"; });

            row.append(checkbox, label, path);
            if (isSsh) {
                const runAs = document.createElement("input");
                runAs.type = "text";
                runAs.className = `ps-checkout-runas w-28 ${inputClass}`;
                runAs.placeholder = `as ${ws.username || "login user"}`;
                runAs.setAttribute("aria-label", "Run as user");
                row.append(runAs);
            }
            const status = document.createElement("div");
            status.className = "ps-checkout-result w-full text-[11px] hidden break-all";
            row.append(status);
            container.appendChild(row);
        });
    },

    async renderLinkedRepositories(projectId, links = null) {
        const container = document.getElementById("ps-linked-repos");
        if (!container) return;
        if (!links) {
            try {
                links = (await gitApi.repositories(projectId)).links || [];
            } catch (e) {
                links = [];
            }
        }
        container.replaceChildren();
        if (!links.length) {
            container.textContent = "No repositories linked yet.";
            return;
        }
        links.forEach((link) => {
            const row = document.createElement("div");
            row.className = "flex items-center gap-2 rounded-lg border border-[var(--ide-border-subtle)] px-2 py-1.5";
            const text = document.createElement("span");
            text.className = "min-w-0 flex-1 truncate text-[var(--ide-text-primary)]";
            text.textContent = `${link.full_name} → ${link.workspace_name} (${link.workspace_type.toUpperCase()}) · ${link.path}${link.run_as ? ` · as ${link.run_as}` : ""}`;
            text.title = text.textContent;
            const unlink = document.createElement("button");
            unlink.type = "button";
            unlink.className = "text-[11px] text-red-400 hover:text-red-300 font-bold cursor-pointer";
            unlink.textContent = "Unlink";
            unlink.title = "Forget this link; files stay in the folder";
            unlink.addEventListener("click", async () => {
                try {
                    const res = await gitApi.unlink(link.id, projectId);
                    await this.renderLinkedRepositories(projectId, res.links || []);
                    eventBus.emit("workspace:changed");
                } catch (error) {
                    showToast(`Unlink failed: ${error.message}`, "error");
                }
            });
            row.append(text, unlink);
            container.appendChild(row);
        });
    },

    async checkoutRepository() {
        const projectId = activeSettingsProjectId || localStorage.getItem("rf_active_project_id") || "";
        const remoteUrl = document.getElementById("ps-github-url")?.value || "";
        const status = document.getElementById("ps-checkout-status");
        const button = document.getElementById("ps-checkout-btn");
        if (!remoteUrl) {
            showToast("Select a GitHub repository first.", "warning");
            return;
        }
        const rows = [...document.querySelectorAll("#ps-checkout-targets .ps-checkout-row")]
            .filter((row) => row.querySelector(".ps-checkout-enabled")?.checked);
        if (!rows.length) {
            showToast("Choose at least one workspace folder.", "warning");
            return;
        }
        const targets = rows.map((row) => ({
            workspace_id: row.dataset.workspaceId,
            path: row.querySelector(".ps-checkout-path")?.value.trim() || "",
            run_as: row.querySelector(".ps-checkout-runas")?.value.trim() || null,
        }));
        button.disabled = true;
        if (status) status.textContent = "Checking out…";
        try {
            const res = await gitApi.checkout(remoteUrl, targets, projectId);
            let failures = 0;
            (res.results || []).forEach((result) => {
                const row = rows.find((r) => r.dataset.workspaceId === result.workspace_id);
                const box = row?.querySelector(".ps-checkout-result");
                if (!box) return;
                box.classList.remove("hidden");
                const ok = ["cloned", "initialized", "exists"].includes(result.status);
                if (!ok) failures += 1;
                box.className = `ps-checkout-result w-full text-[11px] break-all ${ok ? "text-[var(--ide-success)]" : "text-[var(--ide-error)]"}`;
                const labels = { cloned: "Cloned", initialized: `Checked out (${result.branch || "default branch"})`, exists: "Already checked out" };
                box.textContent = ok
                    ? `✓ ${labels[result.status]}: ${result.path}${result.message && result.status === "initialized" ? " — " + result.message : ""}`
                    : `✗ ${result.error || "Failed"}${result.hint ? " — " + result.hint : ""}`;
            });
            if (status) status.textContent = failures ? `${failures} failed` : "Done";
            await this.renderLinkedRepositories(projectId, res.links || null);
            eventBus.emit("workspace:changed");
        } catch (error) {
            if (status) status.textContent = "";
            showToast(`Checkout failed: ${error.message}`, "error");
        } finally {
            button.disabled = false;
        }
    },

    async loadGitHubRepositories(selectedUrl = "") {
        const container = document.getElementById("ps-github-repos-list");
        const remoteInput = document.getElementById("ps-github-url");
        if (!container || !remoteInput) return;
        const token = localStorage.getItem("rf_jwt_token") || localStorage.getItem("access_token") || "";
        container.textContent = "Loading repositories…";
        try {
            const response = await fetch(`${SAAS_URL}/api/v1/social/github/repositories`, {
                headers: { Authorization: `Bearer ${token}` }
            });
            if (!response.ok) {
                if (response.status === 409) {
                    container.textContent = "Connect GitHub above to load your repositories.";
                    return;
                }
                throw new Error(`GitHub API returned HTTP ${response.status}`);
            }
            const data = await response.json();
            const repositories = data.repositories || [];
            container.replaceChildren();
            if (!repositories.length) {
                container.textContent = "No repositories available for this GitHub account.";
                remoteInput.value = "";
                return;
            }
            const selectedMatch = selectedUrl.match(/github\.com[:/]([^/]+\/[^/]+)/i)?.[1]?.replace(/\.git$/i, "").toLowerCase() || "";
            let selectedRepositoryUrl = "";
            repositories.forEach((repository) => {
                const label = document.createElement("label");
                label.className = "flex items-center gap-2 rounded px-2 py-2 hover:bg-[var(--ide-elevated)] cursor-pointer";
                const checkbox = document.createElement("input");
                checkbox.type = "checkbox";
                checkbox.className = "github-repository-checkbox accent-[var(--ide-accent)]";
                checkbox.value = repository.clone_url || repository.html_url;
                checkbox.checked = checkbox.value === selectedUrl || repository.full_name.toLowerCase() === selectedMatch;
                if (checkbox.checked) selectedRepositoryUrl = checkbox.value;
                const name = document.createElement("span");
                name.className = "min-w-0 flex-1 truncate text-[var(--ide-text-primary)]";
                name.textContent = repository.full_name;
                const visibility = document.createElement("span");
                visibility.className = "text-[10px] text-[var(--ide-text-muted)]";
                visibility.textContent = repository.private ? "Private" : "Public";
                label.append(checkbox, name, visibility);
                checkbox.addEventListener("change", () => {
                    container.querySelectorAll(".github-repository-checkbox").forEach((item) => {
                        if (item !== checkbox) item.checked = false;
                    });
                    remoteInput.value = checkbox.checked ? checkbox.value : "";
                    this.updateCheckoutDefaults();
                });
                container.appendChild(label);
            });
            remoteInput.value = selectedRepositoryUrl || selectedUrl;
        } catch (error) {
            container.textContent = `Could not load GitHub repositories: ${error.message}`;
        }
    },

    async connectOAuth(provider) {
        const targetId = activeSettingsProjectId || localStorage.getItem("rf_active_project_id") || "default";
        const token = localStorage.getItem("rf_jwt_token") || localStorage.getItem("access_token") || "";
        if (!token) {
            showToast("Sign in to RuntimeForce before connecting GitHub.", "error");
            return;
        }
        if (provider !== "github") {
            showToast("This social integration is not available yet.", "info");
            return;
        }

        const popup = window.open("about:blank", `${provider}_oauth`, "width=600,height=700,scrollbars=yes");
        if (!popup) {
            showToast("Allow popups to connect your account.", "warning");
            return;
        }
        try {
            const ticket = (typeof crypto !== "undefined" && crypto.randomUUID)
                ? crypto.randomUUID()
                : `ticket_${Date.now()}_${Math.random().toString(36).slice(2, 18)}`;
            const origin = encodeURIComponent(window.location.origin);
            const authResponse = await fetch(
                `${SAAS_URL}/api/v1/social/oauth/${provider}/start?ticket=${encodeURIComponent(ticket)}&origin=${origin}`,
                { headers: { Authorization: `Bearer ${token.startsWith("Bearer ") ? token.slice(7) : token}` } }
            );
            if (!authResponse.ok) {
                const error = await authResponse.json().catch(() => ({ detail: `HTTP ${authResponse.status}` }));
                throw new Error(error.detail || "Could not start account linking");
            }
            const authData = await authResponse.json();
            if (!authData.auth_url) throw new Error("OAuth authorization URL was not returned");
            popup.location.href = authData.auth_url;

            let resolved = false;
            const onDone = async (data) => {
                if (resolved) return;
                resolved = true;
                clearInterval(pollInterval);
                clearTimeout(timeoutId);
                window.removeEventListener("message", onMsg);
                if (popup && !popup.closed) {
                    try { popup.close(); } catch (e) {}
                }
                await this.handleOAuthSuccess(provider, targetId, data);
            };
            const pollInterval = setInterval(async () => {
                try {
                    const res = await fetch(`${SAAS_URL}/api/v1/auth/poll-ticket?ticket=${encodeURIComponent(ticket)}`);
                    if (res.ok) {
                        const data = await res.json();
                        if (data.ready) await onDone(data);
                    }
                } catch (pollErr) {}
            }, 1000);
            const onMsg = async (event) => {
                if (event.data && (event.data.type === "rf_auth_success" || event.data.type === `${provider}_connected`)) {
                    await onDone(event.data);
                }
            };
            window.addEventListener("message", onMsg);
            const timeoutId = setTimeout(() => {
                if (!resolved) {
                    clearInterval(pollInterval);
                    window.removeEventListener("message", onMsg);
                    if (popup && !popup.closed) popup.close();
                    showToast(`${provider.toUpperCase()} connection timed out. Please try again.`, "warning");
                }
            }, 180000);
        } catch (error) {
            if (popup && !popup.closed) popup.close();
            showToast(`Failed to connect ${provider}: ${error.message}`, "error");
        }
    },

    async handleOAuthSuccess(provider, projectId, data) {
        const sessionToken = data.token || localStorage.getItem("rf_jwt_token") || localStorage.getItem("access_token") || "";
        if (!sessionToken) {
            showToast("OAuth completed, but no RuntimeForce session was returned. Sign in again.", "error");
            return;
        }
        localStorage.setItem("rf_jwt_token", sessionToken);
        localStorage.setItem("access_token", sessionToken);
        try {
            const response = await fetch(`${SAAS_URL}/api/v1/social/accounts`, {
                headers: { Authorization: `Bearer ${sessionToken}` }
            });
            if (!response.ok) throw new Error(`Account sync failed (HTTP ${response.status})`);
            showToast(`Connected to ${provider.toUpperCase()} successfully!`, "success");
            await this.loadGitHubStatus();
        } catch (e) {
            showToast(`Failed to sync ${provider} connection: ${e.message}`, "error");
        }
    },

    async disconnectOAuth(provider) {
        const token = localStorage.getItem("rf_jwt_token") || localStorage.getItem("access_token") || "";
        if (!token) {
            showToast("Sign in to manage connected accounts.", "error");
            return;
        }
        try {
            const response = await fetch(`${SAAS_URL}/api/v1/social/${encodeURIComponent(provider)}/disconnect`, {
                method: "DELETE",
                headers: { Authorization: `Bearer ${token}` }
            });
            if (!response.ok) throw new Error(`Disconnect failed (HTTP ${response.status})`);
            showToast(`${provider.toUpperCase()} disconnected`, "info");
            await this.loadGitHubStatus();
        } catch (e) {
            showToast(`Failed to disconnect ${provider}: ${e.message}`, "error");
        }
    },

    async switchProjectSettingsTab(targetTab) {
        if (targetTab === "git") {
            try {
                const entitlements = await billingApi.entitlements();
                if (entitlements?.valid !== true || entitlements?.features?.git !== true) {
                    showFeatureUpgrade(
                        "Git & GitHub project tools are not included in your current plan.",
                        entitlements?.feature_upgrades?.git || null
                    );
                    return false;
                }
            } catch (error) {
                showToast("Could not verify Git access. Reconnect your RuntimeForce account and try again.", "error");
                return false;
            }
        }
        document.querySelectorAll(".proj-settings-content-tab").forEach((t) => t.classList.add("hidden"));
        document.getElementById(`pst-tab-${targetTab}`)?.classList.remove("hidden");
        document.querySelectorAll(".proj-settings-tab-btn").forEach((b) => {
            const isActive = b.dataset.tab === targetTab;
            b.className = `proj-settings-tab-btn px-3 py-1.5 text-xs rounded-lg cursor-pointer ${isActive ? "bg-[var(--ide-accent)] text-black font-bold" : "bg-[var(--ide-elevated)] text-[var(--ide-text-secondary)] hover:text-white"}`;
        });
        if (targetTab === "workspace" && activeSettingsProjectId) {
            workspaceUIController.loadWorkspacesList(activeSettingsProjectId);
        }
        return true;
    },

    closeProjectSettingsModal() {
        const modal = document.getElementById("project-settings-modal");
        if (modal) {
            modal.classList.add("hidden");
            modal.style.display = "none";
        }
        workspaceUIController.setActiveEditingProject(null);
        activeSettingsProjectId = null;
        document.getElementById("project-settings-tabbar")?.classList.remove("hidden");
    },

    async saveProjectSettings() {
        if (!activeSettingsProjectId) return;
        let combinedContext = getVal("ps-context-input");
        if (projectAttachedContextFiles.length > 0) {
            const fileBlocks = projectAttachedContextFiles
                .map((f) => `\n### Attached File: ${f.name}\n\`\`\`\n${f.content}\n\`\`\``)
                .join("");
            combinedContext += fileBlocks;
        }
        const payload = {
            name: getVal("ps-name-input"),
            project_context: combinedContext,
            rules_of_engagement: getVal("ps-rules-input"),
            workspace_path: getVal("ps-path-input"),
            ssh_host: getVal("ps-ssh-host"),
            ssh_port: parseInt(getVal("ps-ssh-port")) || 22,
            ssh_username: getVal("ps-ssh-user"),
            github_remote_url: getVal("ps-github-url"),
            git_mode: getVal("ps-git-mode") || "manual",
            git_branch_main: getVal("ps-branch-main") || "main",
            git_branch_dev: getVal("ps-branch-dev") || "dev",
            version_scheme: getVal("ps-version-scheme") || "semver",
            prerelease_tag: getVal("ps-prerelease-tag"),
            current_version: getVal("ps-current-version") || "v1.0.0",
        };
        try {
            await projectsApi.update(activeSettingsProjectId, payload);
            showToast("Project settings saved successfully", "success");
            this.closeProjectSettingsModal();
            this.loadProjectsList();
            eventBus.emit("workspace:changed");
        } catch (e) {
            showToast(`Save failed: ${e.message}`, "error");
        }
    },
};
