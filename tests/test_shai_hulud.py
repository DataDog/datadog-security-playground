"""
Tests for the shai-hulud scenario.

Runs the shai-hulud detonation via the app_client /inject endpoint and verifies
that the agent detects the worm's stages by checking rule IDs in received events.
"""

import logging
import time

import pytest
from rich.console import Console
from rich.table import Table

from runtime_security_server import EventServer

logger = logging.getLogger("tests.shai-hulud")
console = Console()

# Rules we expect to always trigger. Start conservative and expand
# based on observations from initial CI runs.
REQUIRED_RULES: set[str] = {
    "find_credentials",  # credential file discovery
    "trufflehog_executed",  # secret scanning
    "net_util_exfiltration_v2",  # exfiltration POST
}

# Rules we believe should trigger but won't fail the test if missing.
# Promotes to REQUIRED_RULES once confirmed stable in CI.
OPTIONAL_RULES: set[str] = {
    "bulk_credential_harvesting",
    "aws_imds",
    "net_util_in_container_v3",
    "new_binary_execution_in_container_v2",
}

# Rules for the worm's persistence and propagation stages, added in default rules
# 1.73.0 (security-monitoring #9302, #9303). Optional until 1.73.0 and Agent 7.87.0
# are released to customers, then move them to REQUIRED_RULES.
PENDING_RELEASE_RULES: set[str] = {
    "ci_workflow_write_package_install",  # planted GitHub Actions workflow
    "package_publish_from_package_install",  # republish from inside the install
}

EVENT_TIMEOUT = 90  # seconds to wait for events after triggering scenario

# shai-hulud scenario steps
SCENARIO_STEPS = [
    "/scenarios/shai-hulud/detonate.sh"
]


def _print_event_summary(server: EventServer) -> None:
    """Print all received events for debugging/discovery."""
    events = server.event_store.get_all_events()
    rule_ids = server.event_store.get_rule_ids()

    table = Table(title="Received Security Events", show_header=True, header_style="bold cyan")
    table.add_column("#", style="dim", width=4)
    table.add_column("Rule ID", style="yellow")
    table.add_column("Process", style="green")

    if not events:
        table.add_row("-", "(no events received)", "-")
    else:
        for i, event in enumerate(events, 1):
            process_info = "-"
            process_name = "?"
            if "process" in event.data:
                process_context = event.data["process"]
                if "executable" in process_context:
                    executable = process_context["executable"]
                    if "path" in executable:
                        process_name = executable["path"]
                    elif "name" in executable:
                        process_name = executable["name"]
                if process_name == "?" and "comm" in process_context:
                    process_name = process_context["comm"]
                process_info = f"{process_name} (pid={process_context.get('pid', '?')})"
            table.add_row(str(i), event.rule_id or "(none)", process_info)

    console.print(table)
    console.print(f"\nUnique rule IDs triggered: {sorted(rule_ids)}")


class TestShaiHulud:
    """Tests for the shai-hulud scenario detections."""

    def test_shai_hulud_detections(self, test_server: EventServer, app_client):
        """
        Run the shai-hulud scenario and verify detections.

        Steps:
        1. Execute each scenario step via /inject
        2. Wait for security events
        3. Assert expected rule IDs were triggered
        """
        for i, cmd in enumerate(SCENARIO_STEPS, 1):
            logger.info(f"Step {i}/{len(SCENARIO_STEPS)}: {cmd[:80]}")
            try:
                app_client.inject(cmd)
            except Exception as e:
                logger.warning(f"Step {i} failed: {e}")
            time.sleep(2)

        logger.info(f"Scenario complete. Waiting up to {EVENT_TIMEOUT}s for security events...")
        deadline = time.time() + EVENT_TIMEOUT
        while time.time() < deadline:
            triggered = test_server.event_store.get_rule_ids()
            if REQUIRED_RULES.issubset(triggered):
                logger.info("All required rules triggered!")
                break
            time.sleep(2)

        _print_event_summary(test_server)

        triggered = test_server.event_store.get_rule_ids()

        for label, rules in (("Optional", OPTIONAL_RULES), ("Pending-release", PENDING_RELEASE_RULES)):
            missing = rules - triggered
            if missing:
                logger.warning(f"{label} rules NOT triggered: {sorted(missing)}")
            hit = rules & triggered
            if hit:
                logger.info(f"{label} rules triggered: {sorted(hit)}")

        missing_required = REQUIRED_RULES - triggered
        if missing_required:
            pytest.fail(
                f"Required rules were NOT triggered within {EVENT_TIMEOUT}s.\n"
                f"  Required:  {sorted(REQUIRED_RULES)}\n"
                f"  Triggered: {sorted(triggered)}\n"
                f"  Missing:   {sorted(missing_required)}\n"
                f"\n"
                f"Check the event summary above for all received events."
            )
