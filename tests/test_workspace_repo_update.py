"""WorkspaceDBRepository.update_workspace / is_ssh_key_referenced against real SQLite."""
import sqlite3

from app.repository.workspace_db_repository import WorkspaceDBRepository


class DB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("""CREATE TABLE workspaces (id TEXT, name TEXT, type TEXT, host TEXT, port INTEGER,
            username TEXT, path TEXT, auth_type TEXT, password_enc TEXT, key_id TEXT, is_active INTEGER,
            user_id TEXT, project_id TEXT)""")
        self.conn.execute("INSERT INTO workspaces (id, name, user_id, key_id) VALUES ('w1', 'Old', 'u1', 'k1')")

    def get_connection(self):
        return self.conn


def _repo():
    repo = WorkspaceDBRepository.__new__(WorkspaceDBRepository)
    repo.db = DB()
    return repo


def test_update_whitelisted_columns_only():
    repo = _repo()
    assert repo.update_workspace("w1", "u1", name="New", port=2222, project_id="evil", is_active=1) is True
    row = dict(repo.db.conn.execute("SELECT * FROM workspaces WHERE id='w1'").fetchone())
    assert row["name"] == "New" and row["port"] == 2222 and row["project_id"] is None and row["is_active"] is None


def test_update_respects_owner():
    repo = _repo()
    assert repo.update_workspace("w1", "someone-else", name="X") is False


def test_key_reference_check():
    repo = _repo()
    assert repo.is_ssh_key_referenced("k1", "u1") is True
    assert repo.is_ssh_key_referenced("k2", "u1") is False
