"""
Execution grounding: the agent may only report command output that a tool actually returned.

Two layers:
1. Shell guard (before execution): commands that need an interactive terminal or only change
   the state of a throw-away shell (`su - user`, `sudo -i`, bare `bash`, `exit`) are not executed.
   Each execute_command call runs in a fresh non-interactive shell, so such commands would
   "succeed" with no effect and invite claims like "now running as flhunterbot".
2. Answer verifier (before the final answer is shown): output the answer attributes to a
   command ("`whoami` -> `flhunterbot`", or a `$ cmd` transcript in a code block) must appear
   in the real stdout/stderr of that command. Otherwise the answer is sent back for correction.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

FRESH_SHELL_NOTE = (
    "Each execute_command call is a NEW non-interactive shell: cd/su/sudo -i/export do not persist. "
    "Run as another user with `su - USER -c 'CMD'` or `sudo -u USER -H bash -lc 'CMD'`; chain steps with &&."
)

KNOWN_COMMANDS = {
    "whoami", "id", "pwd", "hostname", "uname", "ls", "cat", "echo", "su", "sudo", "ufw", "ss",
    "netstat", "systemctl", "service", "ps", "df", "du", "free", "uptime", "date", "git", "python",
    "python3", "pip", "pip3", "apt", "apt-get", "dpkg", "docker", "curl", "wget", "grep", "find",
    "head", "tail", "stat", "getent", "groups", "useradd", "adduser", "usermod", "userdel", "passwd",
    "chmod", "chown", "mkdir", "rm", "mv", "cp", "touch", "journalctl", "which", "env", "printenv",
    "crontab", "ip", "ping", "node", "npm", "nginx", "lsb_release", "test", "wc", "sha256sum",
    "md5sum", "tree", "readlink", "realpath", "last", "w", "who", "sshd", "nproc", "lscpu", "lsblk",
}

_SUDO_VALUE_OPTIONS = {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "--user", "--group"}
_SEPARATORS = re.compile(r"\s*(?:&&|\|\||;)\s*")
_INLINE_CLAIM = re.compile(
    r"`(?P<cmd>[^`\n]{1,200})`\s*(?:->|→|=>|⇒|:|—|–|-|=)\s*`(?P<out>[^`\n]{1,300})`"
)
_FENCE = re.compile(r"```[^\n]*\n(?P<body>.*?)```", re.S)
_PROMPT_LINE = re.compile(r"^\s*(?:[\w.@:~/-]*[$#]|>)\s+(?P<cmd>\S.*)$")


# --------------------------------------------------------------------------- shell guard

def _segments(command: str) -> List[List[str]]:
    parts = []
    for raw in _SEPARATORS.split(command.strip()):
        raw = raw.strip()
        if not raw:
            continue
        try:
            parts.append(shlex.split(raw))
        except ValueError:
            parts.append(raw.split())
    return parts


def _interactive_reason(tokens: List[str]) -> Optional[str]:
    if not tokens:
        return None
    head = tokens[0]
    args = tokens[1:]
    if head == "sudo":
        flags, index = set(), 0
        while index < len(args) and args[index].startswith("-") and args[index] != "--":
            flag = args[index]
            index += 1
            if flag.startswith("--"):
                flags.add(flag.split("=", 1)[0])
                if flag in _SUDO_VALUE_OPTIONS:
                    index += 1
                continue
            # Short flags may be combined: -iu USER, -Hu USER, -uUSER.
            for position, char in enumerate(flag[1:], start=1):
                flags.add(f"-{char}")
                if f"-{char}" in _SUDO_VALUE_OPTIONS:
                    if position == len(flag) - 1:
                        index += 1  # value is the next token
                    break  # otherwise the rest of the token is the value
        if index < len(args) and args[index] == "--":
            index += 1
        command = args[index:]
        if not command and flags & {"-i", "-s", "--login", "--shell"}:
            return "`sudo -i`/`sudo -s` without a command opens an interactive shell"
        if command and command[0] in ("su", "bash", "sh", "zsh", "dash"):
            return _interactive_reason(command)
        return None
    if head == "su":
        if any(a in ("-c", "--command") or a.startswith("--command=") for a in args):
            return None
        target = next((a for a in args if not a.startswith("-")), "root")
        return f"`su` without -c opens an interactive shell for '{target}'"
    if head in ("bash", "sh", "zsh", "dash", "fish") and all(a in ("-l", "-i", "--login") for a in args):
        return f"`{head}` without a script or -c opens an interactive shell"
    if head in ("exit", "logout") and len(args) <= 1:
        return f"`{head}` only ends the throw-away shell of this call"
    if head == "ssh":
        positional = [a for a in args if not a.startswith("-")]
        if len(positional) <= 1:
            return "`ssh` without a remote command opens an interactive session"
    return None


def guard_shell_command(command: str) -> Optional[Dict[str, Any]]:
    """Return a tool result for a command that must not run, or None when it may run."""
    for tokens in _segments(command):
        reason = _interactive_reason(tokens)
        if reason:
            return {
                "success": False,
                "executed": False,
                "exit_code": 2,
                "stdout": "",
                "stderr": f"Not executed: {reason}. {FRESH_SHELL_NOTE}",
                "error_code": "INTERACTIVE_COMMAND_BLOCKED",
            }
    return None


def state_only_note(command: str) -> Optional[str]:
    """Note for commands whose only effect is on the throw-away shell (cd/export/source)."""
    segments = _segments(command)
    if segments and all(t and t[0] in ("cd", "export", "source", ".", "unset", "alias") for t in segments):
        return "This command only changed the throw-away shell of this call; the change is already gone. " + FRESH_SHELL_NOTE
    return None


# --------------------------------------------------------------------------- answer verifier

@dataclass
class CommandRecord:
    command: str
    stdout: str = ""
    stderr: str = ""
    exit_code: Optional[int] = None
    workspace: str = ""

    @property
    def output(self) -> str:
        return f"{self.stdout}\n{self.stderr}"


@dataclass
class ClaimViolation:
    command: str
    claimed_output: str
    kind: str  # "contradicted" | "not_executed"
    actual: List[CommandRecord] = field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _looks_like_command(cmd: str) -> bool:
    tokens = cmd.strip().split()
    if not tokens:
        return False
    head = tokens[0].lstrip("$# ")
    return head in KNOWN_COMMANDS


def _matching_records(cmd: str, records: Iterable[CommandRecord]) -> List[CommandRecord]:
    needle = _norm(cmd).lstrip("$# ")
    return [r for r in records if needle and needle in _norm(r.command)]


def extract_output_claims(text: str) -> List[tuple]:
    """(command, claimed_output) pairs the answer presents as real output."""
    claims = []
    for match in _INLINE_CLAIM.finditer(text or ""):
        cmd, out = match.group("cmd").strip(), match.group("out").strip()
        if _looks_like_command(cmd) and out and not _looks_like_command(out):
            claims.append((cmd.lstrip("$# ").strip(), out))
    for fence in _FENCE.finditer(text or ""):
        current_cmd, output_lines = None, []
        for line in fence.group("body").splitlines() + ["$ __end__"]:
            prompt = _PROMPT_LINE.match(line)
            if prompt:
                if current_cmd and _looks_like_command(current_cmd):
                    for out_line in output_lines:
                        if out_line.strip():
                            claims.append((current_cmd, out_line.strip()))
                current_cmd, output_lines = prompt.group("cmd").strip(), []
            elif current_cmd is not None:
                output_lines.append(line)
    return claims


def verify_answer(
    text: str, records: List[CommandRecord], other_tool_outputs: Iterable[str] = ()
) -> List[ClaimViolation]:
    """Claims in the answer that no real tool output supports."""
    pool = _norm("\n".join(other_tool_outputs))
    violations: List[ClaimViolation] = []
    seen = set()
    for cmd, claimed in extract_output_claims(text):
        key = (_norm(cmd), _norm(claimed))
        if key in seen:
            continue
        seen.add(key)
        claimed_norm = _norm(claimed)
        matches = _matching_records(cmd, records)
        if matches:
            if any(claimed_norm in _norm(r.output) for r in matches):
                continue
            violations.append(ClaimViolation(cmd, claimed, "contradicted", matches))
        elif claimed_norm not in pool:
            violations.append(ClaimViolation(cmd, claimed, "not_executed"))
    return violations


def _record_line(record: CommandRecord, limit: int = 300) -> str:
    out = (record.stdout or "").strip() or "(empty)"
    err = (record.stderr or "").strip()
    where = f" [{record.workspace}]" if record.workspace else ""
    line = f"$ {record.command}{where} -> exit_code={record.exit_code}, stdout={out[:limit]!r}"
    return line + (f", stderr={err[:limit]!r}" if err else "")


def correction_message(violations: List[ClaimViolation], records: List[CommandRecord]) -> str:
    lines = [
        "GROUNDING CHECK FAILED. Your answer reports command output that the tools did not return:",
    ]
    for v in violations:
        if v.kind == "contradicted":
            actual = "; ".join((r.stdout or r.stderr or "(empty)").strip()[:200] for r in v.actual)
            lines.append(f"- `{v.command}`: you wrote `{v.claimed_output}`, the real output was: {actual}")
        else:
            lines.append(f"- `{v.command}`: you wrote `{v.claimed_output}`, but this command was not executed in this task.")
    if records:
        lines.append("Commands actually executed in this task (verified by RuntimeForce):")
        lines.extend(_record_line(r) for r in records[-12:])
    lines.append(
        "Rewrite the answer using ONLY these real results. If something was not verified, say so, "
        "or run the command now. " + FRESH_SHELL_NOTE
    )
    return "\n".join(lines)


def warning_text(violations: List[ClaimViolation]) -> str:
    lines = ["\n\n⚠️ RuntimeForce: часть вывода в ответе не подтверждена реальным выполнением:"]
    for v in violations:
        if v.kind == "contradicted":
            actual = "; ".join((r.stdout or r.stderr or "(пусто)").strip()[:200] for r in v.actual)
            lines.append(f"- `{v.command}` → в ответе `{v.claimed_output}`, фактически: `{actual}`")
        else:
            lines.append(f"- `{v.command}` → `{v.claimed_output}`: команда в этой задаче не выполнялась")
    return "\n".join(lines)


def record_from_result(command: str, result: Dict[str, Any]) -> CommandRecord:
    exit_code = result.get("exit_code")
    try:
        exit_code = int(exit_code) if exit_code is not None else None
    except (TypeError, ValueError):
        exit_code = None
    return CommandRecord(
        command=str(command or ""),
        stdout=str(result.get("stdout") or ""),
        stderr=str(result.get("stderr") or result.get("error") or ""),
        exit_code=exit_code,
        workspace=str(result.get("workspace") or ""),
    )
