"""Design system guards: offline assets, tokens, and the type scale."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/templates/index.html").read_text(encoding="utf-8")
MARKUP = [INDEX] + [p.read_text(encoding="utf-8") for p in (ROOT / "app/static/js").rglob("*.js")]


def test_ui_loads_no_remote_assets():
    remote = re.findall(r'(?:src|href)="(https?://[^"]+)"', INDEX)
    allowed = ("https://runtimeforce.dev",)
    assert [url for url in remote if not url.startswith(allowed)] == []
    assert "require.config({ paths: { 'vs': '/static/vendor/monaco/vs' }" in INDEX


def test_local_assets_exist():
    for rel in ("css/tailwind.css", "css/tokens.css", "css/rf-ui.css", "vendor/lucide.min.js",
                "vendor/marked.min.js", "vendor/xterm/xterm.js", "vendor/monaco/vs/loader.js",
                "fonts/ibm-plex-sans-latin-400.woff2", "fonts/ibm-plex-sans-cyrillic-600.woff2"):
        assert (ROOT / "app/static" / rel).is_file(), rel


def test_tokens_load_after_legacy_styles_and_define_both_themes():
    order = [INDEX.index(name) for name in ("css/main.css", "css/redesign.css", "css/tokens.css", "css/rf-ui.css")]
    assert order == sorted(order)
    tokens = (ROOT / "app/static/css/tokens.css").read_text(encoding="utf-8")
    assert tokens == (ROOT / "design/tokens.css").read_text(encoding="utf-8")
    for role in ("--color-canvas", "--color-text", "--color-accent", "--color-danger", "--color-focus"):
        assert tokens.count(role + ":") >= 2, role  # dark and light


def test_no_text_below_eleven_pixels():
    for text in MARKUP:
        assert not re.search(r"text-\[(?:[0-9]|10)px\]", text)
    for css in ("main.css", "agent-graph.css", "redesign.css", "rf-ui.css"):
        sizes = [float(v) for v in re.findall(r"font-size:\s*([0-9.]+)px", (ROOT / "app/static/css" / css).read_text())]
        assert all(size >= 11 for size in sizes), css


def test_components_use_tokens_not_raw_colours():
    ui = (ROOT / "app/static/css/rf-ui.css").read_text(encoding="utf-8")
    assert re.findall(r"#[0-9a-fA-F]{3,6}\b", ui) == ["#ffffff"]  # text on danger in light theme
