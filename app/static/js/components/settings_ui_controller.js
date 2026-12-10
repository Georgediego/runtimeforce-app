/**
 * Global Settings UI Controller with Local Models UI Integration.
 */
import { authFrontendService } from "../services/auth_frontend_service.js";
import { providersUIController } from "./providers_ui_controller.js";
import { showToast, showConfirm } from "./toast_ui_controller.js";
import { eventBus } from "../core/event_bus.js";
import { updateNotificationService } from "../services/update_notification_service.js?v=updates-check-diagnostics-2";
import { desktopControlApi, supportApi } from "../core/api_http_client.js";

export const settingsUIController = {
    async copyDiagnostics() {
        const button = document.getElementById("rf-diagnostics-copy-btn");
        const status = document.getElementById("rf-diagnostics-status");
        if (button) button.disabled = true;
        if (status) status.textContent = "Collecting diagnostics...";
        try {
            const text = JSON.stringify(await supportApi.diagnostics(), null, 2);
            try {
                await navigator.clipboard.writeText(text);
                if (status) status.textContent = "Copied. Paste it into the support chat.";
            } catch {
                const link = document.createElement("a");
                link.href = URL.createObjectURL(new Blob([text], { type: "application/json" }));
                link.download = "runtimeforce-diagnostics.json";
                link.click();
                URL.revokeObjectURL(link.href);
                if (status) status.textContent = "Clipboard unavailable: saved runtimeforce-diagnostics.json instead.";
            }
        } catch (error) {
            if (status) status.textContent = `Could not collect diagnostics: ${error.message}`;
        } finally {
            if (button) button.disabled = false;
        }
    },

    init() {
        document.getElementById("close-settings-btn")?.addEventListener("click", () => this.close());
        const modal = document.getElementById("settings-modal");
        modal?.addEventListener("click", (e) => {
            if (e.target === modal) this.close();
        });
        document.querySelectorAll(".settings-nav-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                this.switchTab(btn.dataset.tab);
            });
        });
        document.getElementById("rf-desktop-control-enable")?.addEventListener("click", () => this.setDesktopControl(true));
        document.getElementById("rf-desktop-control-disable")?.addEventListener("click", () => this.setDesktopControl(false));
        document.getElementById("rf-update-settings-apply-btn")?.addEventListener("click", () => {
            updateNotificationService.applyNow();
        });
        document.getElementById("rf-update-settings-check-btn")?.addEventListener("click", async () => {
            const status = document.getElementById("rf-update-settings-status");
            if (status) status.textContent = "Checking GitHub for updates...";
            await updateNotificationService.checkNow();
            if (status && status.textContent === "Checking GitHub for updates...") {
                status.textContent = "GitHub is temporarily unavailable";
            }
        });
        document.getElementById("rf-diagnostics-copy-btn")?.addEventListener("click", () => this.copyDiagnostics());
        document.getElementById("clear-chat-btn")?.addEventListener("click", () => {
            const history = document.getElementById("chat-history");
            if (history) history.innerHTML = "";
            showToast("Chat history cleared from UI", "info");
        });

        eventBus.on("settings.modal.opened", (tab) => {
            this.open(tab || "general");
        });
    },

    open(tab = "general") {
        const modal = document.getElementById("settings-modal");
        if (modal) {
            modal.classList.remove("hidden");
            modal.style.display = "flex";
        }
        this.switchTab(tab);
    },

    close() {
        const modal = document.getElementById("settings-modal");
        if (modal) {
            modal.classList.add("hidden");
            modal.style.display = "none";
        }
    },

    async switchTab(targetTab) {
        document.querySelectorAll(".settings-tab").forEach((t) => {
            t.classList.add("hidden");
            t.style.display = "none";
        });
        const activePanel = document.getElementById(`stab-${targetTab}`);
        if (activePanel) {
            activePanel.classList.remove("hidden");
            activePanel.style.display = "block";
        }
        document.querySelectorAll(".settings-nav-btn").forEach((b) => {
            const isActive = b.dataset.tab === targetTab;
            b.classList.toggle("active", isActive);
        });

        if (targetTab === "general") {
            this.updateProfileInfo();
            updateNotificationService.checkNow();
        }
        if (targetTab === "providers") providersUIController.loadProvidersList();
        if (targetTab === "desktop-control") this.loadDesktopControlStatus();
        if (targetTab === "local-models") providersUIController.renderLocalModelsSection();
    },

    async loadDesktopControlStatus() {
        const statusEl = document.getElementById("rf-desktop-control-status");
        const detailsEl = document.getElementById("rf-desktop-control-details");
        const enableBtn = document.getElementById("rf-desktop-control-enable");
        const disableBtn = document.getElementById("rf-desktop-control-disable");
        if (statusEl) statusEl.textContent = "Checking availability...";
        try {
            const result = await desktopControlApi.status();
            const available = result.supported === true;
            const armed = result.armed === true;
            if (statusEl) {
                statusEl.textContent = armed ? "ENABLED" : available ? "AVAILABLE · DISABLED" : "UNAVAILABLE";
                statusEl.className = armed
                    ? "text-[10px] font-bold text-[var(--ide-accent)]"
                    : available ? "text-[10px] text-[var(--ide-text-secondary)]" : "text-[10px] text-red-400";
            }
            if (detailsEl) detailsEl.textContent = result.reason || (armed
                ? "Desktop access is enabled for this local session. ATM can now inspect and operate desktop applications."
                : "Desktop access is currently disabled. Enable it only when you want ATM to interact with your computer.");
            if (enableBtn) {
                enableBtn.classList.toggle("hidden", armed);
                enableBtn.disabled = false;
                enableBtn.title = available ? "" : (result.reason || "Desktop Control is unavailable.");
            }
            if (disableBtn) disableBtn.classList.toggle("hidden", !armed);
        } catch (error) {
            if (statusEl) statusEl.textContent = "STATUS UNAVAILABLE";
            if (detailsEl) detailsEl.textContent = error.message || "Unable to read Desktop Control status.";
            if (enableBtn) enableBtn.disabled = true;
            if (disableBtn) disableBtn.classList.add("hidden");
        }
    },

    async setDesktopControl(enabled) {
        const button = document.getElementById(enabled ? "rf-desktop-control-enable" : "rf-desktop-control-disable");
        if (button) button.disabled = true;
        try {
            if (enabled) {
                const approved = await showConfirm("Enable Desktop Control", "Allow RuntimeForce ATM to view your screen and control your mouse and keyboard for this session? You can disable access at any time.", "Enable Desktop Control", "Cancel");
                if (!approved) return;
                await desktopControlApi.arm();
                showToast("Desktop Control enabled for this session.", "success");
            } else {
                await desktopControlApi.disarm();
                showToast("Desktop Control disabled.", "info");
            }
        } catch (error) {
            showToast(error.message || "Desktop Control request failed.", "error");
        } finally {
            if (button) button.disabled = false;
            await this.loadDesktopControlStatus();
        }
    },

    updateProfileInfo() {
        const email = authFrontendService.getEmail() || "User";
        const nameEl = document.getElementById("rf-settings-name");
        if (nameEl) nameEl.textContent = email ? email.split("@")[0] : "User";
        authFrontendService.updateProfileUI();
    }
};
