"""The version is written in several files; they must agree, and the release script must update all of them."""
import datetime as dt
import importlib.util
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("set_version", ROOT / "scripts" / "set_version.py")
set_version = importlib.util.module_from_spec(spec)
spec.loader.exec_module(set_version)


def test_recorded_versions_agree():
    versions = set_version.recorded_versions(ROOT)
    assert len(set(versions.values())) == 1, versions


def test_app_reports_the_config_version():
    from app.config import config
    from app.main import app
    assert app.version == config.VERSION


def _copy(tmp_path):
    for rel in ("app/config.py", "debian/changelog", "CHANGELOG.md", "packaging/linux/README.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tmp_path / rel)
    return tmp_path


def test_set_version_updates_every_file_once(tmp_path):
    root = _copy(tmp_path)
    changed = set_version.set_version("9.8.7", root, today=dt.date(2027, 1, 2))
    assert sorted(changed) == ["CHANGELOG.md", "app/config.py", "debian/changelog", "packaging/linux/README.md"]
    assert set(set_version.recorded_versions(root).values()) == {"9.8.7"}
    changelog = (root / "CHANGELOG.md").read_text()
    assert changelog.startswith("## [9.8.7] - 2027-01-02") and "[Unreleased]" not in changelog
    assert set_version.set_version("9.8.7", root) == []  # idempotent


def test_set_version_rejects_garbage(tmp_path):
    import pytest
    with pytest.raises(SystemExit):
        set_version.set_version("v2.1", _copy(tmp_path))
