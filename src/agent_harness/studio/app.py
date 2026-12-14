"""Local FastAPI service over PostgreSQL and the actual P1 workflow runtime."""

from contextlib import AsyncExitStack, asynccontextmanager
from importlib.resources import files
import json
from uuid import UUID
from urllib.parse import urlparse

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import psycopg
from psycopg_pool import PoolTimeout
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from agent_harness.workflow import ApplicationSpec, WorkflowValidationError, builtin_tool_registry, compile_workflow
from agent_harness.workflow.export_schemas import workflow_schemas
from agent_harness.workflow.errors import WorkflowIssue, pointer
from .applications import ApplicationService
from .contracts import APIApplicationSpec, ApplicationMetadata, BudgetLimitUpdate, PreflightRequest, CopyApplication, DraftRestore, DraftUpdate, LayoutUpdate, RevisionCreate, RevisionSelection, RunCreate
from .budgets import BudgetService
from .events import event_stream
from .errors import StudioError
from .fixtures import FIXTURES
from .jobs import JobService
from .profiles import ModelProfiles
from .settings import StudioSettings
from .storage import Database, SchedulerLease


def create_app(settings: StudioSettings | None = None, *, tool_registry=None, model_profiles_factory=ModelProfiles):
    registry = builtin_tool_registry() if tool_registry is None else tool_registry

    @asynccontextmanager
    async def lifespan(app):
        configured = StudioSettings.from_environment() if settings is None else settings
        async with AsyncExitStack() as stack:
            database = Database(configured)
            await database.open()
            stack.push_async_callback(database.close)
            lease = SchedulerLease(configured.database_url)
            await lease.acquire()
            stack.push_async_callback(lease.close)
            profiles = model_profiles_factory(database, lease, configured)
            stack.push_async_callback(profiles.close)
            applications = ApplicationService(database, registry.catalog, profiles)
            jobs = JobService(database, lease, applications, profiles, registry, configured)
            await jobs.start()
            stack.push_async_callback(jobs.close)
            app.state.database, app.state.lease = database, lease
            app.state.applications, app.state.jobs, app.state.profiles = applications, jobs, profiles
            app.state.budgets = BudgetService(database)
            yield

    app = FastAPI(title="Agent Harness Studio", version="0.1.0", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"])

    @app.middleware("http")
    async def local_boundary(request, call_next):
        origin = request.headers.get("origin")
        if origin is not None:
            parsed = urlparse(origin)
            if parsed.scheme not in {"http", "https"} or parsed.netloc != request.headers.get("host"):
                return error_response(403, WorkflowIssue(code="origin_not_allowed", message="Only same-origin requests are accepted", field_path=""))
        if request.method in {"POST", "PUT", "PATCH"}:
            if len(await request.body()) > 2 * 1024 * 1024:
                return error_response(413, WorkflowIssue(code="request_too_large", message="Request exceeds 2 MiB", field_path=""))
        return await call_next(request)

    def error_response(status, issue, issues=None):
        payload = {"error": issue.model_dump(mode="json")}
        if issues is not None:
            payload["issues"] = [item.model_dump(mode="json") for item in issues]
        return JSONResponse(status_code=status, content=payload)

    @app.exception_handler(StudioError)
    async def studio_error(request, exc):
        return error_response(exc.status, exc.issue)

    @app.exception_handler(WorkflowValidationError)
    async def workflow_error(request, exc):
        return error_response(422, exc.issues[0], exc.issues)

    @app.exception_handler(RequestValidationError)
    async def request_error(request, exc):
        labels = {"StartNodeSpec", "GenerateNodeSpec", "ReviewNodeSpec", "ToolNodeSpec", "ConditionNodeSpec", "EndNodeSpec",
                  "object", "array", "string", "integer", "number", "boolean", "input", "node", "revision", "literal", "str", "int", "float", "bool"}
        issues = []
        for item in exc.errors():
            path, current, node_id, edge_id = [], exc.body, None, None
            for part in item["loc"]:
                if part == "body" and not path:
                    continue
                if isinstance(current, dict) and part in current:
                    path.append(part)
                    current = current[part]
                elif isinstance(current, list) and isinstance(part, int) and 0 <= part < len(current):
                    owner = path[-1]
                    path.append(part)
                    current = current[part]
                    if isinstance(current, dict) and owner == "nodes":
                        candidate = current.get("id")
                        node_id = candidate if isinstance(candidate, str) else None
                    elif isinstance(current, dict) and owner == "edges":
                        candidate = current.get("id")
                        edge_id = candidate if isinstance(candidate, str) else None
                elif part not in labels:
                    path.append(part)
            issues.append(WorkflowIssue(code="invalid_request", message=item["msg"], field_path=pointer(path), node_id=node_id, edge_id=edge_id))
        return error_response(422, issues[0], issues)

    async def storage_error(request, exc):
        return error_response(503, WorkflowIssue(code="storage_unavailable", message="PostgreSQL operation failed; no alternate storage was used", field_path="", retryable=False))

    app.add_exception_handler(psycopg.Error, storage_error)
    app.add_exception_handler(PoolTimeout, storage_error)

    @app.get("/api/v1/health")
    async def health(request: Request):
        await request.app.state.lease.check()
        async with request.app.state.database.transaction() as conn:
            row = await (await conn.execute("SELECT current_setting('server_version') AS postgres_version")).fetchone()
        return {"status": "ready", **row, "schema": "studio"}

    @app.get("/api/v1/capabilities")
    async def capabilities(request: Request):
        configured = request.app.state.jobs.settings
        return {"phase": "P5", "modes": ["simulate", "live"], "fixtures": list(FIXTURES), "nodes": ["start", "agent", "tool", "condition", "end"],
                "review_revision_execution": True, "event_transport": "sse", "live_enabled": bool(configured.live_enabled and configured.live_authorization),
                "cancellation": True, "retry": True, "cumulative_budgets": True}

    @app.get("/api/v1/schemas")
    async def schemas():
        return workflow_schemas()

    @app.get("/api/v1/tools")
    async def tools():
        return registry.catalog.model_dump(mode="json")

    @app.get("/api/v1/templates")
    async def templates():
        names = {"blank": "空白应用", "custom-role": "自定义文案助手", "tool-node": "工具节点示例", "learning": "完整学习审核模板"}
        return [{"id": key, "name": label, "executable": True, "fixture_id": "learning_revise_v1" if key == "learning" else "tools_learning_v1" if key == "tool-node" else "schema_v1",
                 "application": json.loads(files("agent_harness.studio").joinpath(f"templates/{key}.json").read_text(encoding="utf-8"))["application"]}
                for key, label in names.items()]

    @app.get("/api/v1/model-profiles")
    async def profiles(request: Request):
        return request.app.state.profiles.descriptions()

    @app.get("/api/v1/budget-accounts")
    async def budget_accounts(request: Request):
        return await request.app.state.budgets.list()

    @app.put("/api/v1/budget-accounts/{account_id}/limit")
    async def budget_limit(account_id: str, payload: BudgetLimitUpdate, request: Request):
        return await request.app.state.budgets.update(account_id, payload)

    @app.get("/api/v1/budget-accounts/{account_id}/changes")
    async def budget_changes(account_id: str, request: Request):
        return await request.app.state.budgets.changes(account_id)

    @app.get("/api/v1/applications")
    async def applications(request: Request):
        return await request.app.state.applications.list()

    @app.post("/api/v1/applications", status_code=201)
    async def create_application(payload: APIApplicationSpec, request: Request):
        return await request.app.state.applications.create(payload)

    @app.get("/api/v1/applications/{app_id}")
    async def application(app_id: UUID, request: Request):
        return await request.app.state.applications.get(str(app_id))

    @app.patch("/api/v1/applications/{app_id}")
    async def metadata(app_id: UUID, payload: ApplicationMetadata, request: Request):
        return await request.app.state.applications.metadata(str(app_id), payload)

    @app.delete("/api/v1/applications/{app_id}", status_code=204)
    async def delete_application(app_id: UUID, request: Request):
        await request.app.state.applications.delete(str(app_id))
        return Response(status_code=204)

    @app.post("/api/v1/applications/{app_id}/copy", status_code=201)
    async def copy_application(app_id: UUID, payload: CopyApplication, request: Request):
        service = request.app.state.applications
        source = await service.get(str(app_id))
        draft, layout = await service.draft(str(app_id)), await service.layout(str(app_id))
        return await service.create(ApplicationSpec.model_validate({"name": payload.name, "description": source["description"], "config": draft["config"], "editor_layout": layout["editor_layout"]}))

    @app.get("/api/v1/applications/{app_id}/draft")
    async def draft(app_id: UUID, request: Request):
        return await request.app.state.applications.draft(str(app_id))

    @app.put("/api/v1/applications/{app_id}/draft")
    async def save_draft(app_id: UUID, payload: DraftUpdate, request: Request):
        return await request.app.state.applications.save_draft(str(app_id), payload)

    @app.get("/api/v1/applications/{app_id}/layout")
    async def layout(app_id: UUID, request: Request):
        return await request.app.state.applications.layout(str(app_id))

    @app.put("/api/v1/applications/{app_id}/layout")
    async def save_layout(app_id: UUID, payload: LayoutUpdate, request: Request):
        return await request.app.state.applications.save_layout(str(app_id), payload)

    @app.post("/api/v1/applications/{app_id}/validate")
    async def validate(app_id: UUID, request: Request, mode: str = Query(default="simulate", pattern="^(simulate|live)$")):
        service = request.app.state.applications
        draft = await service.draft(str(app_id))
        plan = service.compile_config(draft["config"], mode)
        return {"valid": True, "edit_version": draft["edit_version"], "semantic_hash": plan.semantic_hash}

    @app.post("/api/v1/applications/{app_id}/preflight")
    async def preflight(app_id: UUID, payload: PreflightRequest, request: Request):
        return await request.app.state.jobs.preflight(str(app_id), payload)

    @app.get("/api/v1/applications/{app_id}/revisions")
    async def revisions(app_id: UUID, request: Request):
        return await request.app.state.applications.revisions(str(app_id))

    @app.post("/api/v1/applications/{app_id}/revisions", status_code=201)
    async def save_revision(app_id: UUID, payload: RevisionCreate, request: Request):
        return await request.app.state.applications.save_revision(str(app_id), payload)

    @app.get("/api/v1/applications/{app_id}/revisions/{revision_id}")
    async def revision(app_id: UUID, revision_id: UUID, request: Request):
        return await request.app.state.applications.revision(str(app_id), str(revision_id))

    @app.put("/api/v1/applications/{app_id}/current-revision")
    async def current_revision(app_id: UUID, payload: RevisionSelection, request: Request):
        return await request.app.state.applications.select_revision(str(app_id), payload.revision_id)

    @app.post("/api/v1/applications/{app_id}/draft/restore")
    async def restore(app_id: UUID, payload: DraftRestore, request: Request):
        return await request.app.state.applications.restore(str(app_id), payload.revision_id, payload.edit_version)

    @app.post("/api/v1/runs", status_code=202)
    async def submit(payload: RunCreate, request: Request, idempotency_key: str = Header(min_length=1, max_length=200)):
        run = await request.app.state.jobs.submit(payload, idempotency_key)
        return {**jsonable_encoder(run), "query_url": "/api/v1/runs/" + str(run["run_id"])}

    @app.get("/api/v1/runs")
    async def runs(request: Request, application_id: UUID | None = None):
        return await request.app.state.jobs.list(str(application_id) if application_id is not None else None)

    @app.get("/api/v1/runs/{run_id}")
    async def run(run_id: UUID, request: Request):
        return await request.app.state.jobs.get(str(run_id))

    @app.post("/api/v1/runs/{run_id}/cancel")
    async def cancel(run_id: UUID, request: Request):
        return await request.app.state.jobs.cancel(str(run_id))

    @app.post("/api/v1/runs/{run_id}/retry", status_code=202)
    async def retry(run_id: UUID, request: Request, idempotency_key: str = Header(min_length=1, max_length=200)):
        return await request.app.state.jobs.retry(str(run_id), idempotency_key)

    @app.get("/api/v1/runs/{run_id}/executions")
    async def executions(run_id: UUID, request: Request):
        return await request.app.state.jobs.records(str(run_id), "executions")

    @app.get("/api/v1/runs/{run_id}/model-attempts")
    async def model_attempts(run_id: UUID, request: Request):
        return await request.app.state.jobs.records(str(run_id), "model-attempts")

    @app.get("/api/v1/runs/{run_id}/tool-executions")
    async def tool_executions(run_id: UUID, request: Request):
        return await request.app.state.jobs.records(str(run_id), "tool-executions")

    @app.get("/api/v1/runs/{run_id}/snapshot")
    async def snapshot(run_id: UUID, request: Request):
        return await request.app.state.jobs.snapshot(str(run_id))

    @app.get("/api/v1/runs/{run_id}/events")
    async def events(run_id: UUID, request: Request, after: int = Query(default=0, ge=0), last_event_id: str | None = Header(default=None)):
        if "text/event-stream" in request.headers.get("accept", ""):
            return await event_stream(request, request.app.state.jobs, str(run_id), after, last_event_id)
        return await request.app.state.jobs.events(str(run_id), after)

    @app.get("/api/v1/runs/{run_id}/http-requests")
    async def http_requests(run_id: UUID, request: Request):
        return await request.app.state.jobs.records(str(run_id), "http-requests")

    @app.get("/api/v1/runs/{run_id}/candidates")
    async def candidates(run_id: UUID, request: Request):
        return await request.app.state.jobs.records(str(run_id), "candidates")

    @app.get("/api/v1/runs/{run_id}/checks")
    async def checks(run_id: UUID, request: Request):
        return await request.app.state.jobs.records(str(run_id), "checks")

    @app.get("/api/v1/runs/{run_id}/reviews")
    async def reviews(run_id: UUID, request: Request):
        return await request.app.state.jobs.records(str(run_id), "reviews")

    @app.get("/api/v1/runs/{run_id}/approvals")
    async def approvals(run_id: UUID, request: Request):
        return await request.app.state.jobs.records(str(run_id), "approvals")

    app.mount("/", StaticFiles(directory=files("agent_harness.studio").joinpath("static"), html=True), name="studio-web")
    return app
