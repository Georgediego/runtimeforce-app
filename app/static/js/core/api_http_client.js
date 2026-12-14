/**
 * HTTP API Client with Strict project_id Isolation & AUTOSELECT ALL Endpoints.
 */
import { authFrontendService } from "../services/auth_frontend_service.js";

let authRecoveryPromise = null;

async function request(path, options = {}, allowAuthRetry = true) {
    const headers = { "Content-Type": "application/json", ...options.headers };
    const token = authFrontendService.getToken();
    if (token) {
        const cleanToken = token.startsWith("Bearer ") ? token.slice(7) : token;
        headers["Authorization"] = `Bearer ${cleanToken}`;
    }

    const { timeoutMs = 30000, signal: externalSignal, ...fetchOptions } = options;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), timeoutMs);
    const abortFromCaller = () => controller.abort();
    if (externalSignal) {
        if (externalSignal.aborted) controller.abort();
        else externalSignal.addEventListener("abort", abortFromCaller, { once: true });
    }

    let res;
    try {
        res = await fetch(path, { ...fetchOptions, headers, signal: controller.signal });
    } catch (error) {
        if (controller.signal.aborted && !externalSignal?.aborted) {
            throw new Error("Request timed out after " + Math.ceil(timeoutMs / 1000) + " seconds: " + path);
        }
        throw error;
    } finally {
        clearTimeout(timeout);
        externalSignal?.removeEventListener("abort", abortFromCaller);
    }
    if (res.status === 401) {
        if (allowAuthRetry) {
            // Collapse concurrent 401 responses into one refresh attempt.
            if (!authRecoveryPromise) {
                authRecoveryPromise = authFrontendService.recoverSession()
                    .finally(() => { authRecoveryPromise = null; });
            }
            const recovered = await authRecoveryPromise;
            if (recovered) {
                // Retry the original request exactly once with the renewed token.
                return request(path, options, false);
            }
        }
        throw new Error("Authentication required. Reconnect your RuntimeForce account.");
    }
    if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
        const detail = err.detail;
        if (detail && typeof detail === "object" && detail.code === "feature_not_enabled") {
            const error = new Error(detail.message || "Feature not enabled for this plan.");
            error.code = detail.code;
            error.upgrade = detail.upgrade || null;
            throw error;
        }
        throw new Error(typeof detail === "string" ? detail : `HTTP ${res.status}`);
    }
    return res.json();
}

function resolveProjectId(explicitProjectId) {
    if (explicitProjectId) return explicitProjectId;
    return localStorage.getItem("rf_active_project_id") || "";
}

export const sessionsApi = {
    list: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return request(`/api/v1/sessions${pid ? `?project_id=${encodeURIComponent(pid)}` : ""}`);
    },
    create: (title, id = null, projectId = null) => {
        const pid = resolveProjectId(projectId);
        return request("/api/v1/sessions", {
            method: "POST",
            body: JSON.stringify({ title, id, project_id: pid }),
        });
    },
    delete: (id) => request(`/api/v1/sessions/${id}`, { method: "DELETE" }),
    messages: (id) => request(`/api/v1/sessions/${id}/messages`),
    traces: (id) => request(`/api/v1/sessions/${id}/traces`),
    tools: (id) => request(`/api/v1/sessions/${id}/tools`),
    terminal: (id) => request(`/api/v1/sessions/${id}/terminal`),
    saveTerminalEntry: (id, entry_type, content) =>
        request(`/api/v1/sessions/${id}/terminal`, {
            method: "POST",
            body: JSON.stringify({ entry_type, content }),
        }),
};

function workspaceQuery(projectId, workspaceId, lead) {
    const params = [];
    if (projectId) params.push(`project_id=${encodeURIComponent(projectId)}`);
    if (workspaceId) params.push(`workspace_id=${encodeURIComponent(workspaceId)}`);
    return params.length ? lead + params.join("&") : "";
}

