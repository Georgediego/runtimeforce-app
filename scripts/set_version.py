#!/usr/bin/env python3
"""Set the release version everywhere it is written down.

Run by semantic-release (`@semantic-release/exec` prepare step) as
`python3 scripts/set_version.py <version>`; can also be run by hand.
- app/config.py: AppConfig.VERSION (the app reads its version from here)
- debian/changelog: new top entry (no-op if it already has this version)
- CHANGELOG.md: "## [Unreleased]" becomes "## [<version>] - <date>"
- packaging/linux/README.md: the .deb file name in the install example
"""
from __future__ import annotations

import datetime as dt
import email.utils
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAINTAINER = "Georgediego <203426657+Georgediego@users.noreply.github.com>"
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def set_version(version: str, root: Path = ROOT, today: dt.date | None = None) -> list[str]:
    if not SEMVER.match(version):
        raise SystemExit(f"Not a semantic version: {version!r}")
    today = today or dt.date.today()
    changed = []

    config = root / "app" / "config.py"
    text = config.read_text(encoding="utf-8")
    new = re.sub(r'(VERSION: str = ")[^"]+(")', rf"\g<1>{version}\g<2>", text, count=1)
    if new != text:
        config.write_text(new, encoding="utf-8")
        changed.append("app/config.py")

    deb = root / "debian" / "changelog"
    text = deb.read_text(encoding="utf-8")
    if not text.startswith(f"runtimeforce ({version})"):
        stamp = email.utils.format_datetime(dt.datetime.combine(today, dt.time(12, 0), dt.timezone.utc))
        entry = (f"runtimeforce ({version}) unstable; urgency=medium\n\n"
                 f"  * Release {version}. See CHANGELOG.md.\n\n -- {MAINTAINER}  {stamp}\n\n")
        deb.write_text(entry + text, encoding="utf-8")
        changed.append("debian/changelog")

    changelog = root / "CHANGELOG.md"
    text = changelog.read_text(encoding="utf-8")
    if f"## [{version}]" not in text and "## [Unreleased]" in text:
        changelog.write_text(text.replace("## [Unreleased]", f"## [{version}] - {today.isoformat()}", 1),
                             encoding="utf-8")
        changed.append("CHANGELOG.md")

    readme = root / "packaging" / "linux" / "README.md"
    text = readme.read_text(encoding="utf-8")
    new = re.sub(r"runtimeforce_\d+\.\d+\.\d+_amd64\.deb", f"runtimeforce_{version}_amd64.deb", text)
    if new != text:
        readme.write_text(new, encoding="utf-8")
        changed.append("packaging/linux/README.md")
    return changed


def recorded_versions(root: Path = ROOT) -> dict[str, str]:
    config = re.search(r'VERSION: str = "([^"]+)"', (root / "app" / "config.py").read_text(encoding="utf-8")).group(1)
    deb = re.match(r"runtimeforce \(([^)]+)\)", (root / "debian" / "changelog").read_text(encoding="utf-8")).group(1)
    released = re.search(r"^## \[(\d+\.\d+\.\d+)\]", (root / "CHANGELOG.md").read_text(encoding="utf-8"), re.M).group(1)
    deb_example = re.search(r"runtimeforce_(\d+\.\d+\.\d+)_amd64\.deb",
                            (root / "packaging" / "linux" / "README.md").read_text(encoding="utf-8")).group(1)
    return {"app/config.py": config, "debian/changelog": deb, "CHANGELOG.md": released,
            "packaging/linux/README.md": deb_example}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: set_version.py <version>")
    print("updated:", ", ".join(set_version(sys.argv[1])) or "nothing")
