"""Project activity and directed notifications share the task transaction."""
from uuid import UUID

from worklore.db import Tx


def record(tx: Tx, task_id: UUID, event: str, actor_id: UUID, reason: str | None = None,
           *, recipient_id: UUID | None = None) -> None:
    tx.execute(
        """INSERT INTO task_events (task_id,org_id,version,event,actor_id,reason,recipient_id)
           SELECT id,org_id,version,%s,%s,%s,%s FROM tasks WHERE id=%s AND kind <> 'personal'""",
        (event, actor_id, reason, recipient_id, task_id),
    )
