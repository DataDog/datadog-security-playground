import ipaddress
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from traffic_generator.core.model import (
    PUBLIC_TEST_SOURCE_IP,
    appsec_attacker_unblock_link,
    datadog_app_host,
    raise_if_block_response,
)
from traffic_generator.core.scenarios.automated_blocking import (
    ATTACKER_IP_NETWORK,
    BENIGN_IP_NETWORK,
    SCANNER_USER_AGENT,
    AutomatedIpBlockingScenario,
    cleanup_denylist_ip,
    is_allowed_attacker_ip,
    random_attacker_ip,
    random_rfc5737_benign_ip,
)
from traffic_generator.web import app as web_app_module
from traffic_generator.web.app import app
from traffic_generator.web.catalog import build_catalog_payload

if TYPE_CHECKING:
    from collections.abc import Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_RULE_PATH = REPO_ROOT / "assets" / "aap-blocking" / "backend-rule.json"
CREATE_RULE_SCRIPT = REPO_ROOT / "assets" / "aap-blocking" / "create-rule.sh"
DELETE_RULE_SCRIPT = REPO_ROOT / "assets" / "aap-blocking" / "delete-rule.sh"
DETONATE_SCRIPT = REPO_ROOT / "scenarios" / "aap-automated-blocking" / "detonate.sh"

ATTACKER_NET = ipaddress.IPv4Network("11.51.100.0/24")
BENIGN_NET = ipaddress.IPv4Network("203.0.113.0/24")

BLOCK_HTML = (
    "<!DOCTYPE html><html><head><title>You've been blocked</title></head>"
    "<body><h1>You've been blocked</h1>"
    "<footer>Security provided by "
    '<a href="https://www.datadoghq.com/product/application-security-monitoring/">'
    "Datadog</a></footer></body></html>"
)
BLOCK_JSON = json.dumps(
    {
        "errors": [
            {
                "title": "You've been blocked",
                "detail": (
                    "Sorry, you cannot access this page. Please contact the "
                    "customer service team. Security provided by Datadog."
                ),
            }
        ]
    }
)
GENERIC_BLOCK_TITLE_HTML = (
    "<html><head><title>You've been blocked</title></head>"
    "<body><h1>You've been blocked</h1>"
    "<p>Blocked by corporate reverse proxy</p></body></html>"
)
PROXY_JSON_WITH_DD_DOMAIN = json.dumps(
    {
        "error": "You've been blocked by the proxy access policy",
        "upstream": "https://status.datadoghq.com",
    }
)


def _make_mock_client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    headers: dict[str, str] | None = None,
) -> httpx.Client:
    request_headers = {"X-Forwarded-For": PUBLIC_TEST_SOURCE_IP}
    if headers is not None:
        request_headers.update(headers)
    return httpx.Client(
        base_url="http://test-api.local",
        headers=request_headers,
        transport=httpx.MockTransport(handler),
        event_hooks={"response": [raise_if_block_response]},
    )


def _assert_all_allowed_ips(seen_xff: list[str]) -> None:
    assert seen_xff, "Expected at least one outbound request"
    for xff in seen_xff:
        addr = ipaddress.IPv4Address(xff)
        assert addr in ATTACKER_NET or addr in BENIGN_NET, (
            f"Unexpected X-Forwarded-For outside allowed ranges: {xff}"
        )
        assert xff != PUBLIC_TEST_SOURCE_IP


class TestAutomatedBlockingIpHelpers(unittest.TestCase):
    def test_allowed_ip_ranges_and_isolation(self) -> None:
        assert ATTACKER_IP_NETWORK == ATTACKER_NET
        assert BENIGN_IP_NETWORK == BENIGN_NET
        assert is_allowed_attacker_ip("11.51.100.1")
        assert is_allowed_attacker_ip("11.51.100.254")
        assert not is_allowed_attacker_ip("11.51.100.0")
        assert not is_allowed_attacker_ip("11.51.100.255")
        assert not is_allowed_attacker_ip("198.51.100.10")
        assert not is_allowed_attacker_ip("203.0.113.10")
        assert not is_allowed_attacker_ip("not-an-ip")

        for _ in range(50):
            attacker = random_attacker_ip()
            benign = random_rfc5737_benign_ip()
            attacker_addr = ipaddress.IPv4Address(attacker)
            benign_addr = ipaddress.IPv4Address(benign)

            assert attacker_addr in ATTACKER_NET
            assert is_allowed_attacker_ip(attacker)
            assert attacker_addr.packed[-1] not in (0, 255)
            assert benign_addr in BENIGN_NET
            assert benign_addr.packed[-1] not in (0, 255)
            assert attacker != PUBLIC_TEST_SOURCE_IP
            assert benign != PUBLIC_TEST_SOURCE_IP

    def test_regional_datadog_app_host_and_links(self) -> None:
        expected = {
            "datadoghq.com": "app.datadoghq.com",
            "datadoghq.eu": "app.datadoghq.eu",
            "ddog-gov.com": "app.ddog-gov.com",
            "us3.datadoghq.com": "us3.datadoghq.com",
            "us5.datadoghq.com": "us5.datadoghq.com",
            "ap1.datadoghq.com": "ap1.datadoghq.com",
            "app.datadoghq.com": "app.datadoghq.com",
        }
        for site, host in expected.items():
            assert datadog_app_host(site) == host
            unblock = appsec_attacker_unblock_link("11.51.100.7", site=site)
            assert unblock.startswith(f"https://{host}/security/appsec/")

            with patch.dict(os.environ, {"DD_SITE": site}):
                scenario = AutomatedIpBlockingScenario()
                scenario.attacker_ip = "11.51.100.7"
                link = scenario.datadog_link(service_name="appsec-dogfooding-api-demo")
                assert link is not None
                assert link.startswith(f"https://{host}/security/appsec/investigate/")


