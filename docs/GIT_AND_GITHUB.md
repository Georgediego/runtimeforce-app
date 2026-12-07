# Git & GitHub — Project Workflows

Git and GitHub are existing RuntimeForce capabilities. They should be reusable Operator tools so a larger task can combine repository inspection, code changes, tests, commits, branches, and remote operations when authorized.

## Project-scoped configuration
Each project stores its GitHub repository remote URL, branch preferences, workflow mode, versioning scheme, prerelease tag, and current project version. The Git working directory is resolved from that project's Workspace / SSH configuration.

## Configure a repository
1. Open Projects and the target project's settings.
2. Select the Git tab.
3. Connect GitHub if repository discovery requires authorization.
4. Select the repository and review remote/branch settings.
5. Save the project settings.

## Git operations
Git status, initialization, diff, commit, log, branch listing, push, and pull run against the workspace resolved for the selected project through the Git UI/API, which validates project ownership. The agent loop currently exposes `git_status`, `git_diff`, `git_log`, and `git_commit` (commit requires approval); push, pull, and branch operations are available to the agent only as shell commands through command approval. The Operator must use the same project-scoped services and ownership checks when Git capabilities are exposed as tools; it must not silently use another project's workspace or credentials.

## GitHub authorization and SSH
GitHub authorization permits repository discovery and operations allowed by the connected account. For SSH workspaces, the remote host must have an SSH key authorized for the repository. HTTPS GitHub remotes may be converted to SSH for SSH workspaces by the existing integration.

## Product direction
Git/GitHub is one capability family in the universal Operator, not a separate product boundary. A user may request a task combining repository work with browser research, local file operations, terminal commands, or other tools. Check actual adapter availability and authorization at execution time.
