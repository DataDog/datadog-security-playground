import ipaddress
import os
import random
import re
import time
from http import HTTPStatus
from typing import TYPE_CHECKING
from urllib.parse import quote

import httpx

from traffic_generator.core.model import (
    DATADOG_SITE,
    PUBLIC_TEST_SOURCE_IP,
    AppSecBlockedError,
    Scenario,
    Step,
    StepSummary,
    appsec_attacker_unblock_link,
    datadog_app_host,
    get_client,
)
from traffic_generator.core.registry import register

if TYPE_CHECKING:
    from collections.abc import Callable

DEFAULT_TRIGGER_ATTEMPTS = 20
DEFAULT_TRIGGER_INTERVAL_SECONDS = 0.5
DEFAULT_POLL_INTERVAL_SECONDS = 10.0
DEFAULT_POLL_TIMEOUT_SECONDS = 600.0
SCANNER_USER_AGENT = "dd-test-scanner-log"
BASELINE_USER_AGENT = "dogfooding-aab-baseline/1.0"
PROBE_USER_AGENT = "dogfooding-aab-probe/1.0"
CLEANUP_TIMEOUT_SECONDS = 10.0
SUPPORTED_DATADOG_SITES = frozenset(
    {
        "datadoghq.com",
        "us3.datadoghq.com",
        "us5.datadoghq.com",
        "datadoghq.eu",
        "ap1.datadoghq.com",
        "ap2.datadoghq.com",
        "ddog-gov.com",
        "datad0g.com",
    }
)

# Attacker IPs use 11.51.100.0/24 for synthetic X-Forwarded-For test traffic
# in a dedicated test org (chosen inside 11.0.0.0/8 to match
# random_public_ipv4() in model.py, because AAP safeguards all RFC 5737
# documentation ranges and refuses to add them to the denylist).
ATTACKER_IP_NETWORK = ipaddress.IPv4Network("11.51.100.0/24")
ATTACKER_IP_PREFIX = "11.51.100."
# Benign IPs remain in RFC 5737 TEST-NET-3 (never blocked).
BENIGN_IP_NETWORK = ipaddress.IPv4Network("203.0.113.0/24")
RFC5737_BENIGN_PREFIX = "203.0.113."

DATADOG_BLOCK_TITLE_MARKERS = (
    "you've been blocked",
    "you&#39;ve been blocked",
    "you&#x27;ve been blocked",
    "you&apos;ve been blocked",
)
DATADOG_HTML_ATTRIBUTION_RE = re.compile(
    r"security\s+provided\s+by\s+<a\b[^>]*>\s*datadog\s*</a>"
)


def is_datadog_appsec_block_response(response: httpx.Response | None) -> bool:
    """Return True only for HTTP 403 responses carrying Datadog AppSec attribution."""
    if response is None or response.status_code != HTTPStatus.FORBIDDEN:
        return False

    content_type = response.headers.get("content-type", "").lower()
    if (
        content_type
        and "application/json" not in content_type
        and "text/html" not in content_type
    ):
        return False

    try:
        body = response.text.lower()
    except httpx.ResponseNotRead:
        try:
            response.read()
            body = response.text.lower()
        except httpx.HTTPError:
            return False

    has_title = any(marker in body for marker in DATADOG_BLOCK_TITLE_MARKERS)
    has_attribution = (
        "security provided by datadog" in body
        or DATADOG_HTML_ATTRIBUTION_RE.search(body) is not None
    )
    return has_title and has_attribution


