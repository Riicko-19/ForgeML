# Identity, Authentication & Authorization Architecture

**Epics 1–2** · Decisions: [ADR-022 … ADR-027](../ForgeML_Engineering_Kit_Phase0/docs/10_ARCHITECTURE_DECISIONS.md)
Security analysis: [`SECURITY_REVIEW_EPIC_1.md`](SECURITY_REVIEW_EPIC_1.md) · Operator guide:
[`AUTHENTICATION_GUIDE.md`](AUTHENTICATION_GUIDE.md)

This document is the design. The ADRs hold the decisions and the reasoning; this shows how the
pieces fit and why the seams are where they are.

---

## The one-sentence version

A credential arrives as a header, is turned into a `Principal` — an identity carrying its
resolved permissions — by a verifier at the API boundary, and travels no further as anything
else. Each use case then checks one permission before it touches anything.

---

## What exists, and what deliberately does not

ForgeML V1 has **one kind of principal**. That is a decision (ADR-023), not a gap.

| Concept | State | Where it would attach |
| --- | --- | --- |
| `Principal` | **Implemented** — `actor_type` + `actor_id` + resolved `permissions` | — |
| `Credential` | **Implemented** — API key | — |
| `AuthenticationContext` | **Implemented** — principal + credential id + method | — |
| Anonymous principal | **Deliberately absent** | Nowhere. Absence is `None` — see below |
| Subject / user | Not implemented | A `users` table; `ActorType` gains `USER` |
| Service account | Merged into `OPERATOR` | A new `ActorType` member |
| Session | Not implemented | The Dashboard phase, not here |
| Role / group | **Implemented** (ADR-027) — resolved to permissions at the identity boundary | — |
| Tenant | Not implemented | V2 — a scope on `Principal`, not a new type |
| Delegation | Not implemented | `on_behalf_of` on `AuthenticationContext`, never on `Principal` |
| OIDC / JWT | Not implemented | A new `CredentialVerifier`; identity model unchanged |

**Every remaining row attaches to an existing seam without changing `Principal`.** That is the
test the design sets for itself, and it is how the promise "no future authentication mechanism
requires redesigning the identity model" is kept.

**Epic 2 tested that promise and partly broke it, which is worth recording rather than
smoothing over.** ADR-023 predicted a role would be "an authorization input, not an identity",
and expected it to attach elsewhere. It did not: `Principal` gained a `permissions` field. The
promise held where it mattered — no *authentication* mechanism required a redesign, `ActorType`
is unchanged, and no use case signature changed shape — but the claim as originally written was
broader than what survived contact. ADR-027 argues the case for bundling; the honest summary is
that the model was right about authentication and optimistic about authorization.

### Why there is no anonymous principal

An `ANONYMOUS` singleton would type-check everywhere an authenticated principal is expected. A
route that forgot its check would receive a valid-looking object with weak privileges and proceed.
`None` cannot do that — the type system rejects it at the call site.

**The absence of identity must be a compile-time error, not a runtime value.**

---

## Class model

```mermaid
classDiagram
    class Principal {
        +ActorType actor_type
        +str actor_id
        +frozenset~Permission~ permissions
        +may(permission) bool
    }
    class Role {
        <<enumeration>>
        ADMIN
        DEPLOYER
        READER
        PREDICTOR
    }
    class Permission {
        <<enumeration>>
        READ
        WRITE
        PREDICT
        ADMIN
    }
    class AuthenticationContext {
        +Principal principal
        +UUID credential_id
        +AuthenticationMethod method
    }
    class ApiKey {
        +UUID id
        +str key_id
        +str name
        +Role role
        +str secret_sha256
        +datetime created_at
        +datetime? expires_at
        +datetime? revoked_at
        +datetime? last_used_at
        +is_usable(now) bool
        +principal() Principal
    }
    class CredentialVerifier {
        <<Protocol>>
        +verify(presented) AuthenticationContext?
    }
    class ApiKeyStore {
        <<Protocol>>
        +find_by_key_id(key_id) ApiKey?
        +create(key)
        +list() ApiKey[]
        +revoke(key_id, at) bool
        +touch_last_used(id, at)
    }
    class ApiKeyVerifier {
        -ApiKeyStore store
        +verify(presented) AuthenticationContext?
    }
    class AuditEvent {
        +ActorType actor_type
        +str? actor_id
        +str action
        +UUID correlation_id
    }

    AuthenticationContext --> Principal
    ApiKey --> Role
    Role ..> Permission : ROLE_PERMISSIONS
    Principal --> Permission
    ApiKey ..> Principal : produces, resolving role
    CredentialVerifier <|.. ApiKeyVerifier : implements
    ApiKeyVerifier --> ApiKeyStore : reads
    ApiKeyVerifier ..> AuthenticationContext : produces
    AuditEvent ..> Principal : attributed by
```

