"""AST-enforced dependency direction."""

import ast
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[2] / "src" / "forgeml"
FEATURES = SOURCE / "features"

# Each feature is a folder, and the layers are folders inside it.
API = ("api",)
USE_CASES = ("use_cases",)
DOMAIN = ("domain", "interfaces")
PROVIDERS = ("adapters", "database")


def _files(layers: tuple[str, ...]) -> list[Path]:
    """Every module in these layers, across all features and `shared`."""

    found = sorted(
        path
        for path in SOURCE.rglob("*.py")
        if set(layers) & set(path.relative_to(SOURCE).parts[:-1])
    )
    # An empty list would skip every check below without failing anything.
    assert found, f"no modules found for {layers}"
    return found


def _layer_imports(path: Path, layers: tuple[str, ...]) -> set[str]:
    """ForgeML imports in this module that reach into one of these layers."""

    return {
        item
        for item in _imports(path)
        if item.startswith("forgeml.") and set(layers) & set(item.split("."))
    }


# Docs 05: the domain expresses policy over values. It may not reach for a
# provider, a transport, or the filesystem, and it may not know that a .forge
# archive happens to be a ZIP.
DOMAIN_FORBIDDEN = (
    "fastapi",
    "starlette",
    "sqlalchemy",
    "docker",
    "yaml",
    "zipfile",
    "pathlib",
    "os",
    "shutil",
    "tempfile",
)

# The package owner's acceptance gate: no validation path may import, execute,
# or deserialize package content.
EXECUTION_FORBIDDEN = (
    "importlib",
    "imp",
    "runpy",
    "pickle",
    "marshal",
    "shelve",
    "subprocess",
    "joblib",
    "torch",
)

PACKAGE_PATHS = (FEATURES / "packages",)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_provider_neutral_core_does_not_import_fastapi_or_api() -> None:
    for name in ("config.py", "correlation.py", "errors.py", "logging.py"):
        imports = _imports(SOURCE / "core" / name)
        assert "fastapi" not in imports
        assert _layer_imports(SOURCE / "core" / name, API) == set()


@pytest.mark.parametrize(
    "path", _files(API), ids=lambda path: str(path.relative_to(SOURCE))
)
def test_api_adapts_application_and_never_reaches_a_provider(path: Path) -> None:
    """Docs 02: the API adapter may depend on application use cases, and must
    not reach a provider. It maps transport DTOs to commands; it holds no
    lifecycle rules and never touches an ORM, an artifact path, or Docker.

    Module 0's original rule forbade the use cases outright, because no
    application layer existed yet. Enforcing that today would contradict the
    dependency direction the FEK actually specifies.
    """

    assert _violations(path, ("forgeml.bootstrap", "sqlalchemy", "docker")) == set()
    assert _layer_imports(path, PROVIDERS) == set()


def test_bootstrap_imports_core_not_api() -> None:
    assert _layer_imports(SOURCE / "bootstrap.py", API) == set()


def _violations(path: Path, forbidden: tuple[str, ...]) -> set[str]:
    return {
        item
        for item in _imports(path)
        for prefix in forbidden
        if item == prefix or item.startswith(f"{prefix}.")
    }


@pytest.mark.parametrize(
    "path", _files(DOMAIN), ids=lambda path: str(path.relative_to(SOURCE))
)
def test_domain_depends_on_no_provider_transport_or_filesystem(path: Path) -> None:
    assert _violations(path, DOMAIN_FORBIDDEN) == set()
    assert _layer_imports(path, (*API, *USE_CASES, *PROVIDERS)) == set()


@pytest.mark.parametrize(
    "path", _files(USE_CASES), ids=lambda path: str(path.relative_to(SOURCE))
)
def test_application_depends_on_domain_not_providers(path: Path) -> None:
    assert _violations(path, ("fastapi",)) == set()
    assert _layer_imports(path, (*API, *PROVIDERS)) == set()


def _may_use_the_orm(path: Path) -> bool:
    """The shared database package, and each feature's own repository."""

    if SOURCE / "shared" / "database" in path.parents:
        return True
    return path.name == "repository.py" and path.parent.name == "adapters"


@pytest.mark.parametrize(
    "path",
    sorted(item for item in SOURCE.rglob("*.py") if not _may_use_the_orm(item)),
    ids=lambda path: str(path.relative_to(SOURCE)),
)
def test_sqlalchemy_never_escapes_the_database_adapter(path: Path) -> None:
    """The ORM is confined to the database package and the repositories.

    If SQLAlchemy can be imported anywhere else, a mapped object eventually
    reaches domain policy, and a lazy load fires outside a session in
    production. The membrane is the mapper layer, and this is what holds it.
    """

    assert _violations(path, ("sqlalchemy", "alembic", "psycopg")) == set()


