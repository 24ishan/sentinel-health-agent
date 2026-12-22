"""Offline composition only. No listener, stdio process or database."""

import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from tests import integrated_backend_demo as demo
from app.backend.orchestration.contracts import Invocation
from app.backend.services.advice_review import ReviewUnavailable


def test_report_tracks_execution_and_preserves_privacy(caplog, capsys):
    caplog.set_level(logging.INFO)
    issued = []
    original = demo.credentials

    def sign(key, subject):
        issued.append(original(key, subject))
        return issued[-1]

    with (
        patch.object(demo, "credentials", sign),
        patch.object(demo, "project_turn", wraps=demo.project_turn) as project,
        patch.object(demo, "read_alert", wraps=demo.read_alert) as read,
        patch("app.backend.orchestration.mcp_adapter.stdio_client") as stdio,
    ):
        report = asyncio.run(demo.run_offline())

    assert report.keys() == {"mode", "complete", "stages"}
    assert report["complete"] and report["mode"] == "offline"
    stages = report["stages"]
    assert [step["stage"] for step in stages] == [
        "event_validation",
        "evidence_selection",
        "private_candidate",
        "pending_read",
        "invalid_signature",
        "wrong_patient",
        "summary",
        "checkpoint_reload",
        "forbidden",
        "unsupported",
        "ambiguous",
        "checkpoint_preserved",
        "unauthorized_approval",
        "review_inspection",
        "approval",
        "duplicate_approval",
        "released_read",
        "revoked_grant",
        "revoked_read",
    ]
    rows = {step["stage"]: step for step in stages}
    assert stages[0] == dict(
        stage="event_validation", alerts=1, ignored=1, duplicates=1, invalid=1
    )
    assert rows["private_candidate"]["state"] == "PENDING"
    assert rows["approval"]["state"] == "RELEASED"
    for label in (
        "pending_read",
        "unauthorized_approval",
        "duplicate_approval",
        "revoked_read",
    ):
        assert rows[label]["result"] == "denied"
    assert (
        rows["released_read"]["result"]
        == rows["review_inspection"]["result"]
        == "matched"
    )
    assert (
        rows["checkpoint_reload"]["generation"]
        == rows["checkpoint_preserved"]["generation"]
        == 1
    )

    http = [row for row in stages if "http" in row]
    assert [(r["http"], r["profile_calls"], r["alert_reads"]) for r in http] == [
        (401, 0, 0),
        (403, 0, 0),
        (200, 1, 1),
        (403, 0, 0),
        (502, 0, 1),
        (502, 0, 1),
        (403, 0, 0),
    ]
    assert [r["grant_checks"] for r in http] == [0, 1, 1, 1, 1, 1, 1]
    base = {"stage", "http", "grant_checks", "profile_calls", "alert_reads"}
    metrics = {
        "status",
        "models",
        "steps",
        "requested",
        "attempted",
        "completed",
        "failed",
        "rejected",
    }
    for row in http:
        assert row.keys() == (base | metrics if "status" in row else base)
    turns = [row for row in http if "status" in row]
    assert [(r["status"], r["completed"], r["rejected"]) for r in turns] == [
        ("success", 2, 0),
        ("denied", 0, 1),
        ("invalid_model_output", 1, 0),
        ("invalid_model_output", 1, 0),
    ]
    assert all(t["failed"] == 0 and t["models"] in (1, 2) for t in turns)
    assert project.call_count == 4
    ids = [call.args[0] for call in project.call_args_list]
    assert len(set(ids)) == 4 and all(i.version == 4 for i in ids)
    assert project.call_args_list[0].args[1].text == "Alert: CRITICAL"
    assert all(call.args[1].text is None for call in project.call_args_list[1:])
    assert read.call_count == 3
    event = read.call_args.args[1]
    assert all(c.args[1] is event for c in read.call_args_list)
    stdio.assert_not_called()
    assert len(set(issued)) == 2
    captured = capsys.readouterr()
    visible = json.dumps(report) + captured.out + captured.err + caplog.text
    for marker in (
        *issued,
        *map(str, ids),
        str(event.event_id),
        demo.AGENT,
        demo.REVIEWER,
        demo.ORG,
        demo.PATIENT,
        demo.GUIDANCE,
        "actor-a",
        "actor-b",
        "Bearer ",
        "River Example",
        "Simulation only",
        "CRITICAL",
        "invented",
        "eyJ",
    ):
        if marker in visible:
            raise AssertionError("Sensitive value escaped the demonstration")


