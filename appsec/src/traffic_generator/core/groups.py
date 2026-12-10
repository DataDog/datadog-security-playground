from .model import ScenarioGroup
from .registry import register_group
from .scenarios.ato_detection import CredentialStuffingAtoScenario
from .scenarios.automated_blocking import AutomatedIpBlockingScenario
from .scenarios.rasp_detection import RaspLfiScenario, RaspShiScenario, RaspSsrfScenario
from .scenarios.threat_detection import (
    HealthCommandInjectionThreatScenario,
    HealthLfiThreatScenario,
    HealthSqlInjectionThreatScenario,
    HealthXssThreatScenario,
)


@register_group
class ThreatDetectionScenarioGroup(ScenarioGroup):
    """Ingress-only probes that should emit WAF threat-detection signals."""

    name = "ThreatDetection"
    display_name = "Threat Detection"
    scenarios = (
        HealthSqlInjectionThreatScenario,
        HealthXssThreatScenario,
        HealthCommandInjectionThreatScenario,
        HealthLfiThreatScenario,
    )


@register_group
class RaspDetectionScenarioGroup(ScenarioGroup):
    """Exploit Prevention scenarios.

    Simulate traffic that exploits real vulnerabilities that can be detected using
    App and API Protection RASP capabilities.
    """

    name = "RaspDetection"
    display_name = "RASP Detection"
    scenarios = (
        RaspSsrfScenario,
        RaspShiScenario,
        RaspLfiScenario,
    )


@register_group
class AccountTakeoverScenarioGroup(ScenarioGroup):
    """Account takeover scenarios that should emit ATO signals."""

    name = "AccountTakeover"
    display_name = "Account Takeover"
    scenarios = (CredentialStuffingAtoScenario,)


@register_group
class ProtectionScenarioGroup(ScenarioGroup):
    """Automated protection scenarios that verify active blocking responses."""

    name = "Protection"
    display_name = "Protection"
    scenarios = (AutomatedIpBlockingScenario,)
