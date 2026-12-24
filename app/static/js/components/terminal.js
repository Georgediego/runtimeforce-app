/**
 * Terminal UI Controller with Real-Time Agent Execution Stream & Persistent Storage.
 */
import { workspacesApi, sessionsApi, approvalsApi, projectsApi } from "../core/api_http_client.js";
import { showCommandApprovalModal, showToast } from "./toast_ui_controller.js";
import { eventBus } from "../core/event_bus.js";

let currentSessionId = null;
let saveQueue = [];
let isSaving = false;
let terminalIdentity = { username: "user", hostname: "localhost", root: "~", home: "", type: "local", workspace_id: "" };
let terminalIdentityPromise = Promise.resolve();
// Every command runs in a fresh shell on the server, so the terminal itself keeps
// the working directory and the "su" user and applies them to each command.
let shellState = { runAs: null, runAsHome: null, cwd: null, stack: [] };

const SHELL_STATE_KEY = "rf_terminal_shell_state";

function shellQuote(value) {
    return "'" + String(value).replace(/'/g, "'\\''") + "'";
}

function loadShellState(workspaceId) {
    try {
        const saved = JSON.parse(localStorage.getItem(SHELL_STATE_KEY) || "{}");
        if (saved && saved.workspaceId === workspaceId) {
            return { runAs: saved.runAs || null, runAsHome: saved.runAsHome || null, cwd: saved.cwd || null, stack: saved.stack || [] };
        }
    } catch (e) { /* storage may be unavailable */ }
    return { runAs: null, runAsHome: null, cwd: null, stack: [] };
}

function saveShellState() {
    try {
        localStorage.setItem(SHELL_STATE_KEY, JSON.stringify({ workspaceId: terminalIdentity.workspace_id || "", ...shellState }));
    } catch (e) { /* storage may be unavailable */ }
}

function effectiveUser() {
    return shellState.runAs || terminalIdentity.username || "user";
}

function effectiveHome() {
    if (shellState.runAs) return shellState.runAsHome || (shellState.runAs === "root" ? "/root" : `/home/${shellState.runAs}`);
    return terminalIdentity.home || "";
}

function currentDir() {
    return shellState.cwd || terminalIdentity.root || "~";
}

function displayPath(path) {
    const home = effectiveHome();
    if (home && path === home) return "~";
    if (home && path.startsWith(home + "/")) return "~" + path.slice(home.length);
    return path;
}

function promptText({ agent = false } = {}) {
    const user = agent ? (terminalIdentity.username || "user") : effectiveUser();
    const dir = agent ? (terminalIdentity.root || "~") : currentDir();
    const sigil = user === "root" ? "#" : "$";
    return `${user}@${terminalIdentity.hostname || "localhost"}:${agent ? dir : displayPath(dir)}${sigil}`;
}

/** Wrap a command so it runs as the "su" user in the remembered directory. */
function buildCommand(cmd) {
    if (!shellState.runAs) {
        return { command: cmd, cwd: shellState.cwd };
    }
    const inner = `cd ${shellQuote(currentDir())} && ${cmd}`;
    return { command: runAsCommand(shellState.runAs, inner, true), cwd: null };
}

function runAsCommand(user, inner, login) {
    if ((terminalIdentity.username || "") === "root") {
        return `su ${login ? "- " : ""}${user} -c ${shellQuote(inner)}`;
    }
    return `sudo -u ${user} -H bash -lc ${shellQuote(inner)}`;
}

const SU_PATTERN = /^(?:sudo\s+)?su(?:\s+(-|-l|--login))?(?:\s+([A-Za-z_][A-Za-z0-9._-]*))?$/;
// sudo -i | sudo -s | sudo -iu USER | sudo -i -u USER | sudo -u USER -i
const SUDO_SHELL_PATTERN = /^sudo\s+(?:-[is]u\s*([A-Za-z_][A-Za-z0-9._-]*)|-[is](?:\s+-u\s+([A-Za-z_][A-Za-z0-9._-]*))?|-u\s+([A-Za-z_][A-Za-z0-9._-]*)\s+-[is])$/;
let approvalPollTimer = null;
let approvalPollRunning = false;
let approvalDialogOpen = false;
const activeApprovalDialogs = new Set();

async function flushSaveQueue() {
    if (isSaving || !currentSessionId || saveQueue.length === 0) return;
    isSaving = true;
    const entry = saveQueue.shift();
    try {
        await sessionsApi.saveTerminalEntry(currentSessionId, entry.type, entry.content);
    } catch (e) {
        console.warn("Failed to persist terminal entry:", e);
    } finally {
        isSaving = false;
        if (saveQueue.length > 0) flushSaveQueue();
    }
}

function queueSave(entryType, content) {
    if (!currentSessionId || !content) return;
    saveQueue.push({ type: entryType, content });
    flushSaveQueue();
}

export const terminalUIController = {
    init() {
        if (!approvalPollTimer) {
            approvalPollTimer = setInterval(() => this.pollCommandApprovals(), 700);
            this.pollCommandApprovals();
        }
        this.refreshIdentity(false);
        eventBus.on("workspace:changed", () => this.refreshIdentity(true));
        eventBus.on("project.activated", () => this.refreshIdentity(true));
        const cmdInput = document.getElementById("terminal-cmd-input");
        cmdInput?.addEventListener("keydown", async (e) => {
            if (e.key === "Enter") {
                const cmd = cmdInput.value.trim();
                if (!cmd) return;
                cmdInput.value = "";
                await terminalIdentityPromise;
                this.appendPromptLine(cmd, true);
                await this.runUserCommand(cmd);
            }
        });

        eventBus.on("session:selected", (sessionId) => {
            if (sessionId) this.setSession(sessionId);
        });
        eventBus.on("session.activated", (sessionId) => {
            if (sessionId) this.setSession(sessionId);
        });
        eventBus.on("terminal:write", ({ type, content }) => {
            this.appendOutput(content, type === "stderr" ? "text-red-400" : "text-slate-200", true);
        });
        
        eventBus.on("terminal.agent_output", (data) => {
            if (data && data.session_id === currentSessionId) {
                if (data.command) {
                    this.appendPromptLine(`[AGENT] ${data.command}`, false, { agent: true });
                }
                if (data.output) {
                    const styleClass = data.exit_code === 0 ? "text-emerald-300" : "text-red-400";
                    this.appendOutput(data.output, styleClass, false);
                }
            }
        });
    },

    async refreshIdentity(announce) {
        const activeProjectId = localStorage.getItem("rf_active_project_id") || "";
        terminalIdentityPromise = (async () => {
            try {
                const identity = await workspacesApi.identity(activeProjectId);
                if (identity && identity.connected) {
                    terminalIdentity = {
                        username: identity.username || "user",
                        hostname: identity.hostname || "localhost",
                        root: identity.root || "~",
                        home: identity.home || "",
                        type: identity.type || "local",
                        workspace_id: identity.workspace_id || "",
                        name: identity.name || "",
                    };
                    shellState = loadShellState(terminalIdentity.workspace_id);
                    if (announce) {
                        this.appendOutput(
                            `Connected to ${terminalIdentity.name || "workspace"} (${terminalIdentity.type.toUpperCase()}): ` +
                            `${terminalIdentity.username}@${terminalIdentity.hostname}:${terminalIdentity.root}` +
                            (identity.error ? ` — ${identity.error}` : ""),
                            "text-cyan-400", false,
                        );
                    }
                    this.updateInputPrompt();
                    return;
                }
            } catch (error) {
                console.warn("Could not detect workspace identity:", error);
            }
            try {
                const environment = await workspacesApi.environment();
                terminalIdentity = {
                    ...terminalIdentity,
                    username: environment.username || "user",
                    hostname: environment.hostname || "localhost",
                    root: environment.cwd || "~",
                    home: environment.home || "",
                };
            } catch (error) {
                console.warn("Could not detect terminal identity:", error);
            }
            this.updateInputPrompt();
        })();
        return terminalIdentityPromise;
    },

    updateInputPrompt() {
        const label = document.getElementById("terminal-prompt-label");
        if (label) label.textContent = promptText();
        const input = document.getElementById("terminal-cmd-input");
        if (input) input.title = `Runs as ${effectiveUser()} in ${currentDir()} on ${terminalIdentity.hostname}`;
    },

    async execRaw(command, cwd = null) {
        const activeProjectId = localStorage.getItem("rf_active_project_id") || "";
        return workspacesApi.execute(command, cwd, null, activeProjectId, currentSessionId);
    },

    showResult(res) {
        if (res.stdout) this.appendOutput(res.stdout, "text-slate-200", true);
        if (res.stderr) this.appendOutput(res.stderr, "text-red-400", true);
        const code = Number(res.exit_code);
        if (!res.stderr && Number.isFinite(code) && code !== 0) {
            this.appendOutput(`[exit ${code}]`, "text-red-400", true);
        }
    },

    async runUserCommand(cmd) {
        try {
            if (await this.handleBuiltin(cmd)) return;
            const { command, cwd } = buildCommand(cmd);
            this.showResult(await this.execRaw(command, cwd));
        } catch (err) {
            this.appendOutput(`Error: ${err.message}\n`, "text-red-400", true);
        }
    },

    /** cd / su / sudo -i / exit change the remembered state instead of a throw-away shell. */
    async handleBuiltin(cmd) {
        const cdMatch = cmd.match(/^cd(?:\s+(.+))?$/);
        if (cdMatch) {
            const target = (cdMatch[1] || "").trim();
            const { command, cwd } = buildCommand(`cd ${target} && pwd`);
            const res = await this.execRaw(command, cwd);
            const lines = String(res.stdout || "").trim().split("\n");
            const resolved = lines[lines.length - 1];
            if (Number(res.exit_code) === 0 && resolved.startsWith("/")) {
                shellState.cwd = resolved;
                saveShellState();
                this.updateInputPrompt();
            } else {
                this.showResult(res);
            }
            return true;
        }

        const su = cmd.match(SU_PATTERN);
        const sudoShell = cmd.match(SUDO_SHELL_PATTERN);
        if (su || sudoShell) {
            const login = sudoShell ? true : Boolean(su[1]);
            const user = (sudoShell ? (sudoShell[1] || sudoShell[2] || sudoShell[3]) : su[2]) || "root";
            const previous = { runAs: shellState.runAs, runAsHome: shellState.runAsHome, cwd: shellState.cwd };
            if (user === terminalIdentity.username) {
                shellState = { ...shellState, runAs: null, runAsHome: null, cwd: login ? null : shellState.cwd, stack: [...shellState.stack, previous] };
            } else {
                const inner = login ? "whoami && pwd" : `cd ${shellQuote(currentDir())} && whoami && pwd`;
                const res = await this.execRaw(runAsCommand(user, inner, true));
                const lines = String(res.stdout || "").trim().split("\n");
                if (Number(res.exit_code) !== 0 || lines[0] !== user) {
                    this.showResult(res);
                    this.appendOutput(`Could not switch to ${user}.`, "text-red-400", true);
                    return true;
                }
                const home = login ? lines[lines.length - 1] : null;
                shellState = {
                    runAs: user,
                    runAsHome: home || shellState.runAsHome,
                    cwd: login ? home : shellState.cwd,
                    stack: [...shellState.stack, previous],
                };
            }
            saveShellState();
            this.updateInputPrompt();
            this.appendOutput(
                `Commands now run as ${effectiveUser()} in ${currentDir()}. Type "exit" to return.`,
                "text-cyan-400", true,
            );
            return true;
        }

        if (/^(exit|logout)$/.test(cmd)) {
            if (shellState.stack.length) {
                const previous = shellState.stack[shellState.stack.length - 1];
                shellState = { ...previous, stack: shellState.stack.slice(0, -1) };
                saveShellState();
                this.updateInputPrompt();
                this.appendOutput(`Back to ${effectiveUser()} in ${currentDir()}.`, "text-cyan-400", true);
            } else {
                this.appendOutput("Nothing to exit: every command runs in its own shell.", "text-cyan-400", true);
            }
            return true;
        }
        return false;
    },

    async pollCommandApprovals() {
        if (approvalPollRunning || approvalDialogOpen) return;
        approvalPollRunning = true;
        try {
            const data = await approvalsApi.pending();
            for (const item of (data.pending || [])) {
                if (approvalDialogOpen || activeApprovalDialogs.has(item.pending_id)) break;
                activeApprovalDialogs.add(item.pending_id);
                approvalDialogOpen = true;
                (async () => {
                    try {
                        const [projectData, workspaceData] = await Promise.all([
                            projectsApi.list().catch(() => ({ projects: [] })),
                            workspacesApi.list(item.project_id || null).catch(() => ({ workspaces: [] })),
                        ]);
                        const projectList = Array.isArray(projectData) ? projectData : (projectData.projects || []);
                        const workspaceList = Array.isArray(workspaceData) ? workspaceData : (workspaceData.workspaces || []);
                        const projectName = projectList.find((project) => String(project.id) === String(item.project_id))?.name || (item.project_id ? "Project" : "");
                        const workspaceName = workspaceList.find((workspace) => String(workspace.id) === String(item.workspace_id))?.name || (item.workspace_id ? "Workspace" : "");
                        const context = [
                            `Target: ${item.target || "local"}`,
                            workspaceName ? `Workspace: ${workspaceName}` : "",
                            projectName ? `Project: ${projectName}` : "",
                            item.cwd ? `Working directory: ${item.cwd}` : "",
                            item.session_id ? "Session: active" : "",
                        ].filter(Boolean).join(" · ");
                        const choice = await showCommandApprovalModal(item.command, context, {
                            sessionAvailable: !!item.session_id,
                            workspaceAvailable: !!item.workspace_id,
                            projectAvailable: !!item.project_id,
                            kind: item.kind || "command",
                        });
                        if (choice === "cancelled") return;
                        const decision = await approvalsApi.decide(item.pending_id, choice || "deny");
                        if (decision?.status === "expired") {
                            showToast(item.kind === "action"
                                ? "This approval request expired. The action was not performed."
                                : "This approval request expired. The command was not executed.", "warning");
                            return;
                        }
                        if (choice === "deny") {
                            showToast(item.kind === "action"
                                ? "Action denied. It was not performed."
                                : "Command denied. It was not executed.", "warning");
                        }
                    } catch (error) {
                        console.error("Command approval decision failed:", error);
                        const detail = error instanceof Error ? error.message : (typeof error === "string" ? error : JSON.stringify(error ?? "Unknown approval error"));
                        showToast(`Failed to submit approval decision: ${detail || "Unknown approval error"}`, "error");
                    } finally {
                        activeApprovalDialogs.delete(item.pending_id);
                        approvalDialogOpen = false;
                    }
                })();
                break;
            }
        } catch (error) {
            // Authentication may not be ready during initial page load.
        } finally {
            approvalPollRunning = false;
        }
    },

    async setSession(sessionId) {
        currentSessionId = sessionId;
        saveQueue = [];
        isSaving = false;
        await terminalIdentityPromise;
        await this.restoreHistory();
    },

    async restoreHistory() {
        const output = document.getElementById("terminal-output");
        if (!output || !currentSessionId) return;
        output.innerHTML = "";
        try {
            const data = await sessionsApi.terminal(currentSessionId);
            const entries = data.terminal || [];
            for (const entry of entries) {
                if (entry.entry_type === "input") {
                    this.appendPromptLine(entry.content.replace(/^\$ /, ""), false);
                } else if (entry.entry_type === "stdout") {
                    this.appendOutput(entry.content, "text-slate-200", false);
                } else if (entry.entry_type === "stderr") {
                    this.appendOutput(entry.content, "text-red-400", false);
                } else if (entry.entry_type === "system") {
                    this.appendOutput(entry.content, "text-cyan-400", false);
                }
            }
        } catch (e) {
            console.warn("Failed to restore terminal history:", e);
        }
    },

    appendPromptLine(cmd, persist = true, options = {}) {
        const output = document.getElementById("terminal-output");
        if (!output) return;
        const line = document.createElement("div");
        line.className = "flex items-center gap-2 py-0.5 font-mono text-xs";
        const safeCmd = String(cmd || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;");
        const safePrompt = promptText(options)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;");
        line.innerHTML =
            `<span class="text-[var(--ide-accent)] font-bold shrink-0">${safePrompt}</span> ` +
            `<span class="text-white truncate font-bold">${safeCmd}</span>`;
        output.appendChild(line);
        output.scrollTop = output.scrollHeight;
        if (persist) queueSave("input", `$ ${cmd}`);
    },

    appendOutput(text, className = "text-slate-300", persist = true) {
        const output = document.getElementById("terminal-output");
        if (!output) return;
        const div = document.createElement("div");
        div.className = `font-mono text-xs leading-relaxed whitespace-pre-wrap ${className}`;
        div.textContent = text;
        output.appendChild(div);
        output.scrollTop = output.scrollHeight;
        if (persist) {
            const entryType = className.includes("red") ? "stderr" : "stdout";
            queueSave(entryType, text);
        }
    },

    clear() {
        const output = document.getElementById("terminal-output");
        if (output) output.innerHTML = "";
    },
};
