"""
Repositories linked to a project: which GitHub repository is checked out in which workspace
folder (and as which user on an SSH host). A project may link any number of repositories to
any of its workspaces; everything here is scoped by user and project.
"""
import uuid
from typing import Any, Dict, List, Optional


class ProjectRepositoryDBRepository:
    def __init__(self, db_manager):
        self.db = db_manager

    def list_links(self, user_id: str, project_id: str) -> List[Dict[str, Any]]:
        if not project_id:
            return []
        cur = self.db.get_connection().cursor()
        cur.execute(
            "SELECT * FROM project_repositories WHERE user_id = ? AND project_id = ? ORDER BY created_at, rowid",
            (user_id, project_id),
        )
        return [dict(r) for r in cur.fetchall()]

    def get_link(self, link_id: str, user_id: str, project_id: str) -> Optional[Dict[str, Any]]:
        cur = self.db.get_connection().cursor()
        cur.execute(
            "SELECT * FROM project_repositories WHERE id = ? AND user_id = ? AND project_id = ?",
            (link_id, user_id, project_id),
        )
        row = cur.fetchone()
        return dict(row) if row else None

    def upsert_link(
        self, user_id: str, project_id: str, remote_url: str, workspace_id: str, path: str, run_as: Optional[str],
    ) -> str:
        conn = self.db.get_connection()
        cur = conn.cursor()
        cur.execute(
            "SELECT id FROM project_repositories WHERE user_id = ? AND project_id = ? AND workspace_id = ? AND path = ?",
            (user_id, project_id, workspace_id, path),
        )
        row = cur.fetchone()
        if row:
            link_id = row["id"] if hasattr(row, "keys") else row[0]
            conn.execute(
                "UPDATE project_repositories SET remote_url = ?, run_as = ? WHERE id = ?",
                (remote_url, run_as, link_id),
            )
        else:
            link_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO project_repositories (id, user_id, project_id, remote_url, workspace_id, path, run_as) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (link_id, user_id, project_id, remote_url, workspace_id, path, run_as),
            )
        conn.commit()
        return link_id

    def delete_link(self, link_id: str, user_id: str, project_id: str) -> bool:
        conn = self.db.get_connection()
        cur = conn.execute(
            "DELETE FROM project_repositories WHERE id = ? AND user_id = ? AND project_id = ?",
            (link_id, user_id, project_id),
        )
        conn.commit()
        return cur.rowcount > 0

    def delete_for_workspace(self, workspace_id: str, user_id: str) -> None:
        conn = self.db.get_connection()
        conn.execute(
            "DELETE FROM project_repositories WHERE workspace_id = ? AND user_id = ?",
            (workspace_id, user_id),
        )
        conn.commit()
