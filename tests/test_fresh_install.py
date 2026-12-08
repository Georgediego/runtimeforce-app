"""A brand-new data directory must bootstrap without errors (first run after install)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_app_imports_and_bootstraps_on_an_empty_home(tmp_path):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(ROOT),
    }
    result = subprocess.run(
        [sys.executable, "-c", "import app.main; print('bootstrap ok')"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-3000:]
    assert "bootstrap ok" in result.stdout
    assert (tmp_path / ".local" / "share" / "runtimeforce" / "runtime.db").exists()
