/**
 * Git UI Controller.
 * "Initialize Repository" redirects to Project Settings -> Git tab.
 */
import { gitApi, gitRepoSelection } from "../core/api_http_client.js";
import { escapeHtml } from "../utils/escape.js";
import { showToast } from "./toast_ui_controller.js";
import { projectsUIController } from "./projects_ui_controller.js";
import { eventBus } from "../core/event_bus.js";

let gitStatusGeneration = 0;

export const gitUIController = {
    getProjectId() {
        return localStorage.getItem("rf_active_project_id") || "";
    },

    init() {
        document.getElementById("git-init-btn")?.addEventListener("click", () => this.handleInitClick());
        document.getElementById("commit-btn")?.addEventListener("click", () => this.openCommitModal());
        document.getElementById("cancel-commit-btn")?.addEventListener("click", () => this.closeCommitModal());
        document.getElementById("close-commit-modal-btn")?.addEventListener("click", () => this.closeCommitModal());
        document.getElementById("confirm-commit-btn")?.addEventListener("click", () => this.executeCommit());
        document.getElementById("close-diff-viewer-btn")?.addEventListener("click", () => this.closeDiffModal());
        document.getElementById("git-push-btn")?.addEventListener("click", () => this.executePush());
        document.getElementById("git-pull-btn")?.addEventListener("click", () => this.executePull());

        // Git status is project-scoped; refresh it whenever the active project changes.
        eventBus.on("project.activated", () => this.loadGitStatus());
        eventBus.on("workspace:changed", () => this.loadGitStatus());
        document.getElementById("git-repo-select")?.addEventListener("change", (e) => {
            gitRepoSelection.set(this.getProjectId(), e.target.value);
            this.loadGitStatus();
        });
    },

    async handleInitClick() {
        const activeProjectId = localStorage.getItem("rf_active_project_id");
        if (activeProjectId) {
            await projectsUIController.openProjectSettingsModal(activeProjectId);
            projectsUIController.switchProjectSettingsTab("git");
        } else {
            await this.initRepository();
        }
    },

    async loadGitStatus() {
        const generation = ++gitStatusGeneration;
        const projectId = this.getProjectId();
        const emptyState = document.getElementById("git-empty-state");
        const gitContent = document.getElementById("git-content");
        const filesList = document.getElementById("git-files-list");
        const badge = document.getElementById("git-badge");
        const branchName = document.getElementById("git-branch-name");
        const commitBtn = document.getElementById("commit-btn");

        const showEmptyState = () => {
            if (emptyState) emptyState.classList.remove("hidden");
            if (gitContent) gitContent.classList.add("hidden");
            if (filesList) filesList.replaceChildren();
            if (badge) badge.classList.add("hidden");
            if (commitBtn) {
                commitBtn.classList.add("hidden");
                commitBtn.style.display = "none";
            }
            if (branchName) branchName.textContent = "main";
        };

        if (!projectId) {
            showEmptyState();
            return;
        }

        // Clear the previous project's state while the new project is loading.
        showEmptyState();
        try {
            let data = await gitApi.status(projectId);
            if (generation !== gitStatusGeneration || projectId !== this.getProjectId()) return;
            const repositories = data.repositories || [];
            if (!data.is_repo && !gitRepoSelection.get(projectId) && repositories.length) {
                // The workspace root is not a repository but contains some: open the first one.
                gitRepoSelection.set(projectId, repositories[0]);
                data = await gitApi.status(projectId);
                if (generation !== gitStatusGeneration || projectId !== this.getProjectId()) return;
            } else if (!data.is_repo && gitRepoSelection.get(projectId) && repositories.length
                       && !repositories.includes(gitRepoSelection.get(projectId))) {
                // The remembered repository is gone (deleted or other workspace): fall back.
                gitRepoSelection.set(projectId, repositories[0]);
                data = await gitApi.status(projectId);
                if (generation !== gitStatusGeneration || projectId !== this.getProjectId()) return;
            }
            this.renderRepoSelector(projectId, data, repositories);
            if (!data.is_repo) {
                showEmptyState();
                this.renderEmptyHint(data);
                return;
            }
            if (emptyState) emptyState.classList.add("hidden");
            if (gitContent) gitContent.classList.remove("hidden");
            this.loadBranchName(branchName, projectId, generation);
            const entries = data.entries || [];
            if (badge) {
                if (entries.length > 0) {
                    badge.textContent = entries.length;
                    badge.classList.remove("hidden");
                } else {
                    badge.classList.add("hidden");
                }
            }
            if (commitBtn) {
                if (entries.length > 0) {
                    commitBtn.classList.remove("hidden");
                    commitBtn.style.display = "inline-flex";
                } else {
                    commitBtn.classList.add("hidden");
                }
            }
            if (!entries.length) {
                if (filesList) filesList.innerHTML = '<div class="text-center text-xs text-[var(--ide-text-muted)] py-6">No git changes</div>';
                return;
            }
            if (filesList) {
                filesList.innerHTML = entries
                    .map(
                        (e) => `
                    <div class="git-file-item flex items-center justify-between p-1.5 text-xs hover:bg-[var(--ide-elevated)] rounded cursor-pointer border-b border-[var(--ide-border-subtle)]" data-path="${escapeHtml(e.path)}">
                        <span class="truncate text-[var(--ide-text-primary)] font-mono text-[11px]" title="${escapeHtml(e.path)}">${escapeHtml(e.path)}</span>
                        <span class="text-[10px] uppercase font-bold px-1.5 py-0.5 rounded ${this.getStatusBadgeClass(e.status)}">${escapeHtml(e.status)}</span>
                    </div>`
                    )
                    .join("");
                filesList.querySelectorAll(".git-file-item").forEach((item) => {
                    item.addEventListener("click", () => this.showDiff(item.dataset.path));
                });
            }
        } catch (e) {
            if (generation === gitStatusGeneration && projectId === this.getProjectId()) {
                showEmptyState();
            }
        }
    },

    renderRepoSelector(projectId, data, repositories) {
        const select = document.getElementById("git-repo-select");
        if (!select) return;
        const current = data.repo_path || gitRepoSelection.get(projectId) || "";
        const options = [...new Set([...(repositories || []), ...(current ? [current] : [])])];
        if (options.length <= 1 && (!current || data.is_repo && !data.repo_path)) {
            select.classList.add("hidden");
            select.replaceChildren();
            return;
        }
        const root = data.root || "";
        select.replaceChildren(...options.map((path) => {
            const option = document.createElement("option");
            option.value = path;
            option.textContent = root && path.startsWith(root + "/") ? path.slice(root.length + 1) : path;
            option.selected = path === current;
            return option;
        }));
        select.title = current;
        select.classList.remove("hidden");
    },

    renderEmptyHint(data) {
        const hint = document.getElementById("git-empty-hint");
        if (!hint) return;
        if (data.discovery_error) {
            hint.textContent = `Could not search for repositories: ${data.discovery_error}`;
            return;
        }
        hint.textContent = data.root
            ? `No Git repository in ${data.repo_path || data.root} or the home folder (searched 3 levels deep)`
            : "Git not initialized";
    },

    async loadBranchName(el, projectId = this.getProjectId(), generation = gitStatusGeneration) {
        if (!el || !projectId) return;
        try {
            const res = await gitApi.branches(projectId);
            if (generation !== gitStatusGeneration || projectId !== this.getProjectId()) return;
            if (res.is_repo && res.branches && res.branches.length) {
                const current = res.branches.find((b) => b.current);
                el.textContent = current ? current.name : res.branches[0].name;
            } else {
                el.textContent = "main";
            }
        } catch (e) {
            if (generation === gitStatusGeneration && projectId === this.getProjectId()) {
                el.textContent = "main";
            }
        }
    },

    getStatusBadgeClass(status) {
        const s = (status || "").toLowerCase();
        if (s === "modified") return "bg-amber-500/15 text-amber-400";
        if (s === "added" || s === "untracked") return "bg-emerald-500/15 text-emerald-400";
        if (s === "deleted") return "bg-red-500/15 text-red-400";
        return "bg-blue-500/15 text-blue-400";
    },

    async initRepository() {
        try {
            showToast("Initializing Git repository...", "info");
            const res = await gitApi.init(this.getProjectId());
            if (res.success) {
                showToast("Git repository initialized", "success");
                await this.loadGitStatus();
            } else {
                showToast(`Git init failed: ${res.stderr || "Unknown error"}`, "error");
            }
        } catch (e) {
            showToast(`Failed to initialize Git: ${e.message}`, "error");
        }
    },

    async showDiff(path) {
        const modal = document.getElementById("diff-viewer-modal");
        const nameEl = document.getElementById("diff-viewer-name");
        const contentEl = document.getElementById("diff-viewer-content");
        if (nameEl) nameEl.textContent = path;
        if (contentEl) contentEl.textContent = "Loading diff...";
        if (modal) {
            modal.classList.remove("hidden");
            modal.style.display = "flex";
        }
        try {
            const res = await gitApi.diff(path, false, this.getProjectId());
            if (contentEl) contentEl.textContent = res.diff || "No diff available";
        } catch (e) {
            if (contentEl) contentEl.textContent = `Error: ${e.message}`;
        }
    },

    closeDiffModal() {
        const modal = document.getElementById("diff-viewer-modal");
        if (modal) {
            modal.classList.add("hidden");
            modal.style.display = "none";
        }
    },

    async openCommitModal() {
        const modal = document.getElementById("commit-modal");
        const previewEl = document.getElementById("commit-files-preview");
        const msgInput = document.getElementById("commit-message-input");
        if (msgInput) msgInput.value = "";
        try {
            const data = await gitApi.status(this.getProjectId());
            const entries = data.entries || [];
            if (previewEl) {
                previewEl.innerHTML = entries
                    .map(
                        (e) => `
                    <div class="flex items-center justify-between text-[11px] font-mono">
                        <span class="truncate">${e.path}</span>
                        <span class="uppercase font-bold text-[9px]">${e.status}</span>
                    </div>`
                    )
                    .join("");
            }
        } catch (e) {}
        if (modal) {
            modal.classList.remove("hidden");
            modal.style.display = "flex";
        }
    },

    closeCommitModal() {
        const modal = document.getElementById("commit-modal");
        if (modal) {
            modal.classList.add("hidden");
            modal.style.display = "none";
        }
    },

    async executeCommit() {
        const msgInput = document.getElementById("commit-message-input");
        const msg = msgInput ? msgInput.value.trim() : "";
        if (!msg) {
            showToast("Commit message is required", "warning");
            return;
        }
        try {
            showToast("Committing changes...", "info");
            const res = await gitApi.commit(msg, null, this.getProjectId());
            if (res.error) {
                showToast(`Commit failed: ${res.error}`, "error");
            } else {
                showToast("Changes committed successfully", "success");
                this.closeCommitModal();
                await this.loadGitStatus();
            }
        } catch (e) {
            showToast(`Commit failed: ${e.message}`, "error");
        }
    },

    async executePush() {
        try {
            showToast("Pushing to remote...", "info");
            const res = await gitApi.push(this.getProjectId());
            if (res.success) {
                showToast("Git push completed!", "success");
            } else showToast(`Push failed: ${res.stderr || "Unknown error"}`, "error");
        } catch (e) {
            showToast(`Git push failed: ${e.message}`, "error");
        }
    },

    async executePull() {
        try {
            showToast("Pulling latest...", "info");
            const res = await gitApi.pull(this.getProjectId());
            if (res.success) {
                showToast("Git pull completed!", "success");
                await this.loadGitStatus();
            } else {
                showToast(`Pull failed: ${res.stderr || "Unknown error"}`, "error");
            }
        } catch (e) {
            showToast(`Git pull failed: ${e.message}`, "error");
        }
    },
};
