"""
JSON Schema Manifest declarations for all agent tools.
"""
AGENT_TOOLS_MANIFEST = [
    {
        "type": "function",
        "function": {
            "name": "github_git",
            "description": "Run git clone/fetch/pull/push/ls-remote against GitHub with the GitHub account connected in RuntimeForce (private repositories work; never ask the user for a token). Works in local and SSH workspaces; run_as runs it as another user on that host.",
            "parameters": {
                "type": "object",
                "properties": {
                    "args": {"type": "string", "description": "Git arguments, e.g. 'clone https://github.com/OWNER/REPO.git DIR'"},
                    "cwd": {"type": "string", "description": "Directory to run in (absolute, or relative to the run_as user's home)."},
                    "run_as": {"type": "string", "description": "Optional user on the host, e.g. flhunterbot."},
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                },
                "required": ["args"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_command",
            "description": "Run a shell command in a workspace. Each call is a fresh non-interactive shell: cd/su/export do not persist (use su - USER -c 'CMD'). Returns exit_code, stdout, stderr.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "command": {"type": "string"},
                    "cwd": {"type": "string"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_workspace_file",
            "description": "Read full file content from workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "filepath": {"type": "string"},
                },
                "required": ["filepath"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_workspace_file",
            "description": "Write/overwrite content to file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "filepath": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["filepath", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scan_workspace",
            "description": "Scan files under the workspace or a specific allowed directory. Set path to the project folder when workspace root is system-wide.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "description": "Optional directory path to scan, relative to or within the connected workspace root."},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_grep",
            "description": "Search text under the workspace or a specific allowed directory. Set path to the project folder when workspace root is system-wide.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "query": {"type": "string"},
                    "file_pattern": {"type": "string"},
                    "path": {"type": "string", "description": "Optional directory path to search, relative to or within the connected workspace root."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apply_code_patch",
            "description": "Modify file using SEARCH/REPLACE blocks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "filepath": {"type": "string"},
                    "patch_content": {"type": "string"},
                },
                "required": ["filepath", "patch_content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_status",
            "description": "Get git status of workspace.",
            "parameters": {"type": "object", "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_diff",
            "description": "Get git diff of changes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "path": {"type": "string"},
                    "staged": {"type": "boolean"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_commit",
            "description": "Stage and commit changes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "message": {"type": "string"},
                    "paths": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["message"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_log",
            "description": "Get commit history.",
            "parameters": {
                "type": "object",
                "properties": {
                    "workspace": {"type": "string", "description": "Workspace name or id; default primary."},
                    "n": {"type": "integer"},
                },
                "required": [],
            },
        },
    },

    {
        "type": "function",
        "function": {
            "name": "desktop_control_status",
            "description": "Check whether local Desktop Control is available and armed for the current user. If disarmed, call the required desktop action; RuntimeForce will automatically request user approval.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_screenshot",
            "description": "Capture the local desktop and attach it to the model's vision context. If Desktop Control is disarmed, this tool automatically pauses for explicit user approval.",
            "parameters": {"type": "object", "properties": {
                "monitor": {"type": "integer", "description": "Monitor index; 1 is the primary display."}
            }, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_click",
            "description": "Click a screen coordinate on the local desktop. Use a recent screenshot to determine coordinates.",
            "parameters": {"type": "object", "properties": {
                "x": {"type": "integer"}, "y": {"type": "integer"},
                "clicks": {"type": "integer", "minimum": 1, "maximum": 3},
                "button": {"type": "string", "enum": ["left", "right", "middle"]}
            }, "required": ["x", "y"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_move",
            "description": "Move the local mouse pointer to screen coordinates.",
            "parameters": {"type": "object", "properties": {
                "x": {"type": "integer"}, "y": {"type": "integer"},
                "duration": {"type": "number"}
            }, "required": ["x", "y"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_type",
            "description": "Type text into the currently focused local application.",
            "parameters": {"type": "object", "properties": {
                "text": {"type": "string"}, "interval": {"type": "number"}
            }, "required": ["text"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_keypress",
            "description": "Press one key or a keyboard shortcut, for example ['ctrl', 'l'] or ['enter'].",
            "parameters": {"type": "object", "properties": {
                "keys": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4}
            }, "required": ["keys"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_scroll",
            "description": "Scroll the local desktop. Positive amount scrolls up, negative down.",
            "parameters": {"type": "object", "properties": {
                "amount": {"type": "integer"}, "x": {"type": "integer"}, "y": {"type": "integer"}
            }, "required": ["amount"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_windows",
            "description": "List visible local application windows when supported by the operating system.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_launch",
            "description": "Launch a local application by executable or application name. Never use this to execute shell commands.",
            "parameters": {"type": "object", "properties": {
                "application": {"type": "string"}, "args": {"type": "array", "items": {"type": "string"}}
            }, "required": ["application"]},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_record_start",
            "description": "Start recording the local primary display to MP4. Uses GStreamer on Linux Wayland and FFmpeg on other supported desktop backends.",
            "parameters": {"type": "object", "properties": {
                "output": {"type": "string"}
            }, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_record_stop",
            "description": "Stop the active local desktop recording.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "desktop_record_status",
            "description": "Check whether local desktop recording is active.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_launch",
            "description": "Launch an isolated headless Chromium browser session. Optionally open a URL.",
            "parameters": {"type": "object", "properties": {
                    "url": {"type": "string"},
                }, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_navigate",
            "description": "Navigate the current browser page to an HTTP or HTTPS URL.",
            "parameters": {"type": "object", "properties": {
                    "url": {"type": "string"},
                }, "required": ["url"]}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_screenshot",
            "description": "Capture the current browser viewport. The image is attached to the model's vision context.",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_inspect",
            "description": "Inspect page title, text, headings, buttons, links, inputs and viewport dimensions.",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_click",
            "description": "Click the first element matching a CSS selector.",
            "parameters": {"type": "object", "properties": {
                    "selector": {"type": "string"},
                }, "required": ["selector"]}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_fill",
            "description": "Fill an input or textarea selected by CSS selector.",
            "parameters": {"type": "object", "properties": {
                    "selector": {"type": "string"},
                    "value": {"type": "string"},
                }, "required": ["selector","value"]}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_type",
            "description": "Type text into the first element matching a CSS selector.",
            "parameters": {"type": "object", "properties": {
                    "selector": {"type": "string"},
                    "text": {"type": "string"},
                }, "required": ["selector","text"]}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_press",
            "description": "Press a keyboard key on the selected element.",
            "parameters": {"type": "object", "properties": {
                    "selector": {"type": "string"},
                    "key": {"type": "string"},
                }, "required": ["selector","key"]}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_scroll",
            "description": "Scroll the page vertically. Amount is clamped to +/-3000 pixels.",
            "parameters": {"type": "object", "properties": {
                    "amount": {"type": "integer"},
                }, "required": []}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "browser_close",
            "description": "Close the current user's isolated browser session.",
            "parameters": {"type": "object", "properties": {}, "required": []}
        }
    }
]
