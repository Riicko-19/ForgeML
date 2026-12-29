"""PostgreSQL implementation of `OperationStore`.

Claims use row locks and duplicates are settled by a unique index, never by an
application check that two requests could both pass.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from forgeml.features.operations.domain.models import (
    MAX_ATTEMPTS,
    Operation,
    OperationFailure,
    OperationState,
    OperationType,
)
from forgeml.shared.database import mappers
from forgeml.shared.database.repository_helpers import conflict, not_found
from forgeml.shared.database.tables import (
    OperationRow,
)

ABANDONED = "operation_abandoned"


class SqlAlchemyOperationStore:
    """Durable operations, claimed with row locking (ADR-010, ADR-016)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def begin(
        self,
        idempotency_key: str,
        type: OperationType,
        target_id: str,
        request_fingerprint: str,
        correlation_id: UUID,
    ) -> Operation:
        existing = self._by_key(idempotency_key, type, target_id)
        if existing is not None:
            return self._reuse(existing, request_fingerprint)

        row = OperationRow(
            id=uuid4(),
            idempotency_key=idempotency_key,
            type=type.value,
            target_id=target_id,
            request_fingerprint=request_fingerprint,
            state=OperationState.PENDING.value,
            correlation_id=correlation_id,
            attempts=0,
        )
        try:
            with self._session.begin_nested():
                self._session.add(row)
        except IntegrityError:
            # Two concurrent retries of the same request. The unique index
            # arbitrated; the loser must return the winner's operation, not a
            # second one, or the caller would perform the work twice.
            winner = self._by_key(idempotency_key, type, target_id)
            if winner is None:  # pragma: no cover - unreachable under the index
                raise
            return self._reuse(winner, request_fingerprint)
        return mappers.to_operation(row)

    def get(self, operation_id: UUID) -> Operation | None:
        row = self._session.get(OperationRow, operation_id)
        return mappers.to_operation(row) if row else None

    def claim_next(
        self, types: tuple[OperationType, ...] | None = None
    ) -> Operation | None:
        query = (
            select(OperationRow)
            .where(OperationRow.state == OperationState.PENDING.value)
            .order_by(OperationRow.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if types is not None:
            # `is not None`, not truthiness: an empty lane selection must select
            # nothing. Treating () as "no filter" would make a worker that asked
            # for no lanes claim every lane.
            query = query.where(OperationRow.type.in_([item.value for item in types]))

        row = self._session.execute(query).scalar_one_or_none()
        if row is None:
            return None

        row.state = OperationState.RUNNING.value
        row.claimed_at = datetime.now(tz=UTC)
        row.attempts += 1
        self._session.flush()
        return mappers.to_operation(row)

    def claim(self, operation_id: UUID) -> Operation | None:
        row = self._session.execute(
            select(OperationRow)
            .where(
                OperationRow.id == operation_id,
                OperationRow.state == OperationState.PENDING.value,
            )
            .with_for_update(skip_locked=True)
        ).scalar_one_or_none()
        if row is None:
            return None

        row.state = OperationState.RUNNING.value
        row.claimed_at = datetime.now(tz=UTC)
        row.attempts += 1
        self._session.flush()
        return mappers.to_operation(row)

    def complete(self, operation_id: UUID, result: dict[str, Any]) -> Operation:
        row = self._running(operation_id)
        row.state = OperationState.SUCCEEDED.value
        row.result = result
        row.completed_at = datetime.now(tz=UTC)
        self._session.flush()
        return mappers.to_operation(row)

    def fail(self, operation_id: UUID, failure: OperationFailure) -> Operation:
        row = self._running(operation_id)
        row.state = OperationState.FAILED.value
        row.failure = {"code": failure.code, "message": failure.message}
        row.completed_at = datetime.now(tz=UTC)
        self._session.flush()
        return mappers.to_operation(row)

    def recover_orphaned(self) -> int:
        """Reclaim work abandoned by a dead worker (ADR-016).

        ADR-010 supervises exactly one worker, so every RUNNING row at startup
        belongs to the process that died. Without this, such a row stays RUNNING
        forever, `claim_next` never sees it again, and the client polls an
        operation that can never reach a terminal state.
        """

        rows = list(
            self._session.execute(
                select(OperationRow).where(
                    OperationRow.state == OperationState.RUNNING.value
                )
            ).scalars()
        )
        now = datetime.now(tz=UTC)
        for row in rows:
            if row.attempts >= MAX_ATTEMPTS:
                row.state = OperationState.FAILED.value
                row.failure = {
                    "code": ABANDONED,
                    "message": "the operation was abandoned after repeated failures",
                }
                row.completed_at = now
            else:
                row.state = OperationState.PENDING.value
                row.claimed_at = None
        self._session.flush()
        return len(rows)

    def _running(self, operation_id: UUID) -> OperationRow:
        row = self._session.get(OperationRow, operation_id)
        if row is None:
            raise not_found("operation")
        state = OperationState(row.state)
        if state is not OperationState.RUNNING:
            # Terminal operations are immutable (docs 04); a completed operation
            # cannot be completed again with a different answer.
            raise conflict(
                "invalid_state_transition",
                f"an operation in state {state.value} cannot be completed",
            )
        return row

    def _reuse(self, row: OperationRow, request_fingerprint: str) -> Operation:
        if row.request_fingerprint != request_fingerprint:
            raise conflict(
                "idempotency_conflict",
                "this idempotency key was already used for a different request",
            )
        return mappers.to_operation(row)

    def _by_key(
        self, idempotency_key: str, type: OperationType, target_id: str
    ) -> OperationRow | None:
        return self._session.execute(
            select(OperationRow).where(
                OperationRow.idempotency_key == idempotency_key,
                OperationRow.type == type.value,
                OperationRow.target_id == target_id,
            )
        ).scalar_one_or_none()
