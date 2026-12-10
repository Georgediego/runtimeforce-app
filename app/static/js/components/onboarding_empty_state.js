/**
 * Empty chat state and first-run onboarding.
 *
 * Shows example tasks while the chat is empty, and a "connect a model" step
 * when no provider key, local runtime or selected model is configured.
 * On narrow windows the side panels start closed and behave as drawers.
 */
import { keysApi } from "../core/api_http_client.js";
import { settingsUIController } from "./settings_ui_controller.js";
import { eventBus } from "../core/event_bus.js";

const NARROW = window.matchMedia("(max-width: 760px)");

function syncEmptyState() {
    const history = document.getElementById("chat-history");
    const empty = document.getElementById("rf-chat-empty");
    if (!history || !empty) return;
    empty.hidden = history.childElementCount > 0;
}

async function refreshProviderStep() {
    const card = document.getElementById("rf-onboarding-provider");
    if (!card) return;
    let configured = false;
    try {
        const status = await keysApi.status();
        const providers = Object.keys((status && status.providers) || {});
        const models = await keysApi.getSelectedModels();
        const selected = Object.values((models && models.selected_models) || {})
            .reduce((total, list) => total + ((list && list.length) || 0), 0);
        configured = providers.length > 0 || selected > 0;
    } catch (error) {
        // Unknown state: do not nag; the setup assistant still covers it.
        configured = true;
    }
    card.classList.toggle("hidden", configured);
}

function useSuggestion(button) {
    const input = document.getElementById("prompt-input");
    if (!input) return;
    input.value = button.dataset.prompt || button.textContent.trim();
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
}

function setupDrawers() {
    const explorer = document.getElementById("file-explorer-col");
    const right = document.getElementById("right-sidebar-col");
    const closeDrawers = () => {
        if (!NARROW.matches) return;
        explorer?.classList.add("hidden");
        right?.classList.add("hidden");
    };
    const applyLayout = () => {
        if (NARROW.matches) {
            closeDrawers();
        } else {
            explorer?.classList.remove("hidden");
            right?.classList.remove("hidden");
        }
    };
    applyLayout();
    NARROW.addEventListener("change", applyLayout);
    document.getElementById("center-panel-col")?.addEventListener("pointerdown", (event) => {
        if (event.target.closest("#toggle-left-sidebar-btn, #toggle-right-sidebar-btn")) return;
        closeDrawers();
    });
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") closeDrawers();
    });
    // On narrow windows the session/file icons open the drawer they control.
    document.querySelectorAll(".left-tab-btn").forEach((button) => {
        button.addEventListener("click", () => {
            if (NARROW.matches) explorer?.classList.remove("hidden");
        });
    });
}

function init() {
    const history = document.getElementById("chat-history");
    if (history) {
        new MutationObserver(syncEmptyState).observe(history, { childList: true });
    }
    syncEmptyState();

    document.querySelectorAll(".rf-suggestion").forEach((button) => {
        button.addEventListener("click", () => useSuggestion(button));
    });
    document.getElementById("rf-onboarding-provider-btn")?.addEventListener("click", () => {
        settingsUIController.open("providers");
    });

    refreshProviderStep();
    eventBus.on("providers.updated", refreshProviderStep);
    document.getElementById("close-settings-btn")?.addEventListener("click", () => {
        setTimeout(refreshProviderStep, 300);
    });

    setupDrawers();
    if (window.lucide) window.lucide.createIcons();
}

if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
} else {
    init();
}