`ApiKey` never carries the secret. Only `secret_sha256` is stored, so the record cannot be turned
back into a working credential — which is the property that matters when the *database* is what
leaks.

---

## Request flow

```mermaid
sequenceDiagram
    participant C as Client
    participant RC as RequestContextMiddleware
    participant AM as AuthenticationMiddleware
    participant V as ApiKeyVerifier
    participant DB as PostgreSQL
    participant R as Route
    participant S as Application service

    C->>RC: POST /v1/deployments<br/>Authorization: Bearer forge_...
    RC->>RC: mint server-owned request id
    RC->>AM: forward

    alt path is /healthz or /readyz
        AM->>R: forward, no principal
    else
        AM->>AM: parse header, reject control chars
        AM->>V: verify(presented)
        V->>V: parse token → key_id + secret
        V->>DB: find_by_key_id(key_id)

        alt no such key
            V->>V: absorb_miss(secret) — spend equal work
            V-->>AM: None
        else key found
            V->>V: compare_digest(secret) — constant time
            V->>V: then check revoked / expired
            V->>DB: touch_last_used (best effort)
            V-->>AM: AuthenticationContext
        end

        alt authentication failed
            AM-->>C: 401 authentication_required<br/>WWW-Authenticate: Bearer
        else
            AM->>AM: bind principal to request context
            AM->>R: forward
            R->>S: command(..., principal=principal)

            alt principal lacks the permission
                S-->>C: 403 permission_denied
            else
                S->>DB: state change + audit row (actor_id)
                S-->>C: 2xx
            end
        end
    end
```

Two orderings in that diagram are load-bearing:

**Request context wraps authentication.** A 401 still carries a server-owned request id and is
logged like any other response. An untraceable rejection is one nobody can debug during an
incident.

**The secret is verified before the key's state.** Checking `revoked`/`expired` first would let an
attacker detect revocation by timing, which confirms a `key_id` is real.

**Authorization runs before the repository.** The check needs no resource — there are no
per-resource rules — so a caller who will be refused never causes a lookup and learns nothing
about whether the thing they named exists.

## Permissions and roles

| Role | `read` | `write` | `predict` | `admin` |
| --- | :---: | :---: | :---: | :---: |
| `admin` | ✅ | ✅ | ✅ | ✅ |
| `deployer` | ✅ | ✅ | ✅ | — |
| `reader` | ✅ | — | — | — |
| `predictor` | — | — | ✅ | — |

Four permissions, deliberately coarse (ADR-027). The distinction that carries the most weight is
**`predict` versus everything else**: that credential is embedded in application code and
distributed widely, so it is the one most likely to leak, and it now grants nothing but the
ability to call a model.

Use cases check *permissions*, never roles. A role is a packaging convenience; the permission is
the policy. That indirection is what lets per-key scope lists replace roles later without
touching a single use case.

Two AST tests hold this mechanically: every use case receiving a `Principal` must call
`authorize`, and the call must precede any `_unit_of_work` use. Both were verified to fail when
violated.

---

## Layering

```mermaid
flowchart TB
    subgraph API["forgeml.api — transport"]
        MW["AuthenticationMiddleware<br/>reads the header"]
        DEP["CurrentPrincipal<br/>FastAPI dependency"]
        CTX["core.principal<br/>contextvar"]
    end
    subgraph APP["forgeml.application — use cases"]
        VER["ApiKeyVerifier"]
        ADM["ApiKeyAdministration"]
        SVC["Deployment / Package services<br/>receive Principal as an argument"]
    end
    subgraph DOM["forgeml.domain — policy"]
        MOD["identity.models<br/>Principal, ApiKey"]
        CRED["identity.credentials<br/>generate / parse / hash"]
        PORT["identity.ports<br/>CredentialVerifier, ApiKeyStore"]
    end
    subgraph INF["forgeml.infrastructure — providers"]
        REPO["SqlAlchemyApiKeyStore"]
    end

    MW --> VER
    MW --> CTX
    DEP --> CTX
    DEP --> SVC
    VER --> PORT
    VER --> CRED
    ADM --> PORT
    REPO -.implements.-> PORT
    SVC --> MOD

    style API fill:#1f6feb22
    style APP fill:#8957e522
    style DOM fill:#2ea04322
    style INF fill:#bf8b0022
```

**No arrow points upward.** Three architecture tests hold this mechanically rather than by review:

- No `forgeml.application` or `forgeml.domain` module may import `starlette`, `fastapi`,
  `forgeml.api`, or `forgeml.core.principal`.
- `forgeml.domain.identity.credentials` is importable only from within the identity domain — a
  service that can hash a secret is one refactor from verifying one.
- `core.principal` has exactly one reader: `api/authentication.py`.

That last rule is the subtle one. Services take a `Principal` **as an argument**. If a service
read the contextvar instead, it would look pure while behaving differently depending on an ambient
value — the dependency would become invisible, and so would the bug.

---

