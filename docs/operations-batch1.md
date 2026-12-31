# Retained application preflight and activation evidence

## Batch 1 evidence

2026-12-29, local feature branch. **Backup and isolated restore complete.**
These observations describe Batch 1 before any retained DDL or Kafka writes.
The later, separately approved [normal enrichment result](operations-activation.md#normal-enrichment-result)
closes Batch 1. The commands below document completed gates. Do not replay
them. The pre-007 archive predates the retained attempt and cannot serve
as a current recovery point for 008.

| Check | Observed result |
| --- | --- |
| PostgreSQL | 17.8 primary, pgvector 0.8.1, application connection and local socket agreed on system identity. All five configured tables resolve in public. |
| Privileges | The sole non-system role is the database owner and a superuser. It has schema CREATE, alert REFERENCES and workflow rights. No separately provisioned migration role was identified. |
| Schema | 001/002 workflow and rejection structures present, event and source uniqueness intact, 007 objects absent. No other migration required. |
| Existing data | 2 patients, 2 histories, 130 alerts (129 legacy, 1 completed), 1 claim, 1 E6 rejection. Alert and rejection sequence positions 131 and 1. |
| Queue and writers | 0 pending, processing or retrying. No competing DB clients, prepared transactions, conflicting relation locks or matching local worker processes observed. The retained Compose project ran only DB, broker and Kafka UI. |
| Corpus | All 473 distinct vector IDs had readable content, nonzero 768-dimensional vectors and the same source file hash as the tracked PDF. The configured model family is nomic-embed-text. Legacy metadata contains no embedding model identity or digest. |
| Broker | E6 cluster and listener confirmed. Previous topic preserved, earliest and end both 4. The consumer group was absent. The reason for its disappearance is unknown. |
| New namespace | `sentinel-vitals-traced-20261229-0bd61c371dd7` was absent from the topic list and had no stored rejection coordinates before Gate 2B. |

A matching file hash establishes the recorded source association only.
Exact historical model weights and how those vectors were computed remain
unverifiable. The owner accepted this limitation for the single Batch 1
execution. Obtain fresh approval for any further inference. Do not silently re-embed it. The application role has broad privileges.
Restrict this procedure to the trusted local deployment. Do not infer that a
separate least-privilege role or external writer exclusion was verified.

### Recovery evidence

The pre-007 backup is outside Git under `~/.local/share/sentinel-backups/`.
Identify it by the manifest digest below. Never select a backup by age alone.
Keep this user-private directory on protected local storage. Mode 0700 for
the directory and 0600 for each file restrict access. No additional archive
encryption was applied. Never share the dump, roles or private manifest.

- `database.dump` is a **2,056,438-byte** PostgreSQL custom-format archive.
  SHA-256 `fa1bd901acb013c9e9bf10ad9c546c08d8a281e006b5b05f3b683b9b4a7d5104`.
  The inventory, full read-through and checksums passed. `roles.sql` excludes
  passwords. `SHA256SUMS` also covers that definition and `baseline.private`.
- Deterministic, order-independent full-row comparisons preserving duplicate
  counts matched for all six application database tables, including the
  configured vector table. All four sequence values and called flags agreed
  before and after the dump, on the final restore and on the final source
  recheck. Only aggregate comparison results belong in documentation.
- Isolated restores used the retained image with networking disabled,
  no published ports or host data mounts, a fresh PostgreSQL identity and
  tmpfs-only data. An initial pre-dump check overcounted sequence name suffixes
  and was corrected before writing the archive. Earlier restore comparisons
  flagged cast formatting and bootstrap ownership. A comparison guard also
  needed a parentheses correction. Final verification matched the owner name
  using a fresh disposable password. It checked role attributes excluding
  passwords, database and public schema ownership and ACLs, ten relations,
  three extensions and owners, 15 indexes and 21 validated constraints.
  Three CHECK definitions cast the constant array to text[] on the source
  and cast each element to text on restore. Expanding only these casts gave
  identical definitions including operators and literals.
- Each temporary container was stopped and removed under its own label and
  ID. The final independent check found zero remaining restore containers.
  Password recovery, application startup and failover were outside this test.

## Gate 2A Migration 007

**Completed once on 29 December 2026. Do not rerun.** The owner approved
the retained synthetic target, existing elevated owner and protected backup.
The migration checksum matched the pinned value below. The private archive
and manifest passed permission and checksum checks. Database identity,
volume, original schema and data matched Batch 1. No competing clients,
prepared transactions, conflicting table locks, queued alerts or matching
application processes were observed.

The documented command exited successfully. A separate read-only connection
through the application settings verified the following committed state.

| Check | Result |
| --- | --- |
| Table | Persistent public table, 13 columns including types, nullability and defaults matching 007, zero rows |
| Integrity | All 20 CHECK constraints validated, valid unique primary index on (alert_id, attempt), validated foreign key to clinical_alerts(id) |
| Permissions | Expected owner, effective SELECT, INSERT and UPDATE, zero non-owner grants, no row-level security or user triggers |
| Original data | Separate full-manifest comparison matched all six original table fingerprints and all four sequence values and called flags |
| Original schema | All 10 original table/sequence metadata entries, 21 constraints, 15 indexes, database attributes and three extensions matched |
| Changes | Only the expected new table, its constraints and primary index appeared. No backfill. E6 rejection intact, queue empty. |

Privilege checks used the catalogs. No test insert or worker was run.
The command below is retained as an execution record. Its prerequisites
required keeping readers, producers, workers, automatic restarts and other
writers off throughout. Reconfirm target, storage and locks per the
[preservation checklist](operations-activation.md#preserve-existing-data).
The commands use the verified local container's Unix socket. No host libpq
profile is needed. They are tied to this specific container and backup.
If these or the source data have changed, stop and re-establish the baseline.

The command ran once from the repository root. The SQL file owns its
transaction and five-second lock timeout. The read-only comparison before
and after uses the private baseline for all original tables and sequences.
This published example substitutes `SENTINEL_PRE007_BACKUP_DIR` for the
private path. It requires the verified absolute directory path in the local
process environment. Keep it out of version control. Do not rerun this gate.

```sh
python3 -B - <<'PY'
from os import environ
from pathlib import Path
from hashlib import sha256
import subprocess as sp
import sys

def require(ok):
    if not ok:
        raise SystemExit("Stop. Reconcile the target and committed state. No retry.")

sys.excepthook = lambda *_: print("Unconfirmed. Inspect committed state before any retry.")
folder = Path(environ["SENTINEL_PRE007_BACKUP_DIR"])
require(folder.is_absolute() and folder.is_dir())
manifest = (folder / "SHA256SUMS").read_bytes()
require(sha256(manifest).hexdigest() == "e71a8728c5bbffe7f9eee376b494d7d21ae9b94d7ca8ab7f0900ee02fbc928f8")
for entry in manifest.decode().splitlines():
    digest, name = entry.split("  ")
    require(sha256((folder / name).read_bytes()).hexdigest() == digest)
ddl = Path("migrations/007_alert_enrichment_attempts.sql").read_bytes()
require(sha256(ddl).hexdigest() == "5989b270fb45435112f12827df2e86566b62731aa2e853159775756e52d03146")
cid = "954dca63b2d4ccc0e77339711f6c4bc3f2b0863f11636cf03342020ccdebc9f1"
def psql(data, readonly=True):
    flags = "-c statement_timeout=20000 -c lock_timeout=5000"
    if readonly:
        flags += " -c default_transaction_read_only=on"
    cmd = ["docker", "--host", "unix:///var/run/docker.sock", "exec", "-i",
           "-e", "PGOPTIONS=" + flags, cid, "sh", "-ec",
           'exec psql -X -w -qAt -v ON_ERROR_STOP=1 -h /var/run/postgresql -U "$POSTGRES_USER" -d "$POSTGRES_DB"']
    return sp.run(cmd, input=data, capture_output=True, timeout=40, check=True).stdout.strip()

guard = b"""SELECT system_identifier=7608711158675828774 AND NOT pg_is_in_recovery()
 AND current_schema()='public' AND current_user::regrole::oid=(SELECT datdba FROM pg_database WHERE datname=current_database())
 AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type='client backend')
 AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database())
 AND NOT EXISTS (SELECT FROM public.clinical_alerts WHERE enrichment_status IN ('PENDING','PROCESSING','RETRY_PENDING'))
 AND to_regclass('public.alert_enrichment_attempts') IS NULL
 AND to_regtype('public.alert_enrichment_attempts') IS NULL
 AND to_regclass('public.alert_enrichment_attempts_pkey') IS NULL FROM pg_control_system();"""
snapshot = r"""BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL DateStyle='ISO, YMD';
SET LOCAL extra_float_digits=3;
SET LOCAL search_path=pg_catalog,public;
SELECT format($q$SELECT 'table',%L,count(*),encode(sha256(convert_to(coalesce(string_agg(h,'' ORDER BY h COLLATE "C"),''),'UTF8')),'hex') FROM (SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') h FROM %I.%I t) x$q$, n.nspname||'.'||c.relname,n.nspname,c.relname) FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid WHERE (n.nspname,c.relname) <> ('public','alert_enrichment_attempts') AND c.relkind='r' AND n.nspname !~ '^pg_' AND n.nspname<>'information_schema' ORDER BY n.nspname,c.relname
\gexec
SELECT format('SELECT ''seq'',%L,last_value,is_called FROM %I.%I',schemaname||'.'||sequencename,schemaname,sequencename) FROM pg_sequences WHERE schemaname !~ '^pg_' ORDER BY schemaname,sequencename
\gexec
ROLLBACK;""".encode()
expected = b"\n".join(line for line in (folder / "baseline.private").read_bytes().splitlines()
                      if line.startswith((b"table|", b"seq|")))
require(len(expected.splitlines()) == 10 and psql(snapshot) == expected)
require(psql(guard) == b"t")
psql(ddl, readonly=False)
print("007 returned successfully. Checking from new connections.")
require(psql(snapshot) == expected)
require(psql(b"""SELECT (SELECT count(*) FROM public.alert_enrichment_attempts)=0
 AND NOT relrowsecurity AND has_table_privilege(oid,'SELECT')
 AND has_table_privilege(oid,'INSERT') AND has_table_privilege(oid,'UPDATE')
 AND (SELECT count(*) FROM pg_constraint WHERE conrelid=c.oid AND convalidated AND contype IN ('p','f'))=2
 FROM pg_class c WHERE oid='public.alert_enrichment_attempts'::regclass;""") == b"t")
print("Original rows and sequences unchanged. Empty 007 table and owner rights verified.")
PY
```

Independently compare the committed columns, checks, composite key and FK
to [007](../migrations/007_alert_enrichment_attempts.sql) before proceeding.
Any failure after dispatch can leave a committed migration. Never rerun
blindly, drop the table or overwrite newer data. Reconfirm effective rights
if a different application role is introduced.

## Gate 2B New topic and initial offset

**Completed once on 29 December 2026 with separate owner approval. Do not
repeat creation or initialization.** The retained cluster and volumes matched
the baseline. No matching local application processes were observed. The new
name was unused and had zero rejection coordinates. The fixed group was
absent and had no saved positions. After creation, the client confirmed an
empty partition and no prior commit before committing offset 0 explicitly.

| Verification | Result |
| --- | --- |
| Cluster | `5L6g3nShT-eMCtK--X86sw`, local listener on port 9092 |
| New topic | `sentinel-vitals-traced-20261229-0bd61c371dd7` |
| New topic ID | `ISBdFMMRSJac_mK3xfwgtw` |
| Broker CLI | One partition, 0. Replication factor 1. Leader, replica and in-sync replica all broker 1. Earliest and log end both 0. |
| Group | `sentinel-alert-ingestion-v1`, Empty, zero members. A separate admin client saw only the new partition at offset 0. The broker CLI independently confirmed committed 0 and lag 0. |
| E6 preservation | Original topic ID `5VPVQT5iSoKOes5Z7FAruw` and end offset 4 matched before and after initialization. No E6 offset was written. |
| PostgreSQL recheck | All six original table fingerprints and four sequence states matched the protected baseline. E6 rejection intact, queue empty, zero attempt rows. |

No offset reset, event publication, application startup or inference occurred.
Before later ingestion, [recheck the recorded identity and position](operations-activation.md#normal-launch-sequence).
Stop if the position expires or changes. Never infer a safe offset from
the log end alone.

### Gate 2B execution record

The following read-only check returned zero before topic creation.

```sh
docker --host unix:///var/run/docker.sock exec -i \
  -e PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000" \
  954dca63b2d4ccc0e77339711f6c4bc3f2b0863f11636cf03342020ccdebc9f1 \
  sh -ec 'exec psql -X -w -qAt -v ON_ERROR_STOP=1 -h /var/run/postgresql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT count(*) FROM public.ingestion_rejections
WHERE source_topic='sentinel-vitals-traced-20261229-0bd61c371dd7';
SQL
```

**Already executed.** The following block ran once from the repository root.
It uses the installed
Kafka client and the manual-assignment pattern from [bootstrap](../deploy/demo.py).
It does not invoke the demo bootstrap or subscribe to a topic.

```sh
env -i PATH="$PATH" HOME="$HOME" ../.sentinel-phase12-venv/bin/python -B - <<'PY'
from contextlib import closing
import logging, sys, time
from kafka import KafkaConsumer, TopicPartition, OffsetAndMetadata
from kafka.admin import KafkaAdminClient, NewTopic

logging.disable(logging.CRITICAL)
sys.excepthook = lambda *_: print("Unconfirmed Kafka result. Inspect state. Do not repeat.")
def require(ok):
    if not ok:
        raise SystemExit("Stop and reconcile. No automatic rerun.")

broker = "localhost:9092"
topic = "sentinel-vitals-traced-20261229-0bd61c371dd7"
group = "sentinel-alert-ingestion-v1"
tp = TopicPartition(topic, 0)
zero = {tp: 0}
def verify_cluster(admin):
    info = admin.describe_cluster()
    (node,) = info["brokers"]
    require(info["cluster_id"] == "5L6g3nShT-eMCtK--X86sw")
    require(node["host"] == "localhost" and node["port"] == 9092)
def absent(admin):
    require(all(g != group for g, _ in admin.list_consumer_groups()))

with closing(KafkaAdminClient(bootstrap_servers=broker, request_timeout_ms=15000)) as admin:
    verify_cluster(admin)
    absent(admin)
    names = admin.list_topics()
    require("sentinel-vitals-controlled-20261218-e6-4ec48cc" in names and topic not in names)
    require(not admin.list_consumer_group_offsets(group))
    admin.create_topics([NewTopic(topic, 1, 1)], timeout_ms=10000)
    deadline = time.monotonic() + 15
    while True:
        require(time.monotonic() < deadline)
        if topic in admin.list_topics():
            (meta,) = admin.describe_topics([topic])
            if not meta["error_code"] and meta["partitions"]:
                (part,) = meta["partitions"]
                require(part["partition"] == 0 and part["replicas"] == [1])
                if not part["error_code"] and part["leader"] == 1 and part["isr"] == [1]:
                    break
        time.sleep(0.25)
    print("New single partition verified. Checking position.")
    c = KafkaConsumer(bootstrap_servers=broker, group_id=group,
                      enable_auto_commit=False, auto_offset_reset="none",
                      allow_auto_create_topics=False, request_timeout_ms=30000)
    try:
        c.assign([tp])
        require(c.beginning_offsets([tp]) == zero and c.end_offsets([tp]) == zero)
        require(c.committed(tp, timeout_ms=10000) is None)
        absent(admin)
        require(not admin.list_consumer_group_offsets(group))
        require(c.end_offsets([tp]) == zero)
        c.commit(offsets={tp: OffsetAndMetadata(0, "", -1)}, timeout_ms=10000)
        require(c.committed(tp, timeout_ms=10000) == 0)
    finally:
        c.close(autocommit=False, timeout_ms=2000)

with closing(KafkaAdminClient(bootstrap_servers=broker, request_timeout_ms=15000)) as observer:
    verify_cluster(observer)
    saved = observer.list_consumer_group_offsets(group)
    require(set(saved) == {tp} and saved[tp].offset == 0)
    (state,) = observer.describe_consumer_groups([group])
    require(state.state == "Empty" and not state.members)
    print("Independent offset 0 readback, group empty.")
PY
```

Independently check the broker from the verified container. Record the
new topic ID. Require one healthy partition 0, earliest = latest = committed
= 0, lag 0, no members, and the existing E6 topic ID unchanged. Confirm
the E6 partition still ends at 4. If any command fails, leave both topics
untouched and reconcile before any further action.

```sh
(
  set -eu
  kexec() {
    tool=$1
    shift
    docker --host unix:///var/run/docker.sock exec f98769db81f58f86d68041af42d2a2b863db33f14710b02a8b20a48ba87b0d57 \
      "/opt/kafka/bin/$tool" --bootstrap-server localhost:9092 "$@"
  }
  new=sentinel-vitals-traced-20261229-0bd61c371dd7
  old=sentinel-vitals-controlled-20261218-e6-4ec48cc
  kexec kafka-topics.sh --describe --topic "$new"
  kexec kafka-get-offsets.sh --topic "$new" --time earliest
  kexec kafka-get-offsets.sh --topic "$new" --time latest
  kexec kafka-consumer-groups.sh --describe --group sentinel-alert-ingestion-v1
  kexec kafka-consumer-groups.sh --describe --group sentinel-alert-ingestion-v1 --members --verbose
  kexec kafka-topics.sh --describe --topic "$old"
  kexec kafka-get-offsets.sh --topic "$old" --time latest
)
```

The historical E6 topic ID was `5VPVQT5iSoKOes5Z7FAruw`. A partial result
such as a created topic with an unconfirmed offset needs a new decision.
Do not delete topics or reset any position. Stop after verification. The
[application launch](operations-activation.md#normal-launch-sequence),
publication and model use are separate approval gates.
