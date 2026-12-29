"""PostgreSQL implementation of `AuditLog`."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from forgeml.features.audit.domain.models import AuditEvent
from forgeml.shared.database import mappers
from forgeml.shared.database.tables import (
    AuditEventRow,
)


class SqlAlchemyAuditLog:
    """Append-only audit trail enlisted in the caller's transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def record(self, event: AuditEvent) -> None:
        self._session.add(
            AuditEventRow(
                id=uuid4(),
                actor_type=event.actor_type.value,
                actor_id=event.actor_id,
                action=event.action,
                target_type=event.target_type,
                target_id=event.target_id,
                correlation_id=event.correlation_id,
                event_metadata=dict(event.metadata),
            )
        )

    def for_target(self, target_id: str, limit: int) -> Sequence[AuditEvent]:
        rows = self._session.execute(
            select(AuditEventRow)
            .where(AuditEventRow.target_id == target_id)
            .order_by(AuditEventRow.occurred_at.desc())
            .limit(limit)
        ).scalars()
        return [mappers.to_audit_event(row) for row in rows]

    def for_correlation(self, correlation_id: UUID) -> Sequence[AuditEvent]:
        rows = self._session.execute(
            select(AuditEventRow)
            .where(AuditEventRow.correlation_id == correlation_id)
            .order_by(AuditEventRow.occurred_at)
        ).scalars()
        return [mappers.to_audit_event(row) for row in rows]