def test_in_process_mcp_profile_and_separate_scoped_reader():
    event, _ = demo.sample_alert()
    scope = demo.Scope(
        organization=demo.ORG,
        principal=demo.AGENT,
        patient=demo.PATIENT,
        permissions=demo.PERMISSIONS,
    )
    profile = demo.MCPExecutor(
        enabled=frozenset({demo.Tool.PROFILE}), connect=demo.local_mcp
    )
    assert (
        asyncio.run(profile(Invocation(demo.Tool.PROFILE, scope)))
        == "Fictional profile: River Example"
    )
    call = Invocation(demo.Tool.ALERTS, scope, 1)
    assert event.status in demo.read_alert(call, event)
    for update in (
        dict(patient="other"),
        dict(organization="other"),
        dict(principal="other"),
        dict(permissions=frozenset({demo.Tool.PROFILE})),
    ):
        with pytest.raises(RuntimeError):
            demo.read_alert(replace(call, scope=scope.model_copy(update=update)), event)
    with pytest.raises(RuntimeError):
        demo.read_alert(call, replace(event, patient_id="other"))


def test_generation_follows_evidence_and_abstention_stops_submission():
    event, _ = demo.sample_alert()
    for content in ("first example", "different β"):
        search = SimpleNamespace(
            search_text=AsyncMock(return_value=(demo.chunk(content),))
        )
        generated = asyncio.run(demo.generate(event, search))
        assert generated.advice.endswith(content)
        search.search_text.assert_awaited_once_with("fixture CRITICAL", limit=1)
    with (
        patch.object(demo.Guidelines, "search_text", return_value=()),
        patch.object(demo.AdviceReview, "submit") as submit,
    ):
        report = asyncio.run(demo.run_offline())
        assert not report["complete"]
        assert [r["stage"] for r in report["stages"]] == ["event_validation"]
        submit.assert_not_called()


def test_private_failure_cannot_report_release_or_leak(caplog):
    with patch.object(
        demo.AdviceReview, "inspect", side_effect=ReviewUnavailable("secret-marker")
    ):
        report = asyncio.run(demo.run_offline())
    assert not report["complete"]
    assert report["stages"][-1]["stage"] == "unauthorized_approval"
    assert "secret-marker" not in json.dumps(report) + caplog.text


def test_cancellation_propagates():
    with patch.object(demo, "generate", side_effect=asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(demo.run_offline())


def test_independent_runs_have_separate_state():
    async def run():
        return await asyncio.gather(demo.run_offline(), demo.run_offline())

    first, second = asyncio.run(run())
    assert first["complete"] and first == second
    assert first["stages"] is not second["stages"]


def test_unexpected_profile_failure_does_not_report_success():
    with patch.object(
        demo.MCPExecutor, "__call__", side_effect=RuntimeError("private-failure")
    ):
        report = asyncio.run(demo.run_offline())
    assert not report["complete"]
    assert [r["stage"] for r in report["stages"]][-1] == "wrong_patient"
    assert "private-failure" not in json.dumps(report)


def test_review_is_separate_from_alert_and_bound_to_target():
    async def scenario():
        event, _ = demo.sample_alert()
        key = demo.rsa.generate_private_key(public_exponent=65537, key_size=2048)
        host = demo.Host(key, event)
        agent = demo.credentials(key, "actor-a")
        reviewer = demo.credentials(key, "actor-b")
        call = Invocation(demo.Tool.ALERTS, await host.authorized(agent), 1)
        before = demo.read_alert(call, event)
        gate = host.review
        advice = demo.GeneratedAdvice("private synthetic candidate")
        ref = await gate.submit(host.target, advice, demo.time.monotonic() + 30)
        with pytest.raises(ReviewUnavailable):
            await gate.inspect(await host.identity(agent), ref)
        with pytest.raises(ReviewUnavailable):
            await gate.inspect(
                await host.identity(reviewer),
                replace(ref, target=replace(ref.target, patient="other")),
            )
        assert demo.read_alert(call, event) == before
        await demo.release(host, agent, reviewer, ref, advice, [])
        fresh = Invocation(demo.Tool.ALERTS, await host.authorized(agent), 1)
        assert demo.read_alert(fresh, host.event) == before
        assert advice.advice not in before

    asyncio.run(scenario())
