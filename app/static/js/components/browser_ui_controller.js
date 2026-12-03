import { authFrontendService } from "../services/auth_frontend_service.js";

async function browserRequest(path, options = {}) {
    const token = authFrontendService.getToken();
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (token) headers.Authorization = `Bearer ${token.replace(/^Bearer /, "")}`;
    const response = await fetch(path, { ...options, headers });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
    return data;
}

export const browserUIController = {
    timer: null,
    busy: false,
    running: false,

    async requestState(force = false) {
        if ((!this.running && !force) || this.busy) return;
        this.busy = true;
        try {
            const state = await browserRequest("/api/v1/browser/state");
            this.running = true;
            const image = document.getElementById("rf-browser-screen");
            const address = document.getElementById("rf-browser-address");
            const status = document.getElementById("rf-browser-status");
            if (image && state.image_data_url) {
                image.src = state.image_data_url;
                image.classList.remove("hidden");
                document.getElementById("rf-browser-empty")?.classList.add("hidden");
            }
            if (address && state.url && document.activeElement !== address) address.value = state.url;
            if (status) status.textContent = state.title || "Connected";
        } catch (error) {
            if (/not running|not been launched/i.test(error.message)) {
                this.running = false;
                document.getElementById("rf-browser-status").textContent = "Browser stopped";
            } else {
                document.getElementById("rf-browser-status").textContent = "Connection lost";
            }
        } finally {
            this.busy = false;
        }
    },

    startPolling() {
        clearInterval(this.timer);
        void this.requestState(true);
        this.timer = setInterval(() => {
            if (document.getElementById("right-panel-browser")?.classList.contains("hidden")) return;
            void this.requestState(true);
        }, 850);
    },

    async launch(url) {
        const status = document.getElementById("rf-browser-status");
        if (status) status.textContent = "Launching Chromium…";
        try {
            const result = await browserRequest("/api/v1/browser/launch", {
                method: "POST", body: JSON.stringify({ url: url || "http://127.0.0.1:8000/" })
            });
            this.running = true;
            if (result.url) document.getElementById("rf-browser-address").value = result.url;
            this.startPolling();
        } catch (error) {
            if (status) status.textContent = error.message;
        }
    },

    async navigate(url) {
        const value = String(url || "").trim();
        if (!value) return;
        const normalized = /^[a-z][a-z0-9+.-]*:\/\//i.test(value) ? value : `http://${value}`;
        try {
            const result = await browserRequest(this.running ? "/api/v1/browser/navigate" : "/api/v1/browser/launch", {
                method: "POST", body: JSON.stringify({ url: normalized })
            });
            this.running = true;
            document.getElementById("rf-browser-address").value = result.url || normalized;
            this.startPolling();
        } catch (error) {
            document.getElementById("rf-browser-status").textContent = error.message;
        }
    },

    async action(action, payload = {}) {
        if (!this.running) return;
        try {
            await browserRequest("/api/v1/browser/action", {
                method: "POST", body: JSON.stringify({ action, ...payload })
            });
            void this.requestState();
        } catch (error) {
            document.getElementById("rf-browser-status").textContent = error.message;
        }
    },

    init() {
        document.getElementById("rf-browser-address-form")?.addEventListener("submit", event => {
            event.preventDefault();
            void this.navigate(document.getElementById("rf-browser-address")?.value);
        });
        document.getElementById("rf-browser-start")?.addEventListener("click", () => {
            void this.launch(document.getElementById("rf-browser-address")?.value);
        });
        document.getElementById("rf-browser-back")?.addEventListener("click", () => this.action("back"));
        document.getElementById("rf-browser-forward")?.addEventListener("click", () => this.action("forward"));
        document.getElementById("rf-browser-reload")?.addEventListener("click", () => this.action("reload"));
        document.getElementById("rf-browser-close")?.addEventListener("click", async () => {
            try {
                await browserRequest("/api/v1/browser/close", { method: "POST" });
            } catch (_) {}
            this.running = false;
            clearInterval(this.timer);
            document.getElementById("rf-browser-screen")?.classList.add("hidden");
            document.getElementById("rf-browser-empty")?.classList.remove("hidden");
            document.getElementById("rf-browser-status").textContent = "Browser stopped";
        });

        const viewport = document.getElementById("rf-browser-viewport");
        const image = document.getElementById("rf-browser-screen");
        image?.addEventListener("click", event => {
            if (!image.naturalWidth || !image.naturalHeight) return;
            const rect = image.getBoundingClientRect();
            const x = Math.round((event.clientX - rect.left) * image.naturalWidth / rect.width);
            const y = Math.round((event.clientY - rect.top) * image.naturalHeight / rect.height);
            void this.action("click", { x, y });
            viewport?.focus();
        });
        viewport?.addEventListener("keydown", event => {
            if (event.key === "Tab") event.preventDefault();
            if (event.ctrlKey || event.metaKey || event.altKey) {
                const key = [event.ctrlKey ? "Control" : "", event.metaKey ? "Meta" : "", event.altKey ? "Alt" : "", event.key].filter(Boolean).join("+");
                event.preventDefault();
                void this.action("press", { key });
            } else if (event.key.length === 1) {
                event.preventDefault();
                void this.action("type", { text: event.key });
            } else if (["Enter","Tab","Backspace","Delete","Escape","ArrowUp","ArrowDown","ArrowLeft","ArrowRight","Home","End","PageUp","PageDown"].includes(event.key)) {
                event.preventDefault();
                void this.action("press", { key: event.key });
            }
        });
        viewport?.addEventListener("wheel", event => {
            event.preventDefault();
            void this.action("scroll", { delta: Math.max(-1200, Math.min(1200, event.deltaY)) });
        }, { passive: false });

        document.querySelector('.right-tab-btn[data-panel="browser"]')?.addEventListener("click", () => {
            this.startPolling();
        });
    }
};
