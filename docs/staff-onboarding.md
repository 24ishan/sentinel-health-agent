# Standalone synthetic staff onboarding

This loopback demonstration creates three **local** records for a preapproved
fictional subject. It does not register an external login, set a staff password,
invite anyone, create a patient grant or change the clinical API or Streamlit
dashboard. No application database, Compose project or live identity provider
is involved.

## Trust and write path

[Trusted setup](../tests/staff_setup.py) runs only in the test harness. It
seeds the active Training organization, TrainingAdmin identity, administrator
membership and synthetic issuer binding. No route can seed an administrator,
issue a token, reactivate a record or change an existing assignment.

The [form](../tests/staff_demo.html) lets the operator select `staff-one` or
`staff-two` and `viewer` or `monitor`. For each submission the operator must
enter the temporary phrase chosen at startup. The [browser adapter](../tests/staff_demo.py)
compares it in memory and forwards the request internally with the existing
short-lived administrator bearer. The browser gets only fixed status messages.
There is no bearer in HTML, browser storage, URLs or cookies. Direct requests
to the mounted API require an actual bearer independently of this form.

The [standalone endpoint](../app/backend/staff_onboarding.py) accepts
`POST /api/staff` on the visual host (`POST /staff` within the isolated ASGI
app). The only accepted JSON fields are shown below.

```json
{"organization":"Training","subject":"staff-one","role":"viewer"}
```

1. The [Phase 12 verifier](authentication.md#accepted-token-profile) validates
   one bearer, signature, issuer, audience, client and lifetime. A transaction-local
   reader locks the active binding and identity with `FOR SHARE`. The exact
   external pair must map to the host-approved local principal. Authentication
   checks expiry again after the lookup.
2. A separate administrative policy requires the trusted administrator principal
   and requested Training organization. The same transaction locks the active
   organization and matching active administrator membership. These shared row
   locks block conflicting updates or deletion through commit. A patient role
   or a role supplied by the client cannot confer this permission.
3. The server selects the issuer and local principal. Only the two approved
   non-administrator roles are accepted. Three parameterized inserts create
   the active identity, membership and binding. The keys in [005](../migrations/005_authorization.sql)
   and [006](../migrations/006_identity_bindings.sql) arbitrate races, including
   previously disabled records. There is no upsert or reassignment path.
   Success is returned only after transaction exit.

| HTTP | Meaning |
|---|---|
| 201 | Local staff provisioned |
| 400 / 413 / 422 | Invalid request, size or fields |
| 401 | Missing or invalid authentication, inactive identity or binding, or incorrect form phrase |
| 403 | Administrative access, organization or selection denied |
| 409 | A required identifier or binding is already reserved |
| 503 | Dependency failure or uncertain outcome. Verify state before resubmission. |

The [patient authorization policy](authorization.md) remains separate. A valid
staff token still requires an active, explicit patient grant. These checks do
not retrofit protections on existing clinical routes.

## Offline verification

Use the [offline environment](../README.md#ci-and-local-verification) with
all eight gates disabled, dotenv off and `SENTINEL_STAFF_MODE` unset. From
the repository root in the verified Python 3.11 development environment run

```sh
python -B -m pytest -p no:cacheprovider -q --tb=short tests/unit/test_staff_onboarding.py
python -B -m pytest -p no:cacheprovider -q --setup-show -rs tests/integration/test_staff_postgres.py
```

Expect three skips before fixture setup in the second command. The offline
suite signs ephemeral synthetic JWTs and sends in-process HTTP requests.
A serialized in-memory SQLite double exercises uniqueness and rollback with
test-only tables. It removes PostgreSQL locking clauses and simulates the
unique-violation code. Concurrent offline requests demonstrate one creation
and one conflict under serialization. Actual PG17 locking and concurrency
require the controlled check below. The Uvicorn launcher is mocked offline.

## Controlled PostgreSQL verification

**Requires independent review and separate explicit approval.** Use the
[owned PG17 fixture](../tests/integration/test_alert_migration.py) with local
Linux Docker, the existing `pgvector/pgvector:pg17` image, no pull, a fresh
name and label, generated credentials, a random loopback port and tmpfs-only
storage. Use a clean shell without Docker context overrides, service DSNs,
model credentials or proxy settings. Verify the local socket, image and
ownership before execution. Use the retained development interpreter and
the offline settings above, changing only the two indicated gates.
No application startup, Kafka, MCP, model calls or application migrations.

```sh
DOCKER_HOST=unix:///var/run/docker.sock SENTINEL_TEST_PG17=1 SENTINEL_STAFF_MODE=verify \
  ../.sentinel-phase12-venv/bin/python -B -m pytest -p no:cacheprovider -q -s --tb=short \
  tests/integration/test_staff_postgres.py -k 'not visual'
```

The [two cases](../tests/integration/test_staff_postgres.py) apply only 005
and 006 inside fresh owned databases. Expect two passes. One case synchronizes
two writers after authorization, expects 201 and 409 and checks staff authentication
and denial of admin and patient access. The other probes conflicting row locks
from a separate connection before the binding insert, forces a reserved-binding
collision, verifies rollback and checks membership and binding revocation.
Stop on unexpected state. Confirm fixture teardown and independently verify
absence of the owned container and its tmpfs. Retain the image.

## Visual verification

Obtain **separate visual approval** for another disposable PG17 run, the
foreground listener and owned cleanup. Use the same prerequisites and an
interactive terminal. Confirm loopback port 8767 is free. Do not forward it.
Run only the visual node with capture disabled.

```sh
DOCKER_HOST=unix:///var/run/docker.sock SENTINEL_TEST_PG17=1 SENTINEL_STAFF_MODE=visual \
  ../.sentinel-phase12-venv/bin/python -B -m pytest -p no:cacheprovider -q -s --tb=short \
  tests/integration/test_staff_postgres.py::test_visual
```

1. At the hidden terminal prompt choose a new, unpredictable synthetic phrase
   of 16–128 printable ASCII characters without surrounding spaces. Never
   reuse a password, pass it on the command line or save it in the browser.
2. After startup open **http://127.0.0.1:8767/** locally. A wrong phrase must
   fail. Submit staff-one as viewer with the correct phrase and confirm success.
   Try the same subject as monitor and confirm a conflict. Add staff-two as
   monitor and confirm success. Do not use real identifying information.
3. Close the tab. The launcher requests shutdown after ten minutes. Ctrl+C
   once permits early termination, which may report an interrupted or skipped
   visual test. Check the foreground process exited, port closed and owned
   container and tmpfs removed. Report observations separately from pytest
   status. Do not retry uncertain writes automatically.

## Limits

The phrase unlocks a pre-signed synthetic credential held only by the local
host. Anyone with the phrase can use it during that session. The demo has
no password account system, rate limiter, TLS, key rotation, online token
revocation, replay protection or durable audit. Use only on a trusted local
machine. The ten-minute token is reusable until expiry or local deactivation.
Committed revocation blocks subsequent applicable checks. An operation already
holding the locks can finish before revocation commits. Token expiry is not
rechecked at commit. Reactivation can restore use of an unexpired token.
A timeout or lost acknowledgment during commit can leave the client uncertain.
No provider interoperability, real staff access or production readiness is implied.
