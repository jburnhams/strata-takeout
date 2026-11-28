"""Transactions around slow work that is not the database's.

strata_python.db's engines end a session that sits idle inside a transaction for 2 minutes
(`idle_in_transaction_session_timeout`, strata-python PR #97), so a connection is never held by a job that is busy
elsewhere. A loader that reads its fingerprint first and then decrypts a backup, runs readpst or waits for the
embedding service must end that read transaction before the slow step: `release(session)` here. Only reads and the
idempotent account row have happened by then, so committing them changes nothing a rerun would not redo; the rows a
load replaces are still replaced in one transaction, opened by the next statement after the slow step.

The CLIs open their sessions without `session.begin()` (a commit inside that block is refused) and commit at the end."""

from sqlalchemy.orm import Session


def release(session: Session) -> None:
    """End the current transaction (if any) before slow work, returning the connection to the pool."""
    session.commit()
