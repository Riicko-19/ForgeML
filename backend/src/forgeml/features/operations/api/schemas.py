"""What clients receive when they poll an operation (docs 12)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from forgeml.features.operations.domain.models import Operation
from forgeml.shared.api.wire import WireModel


class OperationFailureResponse(WireModel):
    """A safe classified failure. Never a trace or a host path."""

    code: str
    message: str


class OperationResource(WireModel):
    """A durable operation as clients poll it (ADR-006)."""

    id: UUID
    type: Literal[
        "package_validate",
        "deployment_version_deploy",
        "deployment_version_stop",
        "deployment_version_activate",
        "deployment_reconcile",
    ]
    target: str
    state: Literal["pending", "running", "succeeded", "failed"]
    correlation_id: UUID
    result: dict[str, Any] | None = None
    failure: OperationFailureResponse | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None

    @classmethod
    def of(cls, operation: Operation) -> OperationResource:
        return cls(
            id=operation.id,
            type=operation.type.value,
            target=operation.target_id,
            state=operation.state.value,
            correlation_id=operation.correlation_id,
            result=operation.result,
            failure=(
                OperationFailureResponse(
                    code=operation.failure.code,
                    message=operation.failure.message,
                )
                if operation.failure is not None
                else None
            ),
            created_at=operation.created_at,
            updated_at=operation.updated_at,
            completed_at=operation.completed_at,
        )
