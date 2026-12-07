# RuntimeForce Linux DEB package

## Target

- Ubuntu 24.04 LTS, amd64.
- Python 3.12, matching the Ubuntu 24.04 system runtime.
- The package installs the application under `/usr/lib/runtimeforce` and its private Python environment under `/opt/venvs/runtimeforce`.
- RuntimeForce runs as the logged-in desktop user through a systemd user service. It is not started as root.
- The launcher opens a native GTK + WebKitGTK desktop shell after the local service becomes healthy. If the system WebKit runtime is unavailable, it falls back to the default browser.
- Desktop Control uses the existing XDG Desktop Portal permission flow on Wayland; the app-level approval prompt appears automatically when a task needs desktop access.
- The original application logo at `app/static/logo.png` is installed as the desktop icon.
- User databases, settings, API keys, projects, and workspaces are not stored inside package-owned directories.

## Build

The automated VPS builder creates the DEB inside an Ubuntu 24.04 Docker container. To build manually on Ubuntu 24.04:

```bash
sudo apt-get update
sudo apt-get install -y build-essential debhelper dh-virtualenv python3.12 python3.12-dev python3.12-venv python3-pip libffi-dev libssl-dev libsqlcipher-dev
dpkg-buildpackage -us -uc -b
```

The resulting `.deb` is created in the parent directory.

## Install and launch

```bash
sudo apt install ./runtimeforce_1.1.22_amd64.deb
```

Launch **RuntimeForce Operator** from the desktop application menu. The launcher starts the per-user service and opens the local UI inside a native GTK/WebKitGTK window. Authentication popups open in a separate native window.

Diagnostics:

```bash
systemctl --user status runtimeforce.service --no-pager
journalctl --user -u runtimeforce.service -n 80 --no-pager
```

## BitNet local inference

BitNet is installed and managed independently. Connect its OpenAI-compatible server in Settings → Providers → Local Models → Add Local Engine using provider name `bitnet` and the server base URL. RuntimeForce does not install compilers, build BitNet, or download model weights. See `docs/BITNET.md`.

## BitNet local inference

BitNet is installed and managed independently. See [docs/BITNET.md](../../docs/BITNET.md) for Ubuntu installation, systemd autostart, model compatibility and RuntimeForce connection instructions.

## Remove

```bash
sudo apt remove runtimeforce
```

Removing the package does not delete user-owned application data.