## Credential lifecycle

```mermaid
stateDiagram-v2
    [*] --> Active : forgeml.identity create<br/>token shown exactly once
    Active --> Active : authenticates<br/>last_used_at updated
    Active --> Expired : expires_at passes
    Active --> Revoked : forgeml.identity revoke
    Expired --> Revoked : revoke still permitted
    Revoked --> Revoked : re-revoking keeps the FIRST timestamp
    Expired --> [*]
    Revoked --> [*]

    note right of Revoked
        Revoked, expired, unknown, and
        wrong-secret are indistinguishable
        to the caller. All produce 401
        authentication_required.
    end note
```

Re-revoking preserves the original timestamp: the first revocation is the one the incident
timeline needs, and overwriting it would corrupt the record it exists to provide.

---

## Trust boundaries

```mermaid
flowchart LR
    A["Anonymous caller"] -->|T1: untrusted| CP
    O["Key holder"] -->|"T1: authenticated<br/>+ authorized by role"| CP
    A2["admin key holder"] -->|"T1: FULL authority"| CP
    CP["Control plane"] -->|"T2: trusted<br/>same host"| DB[(PostgreSQL)]
    CP -->|"T3: TRUSTED + ROOT"| D["Docker daemon"]
    D --> RT["Runtime container"]
    CP -->|"T4: semi-trusted<br/>internal endpoint only"| RT

    style D fill:#da363355
    style O fill:#bf8b0033
    style A2 fill:#da363333
```

**T3 is why this epic matters.** The control plane can drive the Docker daemon, and the daemon is
root. The authentication boundary is not protecting model metadata — it is protecting host root.

Epics 1 and 2 harden **T1 only**: authentication decides who crosses it, authorization decides
what they may do once across. T2, T3, and T4 are unchanged — and T3 is why an `admin` key is
still a root credential.

---

## Attribution: what the audit trail records, and what it refuses to

`AuditEvent.actor_id` is nullable, and the nulls are meaningful.

| Event | Attribution | Why |
| --- | --- | --- |
| `package.uploaded` | The operator | They asked for it, in this request |
| `deployment.created` | The operator | Same |
| `deployment_version.building` / `ready` | The operator | Their command, executed synchronously |
| The same events after crash recovery | **`SYSTEM`, no actor** | The request that asked is gone; naming them would be a guess |
| `deployment.reconcile.*` | **`SYSTEM`, no actor** | The container drifted on its own — not an act by whoever triggered the sweep |
| Anything before Epic 1 | **`NULL`** | Those actions genuinely had no recorded principal |

The rule underneath all six rows: **the audit trail says "unknown" rather than guessing.** It is
append-only, so a synthetic actor would be a false claim that can never be corrected. That is
worth more than uniform-looking data.

The trigger of a reconciliation is still traceable — through the operation's `correlation_id` and
the request log — it simply is not recorded as the *cause* of the drift, because it was not.

---

## The extension seam

```python
class CredentialVerifier(Protocol):
    def verify(self, presented: str) -> AuthenticationContext | None: ...
```

One Protocol, one method. That is the entire extension mechanism.

Adding JWT means writing a class that implements it and composing it in the composition root. The
API layer, the application layer, the identity model, the audit trail, and every route are
unchanged. A plugin framework here would be the speculative generality the FEK forbids — **the
seam is the deliverable.**

`create_application(settings, verifier=...)` exposes that seam as a constructor parameter. It is
not a switch: there is no setting, environment variable, or header that reaches it, and
`bootstrap` always passes nothing.

---

## Why SHA-256 and not a password KDF

The decision most likely to be challenged in review, so the reasoning is recorded rather than
assumed (ADR-024).

A password KDF exists to impose cost on **guessing**, and guessing is only feasible against a
small search space — which is what human-chosen passwords are. ForgeML's secret is **256 bits from
the OS CSPRNG**. There is no guess space to protect: brute-forcing it is not made infeasible by a
work factor, it is already infeasible by counting.

Meanwhile a KDF's work factor is paid **on every authenticated request**, turning a sub-millisecond
lookup into a ~100 ms one — a denial-of-service amplifier any anonymous caller can trigger by
presenting garbage.

The property a stored-credential decision must actually deliver is *a database dump yields no
working credentials*, and SHA-256 over 256 random bits delivers it. This is the same construction
Stripe and GitHub use for machine tokens.

**This reasoning is load-bearing on the entropy.** `test_the_secret_carries_the_entropy_the_hashing_decision_rests_on`
asserts the 32-byte width, so a silent narrowing fails the build rather than quietly invalidating
the argument.

---

## Known limitation

**An `admin` key is still a root credential for the host**, because admin can drive the Docker
daemon. Roles make the blast radius of a leak a property of *which* credential leaked rather
than a constant, but they cannot make admin safe — that is what admin means.

Issue the narrowest role that works, and keep `admin` where the operator already has root.