def is_allowed_attacker_ip(ip: str) -> bool:
    """Return True if *ip* is a host IPv4 address in 11.51.100.1-254."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return addr in ATTACKER_IP_NETWORK and addr.packed[-1] not in (0, 255)


def random_attacker_ip() -> str:
    """Return a random host IPv4 address in 11.51.100.1-254.

    Uses 11.51.100.0/24 as synthetic X-Forwarded-For test traffic in a
    dedicated test org (inside 11.0.0.0/8 to match random_public_ipv4(),
    because AAP safeguards RFC 5737 ranges and refuses to block them).
    Never returns
    PUBLIC_TEST_SOURCE_IP.
    """
    rng = random.SystemRandom()
    while True:
        octet = rng.randrange(1, 255)
        candidate = f"{ATTACKER_IP_PREFIX}{octet}"
        if candidate != PUBLIC_TEST_SOURCE_IP:
            return candidate


def random_rfc5737_benign_ip() -> str:
    """Return a random host IPv4 address in RFC 5737 TEST-NET-3 (203.0.113.1-254)."""
    octet = random.SystemRandom().randrange(1, 255)
    return f"{RFC5737_BENIGN_PREFIX}{octet}"


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_non_negative_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def cleanup_denylist_ip(
    attacker_ip: str,
    *,
    post: Callable[..., httpx.Response] | None = None,
) -> tuple[bool, str]:
    """Attempt best-effort denylist expiration for an IP when credentials are set."""
    api_key = os.getenv("DD_API_KEY", "").strip()
    app_key = os.getenv("DD_APP_KEY", "").strip()
    if not api_key or not app_key:
        return (
            False,
            "Automatic expiry in 15-20 minutes (export DD_API_KEY and DD_APP_KEY "
            "for best-effort immediate cleanup).",
        )

    dd_site = os.getenv("DD_SITE", DATADOG_SITE).strip() or DATADOG_SITE
    if dd_site not in SUPPORTED_DATADOG_SITES:
        return (
            False,
            f"Best-effort denylist cleanup skipped: unsupported DD_SITE '{dd_site}'. "
            "Use the Unblock IP link or wait 15-20 minutes for automatic expiry.",
        )
    url = f"https://api.{dd_site}/api/unstable/remote_config/products/asm/data"
    payload = {
        "data": {
            "type": "ip_with_expiration",
            "meta": {"rule_data": "blocked_ips"},
            "attributes": {
                "value": attacker_ip,
                "expiration": int(time.time()),
            },
        },
    }
    headers = {
        "DD-API-KEY": api_key,
        "DD-APPLICATION-KEY": app_key,
        "Content-Type": "application/json",
    }

    http_post = post or httpx.post
    try:
        response = http_post(
            url,
            headers=headers,
            json=payload,
            timeout=CLEANUP_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as error:
        return (
            False,
            f"Best-effort denylist cleanup skipped ({error}); IP expires "
            "automatically in 15-20 minutes.",
        )

    if HTTPStatus.OK <= response.status_code < HTTPStatus.MULTIPLE_CHOICES:
        return (
            True,
            f"Best-effort denylist cleanup succeeded for `{attacker_ip}`.",
        )

    return (
        False,
        f"Best-effort denylist cleanup returned HTTP {response.status_code}; "
        "use the Unblock IP link or wait 15-20 minutes for automatic expiry.",
    )


@register
class AutomatedIpBlockingScenario(Scenario):
    """Validate AAP automated IP blocking end to end.

    Sends security scanner traffic with a synthetic X-Forwarded-For attacker
    IP in 11.51.100.0/24 (chosen inside 11.0.0.0/8 to match
    random_public_ipv4(), because AAP safeguards RFC 5737 documentation
    ranges), then polls `/health` until Datadog AAP automatically blocks the
    attacker with HTTP 403 while an independent RFC 5737 TEST-NET-3 benign IP
    (203.0.113.0/24) keeps receiving HTTP 200. Dedicated test org only (run
    `assets/aap-blocking/create-rule.sh` first; never run against org2).
    """

    name = "automated_ip_blocking"
    display_name = "Automated IP Blocking (/health)"

    def __init__(self) -> None:
        """Initialize per-run attacker/benign IP addresses and HTTP client slots."""
        self.attacker_ip: str = ""
        self.benign_ip: str = ""
        self.attacker_client: httpx.Client | None = None
        self.benign_client: httpx.Client | None = None
        self._baseline_ok: bool = False
        self._trigger_ok: bool = False

    def current_source_ip(self) -> str:
        return self.attacker_ip or self.source_ip

    def before(self) -> None:
        self.attacker_ip = random_attacker_ip()
        self.benign_ip = random_rfc5737_benign_ip()
        self.attacker_client = get_client(
            headers={"X-Forwarded-For": self.attacker_ip},
        )
        self.benign_client = get_client(
            headers={"X-Forwarded-For": self.benign_ip},
        )
        self._baseline_ok = False
        self._trigger_ok = False

    def after(self) -> None:
        if self.attacker_client is not None:
            self.attacker_client.close()
            self.attacker_client = None
        if self.benign_client is not None:
            self.benign_client.close()
            self.benign_client = None

    def steps(self) -> tuple[Step, ...]:
        return (
            self.verify_baseline_access,
            self.trigger_scanner_detection_rule,
            self.wait_for_automated_ip_block,
        )

    def resolve_service_name(self) -> str | None:
        if self.benign_client is None:
            return None
        try:
            health_response = self.benign_client.get(
                "/health",
                headers={"User-Agent": BASELINE_USER_AGENT},
            )
        except AppSecBlockedError, httpx.HTTPError:
            return None
        return self._extract_service_name(health_response)

    def datadog_link(self, *, service_name: str | None) -> str | None:
        terms = ["@appsec.blocked:true"]
        if self.attacker_ip:
            terms.append(f"@http.client_ip:{self.attacker_ip}")
        if service_name is not None:
            terms.append(f"service:{service_name}")
        query = quote(" ".join(terms), safe="")
        return (
            f"https://{datadog_app_host()}/security/appsec/investigate/traces"
            f"?query={query}"
        )

    def _require_clients(self) -> tuple[httpx.Client, httpx.Client]:
        if self.attacker_client is None or self.benign_client is None:
            msg = "Scenario clients are not initialized; call before() first."
            raise RuntimeError(msg)
        return self.attacker_client, self.benign_client

    def _probe_baseline(
        self,
        client: httpx.Client,
        *,
        label: str,
        ip: str,
    ) -> StepSummary | None:
        try:
            response = client.get(
                "/health",
                headers={"User-Agent": BASELINE_USER_AGENT},
            )
        except AppSecBlockedError:
            return StepSummary(
                outcome="failure",
                summary=(
                    f"{label} IP `{ip}` is already blocked before triggering the rule."
                ),
                meta={"unblock_link": appsec_attacker_unblock_link(ip)},
            )
        except httpx.HTTPError as error:
            return StepSummary(
                outcome="failure",
                summary=f"Failed to reach `/health` from {label.lower()} IP: {error}",
            )

        if response.status_code == HTTPStatus.FORBIDDEN:
            return StepSummary(
                outcome="failure",
                summary=(
                    f"{label} IP `{ip}` received HTTP 403 before triggering the rule."
                ),
                meta={"unblock_link": appsec_attacker_unblock_link(ip)},
            )
        if response.status_code != HTTPStatus.OK:
            return StepSummary(
                outcome="failure",
                summary=(
                    f"Baseline request from {label.lower()} IP `{ip}` returned "
                    f"HTTP {response.status_code} (expected 200)."
                ),
            )
        return None

    def verify_baseline_access(self) -> StepSummary:
        """Verify baseline access before triggering automated blocking.

        Confirm `/health` returns HTTP 200 for both the attacker IP
        (11.51.100.0/24) and the independent RFC 5737 benign IP (203.0.113.0/24)
        before sending scanner traffic.
        """
        attacker_client, benign_client = self._require_clients()

        attacker_failure = self._probe_baseline(
            attacker_client,
            label="Attacker",
            ip=self.attacker_ip,
        )
        if attacker_failure is not None:
            return attacker_failure

        benign_failure = self._probe_baseline(
            benign_client,
            label="Benign",
            ip=self.benign_ip,
        )
        if benign_failure is not None:
            return benign_failure

        self._baseline_ok = True
        return StepSummary(
            outcome="success",
            summary=(
                f"Baseline access verified: attacker `{self.attacker_ip}` and "
                f"benign `{self.benign_ip}` both received HTTP 200 on `/health`."
            ),
        )

    def trigger_scanner_detection_rule(self) -> StepSummary:
        """Send security scanner traffic to trigger the AAP blocking rule.

        Send requests with `User-Agent: dd-test-scanner-log` from the
        11.51.100.0/24 attacker IP so the custom AAP rule emits a signal and
        adds the IP to the denylist.
        """
        if not self._baseline_ok:
            return StepSummary(
                outcome="failure",
                summary="Skipped scanner traffic because baseline access failed.",
            )

        attacker_client, _ = self._require_clients()
        attempts = _env_int(
            "DOGFOODING_AAB_TRIGGER_ATTEMPTS",
            DEFAULT_TRIGGER_ATTEMPTS,
        )
        interval = _env_non_negative_float(
            "DOGFOODING_AAB_TRIGGER_INTERVAL_SECONDS",
            DEFAULT_TRIGGER_INTERVAL_SECONDS,
        )

        sent = 0
        non_ok = 0
        for idx in range(attempts):
            probe_status, probe_error = self._send_scanner_request(attacker_client)
            if probe_error is not None:
                return StepSummary(
                    outcome="failure",
                    summary=f"Scanner request failed: {probe_error}",
                )

            sent += 1
            if probe_status == "blocked":
                self._trigger_ok = True
                return StepSummary(
                    outcome="success",
                    summary=(
                        f"Sent {sent} scanner requests from `{self.attacker_ip}` "
                        "(AppSec block observed during trigger phase)."
                    ),
                )
            if probe_status != "ok":
                non_ok += 1

            if idx + 1 < attempts and interval > 0:
                time.sleep(interval)

        if non_ok:
            return StepSummary(
                outcome="failure",
                summary=(
                    f"`/health` returned unexpected non-200 for {non_ok} of "
                    f"{sent} scanner requests."
                ),
            )

        self._trigger_ok = True
        return StepSummary(
            outcome="success",
            summary=(
                f"Sent {sent} security scanner requests (`{SCANNER_USER_AGENT}`) "
                f"from `{self.attacker_ip}` to `/health`."
            ),
        )

    @staticmethod
    def _send_scanner_request(
        attacker_client: httpx.Client,
    ) -> tuple[str, str | None]:
        try:
            response = attacker_client.get(
                "/health",
                headers={"User-Agent": SCANNER_USER_AGENT},
            )
        except AppSecBlockedError as error:
            if is_datadog_appsec_block_response(error.response):
                return "blocked", None
            return "non_ok", None
        except httpx.HTTPError as error:
            return "error", str(error)

        if is_datadog_appsec_block_response(response):
            return "blocked", None
        if response.status_code == HTTPStatus.OK:
            return "ok", None
        return "non_ok", None

    def _poll_until_blocked(
        self,
        attacker_client: httpx.Client,
        *,
        poll_interval: float,
        poll_timeout: float,
    ) -> tuple[bool, int, float, str | None, bool]:
        started_at = time.monotonic()
        polls = 0
        unrecognized_403_seen = False
        while True:
            polls += 1
            try:
                response = attacker_client.get(
                    "/health",
                    headers={"User-Agent": PROBE_USER_AGENT},
                )
            except AppSecBlockedError as error:
                if is_datadog_appsec_block_response(error.response):
                    return True, polls, time.monotonic() - started_at, None, False
                unrecognized_403_seen = True
                response = None
            except httpx.HTTPError as error:
                return (
                    False,
                    polls,
                    time.monotonic() - started_at,
                    str(error),
                    unrecognized_403_seen,
                )

            if response is not None:
                if is_datadog_appsec_block_response(response):
                    return True, polls, time.monotonic() - started_at, None, False
                if response.status_code == HTTPStatus.FORBIDDEN:
                    unrecognized_403_seen = True

            elapsed = time.monotonic() - started_at
            if elapsed >= poll_timeout:
                return False, polls, elapsed, None, unrecognized_403_seen

            sleep_for = min(poll_interval, poll_timeout - elapsed)
            if sleep_for > 0:
                time.sleep(sleep_for)

    def _verify_benign_allowed(
        self,
        benign_client: httpx.Client,
        *,
        unblock_link: str,
    ) -> StepSummary | None:
        try:
            benign_resp = benign_client.get(
                "/health",
                headers={"User-Agent": PROBE_USER_AGENT},
            )
        except AppSecBlockedError:
            return StepSummary(
                outcome="failure",
                summary=(
                    f"Benign IP `{self.benign_ip}` was also blocked by AppSec. "
                    "Verify `DD_TRACE_CLIENT_IP_HEADER=x-forwarded-for` is "
                    "configured on the test API."
                ),
                meta={"unblock_link": unblock_link},
            )
        except httpx.HTTPError as error:
            return StepSummary(
                outcome="failure",
                summary=(
                    f"Attacker `{self.attacker_ip}` was blocked, but benign "
                    f"check failed: {error}"
                ),
                meta={"unblock_link": unblock_link},
            )

        if benign_resp.status_code != HTTPStatus.OK:
            return StepSummary(
                outcome="failure",
                summary=(
                    f"Attacker `{self.attacker_ip}` was blocked, but benign IP "
                    f"`{self.benign_ip}` returned HTTP {benign_resp.status_code} "
                    "(expected 200)."
                ),
                meta={"unblock_link": unblock_link},
            )
        return None

    def wait_for_automated_ip_block(self) -> StepSummary:
        """Poll until attacker IP is blocked (403) while benign IP stays allowed (200).

        Sends clean requests without the scanner User-Agent (typical wait: 1-3
        minutes for rule evaluation and Remote Configuration propagation).
        """
        if not self._trigger_ok:
            return StepSummary(
                outcome="failure",
                summary="Skipped polling because scanner trigger step failed.",
            )

        attacker_client, benign_client = self._require_clients()
        poll_interval = _env_non_negative_float(
            "DOGFOODING_AAB_POLL_INTERVAL_SECONDS",
            DEFAULT_POLL_INTERVAL_SECONDS,
        )
        poll_timeout = _env_non_negative_float(
            "DOGFOODING_AAB_POLL_TIMEOUT_SECONDS",
            DEFAULT_POLL_TIMEOUT_SECONDS,
        )
        unblock_link = appsec_attacker_unblock_link(self.attacker_ip)

        blocked, polls, elapsed, poll_error, unrecognized_403_seen = (
            self._poll_until_blocked(
                attacker_client,
                poll_interval=poll_interval,
                poll_timeout=poll_timeout,
            )
        )
        if poll_error is not None:
            return StepSummary(
                outcome="failure",
                summary=(
                    f"Polling request failed for `{self.attacker_ip}`: {poll_error}"
                ),
            )

        if not blocked:
            extra_note = (
                " Received HTTP 403 without Datadog AppSec block markers "
                "(origin/proxy 403 is not treated as an AAP automated block)."
                if unrecognized_403_seen
                else ""
            )
            return StepSummary(
                outcome="failure",
                summary=(
                    f"Timed out after {poll_timeout:.0f}s ({polls} polls) waiting "
                    f"for `{self.attacker_ip}` to be blocked by Datadog AppSec."
                    f"{extra_note} Confirm the custom rule exists "
                    "(`assets/aap-blocking/create-rule.sh`), "
                    "`DD_TRACE_CLIENT_IP_HEADER=x-forwarded-for` is set, and "
                    "Remote Configuration is enabled for both the org and API key."
                ),
            )

        benign_failure = self._verify_benign_allowed(
            benign_client,
            unblock_link=unblock_link,
        )
        if benign_failure is not None:
            return benign_failure

        _, cleanup_note = cleanup_denylist_ip(self.attacker_ip)
        poll_word = "poll" if polls == 1 else "polls"
        return StepSummary(
            outcome="success",
            summary=(
                f"Automated IP blocking verified in {elapsed:.1f}s "
                f"({polls} {poll_word}): attacker `{self.attacker_ip}` received "
                f"HTTP 403 while benign `{self.benign_ip}` received HTTP 200. "
                f"{cleanup_note}"
            ),
            meta={"unblock_link": unblock_link},
        )
