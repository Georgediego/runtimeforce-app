"""Static checks for the 2.1 interface refresh (accessibility, onboarding, responsive CSS)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "app/templates/index.html").read_text(encoding="utf-8")
CSS = (ROOT / "app/static/css/redesign.css").read_text(encoding="utf-8")


def test_stylesheet_and_onboarding_module_are_loaded():
    assert "/static/css/redesign.css" in TEMPLATE
    assert "/static/js/components/onboarding_empty_state.js" in TEMPLATE
    assert (ROOT / "app/static/js/components/onboarding_empty_state.js").is_file()


def test_navigation_icons_are_keyboard_buttons_with_names():
    for panel in ("sessions", "explorer", "git", "projects"):
        match = re.search(r'<(\w+) [^>]*data-panel="%s"[^>]*>' % panel, TEMPLATE)
        assert match and match.group(1) == "button", panel
        assert "aria-label=" in match.group(0), panel
    assert re.search(r'<button [^>]*id="rf-menu-settings-btn"[^>]*aria-label="Settings"', TEMPLATE)


def test_no_text_smaller_than_eleven_pixels():
    assert "text-[9px]" not in TEMPLATE and "text-[10px]" not in TEMPLATE


def test_empty_chat_offers_first_run_steps():
    assert 'id="rf-chat-empty"' in TEMPLATE
    assert 'id="rf-onboarding-provider-btn"' in TEMPLATE
    assert TEMPLATE.count('class="rf-suggestion"') >= 3
    assert "Start Coding" not in TEMPLATE


def test_focus_contrast_and_narrow_layout_rules_exist():
    assert ":focus-visible" in CSS
    assert "--ide-text-muted: #8b9bb0" in CSS  # >= 5.4:1 on dark surfaces
    assert "@media (max-width: 760px)" in CSS
    assert "prefers-reduced-motion" in CSS


def test_settings_dialog_is_labelled():
    assert re.search(r'id="settings-modal"[^>]*role="dialog"[^>]*aria-modal="true"', TEMPLATE)
    assert 'aria-label="Close settings"' in TEMPLATE
