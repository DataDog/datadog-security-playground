import ipaddress
import json
import os
import time
import unittest
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from traffic_generator.core.model import (
    PUBLIC_TEST_SOURCE_IP,
    raise_if_block_response,
)
from traffic_generator.core.scenarios.automated_blocking import (
    SCANNER_USER_AGENT,
    AutomatedIpBlockingScenario,
    cleanup_denylist_ip,
    random_rfc5737_attacker_ip,
    random_rfc5737_benign_ip,
)
from traffic_generator.web.app import app
from traffic_generator.web.catalog import build_catalog_payload

if TYPE_CHECKING:
    from collections.abc import Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_RULE_PATH = REPO_ROOT / "assets" / "aap-blocking" / "backend-rule.json"

ATTACKER_NET = ipaddress.IPv4Network("198.51.100.0/24")
BENIGN_NET = ipaddress.IPv4Network("203.0.113.0/24")

BLOCK_HTML = (
    "<html><body>You've been blocked - Security provided by Datadog</body></html>"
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


class TestAutomatedBlockingIpHelpers(unittest.TestCase):
    def test_rfc5737_ranges_and_isolation(self) -> None:
        for _ in range(50):
            attacker = random_rfc5737_attacker_ip()
            benign = random_rfc5737_benign_ip()
            attacker_addr = ipaddress.IPv4Address(attacker)
            benign_addr = ipaddress.IPv4Address(benign)

            assert attacker_addr in ATTACKER_NET
            assert attacker_addr.packed[-1] not in (0, 255)
            assert benign_addr in BENIGN_NET
            assert benign_addr.packed[-1] not in (0, 255)
            assert attacker != PUBLIC_TEST_SOURCE_IP
            assert benign != PUBLIC_TEST_SOURCE_IP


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
                "DOGFOODING_AAB_POLL_TIMEOUT_SECONDS": "0.1",
                "DD_API_KEY": "",
                "DD_APP_KEY": "",
            },
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()

    def test_happy_path_blocks_attacker_allows_benign(self) -> None:
        scanner_hits = 0
        attacker_polls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal scanner_hits, attacker_polls
            xff = request.headers.get("x-forwarded-for", "")
            ua = request.headers.get("user-agent", "")

            if request.url.path == "/health" and xff == PUBLIC_TEST_SOURCE_IP:
                return httpx.Response(
                    HTTPStatus.OK,
                    json={"service_name": "appsec-dogfooding-api-tester"},
                )

            if ua == SCANNER_USER_AGENT:
                scanner_hits += 1
                return httpx.Response(HTTPStatus.OK, json={"status": "ok"})

            if xff.startswith("198.51.100.") and scanner_hits >= 3:
                attacker_polls += 1
                if attacker_polls >= 2:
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
            scenario = AutomatedIpBlockingScenario()
            result = scenario.execute()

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

    def test_timeout_returns_actionable_failure(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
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
            ok, note = cleanup_denylist_ip("198.51.100.42", post=fake_post)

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
            ok, note = cleanup_denylist_ip("198.51.100.42", post=fake_post)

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
        assert data["attributes"]["value"] == "198.51.100.42"
        assert isinstance(data["attributes"]["expiration"], int)

    def test_handles_api_failure_without_raising(self) -> None:
        def failing_post(*_args: object, **_kwargs: object) -> httpx.Response:
            msg = "network unreachable"
            raise httpx.ConnectError(msg)

        with patch.dict(
            os.environ,
            {"DD_API_KEY": "test-api-key", "DD_APP_KEY": "test-app-key"},
        ):
            ok, note = cleanup_denylist_ip("198.51.100.42", post=failing_post)

        assert not ok
        assert "15-20 minutes" in note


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
            if scanner_seen and xff.startswith("198.51.100."):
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


if __name__ == "__main__":
    unittest.main()
