"""Reading durable operations (ADR-006: clients poll an operation resource)."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from forgeml.core.errors import AppError, ErrorCategory
from forgeml.features.identity.domain.models import Permission, Principal
from forgeml.features.identity.use_cases.authorization import authorize
from forgeml.features.operations.domain.models import Operation
from forgeml.shared.interfaces.unit_of_work import UnitOfWork

UnitOfWorkFactory = Callable[[], UnitOfWork]


class OperationService:
    """Reads operations for polling clients."""

    def __init__(self, unit_of_work: UnitOfWorkFactory) -> None:
        self._unit_of_work = unit_of_work

    def get(self, operation_id: UUID, principal: Principal) -> Operation:
        authorize(principal, Permission.READ)
        with self._unit_of_work() as uow:
            operation = uow.operations.get(operation_id)
        if operation is None:
            raise AppError(
                category=ErrorCategory.NOT_FOUND,
                code="operation_not_found",
                message="the referenced operation does not exist",
            )
        return operation
