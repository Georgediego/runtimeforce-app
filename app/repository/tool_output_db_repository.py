"""
Repository for full tool outputs (lossless context, stage 1).

The table lives in the SQLCipher database (see db_connection.SCHEMA), so stored
outputs are encrypted at rest like the rest of the local history.
"""
import logging
from typing import Any, Dict, Optional

from app.repository.db_connection import DatabaseConnectionManager

logger = logging.getLogger("runtimeforce.repository.tool_output")

_COLUMNS = (
    "id", "user_id", "project_id", "session_id", "tool_call_id", "tool_name",
    "arguments", "content", "line_count", "char_count", "exit_code",
)


class ToolOutputDBRepository:
    def __init__(self, db_manager: DatabaseConnectionManager):
        self.db = db_manager

    def save(self, record: Dict[str, Any]) -> None:
        values = tuple(record.get(column) for column in _COLUMNS)
        placeholders = ", ".join("?" for _ in _COLUMNS)
        with self.db.transaction() as conn:
            conn.execute(
                f"INSERT INTO tool_outputs ({', '.join(_COLUMNS)}) VALUES ({placeholders})",
                values,
            )

    def get(self, output_id: str, user_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        conn = self.db.get_connection()
        row = conn.execute(
            f"SELECT {', '.join(_COLUMNS)}, created_at FROM tool_outputs "
            "WHERE id=? AND user_id=? AND session_id=?",
            (output_id, user_id, session_id),
        ).fetchone()
        return dict(row) if row else None

    def delete_session(self, session_id: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM tool_outputs WHERE session_id=?", (session_id,))