export const workspacesApi = {
    environment: () => request("/api/v1/workspaces/environment"),
    identity: (projectId = null, workspaceId = null) => {
        const pid = resolveProjectId(projectId);
        return request(`/api/v1/workspaces/identity${workspaceQuery(pid, workspaceId, "?")}`);
    },
    list: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return request(`/api/v1/workspaces${pid ? `?project_id=${encodeURIComponent(pid)}` : ""}`);
    },
    active: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return request(`/api/v1/workspaces/active${pid ? `?project_id=${encodeURIComponent(pid)}` : ""}`);
    },
    create: (payload) =>
        request("/api/v1/workspaces", {
            method: "POST",
            body: JSON.stringify(payload),
        }),
    delete: (id) => request(`/api/v1/workspaces/${id}`, { method: "DELETE" }),
    activate: (id) => request(`/api/v1/workspaces/${id}/activate`, { method: "POST" }),
    test: (id) => request(`/api/v1/workspaces/${id}/test`, { method: "POST" }),
    update: (id, payload) =>
        request(`/api/v1/workspaces/${encodeURIComponent(id)}`, {
            method: "PATCH",
            body: JSON.stringify(payload),
        }),
    tree: (projectId = null, workspaceId = null) => {
        const pid = resolveProjectId(projectId);
        return request(`/api/v1/workspaces/tree${workspaceQuery(pid, workspaceId, "?")}`);
    },
    treeChildren: (path, projectId = null, workspaceId = null) => {
        const pid = resolveProjectId(projectId);
        return request(`/api/v1/workspaces/tree/children?path=${encodeURIComponent(path)}${workspaceQuery(pid, workspaceId, "&")}`);
    },
    file: (path, projectId = null, workspaceId = null) => {
        const pid = resolveProjectId(projectId);
        return request(`/api/v1/workspaces/file?path=${encodeURIComponent(path)}${workspaceQuery(pid, workspaceId, "&")}`);
    },
    saveFile: (path, content, projectId = null, workspaceId = null) => {
        const pid = resolveProjectId(projectId);
        return request("/api/v1/workspaces/file", {
            method: "POST",
            body: JSON.stringify({ path, content, project_id: pid, workspace_id: workspaceId || null }),
        });
    },
    execute: (command, cwd = null, password = null, projectId = null, sessionId = null, workspaceId = null) => {
        const pid = resolveProjectId(projectId);
        return request("/api/v1/workspaces/execute", {
            method: "POST",
            timeoutMs: 120000,
            body: JSON.stringify({ command, cwd, password, project_id: pid, session_id: sessionId, workspace_id: workspaceId || null }),
        });
    },
};

/** Repository selected in the Git panel for a project: { workspaceId, path }. */
export const gitRepoSelection = {
    get(projectId) {
        try {
            const raw = localStorage.getItem(`rf_git_repo_${projectId}`) || "";
            if (!raw) return null;
            const value = raw.startsWith("{") ? JSON.parse(raw) : { workspaceId: "", path: raw };
            return value && value.path ? value : null;
        } catch (e) { return null; }
    },
    set(projectId, selection) {
        try {
            if (selection && selection.path) {
                localStorage.setItem(`rf_git_repo_${projectId}`, JSON.stringify({
                    workspaceId: selection.workspaceId || "", path: selection.path,
                }));
            } else {
                localStorage.removeItem(`rf_git_repo_${projectId}`);
            }
        } catch (e) { /* storage may be unavailable */ }
    },
};

function gitRequest(projectId, path, options = {}) {
    const selection = gitRepoSelection.get(projectId || "");
    const headers = { ...(options.headers || {}) };
    if (selection) {
        headers["X-RuntimeForce-Repo"] = selection.path;
        if (selection.workspaceId) headers["X-RuntimeForce-Workspace"] = selection.workspaceId;
    }
    return request(path, { ...options, headers });
}

export const gitApi = {
    status: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, `/api/v1/git/status?project_id=${encodeURIComponent(pid)}`);
    },
    init: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, `/api/v1/git/init?project_id=${encodeURIComponent(pid)}`, { method: "POST" });
    },
    diff: (path, staged = false, projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, `/api/v1/git/diff?path=${encodeURIComponent(path || "")}&staged=${staged}&project_id=${encodeURIComponent(pid)}`);
    },
    log: (n = 10, projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, `/api/v1/git/log?n=${n}&project_id=${encodeURIComponent(pid)}`);
    },
    branches: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, `/api/v1/git/branches?project_id=${encodeURIComponent(pid)}`);
    },
    commit: (message, paths = null, projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, "/api/v1/git/commit", {
            method: "POST",
            body: JSON.stringify({ message, paths, project_id: pid }),
        });
    },
    push: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, "/api/v1/git/push", {
            method: "POST",
            body: JSON.stringify({ project_id: pid }),
        });
    },
    pull: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, "/api/v1/git/pull", {
            method: "POST",
            body: JSON.stringify({ project_id: pid }),
        });
    },
    checkout: (remoteUrl, targets, projectId = null) => {
        const pid = resolveProjectId(projectId);
        return request("/api/v1/git/github/checkout", {
            method: "POST",
            timeoutMs: 600000,
            body: JSON.stringify({ project_id: pid, remote_url: remoteUrl, targets }),
        });
    },
    githubRepos: (projectId = null) => {
        const pid = resolveProjectId(projectId);
        return gitRequest(pid, `/api/v1/git/github/repos?project_id=${encodeURIComponent(pid)}`);
    },
};

