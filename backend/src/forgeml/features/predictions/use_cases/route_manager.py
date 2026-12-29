"""Platform prediction routing (docs 04/12; ADR-005/ADR-010).

The route manager is the only thing between a client and a model: the client
speaks to ForgeML, never to a runtime container. It resolves a deployment's one
active version through the deployment service, confirms the runtime is healthy
through the runtime manager, forwards the request through the prediction gateway,
and maps every failure to a platform error that leaks no runtime topology.

It is provider-independent by construction: it depends on the `RuntimeManager`
and `PredictionGateway` ports and the deployment service, never on Docker.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing.exceptions import Unresolvable
from referencing.jsonschema import EMPTY_REGISTRY

from forgeml.core.errors import AppError, ErrorCategory
from forgeml.features.deployments.interfaces.runtime_manager import (
    RuntimeManager,
    RuntimeStatus,
    RuntimeUnavailable,
)
from forgeml.features.deployments.use_cases.queries import DeploymentQueryService
from forgeml.features.identity.domain.models import Permission, Principal
from forgeml.features.identity.use_cases.authorization import authorize
from forgeml.features.predictions.interfaces.prediction_gateway import (
    PredictionGateway,
    PredictionUnavailable,
    PredictionUpstreamError,
)

_LOGGER = logging.getLogger("forgeml.predictions")


class RouteManager:
    """Resolves the active version and proxies a prediction to its runtime."""

    def __init__(
        self,
        deployments: DeploymentQueryService,
        runtime: RuntimeManager,
        gateway: PredictionGateway,
        health_cache_seconds: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._deployments = deployments
        self._runtime = runtime
        self._gateway = gateway
        self._health_cache_seconds = health_cache_seconds
        self._clock = clock
        self._healthy: dict[str, tuple[float, RuntimeStatus]] = {}

    def predict(
        self, name: str, payload: Any, correlation_id: UUID, principal: Principal
    ) -> Any:
        """Forward one prediction to the deployment's active version."""

        authorize(principal, Permission.PREDICT)

        target = self._deployments.resolve_active_target(name)
        if target is None:
            raise _unavailable()

        # Python reads `NaN` and `1e999` as numbers, and so would the schema check.
        try:
            message = (
                "numbers must be finite"
                if _has_non_finite(payload)
                else _schema_error(payload, target.input_schema)
            )
        except Unresolvable as error:
            # Upload rejects such a schema now, but one may already be stored.
            _LOGGER.exception(
                "The model's input schema is unusable",
                extra={"event": "prediction_schema_invalid"},
            )
            raise _runtime_failed() from error
        if message is not None:
            raise _input_invalid(message)

        # docs 12: a prediction only reaches a runtime that is actually healthy.
        try:
            status = self._status_of(target.container_id)
        except RuntimeUnavailable as error:
            raise _unavailable() from error
        if not (status.present and status.running and status.healthy):
            raise _unavailable()

        try:
            body = self._gateway.predict(status.endpoint or target.endpoint, payload)
        except PredictionUnavailable as error:
            # Whatever the cache believed is wrong; look again next time.
            self._healthy.pop(target.container_id, None)
            raise _unavailable() from error
        except PredictionUpstreamError as error:
            raise _runtime_failed() from error

        result = body.get("result") if isinstance(body, dict) else None
        problem = _output_problem(result, target.output_schema)
        if problem is not None:
            _LOGGER.error(
                "The model's output was rejected: %s",
                problem,
                extra={"event": "prediction_output_invalid"},
            )
            raise _runtime_failed()
        return result

    def _status_of(self, container_id: str) -> RuntimeStatus:
        """Inspect the runtime, reusing a recent healthy answer.

        Inspecting starts a `docker` process, which costs far more than a small
        model's own prediction. Only healthy answers are kept, and briefly: a
        runtime that dies meanwhile fails in the gateway with the same 503.
        """

        now = self._clock()
        cached = self._healthy.get(container_id)
        if cached is not None and now < cached[0]:
            return cached[1]
        status = self._runtime.inspect(container_id)
        fresh = {
            key: entry for key, entry in list(self._healthy.items()) if now < entry[0]
        }
        if status.present and status.running and status.healthy:
            fresh[container_id] = (now + self._health_cache_seconds, status)
        self._healthy = fresh
        return status


def _output_problem(result: Any, schema: Any) -> str | None:
    """Why a model's output is unusable, without repeating the output itself."""

    if result is None:
        return "predict() returned nothing"
    if _has_non_finite(result):
        return "it contains infinity or NaN"
    try:
        error = _first_error(result, schema)
    except Unresolvable:
        return "the output schema has a reference that cannot be followed"
    except RecursionError:
        return "it is nested too deeply to check"
    if error is None:
        return None
    return f"{error.json_path} breaks the output schema rule '{error.validator}'"


def _has_non_finite(value: Any) -> bool:
    """Whether infinity or NaN appears anywhere in a decoded JSON value.

    Neither exists in JSON. Left alone they reach the client as `null`, which
    looks like a successful prediction.
    """

    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, float) and not math.isfinite(item):
            return True
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False


def _schema_error(instance: Any, schema: Any) -> str | None:
    try:
        error = _first_error(instance, schema)
    except RecursionError:
        return "it is nested too deeply"
    return error.message if error is not None else None


def _first_error(instance: Any, schema: Any) -> ValidationError | None:
    # An explicit registry: the default one downloads whatever a schema names.
    validator = Draft202012Validator(schema, registry=EMPTY_REGISTRY)
    return next(iter(validator.iter_errors(instance)), None)


def _unavailable() -> AppError:
    return AppError(
        category=ErrorCategory.DEPENDENCY_UNAVAILABLE,
        code="deployment_unavailable",
        message="the deployment has no active healthy runtime to serve predictions",
    )


def _input_invalid(message: str) -> AppError:
    return AppError(
        category=ErrorCategory.VALIDATION,
        code="prediction_input_invalid",
        message=f"the prediction input does not match the model schema: {message}"[
            :512
        ],
    )


def _runtime_failed() -> AppError:
    # Opaque by design (docs 12): the model's own error stays in protected logs.
    return AppError(
        category=ErrorCategory.UPSTREAM_FAILURE,
        code="prediction_runtime_failed",
        message="the model runtime failed to produce a valid prediction",
    )
