/**
 * Main Application Bootstrap Script.
 */
import { eventBus } from "./core/event_bus.js";
import { keysApi } from "./core/api_http_client.js?v=chat-timeout-2";
import { authFrontendService } from "./services/auth_frontend_service.js";
import { fileTreeUIController } from "./components/file_tree_ui_controller.js";
import { editorUIController } from "./components/editor_ui_controller.js";
import { workspaceUIController } from "./components/workspace_ui_controller.js";
import { providersUIController } from "./components/providers_ui_controller.js";
import { settingsUIController } from "./components/settings_ui_controller.js?v=updates-check-diagnostics-2";
import { chatUIController } from "./components/chat_ui_controller.js?v=chat-session-restore-1";
import { gitUIController } from "./components/git_ui_controller.js";
import { orchestratorUIController } from "./components/orchestrator_ui.js";
import { terminalUIController } from "./components/terminal.js";
import { browserUIController } from "./components/browser_ui_controller.js";
import { projectsUIController } from "./components/projects_ui_controller.js";
import { traceUIController } from "./components/trace_ui_controller.js";
import { setupWizardUIController } from "./components/setup_wizard_ui_controller.js";
import { updateNotificationService } from "./services/update_notification_service.js?v=updates-check-diagnostics-2";

document.addEventListener("DOMContentLoaded", async () => {
    console.log("🚀 Initializing RuntimeForce IDE...");

    const controllers = [
        { name: "editorUIController", instance: editorUIController },
        { name: "workspaceUIController", instance: workspaceUIController },
        { name: "providersUIController", instance: providersUIController },
        { name: "settingsUIController", instance: settingsUIController },
        { name: "chatUIController", instance: chatUIController },
        { name: "orchestratorUIController", instance: orchestratorUIController },
        { name: "terminalUIController", instance: terminalUIController },
        { name: "browserUIController", instance: browserUIController },
        { name: "gitUIController", instance: gitUIController },
        { name: "projectsUIController", instance: projectsUIController },
        { name: "traceUIController", instance: traceUIController },
        { name: "setupWizardUIController", instance: setupWizardUIController },
    ];

    controllers.forEach(({ name, instance }) => {
        try {
            if (instance && typeof instance.init === "function") {
                instance.init();
            }
        } catch (err) {
            console.error(`[Bootstrap] Failed to initialize ${name}:`, err);
        }
    });

    // Run legacy model migration in the background; it must never block IDE startup.
    void (async () => {
        try {
            const data = await keysApi.getSelectedModels();
            const serverSelected = data.selected_models || {};
            const legacyKeys = [];
            for (let i = 0; i < localStorage.length; i++) {
                const key = localStorage.key(i);
                if (key && key.startsWith("rf_selected_models_")) legacyKeys.push(key);
            }

            for (const key of legacyKeys) {
                const providerId = key.replace("rf_selected_models_", "").toLowerCase();
                const rawVal = localStorage.getItem(key);
                if (rawVal) {
                    const modelIds = JSON.parse(rawVal);
                    if (Array.isArray(modelIds) && modelIds.length > 0) {
                        if (!serverSelected[providerId] || serverSelected[providerId].length === 0) {
                            await keysApi.saveSelectedModels(providerId, modelIds);
                            console.log(`[Migration] Migrated selected models for provider '${providerId}' from localStorage to server.`);
                        }
                    }
                }
                localStorage.removeItem(key);
            }
        } catch (e) {
            console.warn("[Migration] Failed to migrate localStorage selected models:", e);
        }
    })();

    const explorerCol = document.getElementById("file-explorer-col");
    const rightSidebar = document.getElementById("right-sidebar-col");

    document.getElementById("toggle-left-sidebar-btn")?.addEventListener("click", () => {
        if (explorerCol) explorerCol.classList.toggle("hidden");
    });
    document.getElementById("toggle-right-sidebar-btn")?.addEventListener("click", () => {
        if (rightSidebar) rightSidebar.classList.toggle("hidden");
    });

    const themeBtn = document.getElementById("theme-toggle-btn");
    themeBtn?.addEventListener("click", () => {
        const html = document.documentElement;
        const currentTheme = html.classList.contains("dark") ? "dark" : "light";
        const newTheme = currentTheme === "dark" ? "light" : "dark";
        html.classList.remove("dark", "light");
        html.classList.add(newTheme);
        localStorage.setItem("ide:theme", newTheme);
        const themeIcon = document.getElementById("theme-icon");
        if (themeIcon) {
            themeIcon.setAttribute("data-lucide", newTheme === "dark" ? "moon" : "sun");
            if (window.lucide) window.lucide.createIcons({ root: themeBtn });
        }
    });

    document.querySelectorAll(".left-tab-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
            const panel = btn.dataset.panel;
            if (explorerCol && explorerCol.classList.contains("hidden")) explorerCol.classList.remove("hidden");
            document.querySelectorAll(".left-panel-content").forEach((p) => p.classList.add("hidden"));
            document.getElementById(`left-panel-${panel}`)?.classList.remove("hidden");
            document.querySelectorAll(".left-tab-btn").forEach((b) => b.classList.remove("active"));
            btn.classList.add("active");
            if (panel === "git") gitUIController.loadGitStatus();
            if (panel === "sessions") chatUIController.loadSessionsList();
            if (panel === "explorer") fileTreeUIController.loadTree();
            if (panel === "projects") projectsUIController.loadProjectsList();
        });
    });

    document.getElementById("refresh-tree-btn")?.addEventListener("click", () => fileTreeUIController.loadTree(true));

    const syncRightTabs = (preferredPanel = null) => {
        const visiblePanel = preferredPanel || Array.from(document.querySelectorAll(".right-panel-content"))
            .find((panel) => !panel.classList.contains("hidden"))?.id?.replace("right-panel-", "") || "chat";
        document.querySelectorAll(".right-panel-content").forEach((panel) => panel.classList.toggle("hidden", panel.id !== `right-panel-${visiblePanel}`));
        document.querySelectorAll(".right-tab-btn").forEach((button) => {
            const active = button.dataset.panel === visiblePanel;
            button.classList.toggle("border-[var(--ide-accent)]", active);
            button.classList.toggle("text-[var(--ide-text-primary)]", active);
            button.classList.toggle("border-transparent", !active);
            button.classList.toggle("text-[var(--ide-text-muted)]", !active);
            button.setAttribute("aria-selected", active ? "true" : "false");
        });
    };
    document.querySelectorAll(".right-tab-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
            syncRightTabs(btn.dataset.panel);
            if (btn.dataset.panel === "editor") window.dispatchEvent(new Event("runtimeforce:editor-visible"));
        });
    });
    syncRightTabs();

    const openProfileBtn = document.getElementById("open-profile-btn");
    const userMenu = document.getElementById("rf-user-menu");
    openProfileBtn?.addEventListener("click", (e) => {
        e.stopPropagation();
        if (!userMenu) return;
        const isHidden = userMenu.classList.contains("hidden") || userMenu.style.opacity === "0";
        if (isHidden) {
            userMenu.classList.remove("hidden");
            userMenu.style.opacity = "1";
            userMenu.style.transform = "translateY(0)";
            userMenu.style.pointerEvents = "auto";
        } else {
            userMenu.classList.add("hidden");
            userMenu.style.opacity = "0";
            userMenu.style.transform = "translateY(10px)";
            userMenu.style.pointerEvents = "none";
        }
    });
    document.addEventListener("click", (e) => {
        if (userMenu && !userMenu.contains(e.target) && !openProfileBtn?.contains(e.target)) {
            userMenu.classList.add("hidden");
            userMenu.style.opacity = "0";
            userMenu.style.transform = "translateY(10px)";
            userMenu.style.pointerEvents = "none";
        }
    });

    document.getElementById("open-settings-btn")?.addEventListener("click", () => settingsUIController.open("general"));
    document.getElementById("rf-menu-settings-btn")?.addEventListener("click", () => settingsUIController.open("general"));
    document.getElementById("rf-menu-logout-btn")?.addEventListener("click", () => authFrontendService.logout());

    eventBus.on("file:open", ({ path, name, workspaceId }) => {
        editorUIController.openFile(path, name, workspaceId);
        document.querySelector('.right-tab-btn[data-panel="editor"]')?.click();
    });
    eventBus.on("settings:open", (tab) => settingsUIController.open(tab || "general"));
    
    eventBus.on("auth:success", async () => {
        await projectsUIController.initActiveProject();
        settingsUIController.updateProfileInfo();
        authFrontendService.updateProfileUI();
        setupWizardUIController.checkAndPrompt();
    });

    eventBus.on("auth:required", () => authFrontendService.showAuth());
    eventBus.on("workspace:changed", () => {
        fileTreeUIController.loadTree(true);
        workspaceUIController.loadActiveWorkspace();
        gitUIController.loadGitStatus();
    });

    document.getElementById("rf-auth-google-btn")?.addEventListener("click", () => authFrontendService.oauth("google"));
    document.getElementById("rf-auth-github-btn")?.addEventListener("click", () => authFrontendService.oauth("github"));

    // Start update checks alongside authentication so a slow or failed auth request
    // cannot prevent the IDE from detecting available stable releases.
    const authInitPromise = authFrontendService.init();
    updateNotificationService.init();
    await authInitPromise;

    if (window.lucide) window.lucide.createIcons();
});
