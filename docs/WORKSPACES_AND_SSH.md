# Workspaces & SSH

Workspaces and SSH provide local and remote development access. They are part of RuntimeForce's broader computer-operation capabilities and should be composable by the Universal Personal AI Operator when the relevant adapter and authorization are available.

## Project-scoped workspace configuration
Workspace configuration belongs to a RuntimeForce project. A project can have its own local folder or SSH workspace. Workspace records are scoped by local user and project ID. The app must not silently reuse another project's workspace or credentials.

## Configure a local workspace
1. Open Projects, open the target project's settings, and select Workspace.
2. Add a local workspace and select its directory.
3. Test and activate it for that project.

## Configure an SSH workspace
1. Open the target project's Workspace settings and choose Add SSH Workspace.
2. Enter host, port, username, and authentication method.
3. Select the SSH key or credential for that host.
4. Test and activate the connection for that project.

## Operator composition
A user task may combine local and remote work—for example, inspect a local project, connect to an authorized host, update files, run commands, and verify service state. The Operator should compose these steps when the required tools exist. SSH/SFTP does not automatically provide remote desktop control; describe capabilities accurately.

## Project isolation
New projects start without inherited workspaces, SSH hosts, local paths, or project context. Existing migrations preserve prior paths and SSH references. Switching projects changes the context used by editor, file tree, terminal, agent tools, and Git operations. Never silently borrow another project's connection.

## Entitlements and troubleshooting
Project and SSH-host limits are determined by server-verified plan entitlements. If a connection fails, verify host, port, username, key, remote permissions, and selected project workspace.
