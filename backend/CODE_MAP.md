# Code map

All the code is in `src/forgeml/`. There is one folder per feature.

| Folder | What it does |
| --- | --- |
| `features/packages/` | Accepts a `.forge` file, checks it, and works out how to build it |
| `features/deployments/` | Builds the image, runs the container, activates, rolls back, stops |
| `features/predictions/` | Sends a request to the active version and returns the answer |
| `features/identity/` | API keys, roles and permission checks |
| `features/operations/` | Records each long action, so a repeated request is not run twice |
| `features/audit/` | The append-only log of who did what |
| `shared/` | Code every feature uses: error responses, request limits, database tables |
| `core/` | Settings, logging, errors, and `composition.py`, which connects everything |
| `identity/` | The command behind `make key` |

## Inside a feature

| Folder | What it holds | Example |
| --- | --- | --- |
| `api/` | The URLs, and the JSON sent and received | `packages/api/routes.py` |
| `use_cases/` | The steps of each action, in order | `deployments/use_cases/activation.py` |
| `domain/` | Plain data and rules; no database, web or Docker | `deployments/domain/rules.py` |
| `interfaces/` | What the use cases need, without saying how it is done | `deployments/interfaces/runtime_manager.py` |
| `adapters/` | The real implementation of each interface | `deployments/adapters/docker_runtime.py` |

A feature only has the folders it needs. The use cases never import an adapter;
`tests/architecture/` fails if one does.

## Interface to implementation

| Interface | Implemented by |
| --- | --- |
| `packages/interfaces/artifact_store.py` | `packages/adapters/filesystem_artifact_store.py` |
| `packages/interfaces/archive_reader.py` | `packages/adapters/zip_archive.py` |
| `packages/interfaces/package_catalog.py` | `packages/adapters/repository.py` |
| `deployments/interfaces/runtime_manager.py` | `deployments/adapters/docker_runtime.py` |
| `deployments/interfaces/deployment_repository.py` | `deployments/adapters/repository.py` |
| `predictions/interfaces/prediction_gateway.py` | `predictions/adapters/http_gateway.py` |
| `identity/interfaces/credential_verifier.py` | `identity/use_cases/api_keys.py` |
| `identity/interfaces/api_key_store.py` | `identity/adapters/repository.py` |
| `operations/interfaces/operation_store.py` | `operations/adapters/repository.py` |
| `audit/interfaces/audit_log.py` | `audit/adapters/repository.py` |

## Follow one model through the code

Paths are inside `features/`.

1. **Upload:** `packages/api/routes.py` → `packages/use_cases/upload_package.py` →
   `packages/use_cases/validate_package.py`. The rules are in
   `packages/domain/rules.py`, with schema references checked in
   `schema_references.py`. `packages/domain/analyzer.py` then creates the
   *contract*: the function to call, its dependencies, and its schemas.
2. **Deploy:** `deployments/api/routes.py` → `deployments/use_cases/lifecycle.py`.
   `packages/domain/generator.py` writes the Dockerfile,
   `deployments/adapters/docker_runtime.py` builds and starts it, and
   `deployments/adapters/serving.py` is the small web server inside the container.
3. **Activate or roll back:** `deployments/use_cases/activation.py`.
   Stopping is in `lifecycle.py`: the version is marked `stopping` first, so
   nothing can activate it while its container is being removed.
4. **Predict:** `predictions/api/routes.py` →
   `predictions/use_cases/route_manager.py` → `predictions/adapters/http_gateway.py`.

Every request passes `identity/api/authentication.py` first.

## Known limits

- A deploy runs inside its web request, so the request waits for the whole build.
- After a crash, an unfinished deploy is marked failed. Repeat the request to retry.
- If Docker cannot remove a container, the stop is recorded as failed. Try again
  with a new `Idempotency-Key`; the old key returns the old answer.
- Containers do not restart after a reboot; deploy the version again.
- `POST /v1/admin/reconcile` reports a container that is gone; it does not replace it.
- After an update that adds a migration, ForgeML refuses to start until
  `make migrate` has run. A new migration must also update `SCHEMA_REVISION` in
  `shared/database/tables.py`.
- Old images and uploaded packages are never deleted.

The design documents in `ForgeML_Engineering_Kit_Phase0/` were written before this
layout and use the old folder names (`api`, `application`, `domain`,
`infrastructure`).
