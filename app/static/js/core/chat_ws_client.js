/**
 * RuntimeForce WebSocket Client with Abort Protocol & ATM 5-Role Payload (including Designer).
 */
export class ChatWSClient {
    constructor(sessionId, callbacks = {}) {
        this.sessionId = sessionId;
        this.ws = null;
        this.onEvent = callbacks.onEvent || (() => {});
        this.onError = callbacks.onError || (() => {});
        this.onClose = callbacks.onClose || (() => {});
        this.abortRequested = false;
    }

    connect(timeoutMs = 15000) {
        return new Promise((resolve, reject) => {
            const token = localStorage.getItem("rf_jwt_token") || localStorage.getItem("access_token") || "";
            const proto = location.protocol === "https:" ? "wss:" : "ws:";
            const url = `${proto}//${location.host}/ws/chat/${encodeURIComponent(this.sessionId)}`;
            let settled = false;
            let opened = false;
            let connectTimer = null;
            const finish = (callback, value) => {
                if (settled) return;
                settled = true;
                if (connectTimer) clearTimeout(connectTimer);
                callback(value);
            };

            try {
                this.ws = new WebSocket(url);
            } catch (error) {
                finish(reject, error);
                return;
            }

            const socket = this.ws;
            connectTimer = setTimeout(() => {
                const error = new Error("WebSocket connection timed out after " + Math.ceil(timeoutMs / 1000) + " seconds.");
                this.onError(error);
                finish(reject, error);
                socket.close();
            }, timeoutMs);

            socket.onopen = () => {
                opened = true;
                try {
                    socket.send(JSON.stringify({
                        action: "authenticate",
                        token: token.replace(/^Bearer\\s+/i, "")
                    }));
                    finish(resolve);
                } catch (error) {
                    this.onError(error);
                    finish(reject, error);
                    socket.close();
                }
            };

            socket.onmessage = (event) => {
                try {
                    const data = JSON.parse(event.data);
                    if (data.status === "memory_graph") {
                        window.dispatchEvent(new CustomEvent("rf:memory-graph", { detail: data }));
                    }
                    this.onEvent(data);
                    if (data.status === "aborted" && this.abortRequested) {
                        window.dispatchEvent(new Event("rf:agent-stop-ack"));
                        this.close();
                    }
                } catch (e) {
                    console.error("WS JSON parse error:", e);
                }
            };

            socket.onerror = () => {
                const error = new Error("WebSocket transport error. Check the local RuntimeForce connection.");
                this.onError(error);
                if (!opened) finish(reject, error);
            };

            socket.onclose = (event) => {
                if (!opened) {
                    const reason = event.reason || "Connection closed before it was established.";
                    finish(reject, new Error("WebSocket connection failed (code " + event.code + "): " + reason));
                }
                this.onClose(event);
            };
        });
    }

    send(text, options = {}) {
        if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
        try {
            this.ws.send(JSON.stringify({
                action: "send",
                text: text,
                strategy: options.strategy || "auto",
                model_lock: options.model_lock || null,
                temperature: options.temperature || 0.2,
                enabled_models: options.enabled_models || null,
                allowed_model_tiers: Array.isArray(options.allowed_model_tiers) ? options.allowed_model_tiers : null,
                atm_architect_model: options.atm_architect_model || null,
                atm_engineer_model: options.atm_engineer_model || null,
                atm_tester_model: options.atm_tester_model || null,
                atm_critic_model: options.atm_critic_model || null,
                atm_designer_model: options.atm_designer_model || null,
                existing_message_id: options.existing_message_id || null,
            }));
            return true;
        } catch (error) {
            this.onError(error);
            return false;
        }
    }

    abort() {
        if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
        this.abortRequested = true;
        this.ws.send(JSON.stringify({ action: "abort" }));
        return true;
    }

    close() {
        if (this.ws) {
            this.ws.close();
            this.ws = null;
        }
    }
}
