"""HTTP prediction gateway: the real `PredictionGateway` (ADR-010).

Forwards a prediction to a runtime container's internal `/predict` endpoint over
HTTP. It uses the standard library rather than an HTTP client dependency, for the
same reason the runtime adapter shells out to the Docker CLI: the transport is
simple and adding a pinned runtime dependency is not worth it. The control plane
reaches the runtime on the internal Docker network (ADR-010); the endpoint is
never a client-supplied URL, so only the platform's own internal targets are
opened here.
"""

from __future__ import annotations

import json
import logging
from http.client import HTTPException, HTTPResponse
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from forgeml.features.predictions.interfaces.prediction_gateway import (
    PredictionUnavailable,
    PredictionUpstreamError,
)

_LOGGER = logging.getLogger("forgeml.predictions")
_DEFAULT_TIMEOUT_SECONDS = 30.0
_MAX_LOGGED_BYTES = 400


class HttpPredictionGateway:
    """POSTs a prediction to a runtime's internal endpoint over HTTP."""

    def __init__(self, timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout_seconds

    def predict(self, endpoint: str, payload: Any) -> Any:
        url = f"{endpoint.rstrip('/')}/predict"
        request = (
            Request(  # noqa: S310 - platform-internal endpoint, never client input
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                raw = _read_all(response)
        except HTTPError as error:  # the runtime answered with a non-2xx status
            _LOGGER.error(
                "The model returned an error: %s",
                _error_text(error),
                extra={"event": "prediction_failed"},
            )
            raise PredictionUpstreamError("the runtime returned an error") from error
        except TimeoutError as error:
            raise PredictionUpstreamError("the runtime timed out") from error
        except (URLError, OSError) as error:  # could not reach the runtime at all
            raise PredictionUnavailable("the runtime is unreachable") from error
        except HTTPException as error:  # it answered, but not in valid HTTP
            raise PredictionUpstreamError("the runtime reply was not HTTP") from error
        try:
            return json.loads(raw)
        except (ValueError, RecursionError) as error:
            raise PredictionUpstreamError(
                "the runtime response was unreadable"
            ) from error


def _read_all(response: HTTPResponse) -> bytes:
    """Read the whole body. The model has replied, so a break now is its failure."""

    try:
        return response.read()
    except (HTTPException, OSError) as error:
        raise PredictionUpstreamError("the runtime reply was cut off") from error


def _error_text(error: HTTPError) -> str:
    """The start of an error reply, for the log only."""

    try:
        return error.read(_MAX_LOGGED_BYTES).decode("utf-8", "replace")
    except (HTTPException, OSError):
        return "(its reply was cut off)"