export const projectsApi = {
    list: () => request("/api/v1/projects"),
    get: (id) => request(`/api/v1/projects/${id}`),
    create: (payload) => request("/api/v1/projects", { method: "POST", body: JSON.stringify(payload) }),
    update: (id, payload) => request(`/api/v1/projects/${id}`, { method: "PUT", body: JSON.stringify(payload) }),
    activate: (id) => request(`/api/v1/projects/${id}/activate`, { method: "POST" }),
    delete: (id) => request(`/api/v1/projects/${id}`, { method: "DELETE" }),
    bumpVersion: (id, changelog, bumpType = "patch") =>
        request(`/api/v1/projects/${id}/bump-version`, {
            method: "POST",
            body: JSON.stringify({ changelog, bump_type: bumpType }),
        }),
};

export const modelsApi = {
    list: () => request("/api/v1/models"),
};

let selectedModelsCache = null;

export const keysApi = {
    update: (keys) => {
        selectedModelsCache = null;
        return request("/api/v1/keys/update", { method: "POST", body: JSON.stringify({ keys }) });
    },
    delete: (provider) => {
        selectedModelsCache = null;
        return request(`/api/v1/keys/${provider}`, { method: "DELETE" });
    },
    status: () => request("/api/v1/keys/status"),
    getSelectedModels: async () => {
        if (selectedModelsCache !== null) return selectedModelsCache;
        selectedModelsCache = await request("/api/v1/keys/selected-models");
        return selectedModelsCache;
    },
    saveSelectedModels: async (provider_id, model_ids) => {
        const res = await request("/api/v1/keys/selected-models", {
            method: "POST",
            body: JSON.stringify({ provider_id, model_ids }),
        });
        selectedModelsCache = null;
        return res;
    },
    autoselect: async (provider_id) => {
        const res = await request("/api/v1/keys/autoselect", {
            method: "POST",
            body: JSON.stringify({ provider_id }),
        });
        selectedModelsCache = null;
        return res;
    },
    autoselectAll: async () => {
        const res = await request("/api/v1/keys/autoselect-all", {
            method: "POST",
        });
        selectedModelsCache = null;
        return res;
    },
};

export const billingApi = {
    status: () => request("/api/v1/billing/status"),
    entitlements: () => request("/api/v1/billing/entitlements"),
};

export const usageApi = {
    summary: (hours = 24) => request(`/api/v1/usage/summary?hours=${hours}`),
};

export const auditApi = {
    logs: (limit = 50, eventType = null) =>
        request(`/api/v1/audit/logs?limit=${limit}${eventType ? `&event_type=${eventType}` : ""}`),
};

export const supportApi = {
    diagnostics: () => request("/api/v1/support/diagnostics", { timeoutMs: 60000 }),
    createTicket: (subject, description, diagnostics = null) =>
        request("/api/v1/support/tickets", {
            method: "POST",
            body: JSON.stringify({ subject, description, diagnostics }),
        }),
    listTickets: () => request("/api/v1/support/tickets"),
};



export const approvalsApi = {
    pending: () => request("/api/v1/approvals/pending"),
    decide: (pendingId, choice) => request(`/api/v1/approvals/${encodeURIComponent(pendingId)}/decision`, {
        method: "POST",
        body: JSON.stringify({ choice }),
    }),
};


export const desktopControlApi = {
    status: () => request("/api/v1/desktop-control/status"),
    permissionRequest: () => request("/api/v1/desktop-control/permission-request"),
    arm: () => request("/api/v1/desktop-control/arm", { method: "POST", timeoutMs: 180000 }),
    deny: () => request("/api/v1/desktop-control/permission-deny", { method: "POST" }),
    disarm: () => request("/api/v1/desktop-control/disarm", { method: "POST" }),
};
