"""FIFO membership renewals whose database changes commit with their receipt."""

import sqlite3


JOB_FIELDS = """
    id, subscription_id, request_id, duration_days, created_at, finished_at,
    CASE WHEN finished_at IS NULL THEN 'pending' ELSE 'applied' END AS status
"""


def claim_next(connection: sqlite3.Connection, now: str) -> sqlite3.Row | None:
    """Claim the oldest waiting job inside the caller's write transaction."""
    candidate = connection.execute(
        """
        SELECT id FROM renewal_jobs
        WHERE finished_at IS NULL AND claimed_at IS NULL
        ORDER BY id LIMIT 1
        """
    ).fetchone()
    if candidate is None:
        return None
    return connection.execute(
        """
        UPDATE renewal_jobs SET claimed_at = ?
        WHERE id = ? AND finished_at IS NULL AND claimed_at IS NULL
        RETURNING id, subscription_id, duration_days
        """,
        (now, candidate["id"]),
    ).fetchone()


def finish(connection: sqlite3.Connection, job_id: int, claim: str) -> None:
    """Persist the queue receipt with the corresponding subscription update."""
    cursor = connection.execute(
        """
        UPDATE renewal_jobs SET finished_at = ?
        WHERE id = ? AND claimed_at = ? AND finished_at IS NULL
        """,
        (claim, job_id, claim),
    )
    if cursor.rowcount != 1:
        raise RuntimeError("The renewal job has no active claim.")