class TestCatalogAndGroupRegistration(unittest.TestCase):
    def test_protection_group_and_scenario_registered(self) -> None:
        catalog = build_catalog_payload()
        groups_by_name = {group["name"]: group for group in catalog["groups"]}

        assert "Protection" in groups_by_name
        assert "ThreatDetection" in groups_by_name
        assert "RaspDetection" in groups_by_name
        assert "AccountTakeover" in groups_by_name

        protection = groups_by_name["Protection"]
        assert protection["display_name"] == "Protection"
        scenarios_by_name = {
            scenario["name"]: scenario for scenario in protection["scenarios"]
        }
        assert "automated_ip_blocking" in scenarios_by_name

        step_ids = [
            step["id"] for step in scenarios_by_name["automated_ip_blocking"]["steps"]
        ]
        assert step_ids == [
            "verify_baseline_access",
            "trigger_scanner_detection_rule",
            "wait_for_automated_ip_block",
        ]


class TestAutomatedIpBlockingScenario(unittest.TestCase):
    def setUp(self) -> None:
        self._env_patch = patch.dict(
            os.environ,
            {
                "DOGFOODING_AAB_TRIGGER_ATTEMPTS": "3",
                "DOGFOODING_AAB_TRIGGER_INTERVAL_SECONDS": "0",
                "DOGFOODING_AAB_POLL_INTERVAL_SECONDS": "0.01",
                "DOGFOODING_AAB_POLL_TIMEOUT_SECONDS": "0.05",
                "DD_API_KEY": "",
                "DD_APP_KEY": "",
            },
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()

    def test_happy_path_blocks_attacker_allows_benign_and_only_uses_allowed_ips(
        self,
    ) -> None:
        scanner_hits = 0
        attacker_polls = 0
        seen_xff: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal scanner_hits, attacker_polls
            xff = request.headers.get("x-forwarded-for", "")
            seen_xff.append(xff)
            ua = request.headers.get("user-agent", "")

            if ua == SCANNER_USER_AGENT:
                scanner_hits += 1
                return httpx.Response(HTTPStatus.OK, json={"status": "ok"})

            if xff.startswith("11.51.100.") and scanner_hits >= 3:
                attacker_polls += 1
                if attacker_polls >= 2:
                    return httpx.Response(
                        HTTPStatus.FORBIDDEN,
                        headers={"content-type": "text/html"},
                        text=BLOCK_HTML,
                    )

            return httpx.Response(
                HTTPStatus.OK,
                json={"status": "ok", "service_name": "appsec-dogfooding-api-tester"},
            )

        def fake_get_client(*, headers: dict[str, str] | None = None) -> httpx.Client:
            return _make_mock_client(handler, headers=headers)

        with (
            patch(
                "traffic_generator.core.scenarios.automated_blocking.get_client",
                side_effect=fake_get_client,
            ),
            patch(
                "traffic_generator.core.model.get_client",
                side_effect=fake_get_client,
            ),
        ):
            scenario = AutomatedIpBlockingScenario()
            result = scenario.execute()

        _assert_all_allowed_ips(seen_xff)
        assert result.succeeded
        assert scanner_hits == 3
        assert attacker_polls == 2
        assert len(result.step_results) == 3
        wait_step = result.step_results[2]
        assert wait_step.outcome == "success"
        assert isinstance(wait_step.meta, dict)
        assert scenario.attacker_ip in wait_step.meta["unblock_link"]
        assert result.datadog_link is not None
        assert "appsec.blocked" in result.datadog_link
        assert scenario.attacker_ip in result.datadog_link
        assert "appsec-dogfooding-api-tester" in result.datadog_link

    def test_plain_origin_403_does_not_report_success(self) -> None:
        scanner_done = False
        seen_xff: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal scanner_done
            xff = request.headers.get("x-forwarded-for", "")
            seen_xff.append(xff)
            ua = request.headers.get("user-agent", "")

            if ua == SCANNER_USER_AGENT:
                scanner_done = True
                return httpx.Response(HTTPStatus.OK, json={"status": "ok"})

            if scanner_done and xff.startswith("11.51.100."):
                return httpx.Response(
                    HTTPStatus.FORBIDDEN,
                    headers={"content-type": "text/plain"},
                    text="Forbidden by origin reverse proxy",
                )

            return httpx.Response(HTTPStatus.OK, json={"status": "ok"})

        def fake_get_client(*, headers: dict[str, str] | None = None) -> httpx.Client:
            return _make_mock_client(handler, headers=headers)

        with (
            patch(
                "traffic_generator.core.scenarios.automated_blocking.get_client",
                side_effect=fake_get_client,
            ),
            patch(
                "traffic_generator.core.model.get_client",
                side_effect=fake_get_client,
            ),
            patch(
                "traffic_generator.core.scenarios.automated_blocking.cleanup_denylist_ip"
            ) as mock_cleanup,
        ):
            result = AutomatedIpBlockingScenario().execute()

        _assert_all_allowed_ips(seen_xff)
        assert not result.succeeded
        wait_step = result.step_results[2]
        assert wait_step.outcome == "failure"
        assert "without Datadog AppSec block markers" in wait_step.summary
        mock_cleanup.assert_not_called()

    def test_lab_accepts_datadog_json_and_html_and_rejects_unattributed_title(
        self,
    ) -> None:
        cases = [
            ("application/json", BLOCK_JSON, True),
            ("text/html; charset=utf-8", BLOCK_HTML, True),
            ("text/html; charset=utf-8", GENERIC_BLOCK_TITLE_HTML, False),
            ("application/json", PROXY_JSON_WITH_DD_DOMAIN, False),
        ]
        for content_type, body, expect_success in cases:
            scanner_done = False

            def handler(
                request: httpx.Request,
                ct: str = content_type,
                b: str = body,
            ) -> httpx.Response:
                nonlocal scanner_done
                xff = request.headers.get("x-forwarded-for", "")
                ua = request.headers.get("user-agent", "")
                if ua == SCANNER_USER_AGENT:
                    scanner_done = True
                    return httpx.Response(HTTPStatus.OK, json={"status": "ok"})
                if scanner_done and xff.startswith("11.51.100."):
                    return httpx.Response(
                        HTTPStatus.FORBIDDEN,
                        headers={"content-type": ct},
                        text=b,
                    )
                return httpx.Response(HTTPStatus.OK, json={"status": "ok"})

            def fake_get_client(
                *,
                headers: dict[str, str] | None = None,
                fn: Callable[[httpx.Request], httpx.Response] = handler,
            ) -> httpx.Client:
                return _make_mock_client(fn, headers=headers)

            with (
                patch(
                    "traffic_generator.core.scenarios.automated_blocking.get_client",
                    side_effect=fake_get_client,
                ),
                patch(
                    "traffic_generator.core.model.get_client",
                    side_effect=fake_get_client,
                ),
                patch(
                    "traffic_generator.core.scenarios.automated_blocking.cleanup_denylist_ip",
                    return_value=(False, "skipped"),
                ) as mock_cleanup,
            ):
                result = AutomatedIpBlockingScenario().execute()

            assert result.succeeded is expect_success, (
                f"Expected succeeded={expect_success} for {content_type}: {body}"
            )
            if not expect_success:
                mock_cleanup.assert_not_called()

    def test_timeout_returns_actionable_failure(self) -> None:
        seen_xff: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_xff.append(request.headers.get("x-forwarded-for", ""))
            return httpx.Response(HTTPStatus.OK, json={"status": "ok"})

        def fake_get_client(*, headers: dict[str, str] | None = None) -> httpx.Client:
            return _make_mock_client(handler, headers=headers)

        with (
            patch(
                "traffic_generator.core.scenarios.automated_blocking.get_client",
                side_effect=fake_get_client,
            ),
            patch(
                "traffic_generator.core.model.get_client",
                side_effect=fake_get_client,
            ),
        ):
            result = AutomatedIpBlockingScenario().execute()

        _assert_all_allowed_ips(seen_xff)
        assert not result.succeeded
        assert result.step_results[0].outcome == "success"
        assert result.step_results[1].outcome == "success"
        wait_step = result.step_results[2]
        assert wait_step.outcome == "failure"
        assert "Timed out" in wait_step.summary
        assert "DD_TRACE_CLIENT_IP_HEADER" in wait_step.summary

    def test_benign_also_blocked_fails_with_unblock_link(self) -> None:
        scanner_done = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal scanner_done
            ua = request.headers.get("user-agent", "")
            if ua == SCANNER_USER_AGENT:
                scanner_done = True
                return httpx.Response(HTTPStatus.OK, json={"status": "ok"})
            if scanner_done:
                return httpx.Response(
                    HTTPStatus.FORBIDDEN,
                    headers={"content-type": "text/html"},
                    text=BLOCK_HTML,
                )
            return httpx.Response(HTTPStatus.OK, json={"status": "ok"})

        def fake_get_client(*, headers: dict[str, str] | None = None) -> httpx.Client:
            return _make_mock_client(handler, headers=headers)

        with (
            patch(
                "traffic_generator.core.scenarios.automated_blocking.get_client",
                side_effect=fake_get_client,
            ),
            patch(
                "traffic_generator.core.model.get_client",
                side_effect=fake_get_client,
            ),
        ):
            result = AutomatedIpBlockingScenario().execute()

        assert not result.succeeded
        wait_step = result.step_results[2]
        assert wait_step.outcome == "failure"
        assert "Benign IP" in wait_step.summary
        assert "DD_TRACE_CLIENT_IP_HEADER" in wait_step.summary
        assert isinstance(wait_step.meta, dict)
        assert "unblock_link" in wait_step.meta


class TestDenylistCleanup(unittest.TestCase):
    def test_skips_when_keys_missing(self) -> None:
        called = False

        def fake_post(*_args: object, **_kwargs: object) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(HTTPStatus.OK)

        with patch.dict(os.environ, {"DD_API_KEY": "", "DD_APP_KEY": ""}):
            ok, note = cleanup_denylist_ip("11.51.100.42", post=fake_post)

        assert not ok
        assert not called
        assert "15-20 minutes" in note

    def test_posts_expiration_when_keys_present(self) -> None:
        captured: dict[str, object] = {}

        def fake_post(
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
            timeout: float,
        ) -> httpx.Response:
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            captured["timeout"] = timeout
            return httpx.Response(HTTPStatus.OK)

        with patch.dict(
            os.environ,
            {
                "DD_API_KEY": "test-api-key",
                "DD_APP_KEY": "test-app-key",
                "DD_SITE": "datadoghq.eu",
            },
        ):
            ok, note = cleanup_denylist_ip("11.51.100.42", post=fake_post)

        assert ok
        assert "succeeded" in note
        assert captured["url"] == (
            "https://api.datadoghq.eu/api/unstable/remote_config/products/asm/data"
        )
        payload = captured["json"]
        assert isinstance(payload, dict)
        data = payload["data"]
        assert isinstance(data, dict)
        assert data["type"] == "ip_with_expiration"
        assert data["meta"] == {"rule_data": "blocked_ips"}
        assert data["attributes"]["value"] == "11.51.100.42"
        assert isinstance(data["attributes"]["expiration"], int)

    def test_handles_api_failure_without_raising(self) -> None:
        def failing_post(*_args: object, **_kwargs: object) -> httpx.Response:
            msg = "network unreachable"
            raise httpx.ConnectError(msg)

        with patch.dict(
            os.environ,
            {"DD_API_KEY": "test-api-key", "DD_APP_KEY": "test-app-key"},
        ):
            ok, note = cleanup_denylist_ip("11.51.100.42", post=failing_post)

        assert not ok
        assert "15-20 minutes" in note

    def test_rejects_unsupported_dd_site_without_sending_credentials(self) -> None:
        called = False

        def fake_post(*_args: object, **_kwargs: object) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(HTTPStatus.OK)

        with patch.dict(
            os.environ,
            {
                "DD_API_KEY": "test-api-key",
                "DD_APP_KEY": "test-app-key",
                "DD_SITE": "example.org",
            },
        ):
            ok, note = cleanup_denylist_ip("11.51.100.42", post=fake_post)

        assert not ok
        assert not called
        assert "unsupported DD_SITE" in note


class TestWebAsyncRunEndpoints(unittest.TestCase):
    def test_async_runs_sync_run_and_404_handling(self) -> None:
        scanner_seen = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal scanner_seen
            xff = request.headers.get("x-forwarded-for", "")
            ua = request.headers.get("user-agent", "")
            if ua == SCANNER_USER_AGENT:
                scanner_seen = True
                return httpx.Response(HTTPStatus.OK, json={"status": "ok"})
            if scanner_seen and xff.startswith("11.51.100."):
                return httpx.Response(
                    HTTPStatus.FORBIDDEN,
                    headers={"content-type": "text/html"},
                    text=BLOCK_HTML,
                )
            return httpx.Response(
                HTTPStatus.OK,
                json={"service_name": "appsec-dogfooding-api-webtest"},
            )

        def fake_get_client(*, headers: dict[str, str] | None = None) -> httpx.Client:
            return _make_mock_client(handler, headers=headers)

        env = {
            "DOGFOODING_AAB_TRIGGER_ATTEMPTS": "2",
            "DOGFOODING_AAB_TRIGGER_INTERVAL_SECONDS": "0",
            "DOGFOODING_AAB_POLL_INTERVAL_SECONDS": "0.01",
            "DOGFOODING_AAB_POLL_TIMEOUT_SECONDS": "1.0",
            "DD_API_KEY": "",
            "DD_APP_KEY": "",
        }

        with (
            patch.dict(os.environ, env),
            patch(
                "traffic_generator.core.scenarios.automated_blocking.get_client",
                side_effect=fake_get_client,
            ),
            patch(
                "traffic_generator.core.model.get_client",
                side_effect=fake_get_client,
            ),
            TestClient(app) as client,
        ):
            start_resp = client.post(
                "/dogfooding/api/scenarios/automated_ip_blocking/runs"
            )
            assert start_resp.status_code == HTTPStatus.ACCEPTED
            started = start_resp.json()
            run_id = started["run_id"]
            assert run_id

            final_payload = started
            deadline = time.monotonic() + 5.0
            while final_payload["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.02)
                poll_resp = client.get(f"/dogfooding/api/runs/{run_id}")
                assert poll_resp.status_code == HTTPStatus.OK
                final_payload = poll_resp.json()

            assert final_payload["status"] == "completed"
            assert final_payload["outcome"] == "success"
            assert len(final_payload["step_results"]) == 3
            assert final_payload["step_results"][2]["unblock_link"] is not None

            scanner_seen = False
            sync_resp = client.post(
                "/dogfooding/api/scenarios/automated_ip_blocking/run"
            )
            assert sync_resp.status_code == HTTPStatus.OK
            sync_payload = sync_resp.json()
            assert sync_payload["outcome"] == "success"
            assert len(sync_payload["step_results"]) == 3

            page_resp = client.get("/dogfooding")
            assert page_resp.status_code == HTTPStatus.OK
            assert "Protection" in page_resp.text
            assert "Automated IP Blocking (/health)" in page_resp.text

            assert (
                client.post("/dogfooding/api/scenarios/does_not_exist/runs").status_code
                == HTTPStatus.NOT_FOUND
            )
            assert (
                client.post("/dogfooding/api/scenarios/does_not_exist/run").status_code
                == HTTPStatus.NOT_FOUND
            )
            assert (
                client.get("/dogfooding/api/runs/missing-run-id").status_code
                == HTTPStatus.NOT_FOUND
            )

    def test_active_run_limit_and_intermediate_progress_polling(self) -> None:
        entered_step3 = threading.Event()
        release_step3 = threading.Event()
        scanner_seen = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal scanner_seen
            xff = request.headers.get("x-forwarded-for", "")
            ua = request.headers.get("user-agent", "")
            if ua == SCANNER_USER_AGENT:
                scanner_seen = True
                return httpx.Response(HTTPStatus.OK, json={"status": "ok"})
            if scanner_seen and xff.startswith("11.51.100."):
                entered_step3.set()
                release_step3.wait(timeout=5.0)
                return httpx.Response(
                    HTTPStatus.FORBIDDEN,
                    headers={"content-type": "text/html"},
                    text=BLOCK_HTML,
                )
            return httpx.Response(
                HTTPStatus.OK,
                json={"service_name": "appsec-dogfooding-api-captest"},
            )

        def fake_get_client(*, headers: dict[str, str] | None = None) -> httpx.Client:
            return _make_mock_client(handler, headers=headers)

        env = {
            "DOGFOODING_AAB_TRIGGER_ATTEMPTS": "1",
            "DOGFOODING_AAB_TRIGGER_INTERVAL_SECONDS": "0",
            "DOGFOODING_AAB_POLL_INTERVAL_SECONDS": "0.01",
            "DOGFOODING_AAB_POLL_TIMEOUT_SECONDS": "5.0",
            "DD_API_KEY": "",
            "DD_APP_KEY": "",
        }

        with (
            patch.dict(os.environ, env),
            patch.object(web_app_module, "_MAX_ACTIVE_RUNS", 1),
            patch.object(web_app_module, "_MAX_RUN_HISTORY", 1),
            patch(
                "traffic_generator.core.scenarios.automated_blocking.get_client",
                side_effect=fake_get_client,
            ),
            patch(
                "traffic_generator.core.model.get_client",
                side_effect=fake_get_client,
            ),
            TestClient(app) as client,
        ):
            try:
                first_resp = client.post(
                    "/dogfooding/api/scenarios/automated_ip_blocking/runs"
                )
                assert first_resp.status_code == HTTPStatus.ACCEPTED
                run_id = first_resp.json()["run_id"]

                assert entered_step3.wait(timeout=5.0), (
                    "Scenario did not reach step 3 within timeout"
                )

                # Intermediate progress shows steps 1-2 finished while step 3 runs
                mid_resp = client.get(f"/dogfooding/api/runs/{run_id}")
                assert mid_resp.status_code == HTTPStatus.OK
                mid_payload = mid_resp.json()
                assert mid_payload["status"] == "running"
                assert [s["step_id"] for s in mid_payload["step_results"]] == [
                    "verify_baseline_access",
                    "trigger_scanner_detection_rule",
                ]

                # Second concurrent run rejected with 429 while active run stays visible
                second_resp = client.post(
                    "/dogfooding/api/scenarios/automated_ip_blocking/runs"
                )
                assert second_resp.status_code == HTTPStatus.TOO_MANY_REQUESTS

                still_visible = client.get(f"/dogfooding/api/runs/{run_id}")
                assert still_visible.status_code == HTTPStatus.OK
                assert still_visible.json()["status"] == "running"
            finally:
                release_step3.set()

            deadline = time.monotonic() + 5.0
            final_payload = client.get(f"/dogfooding/api/runs/{run_id}").json()
            while final_payload["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.02)
                final_payload = client.get(f"/dogfooding/api/runs/{run_id}").json()

            assert final_payload["status"] == "completed"
            assert final_payload["outcome"] == "success"
            assert len(final_payload["step_results"]) == 3


class TestBackendRuleSchema(unittest.TestCase):
    def test_backend_rule_json_invariants(self) -> None:
        rule = json.loads(BACKEND_RULE_PATH.read_text(encoding="utf-8"))

        assert rule["type"] == "application_security"
        assert rule["isEnabled"] is True
        assert "purpose:aab-e2e-test" in rule["tags"]

        queries = rule["queries"]
        assert len(queries) == 1
        query = queries[0]
        assert "playground-app" in query["query"]
        assert "appsec-dogfooding-api-*" in query["query"]
        assert "@http.client_ip:11.51.100.*" in query["query"]
        assert query["groupByFields"] == ["@http.client_ip"]
        assert "dataSource" not in query

        cases = rule["cases"]
        assert len(cases) > 0
        for case in cases:
            actions = case.get("actions")
            assert isinstance(actions, list)
            assert len(actions) > 0
            block_actions = [a for a in actions if a.get("type") == "block_ip"]
            assert len(block_actions) > 0
            for action in block_actions:
                duration = action["options"]["duration"]
                assert duration == 900
                assert duration > 0


class _RuleStubHandler(BaseHTTPRequestHandler):
    state: ClassVar[dict[str, Any]] = {}

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
        return

    def _send_json(self, code: int, payload: object) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record_headers(self) -> None:
        self.state.setdefault("headers", []).append(
            {k.lower(): v for k, v in self.headers.items()}
        )

    def _current_user_payload(self) -> dict[str, Any]:
        if "current_user_payload" in self.state:
            return self.state["current_user_payload"]
        org_id = self.state.get("current_org_id", "pub-123")
        org_name = self.state.get("org_name", "aab-sandbox-test")
        return {
            "data": {
                "id": "user-uuid-1",
                "type": "users",
                "relationships": {"org": {"data": {"id": org_id, "type": "orgs"}}},
            },
            "included": [
                {
                    "id": org_id,
                    "type": "orgs",
                    "attributes": {"name": org_name, "public_id": org_id},
                }
            ],
        }

    def do_GET(self) -> None:
        self._record_headers()
        parsed = urlparse(self.path)
        self.state["requests"].append(("GET", parsed.path, parsed.query))
        if parsed.path == "/api/v2/current_user":
            if self.state["org_status"] != 200:
                self._send_json(self.state["org_status"], {"errors": ["forbidden"]})
                return
            self._send_json(200, self._current_user_payload())
            return
        if parsed.path == "/api/v2/security_monitoring/rules":
            qs = parse_qs(parsed.query)
            page_num = int(qs.get("page[number]", ["0"])[0])
            page_size = int(qs.get("page[size]", ["100"])[0])
            start = page_num * page_size
            chunk = self.state["rules"][start : start + page_size]
            self._send_json(200, {"data": chunk})
            return
        self._send_json(404, {"errors": ["not found"]})

    def do_POST(self) -> None:
        self._record_headers()
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        self.state["requests"].append(("POST", self.path, ""))
        new_rule = {"id": "rule-created-1", **payload}
        self.state["rules"].append(new_rule)
        self._send_json(201, new_rule)

    def do_PUT(self) -> None:
        self._record_headers()
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        self.state["requests"].append(("PUT", self.path, ""))
        self.state["put_payloads"].append(payload)
        rule_id = self.path.rsplit("/", 1)[-1]
        self._send_json(200, {"id": rule_id, **payload})

    def do_DELETE(self) -> None:
        self._record_headers()
        self.state["requests"].append(("DELETE", self.path, ""))
        rule_id = self.path.rsplit("/", 1)[-1]
        before = len(self.state["rules"])
        self.state["rules"] = [r for r in self.state["rules"] if r.get("id") != rule_id]
        if len(self.state["rules"]) < before:
            self.send_response(204)
            self.end_headers()
        else:
            self._send_json(404, {"errors": ["not found"]})


class TestRuleAndDetonateScripts(unittest.TestCase):
    def _start_stub_server(
        self,
        handler_cls: type[BaseHTTPRequestHandler],
    ) -> tuple[ThreadingHTTPServer, str]:
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address[:2]
        return server, f"http://{host}:{port}"

    def _run_script(
        self,
        script: Path,
        args: list[str],
        env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [str(script), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_rule_scripts_reject_non_loopback_base_url_and_bad_site(self) -> None:
        base_env = {
            **os.environ,
            "DD_API_KEY": "stub-api",
            "DD_APP_KEY": "stub-app",
            "DD_SITE": "datadoghq.com",
            "DD_TEST_ORG_ID": "pub-123",
        }
        for script in (CREATE_RULE_SCRIPT, DELETE_RULE_SCRIPT):
            bad_url = self._run_script(
                script,
                [],
                {**base_env, "DD_API_BASE_URL": "https://evil.example.com"},
            )
            assert bad_url.returncode != 0
            assert "restricted to loopback" in bad_url.stderr

            for bad in ("datadoghq.com/evil", "example.org"):
                bad_site = self._run_script(
                    script,
                    [],
                    {**base_env, "DD_SITE": bad, "DD_API_BASE_URL": ""},
                )
                assert bad_site.returncode != 0
                assert "not a supported Datadog site" in bad_site.stderr

        bad_detonate_site = self._run_script(
            DETONATE_SCRIPT,
            ["--attacker-ip", "11.51.100.10", "--benign-ip", "203.0.113.10"],
            {**base_env, "DD_SITE": "example.org"},
        )
        assert bad_detonate_site.returncode != 0
        assert "not a supported Datadog site" in bad_detonate_site.stderr

        # RFC 5737 TEST-NET-2 is safeguarded by AAP and must be rejected as attacker IP
        safeguarded_attacker = self._run_script(
            DETONATE_SCRIPT,
            ["--attacker-ip", "198.51.100.10", "--benign-ip", "203.0.113.10"],
            base_env,
        )
        assert safeguarded_attacker.returncode != 0
        assert "11.51.100.1-254" in safeguarded_attacker.stderr

    def test_standalone_detonate_ignores_prefix_env_overrides(self) -> None:
        request_count = 0

        class CountingHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
                return

            def do_GET(self) -> None:
                nonlocal request_count
                request_count += 1
                self.send_response(200)
                self.end_headers()

        server, base_url = self._start_stub_server(CountingHandler)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                standalone = Path(tmpdir) / "detonate.sh"
                shutil.copy2(DETONATE_SCRIPT, standalone)
                env = {
                    **os.environ,
                    "AAP_ATTACKER_IP_PREFIX": "192.0.2",
                    "AAP_BENIGN_IP_PREFIX": "192.0.2",
                }
                for attacker_ip, benign_ip, expected_err in (
                    ("192.0.2.42", "203.0.113.10", "11.51.100.1-254"),
                    ("11.51.100.10", "192.0.2.43", "203.0.113.1-254"),
                ):
                    res = self._run_script(
                        standalone,
                        [
                            "--target",
                            base_url,
                            "--attacker-ip",
                            attacker_ip,
                            "--benign-ip",
                            benign_ip,
                            "--attempts",
                            "1",
                            "--timeout",
                            "5",
                            "--no-cleanup",
                        ],
                        env,
                    )
                    assert res.returncode != 0
                    assert expected_err in res.stderr
            assert request_count == 0
        finally:
            server.shutdown()
            server.server_close()

    def test_rule_scripts_org_guard_fails_closed_for_create_and_delete(self) -> None:
        state: dict[str, Any] = {
            "org_name": "aab-sandbox-test",
            "org_status": 200,
            "rules": [
                {"id": "existing-1", "name": "x", "tags": ["purpose:aab-e2e-test"]}
            ],
            "requests": [],
            "put_payloads": [],
        }
        handler_cls = type("_GuardStubHandler", (_RuleStubHandler,), {"state": state})
        server, base_url = self._start_stub_server(handler_cls)
        base_env = {
            **os.environ,
            "DD_API_KEY": "stub-api",
            "DD_APP_KEY": "stub-app",
            "DD_SITE": "datadoghq.com",
            "DD_API_BASE_URL": base_url,
            "DD_TEST_ORG_ID": "",
        }
        try:
            for script in (CREATE_RULE_SCRIPT, DELETE_RULE_SCRIPT):
                state["requests"].clear()
                res_missing = self._run_script(script, [], base_env)
                assert res_missing.returncode != 0
                assert "DD_TEST_ORG_ID" in res_missing.stderr
                assert state["requests"] == []

                state["requests"].clear()
                res_mismatch = self._run_script(
                    script,
                    [],
                    {**base_env, "DD_TEST_ORG_ID": "different-org-id"},
                )
                assert res_mismatch.returncode != 0
                assert "does not match expected DD_TEST_ORG_ID" in res_mismatch.stderr
                assert not any(
                    m in ("POST", "PUT", "DELETE") for m, _, _ in state["requests"]
                )

                state["org_status"] = 403
                state["requests"].clear()
                res_err = self._run_script(
                    script,
                    [],
                    {**base_env, "DD_TEST_ORG_ID": "pub-123"},
                )
                assert res_err.returncode != 0
                assert "Failing closed" in res_err.stderr
                assert not any(
                    m in ("POST", "PUT", "DELETE") for m, _, _ in state["requests"]
                )
                state["org_status"] = 200

            state["org_name"] = "Datadog (org2)"
            state["requests"].clear()
            res_org2 = self._run_script(
                CREATE_RULE_SCRIPT,
                [],
                {**base_env, "DD_TEST_ORG_ID": "pub-123"},
            )
            assert res_org2.returncode != 0
            assert "Refusing to run against shared/production org" in res_org2.stderr
            assert not any(m in ("POST", "PUT") for m, _, _ in state["requests"])

            res_removed_flag = self._run_script(
                CREATE_RULE_SCRIPT,
                ["--allow-unverified-org"],
                {**base_env, "DD_TEST_ORG_ID": "pub-123"},
            )
            assert res_removed_flag.returncode != 0
            assert "Unknown option" in res_removed_flag.stderr
        finally:
            server.shutdown()
            server.server_close()

    def test_create_and_delete_scripts_happy_path_and_pagination(self) -> None:
        state: dict[str, Any] = {
            "org_name": "aab-sandbox-test",
            "org_status": 200,
            "rules": [],
            "requests": [],
            "put_payloads": [],
        }
        handler_cls = type("_HappyStubHandler", (_RuleStubHandler,), {"state": state})
        server, base_url = self._start_stub_server(handler_cls)
        env = {
            **os.environ,
            "DD_API_KEY": "stub-api",
            "DD_APP_KEY": "stub-app",
            "DD_SITE": "datadoghq.com",
            "DD_API_BASE_URL": base_url,
            "DD_TEST_ORG_ID": "pub-123",
        }
        try:
            res_create = self._run_script(CREATE_RULE_SCRIPT, [], env)
            assert res_create.returncode == 0, res_create.stderr
            assert (
                "Target Datadog org verified: aab-sandbox-test (org: pub-123"
                in res_create.stdout
            )
            assert any(m == "POST" for m, _, _ in state["requests"])

            state["requests"].clear()
            res_update = self._run_script(CREATE_RULE_SCRIPT, [], env)
            assert res_update.returncode == 0, res_update.stderr
            assert any(
                m == "PUT" and p.endswith("/rule-created-1")
                for m, p, _ in state["requests"]
            )
            assert "type" not in state["put_payloads"][-1]

            state["requests"].clear()
            res_skip = self._run_script(CREATE_RULE_SCRIPT, ["--skip-if-exists"], env)
            assert res_skip.returncode == 0, res_skip.stderr
            assert not any(m in ("POST", "PUT") for m, _, _ in state["requests"])

            state["rules"] = [
                {"id": f"other-{i}", "name": f"Other {i}", "tags": []}
                for i in range(100)
            ] + [
                {
                    "id": "rule-on-page-2",
                    "name": "[AAB test] Playground automated IP blocking",
                    "tags": ["purpose:aab-e2e-test"],
                }
            ]
            state["requests"].clear()
            res_delete = self._run_script(DELETE_RULE_SCRIPT, [], env)
            assert res_delete.returncode == 0, res_delete.stderr
            assert any(
                m == "DELETE" and p.endswith("/rule-on-page-2")
                for m, p, _ in state["requests"]
            )
            assert all(r["id"] != "rule-on-page-2" for r in state["rules"])

            # Verify loopback seam never receives DD-API-KEY or DD-APPLICATION-KEY
            assert state["headers"], "Expected loopback requests to be recorded"
            for hdrs in state["headers"]:
                assert "dd-api-key" not in hdrs
                assert "dd-application-key" not in hdrs
        finally:
            server.shutdown()
            server.server_close()

    def test_rule_scripts_check_authenticated_org_from_current_user(self) -> None:
        state: dict[str, Any] = {
            "org_status": 200,
            "current_user_payload": {
                "data": {
                    "id": "user-uuid-1",
                    "type": "users",
                    "relationships": {
                        "org": {"data": {"id": "child-org-id", "type": "orgs"}}
                    },
                },
                "included": [
                    {
                        "id": "other-org-id",
                        "type": "orgs",
                        "attributes": {
                            "name": "other-org",
                            "public_id": "other-pub-id",
                        },
                    },
                    {
                        "id": "child-org-id",
                        "type": "orgs",
                        "attributes": {
                            "name": "aab-child-sandbox",
                            "public_id": "child-pub-id",
                        },
                    },
                ],
            },
            "rules": [],
            "requests": [],
            "put_payloads": [],
        }
        handler_cls = type(
            "_CurrentUserOrgStubHandler", (_RuleStubHandler,), {"state": state}
        )
        server, base_url = self._start_stub_server(handler_cls)
        base_env = {
            **os.environ,
            "DD_API_KEY": "stub-api",
            "DD_APP_KEY": "stub-app",
            "DD_SITE": "datadoghq.com",
            "DD_API_BASE_URL": base_url,
        }
        try:
            # Passing another included org's ID/public_id MUST fail closed
            for wrong_id in ("other-org-id", "other-pub-id", "user-uuid-1"):
                state["requests"].clear()
                res_other = self._run_script(
                    CREATE_RULE_SCRIPT,
                    [],
                    {**base_env, "DD_TEST_ORG_ID": wrong_id},
                )
                assert res_other.returncode != 0
                assert "does not match expected DD_TEST_ORG_ID" in res_other.stderr
                assert not any(m in ("POST", "PUT") for m, _, _ in state["requests"])

            # Passing the authenticated org's public_id succeeds
            state["requests"].clear()
            res_child = self._run_script(
                CREATE_RULE_SCRIPT,
                [],
                {**base_env, "DD_TEST_ORG_ID": "child-pub-id"},
            )
            assert res_child.returncode == 0, res_child.stderr
            assert "aab-child-sandbox" in res_child.stdout
            assert any(m == "POST" for m, _, _ in state["requests"])

            # Missing relationships.org MUST fail closed
            state["current_user_payload"] = {
                "data": {"id": "user-uuid-1", "type": "users"},
                "included": [
                    {
                        "id": "child-org-id",
                        "type": "orgs",
                        "attributes": {
                            "name": "aab-child-sandbox",
                            "public_id": "child-pub-id",
                        },
                    }
                ],
            }
            res_missing_rel = self._run_script(
                CREATE_RULE_SCRIPT,
                [],
                {**base_env, "DD_TEST_ORG_ID": "child-pub-id"},
            )
            assert res_missing_rel.returncode != 0
            assert "current_user" in res_missing_rel.stderr

            # Regression: missing public_id with org2 name MUST still be rejected
            state["current_user_payload"] = {
                "data": {
                    "id": "user-uuid-1",
                    "type": "users",
                    "relationships": {
                        "org": {"data": {"id": "org2-uuid", "type": "orgs"}}
                    },
                },
                "included": [
                    {
                        "id": "org2-uuid",
                        "type": "orgs",
                        "attributes": {"name": "Datadog (org2)"},
                    }
                ],
            }
            state["requests"].clear()
            res_org2_no_pub = self._run_script(
                CREATE_RULE_SCRIPT,
                [],
                {**base_env, "DD_TEST_ORG_ID": "org2-uuid"},
            )
            assert res_org2_no_pub.returncode != 0
            assert (
                "Refusing to run against shared/production org"
                in res_org2_no_pub.stderr
            )
            assert not any(m in ("POST", "PUT") for m, _, _ in state["requests"])

            # Empty org name MUST fail closed
            state["current_user_payload"] = {
                "data": {
                    "id": "user-uuid-1",
                    "type": "users",
                    "relationships": {
                        "org": {"data": {"id": "child-org-id", "type": "orgs"}}
                    },
                },
                "included": [
                    {
                        "id": "child-org-id",
                        "type": "orgs",
                        "attributes": {"name": "", "public_id": "child-pub-id"},
                    }
                ],
            }
            state["requests"].clear()
            res_empty_name = self._run_script(
                CREATE_RULE_SCRIPT,
                [],
                {**base_env, "DD_TEST_ORG_ID": "child-pub-id"},
            )
            assert res_empty_name.returncode != 0
            assert "empty org name" in res_empty_name.stderr
            assert not any(m in ("POST", "PUT") for m, _, _ in state["requests"])
        finally:
            server.shutdown()
            server.server_close()

    def test_detonate_script_fails_fast_on_unreachable_and_preblocked_attacker(
        self,
    ) -> None:
        # 1. Unreachable target fails fast with single 000 handling (not 000000)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            unused_port = sock.getsockname()[1]

        res_unreachable = subprocess.run(  # noqa: S603
            [
                str(DETONATE_SCRIPT),
                "--target",
                f"http://127.0.0.1:{unused_port}",
                "--attacker-ip",
                "11.51.100.10",
                "--benign-ip",
                "203.0.113.10",
                "--attempts",
                "1",
                "--timeout",
                "5",
                "--no-cleanup",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_unreachable.returncode != 0
        assert "Cannot reach" in res_unreachable.stderr
        assert "000000" not in res_unreachable.stdout + res_unreachable.stderr

        # 2. Already-blocked attacker IP fails fast in preflight before Phase 1
        scanner_requests = 0

        class PreBlockedHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
                return

            def do_GET(self) -> None:
                nonlocal scanner_requests
                ua = self.headers.get("User-Agent", "")
                xff = self.headers.get("X-Forwarded-For", "")
                if ua == SCANNER_USER_AGENT:
                    scanner_requests += 1
                if xff == "11.51.100.10":
                    self.send_response(403)
                else:
                    self.send_response(200)
                self.end_headers()

        server, base_url = self._start_stub_server(PreBlockedHandler)
        try:
            res_preblocked = subprocess.run(  # noqa: S603
                [
                    str(DETONATE_SCRIPT),
                    "--target",
                    base_url,
                    "--attacker-ip",
                    "11.51.100.10",
                    "--benign-ip",
                    "203.0.113.10",
                    "--attempts",
                    "1",
                    "--timeout",
                    "5",
                    "--no-cleanup",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            assert res_preblocked.returncode != 0
            assert "already blocked (HTTP 403)" in res_preblocked.stderr
            assert "ipAttacker=11.51.100.10" in res_preblocked.stderr
            assert scanner_requests == 0
        finally:
            server.shutdown()
            server.server_close()

    def _run_detonate_phase2(
        self,
        *,
        block_content_type: str,
        block_body: str,
    ) -> subprocess.CompletedProcess[str]:
        scanner_seen = False

        class Phase2Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002, ARG002
                return

            def do_GET(self) -> None:
                nonlocal scanner_seen
                ua = self.headers.get("User-Agent", "")
                xff = self.headers.get("X-Forwarded-For", "")
                if ua == SCANNER_USER_AGENT:
                    scanner_seen = True
                    self.send_response(200)
                    self.end_headers()
                    return
                if scanner_seen and xff == "11.51.100.22":
                    encoded = block_body.encode("utf-8")
                    self.send_response(403)
                    self.send_header("Content-Type", block_content_type)
                    self.send_header("Content-Length", str(len(encoded)))
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
                self.send_response(200)
                self.end_headers()

        server, base_url = self._start_stub_server(Phase2Handler)
        try:
            return subprocess.run(  # noqa: S603
                [
                    str(DETONATE_SCRIPT),
                    "--target",
                    base_url,
                    "--attacker-ip",
                    "11.51.100.22",
                    "--benign-ip",
                    "203.0.113.22",
                    "--attempts",
                    "1",
                    "--interval",
                    "1",
                    "--timeout",
                    "1",
                    "--no-cleanup",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        finally:
            server.shutdown()
            server.server_close()

    def test_detonate_script_requires_appsec_block_markers_in_phase2(self) -> None:
        plain_res = self._run_detonate_phase2(
            block_content_type="text/plain",
            block_body="403 Forbidden by origin nginx",
        )
        assert plain_res.returncode != 0
        assert "Automated IP blocking verified!" not in plain_res.stdout
        assert "without Datadog AppSec block markers" in plain_res.stderr

        for non_appsec_ct, non_appsec_body in (
            (
                "text/html; charset=utf-8",
                "<html><body><h1>403 Forbidden</h1>"
                "<p>Contact the DatadogHQ proxy administrator</p></body></html>",
            ),
            (
                "text/html; charset=utf-8",
                "<html><body><h1>403 Forbidden</h1>"
                "<p>Your request has been blocked by the proxy access policy</p>"
                "</body></html>",
            ),
            ("text/html; charset=utf-8", GENERIC_BLOCK_TITLE_HTML),
            ("application/json", PROXY_JSON_WITH_DD_DOMAIN),
        ):
            proxy_res = self._run_detonate_phase2(
                block_content_type=non_appsec_ct,
                block_body=non_appsec_body,
            )
            assert proxy_res.returncode != 0
            assert "Automated IP blocking verified!" not in proxy_res.stdout
            assert "without Datadog AppSec block markers" in proxy_res.stderr

        for content_type, body in (
            ("text/html; charset=utf-8", BLOCK_HTML),
            ("application/json", BLOCK_JSON),
        ):
            appsec_res = self._run_detonate_phase2(
                block_content_type=content_type,
                block_body=body,
            )
            assert appsec_res.returncode == 0, appsec_res.stderr
            assert "Automated IP blocking verified!" in appsec_res.stdout


if __name__ == "__main__":
    unittest.main()
