"""No socket, browser, database or live model. Exercise both ASGI layers."""

import asyncio
import logging
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from tests import security_demo as demo


ORIGIN = "http://127.0.0.1:8765"


def browser():
    return AsyncClient(transport=ASGITransport(app=demo.create_app()), base_url=ORIGIN)


def test_home_and_private_boundary():
    async def run():
        async with browser() as client:
            home = await client.get("/")
            assert home.status_code == 200
            assert "SYNTHETIC SECURITY DEMO" in home.text
            assert home.text.count('class="Waiting"') == 6
            assert home.text.count("formaction=") == 4
            for name in ("profile", "patient", "signature", "history"):
                assert f'formaction="/run/{name}"' in home.text
            for path in ("/docs", "/openapi.json", "/redoc", "/probe"):
                assert (await client.get(path)).status_code == 404
            assert (await client.get("/run/profile")).status_code == 405
            with patch.object(demo, "run_case", new_callable=AsyncMock) as runner:
                for headers in (
                    {},
                    {"origin": "https://foreign.invalid"},
                    {"origin": ORIGIN, "host": "foreign.invalid"},
                    {"origin": ORIGIN, "authorization": "Bearer outside"},
                    [("origin", ORIGIN), ("origin", ORIGIN)],
                ):
                    assert (
                        await client.post("/run/profile", headers=headers)
                    ).status_code == 400
                client.headers["Origin"] = ORIGIN
                for path, content, status in [
                    ("/run/unknown", b"", 404),
                    ("/run/profile?patient=outside", b"", 400),
                    ("/run/profile", b'{"role":"outside"}', 400),
                    ("/probe", b"", 404),
                ]:
                    response = await client.post(path, content=content)
                    assert (
                        response.status_code == status
                        and "outside" not in response.text
                    )
                runner.assert_not_awaited()

    asyncio.run(run())


def test_concurrent_real_requests_and_redaction(caplog, capsys):
    caplog.set_level(logging.DEBUG)
    cases = [
        ("profile", 200, 1, 1, None),
        ("history", 403, 1, 0, 4),
        ("patient", 403, 0, 0, 2),
        ("signature", 401, 0, 0, 0),
    ]
    issued = []
    sign = demo.tokens.signed

    def capture(*args):
        token = sign(*args)
        issued.append(token)
        return token

    async def run():
        async with browser() as client:
            client.headers["Origin"] = ORIGIN
            with patch.object(demo.tokens, "signed", capture):
                responses = await asyncio.gather(
                    *(client.post("/run/" + case[0]) for case in cases * 2)
                )
            assert len(set(issued)) == len(responses) == 8
            for response, (case, status, agent, executor, stop) in zip(
                responses, cases * 2, strict=True
            ):
                assert response.status_code == status
                assert response.headers["cache-control"] == "no-store"
                assert (
                    "frame-ancestors 'none'"
                    in response.headers["content-security-policy"]
                )
                assert f'formaction="/run/{case}" aria-pressed="true"' in response.text
                assert f"<dd>HTTP {status}</dd>" in response.text
                assert f"Agent calls</dt><dd>{agent}</dd>" in response.text
                assert f"Executor calls</dt><dd>{executor}</dd>" in response.text
                states = [
                    item.split('"')[0]
                    for item in response.text.split('<li class="')[1:]
                ]
                expected = ["Passed"] * 6
                if stop is not None:
                    expected[stop:] = ["Stopped"] + ["Skipped"] * (5 - stop)
                assert states == expected
            return "".join(r.text + str(r.headers) for r in responses)

    visible = asyncio.run(run())
    output = capsys.readouterr()
    visible += output.out + output.err + caplog.text
    for secret in (
        *issued,
        "eyJ",
        "PRIVATE KEY",
        "Bearer ",
        demo.tokens.ISSUER,
        demo.tokens.BINDING.subject,
        "Alpha",
        "Gamma",
        "synthetic-result",
    ):
        if secret in visible:
            raise AssertionError("Private data escaped the server")


def test_decision_follows_actual_signature_not_button():
    async def run():
        async with browser() as client:
            with patch.object(demo.tokens, "signed", return_value="a.b.c"):
                response = await client.post("/run/profile", headers={"Origin": ORIGIN})
            assert response.status_code == 401
            assert 'class="Stopped">Verify token' in response.text
            assert "Agent calls</dt><dd>0</dd>" in response.text

    asyncio.run(run())


@pytest.mark.parametrize("failure", [RuntimeError, TimeoutError])
def test_generic_error_without_details(failure, caplog):
    async def run():
        async with browser() as client:
            with patch.object(
                demo, "build_probe", side_effect=failure("private detail")
            ):
                response = await client.post("/run/profile", headers={"Origin": ORIGIN})
            assert response.status_code == 503
            assert "private detail" not in response.text + caplog.text

    asyncio.run(run())


def test_fixed_launcher_without_binding_a_socket():
    with patch.object(demo.uvicorn, "run") as serve:
        demo.main()
    serve.assert_called_once()
    options = serve.call_args.kwargs
    assert (options["host"], options["port"]) == ("127.0.0.1", 8765)
    assert options["workers"] == 1 and options["limit_concurrency"] == 8
    assert not options["access_log"] and not options["proxy_headers"]