@pytest.mark.parametrize(
    "path",
    sorted(item for root in PACKAGE_PATHS for item in root.rglob("*.py")),
    ids=lambda path: str(path.relative_to(SOURCE)),
)
def test_no_package_path_can_import_or_deserialize_package_content(path: Path) -> None:
    assert _violations(path, EXECUTION_FORBIDDEN) == set()

    tree = ast.parse(path.read_text(encoding="utf-8"))
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert not called & {"eval", "exec", "compile", "__import__"}


# --------------------------------------------------------------------------
# Epic 1: the authentication and identity boundaries (ADR-019, ADR-023).
#
# ADR-019: "A boundary defended only by review is a boundary already lost."
# --------------------------------------------------------------------------

IDENTITY_HOME = FEATURES / "identity" / "domain"

#: The credential lives in the API layer and the identity use cases. Nothing
#: below may import the machinery of proving who someone is -- an application
#: service that can hash a secret is one refactor away from verifying one.
CREDENTIAL_MODULES = ("forgeml.features.identity.domain.credentials",)


@pytest.mark.parametrize(
    "path",
    _files(DOMAIN),
    ids=lambda path: str(path.relative_to(SOURCE)),
)
def test_the_identity_domain_is_the_only_domain_that_knows_about_credentials(
    path: Path,
) -> None:
    """Identity policy is confined to one package.

    Deployment or package policy that could reach a credential type would be
    policy that can branch on who is asking, and ADR-019 keeps the domain
    decidable without knowing that.
    """

    if IDENTITY_HOME in path.parents:
        return

    assert _violations(path, CREDENTIAL_MODULES) == set()


@pytest.mark.parametrize(
    "path",
    _files((*USE_CASES, *DOMAIN)),
    ids=lambda path: str(path.relative_to(SOURCE)),
)
def test_no_transport_credential_type_crosses_below_the_api(path: Path) -> None:
    """ADR-019: no credential, header, token, or request object may cross into
    the application or domain layers.

    The application layer receives a Principal -- a domain value -- exactly as
    it already receives a correlation id. If a Request or a header type can be
    imported here, authentication has started leaking downward.
    """

    assert _violations(path, ("starlette", "fastapi")) == set()
    assert _layer_imports(path, API) == set()


def test_the_principal_context_is_read_only_inside_the_api_layer() -> None:
    """`request_identity` is a transport detail with exactly one consumer.

    Services take a Principal as an argument. If anything outside the API layer
    reads the contextvar instead, the dependency becomes invisible: the service
    would look pure and behave differently depending on an ambient value.
    """

    readers = {
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*.py")
        if "forgeml.features.identity.api.request_identity" in _imports(path)
    }

    assert readers == {"features/identity/api/authentication.py"}


#: The authorization guard's own definition. It takes a principal and does not
#: call itself, which is the one correct exception to the rule below.
GUARD = FEATURES / "identity" / "use_cases" / "authorization.py"


def _required_principal(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether this function takes a principal it must authorize.

    `Principal` means a caller to check. `Principal | None` means attribution
    only -- the private helpers that re-emit an audit event during crash
    recovery, where there is no caller left to authorize.
    """

    arguments = node.args
    return any(
        argument.arg == "principal"
        and isinstance(argument.annotation, ast.Name)
        and argument.annotation.id == "Principal"
        for argument in [
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        ]
    )


def test_every_use_case_taking_a_principal_authorizes_it() -> None:
    """ADR-027, enforced rather than reviewed.

    Epic 1 shipped a test asserting no authorization logic existed yet. This is
    its inverse and the reason that one was worth writing: the moment
    authorization arrived, the guard became "every use case that receives a
    caller must decide about them". A use case added without a check fails the
    build instead of shipping open.
    """

    unguarded: set[str] = set()
    for path in _files(USE_CASES):
        if path == GUARD:
            continue  # the guard itself takes a principal and *is* the check
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if not _required_principal(node):
                continue
            calls = {
                child.func.id
                for child in ast.walk(node)
                if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
            }
            if "authorize" not in calls:
                unguarded.add(f"{path.relative_to(SOURCE).as_posix()}:{node.name}")

    assert unguarded == set()


def test_authorization_happens_before_the_repository_is_touched() -> None:
    """ADR-027: the check needs no resource, so it runs before the lookup.

    Checking after a lookup would leak whether the named thing exists to a
    caller who is about to be refused, and would pay for a query nobody is
    allowed to see the result of.
    """

    late: set[str] = set()
    for path in _files(USE_CASES):
        if path == GUARD:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if not _required_principal(node):
                continue
            guarded_at = min(
                (
                    child.lineno
                    for child in ast.walk(node)
                    if isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Name)
                    and child.func.id == "authorize"
                ),
                default=None,
            )
            touched_at = min(
                (
                    child.lineno
                    for child in ast.walk(node)
                    if isinstance(child, ast.Attribute)
                    and child.attr == "_unit_of_work"
                ),
                default=None,
            )
            if guarded_at is None:
                continue  # the previous test owns this failure
            if touched_at is not None and touched_at < guarded_at:
                late.add(f"{path.relative_to(SOURCE).as_posix()}:{node.name}")

    assert late == set()
