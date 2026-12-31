# Standalone scope authorization

[Phase 12.1](PROJECT_STATE.md#phase-12-roadmap) adds a decision before standalone orchestration. It does not secure existing routes, authenticate credentials or change application startup. Tests use invented subjects, roles and records.

## Trust boundaries

The trusted host configures [AuthorizationService](../app/backend/authorization/service.py) with an async snapshot reader and a role-to-tool mapping. The host supplies an [EstablishedIdentity](../app/backend/authorization/contracts.py) separately from the untrusted selectors. Constructing this Python object proves nothing about a caller. The [standalone authentication service](authentication.md) can establish the principal from a verified token and a trusted binding. Never bind the identity, policy or reader to request or model data.

Pass the complete selector object to the service so unexpected fields are rejected. Only `organization` and `patient` are accepted. These identify the requested target but grant no rights. Identifiers are opaque, case-sensitive strings of 1–128 characters with no whitespace or Unicode category C characters. No trimming, normalization or coercion is performed.

```python
decision = await service.authorize(identity, selectors=selectors)
if isinstance(decision, Scope):
    return await agent.run(turn, decision)
return decision
```

Branch on the explicit type, never on truthiness. Only the existing frozen Phase 11 Scope permits execution. Failure.DENIED covers absent or invalid identity, invalid selectors, missing or inconsistent facts and insufficient grants. Failure.DEPENDENCY_FAILURE covers reader exceptions including timeouts. Neither returns a scope or exception detail. Cancellation propagates. The reader owns its resources, timeouts and cleanup and must preserve cancellation.

## Decision and consistency

1. Validate the host identity and selector object before looking up facts. An invalid subject or selector never reaches the reader.
2. Request one authorization snapshot for the principal, organization and patient. Require active identity, active membership with one role, and an active explicit patient grant. Revalidate all returned records. Match every principal to the subject, both organizations to the selection and the grant's patient to the requested patient.
3. Look up the membership role in the host's validated policy copy. Only explicit frozen sets of Tool values are accepted. Invalid policy configuration fails construction. No default role, wildcard, implicit administrator or permission union exists. Unknown roles and empty sets deny access. The example roles in tests are synthetic and have no clinical approval.
4. Return the exact permitted set on a new immutable Scope. The [Phase 11 graph](agent-orchestration.md#routing-and-invocation) still intersects permissions with enabled tools and route capabilities. Conversation ownership and the synthetic MCP restrictions remain independent checks.

## PostgreSQL authorization records

[Migration 005](../migrations/005_authorization.sql) defines the five standalone tables in one explicit transaction. It is the schema source, independent of SQLAlchemy application metadata and migrations 001–004. There is no application startup hook, backfill or clinical table reference. The separate [synthetic staff writer](staff-onboarding.md) creates memberships under its own administrative policy without patient grants.

```text
auth_identities (principal PK)       auth_organizations (organization PK)
            |                           |                         |
            +----------+----------------+                         |
                       v                                          v
       auth_memberships                              auth_patient_owners
       PK (organization, principal)                  PK (patient)
       role_name                                     UNIQUE (organization, patient)
                       |                                          |
                       +---------- composite FKs -----------------+
                                          v
                              auth_patient_grants
                              PK (organization, principal, patient)
```

Identities are global. A principal can have one membership role per organization. That role grants capabilities only through the trusted host policy. A patient has a single global owner row, including when inactive. The additional unique pair lets a grant reference the exact owner. Both foreign keys on a grant share its organization. Neither an unrelated membership nor a grant in another organization establishes ownership. All parent deletions are restricted while referenced. Deactivation keeps dependent rows intact.

The clinical Patient key is global and its table has no organization field. The separate registry preserves that convention without changing existing records. Registry ownership does not prove that a clinical record exists. Future provisioning must verify ownership independently, avoid identifier recycling and coordinate transfers and deletions. No credentials or tool permission lists are stored.

All records default to inactive. Identifiers and role names share a text domain with exact PostgreSQL `"C"` comparisons, a 1–128 character bound and ASCII space/control rejection. The application contracts additionally enforce the full Unicode restrictions above. Invalid returned identifiers never authorize access. Future writers must apply those contracts before storage too.

## Read consistency and revocation

The trusted host can inject [PostgresSnapshotReader](../app/backend/authorization/postgres.py) as the existing SnapshotReader. The host supplies an async session factory and owns its engine. Use a fresh session per call against an authoritative PostgreSQL source. The reader has a five-second cooperative timeout, closes its transaction and session, and never disposes the engine. There is no result cache or retry. No application configuration is imported by the reader.

One parameterized SELECT joins all five active records on the exact principal, organization and patient. It reads identifiers, the assigned role and active flags only. Under READ COMMITTED all joins use one statement snapshot. Missing, ambiguous, malformed or mismatched results yield None and therefore denial. Database errors, including transaction exit failures, reach AuthorizationService as dependency failures. Cancellation propagates. Unknown roles and empty capabilities remain the service's responsibility.

- Reauthorize every protected operation. A revocation committed before the next statement snapshot affects that read. A commit during a read may be invisible to it. There is no lock across authorization and use.
- Revocation cannot invalidate an already issued immutable Scope, recall history already returned, cancel in-flight turns or automatically prevent their publication. Deactivating a parent does not revoke the child grant permanently. Reactivating all required facts can restore access.
- Phase 11 conversation ownership compares exact organization, principal, patient and permissions. A changed permission set denies reuse. Regranting the same effective permissions, even via a different role, can reopen an active old conversation given its handle. There is no grant version in the binding. **Before activation, a security decision is required** on how to invalidate conversations and fence outstanding work on revocation, reassignment or identity reuse. This checkpoint provides no such invalidation.

The [combined PostgreSQL scenario](authentication.md#controlled-combined-results) verified next-request denial after committed binding and patient-grant revocations. Identity resolution and authorization still use separate statement snapshots. The sequential run did not exercise concurrent revocation or stale conversation publication.

## Offline verification

From the repository root in the existing Python 3.11 development environment, run

```sh
SENTINEL_TEST_PG17=0 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 python -m pytest -q tests/unit/test_authorization.py tests/unit/test_authorization_reader.py tests/unit/test_agent_orchestration.py tests/unit/test_agent_sessions.py --tb=short -ra
ruff check app/backend/authorization tests/unit/test_authorization.py tests/unit/test_authorization_reader.py tests/integration/test_authorization_postgres.py
ruff format --check app/backend/authorization tests/unit/test_authorization.py tests/unit/test_authorization_reader.py tests/integration/test_authorization_postgres.py
git diff --check
```

The [reader tests](../tests/unit/test_authorization_reader.py) compile the query for asyncpg and use real SQLAlchemy result mappings with simulated sessions. The [authorization tests](../tests/unit/test_authorization.py) include the real bounded graph with synthetic model and executor doubles. Session regressions use scripted persistence responses. See [local evidence](PROJECT_STATE.md#deployment-and-verification-baseline) for recorded results.

## Disposable PostgreSQL verification

Each run requires independent review and separate explicit authorization. Use the [owned PG17 fixture](alert-persistence-foundation.md#phase-91c-verification) and its existing local image, random loopback port, generated credentials and verified tmpfs. Never supply an application connection or run migration 005 on existing data.

```sh
SENTINEL_TEST_PG17=1 SENTINEL_TEST_KAFKA=0 SENTINEL_TEST_MCP_STDIO=0 python -m pytest -q -s tests/integration/test_authorization_postgres.py --tb=short -ra
```

The [opt-in suite](../tests/integration/test_authorization_postgres.py) uses fresh synthetic databases to check migration rollback, keys, restricted deletes, inactive defaults, case-sensitive identifiers, cross-tenant rejection, successful scope construction, revocation and reactivation at all five tables, and unchanged unrelated rows and row versions. A separate writer changes role and grant in one transaction. Reads overlap uncommitted writes and bracket rollback and commit. The test does not force a commit mid-SELECT. Verify owned container and tmpfs teardown separately. No authentication or deployment claim follows from these tests.


## Controlled PostgreSQL results

The single authorized run passed **9/9 in 2.50 seconds** on PostgreSQL 17.8. Before execution the cumulative patch against `fb17052562e337983bf437c63f43ce28f8ee2a13` matched the independently approved SHA-256 `3546d11e9d4c01a8092e52846ed796c6fdba480a79e0c92db8efa4d573c29f1f` byte for byte. All 13 reconstructed files matched and the reverse check passed.

- Migration 005 rolled back after an injected error and could then be applied. Duplicate keys, invalid cross-organization grants and restricted parent deletion were rejected. Inactive defaults and case-sensitive keys passed.
- The service issued the expected scope. Deactivation at each of the five tables denied access and reactivation restored the same scope. Unrelated synthetic rows and their row versions were preserved.
- A separate reader saw the earlier committed snapshot during the writer's uncommitted role and grant changes and after rollback. After commit it denied access until explicit regrant, then returned the new role. No commit was forced during an individual SELECT. The run did not test conversation invalidation or already-issued scope revocation.

The fixture used the existing local PG17 image without a pull, generated credentials, fresh databases and tmpfs-only storage at random loopback port 32770. It verified disposal of `alert-test-9f7f6b238f7e42e29239e87a2799c9c4` and its tmpfs. A follow-up Docker query found no container with the ownership label. No retries, implementation changes, application migrations or live data access occurred.
