from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, Thread
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from traffic_generator.core import registry
from traffic_generator.web.catalog import (
    CatalogPayload,
    build_catalog,
    build_catalog_payload,
)

if TYPE_CHECKING:
    from traffic_generator.core.model import Scenario, StepExecutionResult

Outcome = Literal["success", "failure"]
RunStatus = Literal["running", "completed", "failed"]

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"
_MAX_RUN_HISTORY = 100
_MAX_ACTIVE_RUNS = 10

app = FastAPI(
    title="AppSec Dogfooding",
    description="Scenario catalog and execution console.",
)
app.mount(
    "/dogfooding/static",
    StaticFiles(directory=STATIC_DIR),
    name="dogfooding-static",
)

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


class ScenarioStepRunPayload(TypedDict):
    step_id: str
    step_display_name: str
    step_description: str
    duration_ms: int
    outcome: Outcome
    summary: str
    unblock_link: str | None


class ScenarioRunPayload(TypedDict):
    scenario_name: str
    outcome: Outcome
    datadog_link: str | None
    step_results: list[ScenarioStepRunPayload]


class ScenarioRunStatusPayload(TypedDict):
    run_id: str
    scenario_name: str
    status: RunStatus
    outcome: Outcome | None
    datadog_link: str | None
    step_results: list[ScenarioStepRunPayload]
    error: str | None


def _empty_step_results() -> list[ScenarioStepRunPayload]:
    return []


@dataclass(slots=True)
class _RunRecord:
    run_id: str
    scenario_name: str
    status: RunStatus = "running"
    outcome: Outcome | None = None
    datadog_link: str | None = None
    step_results: list[ScenarioStepRunPayload] = field(
        default_factory=_empty_step_results
    )
    error: str | None = None

    def as_payload(self) -> ScenarioRunStatusPayload:
        return {
            "run_id": self.run_id,
            "scenario_name": self.scenario_name,
            "status": self.status,
            "outcome": self.outcome,
            "datadog_link": self.datadog_link,
            "step_results": list(self.step_results),
            "error": self.error,
        }


_RUNS: OrderedDict[str, _RunRecord] = OrderedDict()
_RUNS_LOCK = Lock()


def _overall_outcome(step_outcomes: tuple[str, ...]) -> Outcome:
    if not step_outcomes:
        return "success"
    if any(outcome == "failure" for outcome in step_outcomes):
        return "failure"
    return "success"


def _unblock_link(meta: object | None) -> str | None:
    if not isinstance(meta, dict):
        return None

    meta_object = cast("dict[str, object]", meta)
    link = meta_object.get("unblock_link")
    if not isinstance(link, str):
        return None

    return link or None


def _serialize_step_result(
    step_result: StepExecutionResult,
) -> ScenarioStepRunPayload:
    return {
        "step_id": step_result.step_id,
        "step_display_name": step_result.step_display_name,
        "step_description": step_result.step_description,
        "duration_ms": step_result.duration_ms,
        "outcome": step_result.outcome,
        "summary": step_result.summary,
        "unblock_link": _unblock_link(step_result.meta),
    }


def _evict_finished_runs_if_needed() -> None:
    while len(_RUNS) > _MAX_RUN_HISTORY:
        finished_key = next(
            (key for key, record in _RUNS.items() if record.status != "running"),
            None,
        )
        if finished_key is None:
            break
        del _RUNS[finished_key]


def _execute_run_in_background(
    run_id: str,
    scenario_name: str,
    scenario_class: type[Scenario],
) -> None:
    def _on_step_complete(step_result: StepExecutionResult) -> None:
        serialized = _serialize_step_result(step_result)
        with _RUNS_LOCK:
            record = _RUNS.get(run_id)
            if record is not None:
                record.step_results.append(serialized)

    try:
        run_result = scenario_class().execute(on_step_complete=_on_step_complete)
    except Exception as error:  # noqa: BLE001
        with _RUNS_LOCK:
            record = _RUNS.get(run_id)
            if record is not None:
                record.status = "failed"
                record.outcome = "failure"
                record.error = f"Failed to run scenario '{scenario_name}': {error}"
            _evict_finished_runs_if_needed()
        return

    step_results = [
        _serialize_step_result(step_result) for step_result in run_result.step_results
    ]
    outcomes = tuple(step_result.outcome for step_result in run_result.step_results)
    with _RUNS_LOCK:
        record = _RUNS.get(run_id)
        if record is not None:
            record.step_results = step_results
            record.datadog_link = run_result.datadog_link
            record.outcome = _overall_outcome(outcomes)
            record.status = "completed"
        _evict_finished_runs_if_needed()


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/dogfooding")


@app.get("/dogfooding", response_class=HTMLResponse, include_in_schema=False)
def dogfooding_catalog_page(request: Request) -> HTMLResponse:
    catalog = build_catalog()
    template_context: dict[str, Any] = {
        "request": request,
        "global_scenarios": catalog.global_scenarios,
        "groups": catalog.groups,
    }
    return templates.TemplateResponse(
        request,
        "dogfooding/index.html",
        template_context,
    )


@app.get("/dogfooding/api/catalog")
def dogfooding_catalog_api() -> CatalogPayload:
    return build_catalog_payload()


@app.post("/dogfooding/api/scenarios/{scenario_name}/run")
def dogfooding_scenario_run_api(scenario_name: str) -> ScenarioRunPayload:
    registry.load_scenarios()
    try:
        scenario_class = registry.by_name(scenario_name)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    try:
        run_result = scenario_class().execute()
    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to run scenario '{scenario_name}': {error}",
        ) from error

    step_results = [
        _serialize_step_result(step_result) for step_result in run_result.step_results
    ]
    outcomes = tuple(step_result.outcome for step_result in run_result.step_results)
    return {
        "scenario_name": run_result.scenario_name,
        "outcome": _overall_outcome(outcomes),
        "datadog_link": run_result.datadog_link,
        "step_results": step_results,
    }


@app.post(
    "/dogfooding/api/scenarios/{scenario_name}/runs",
    status_code=status.HTTP_202_ACCEPTED,
)
def dogfooding_scenario_start_run_api(
    scenario_name: str,
) -> ScenarioRunStatusPayload:
    registry.load_scenarios()
    try:
        scenario_class = registry.by_name(scenario_name)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error

    run_id = uuid4().hex
    record = _RunRecord(run_id=run_id, scenario_name=scenario_class.scenario_name())
    with _RUNS_LOCK:
        active_runs = sum(
            1 for existing in _RUNS.values() if existing.status == "running"
        )
        if active_runs >= _MAX_ACTIVE_RUNS:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"Too many active scenario runs (limit: {_MAX_ACTIVE_RUNS}). "
                    "Wait for an in-progress run to finish."
                ),
            )
        _RUNS[run_id] = record
        _evict_finished_runs_if_needed()
        initial_payload = record.as_payload()

    worker = Thread(
        target=_execute_run_in_background,
        args=(run_id, scenario_class.scenario_name(), scenario_class),
        daemon=True,
    )
    worker.start()
    return initial_payload


@app.get("/dogfooding/api/runs/{run_id}")
def dogfooding_scenario_run_status_api(run_id: str) -> ScenarioRunStatusPayload:
    with _RUNS_LOCK:
        record = _RUNS.get(run_id)
        if record is None:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown run '{run_id}'.",
            )
        return record.as_payload()
