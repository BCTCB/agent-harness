"""Draft concurrency and immutable version/preview snapshots, without model I/O."""

from dataclasses import asdict

from psycopg.types.json import Jsonb

from agent_harness.workflow import AppConfigSpec, compile_workflow, parse_config
from agent_harness.workflow.models import new_id
from .errors import StudioError
from .storage import visible_application


class ApplicationService:
    def __init__(self, database, catalog, profiles):
        self.db, self.catalog, self.profiles = database, catalog, profiles

    async def create(self, application):
        config = parse_config(application.config.model_dump(mode="json"), catalog=self.catalog)
        app_id = new_id()
        async with self.db.transaction() as conn:
            await conn.execute("INSERT INTO studio.applications(id,name,description) VALUES (%s,%s,%s)", (app_id, application.name, application.description))
            await conn.execute("INSERT INTO studio.drafts(application_id,config) VALUES (%s,%s)", (app_id, Jsonb(config.model_dump(mode="json"))))
            await conn.execute("INSERT INTO studio.editor_layouts(application_id,layout) VALUES (%s,%s)", (app_id, Jsonb(application.editor_layout.model_dump(mode="json"))))
            return await visible_application(conn, app_id)

    async def list(self):
        async with self.db.transaction() as conn:
            return await (await conn.execute("SELECT a.*, jsonb_array_length(d.config->'workflow'->'nodes') AS node_count, (SELECT count(*) FROM studio.runs r WHERE r.application_id=a.id) AS run_count, v.version AS current_version FROM studio.applications a JOIN studio.drafts d ON d.application_id=a.id LEFT JOIN studio.revisions v ON v.id=a.current_revision_id WHERE a.deleted_at IS NULL ORDER BY a.created_at DESC")).fetchall()

    async def metadata(self, app_id, request):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id, lock=True)
            return await (await conn.execute("UPDATE studio.applications SET name=%s,description=%s,updated_at=now() WHERE id=%s RETURNING *", (request.name, request.description, app_id))).fetchone()

    async def get(self, app_id):
        async with self.db.transaction() as conn:
            return await visible_application(conn, app_id)

    async def draft(self, app_id):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id)
            return await (await conn.execute("SELECT config,edit_version,updated_at FROM studio.drafts WHERE application_id=%s", (app_id,))).fetchone()

    async def save_draft(self, app_id, request):
        config = parse_config(request.config.model_dump(mode="json"), catalog=self.catalog)
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id, lock=True)
            row = await (await conn.execute("UPDATE studio.drafts SET config=%s,edit_version=edit_version+1,updated_at=now() WHERE application_id=%s AND edit_version=%s RETURNING config,edit_version,updated_at",
                                           (Jsonb(config.model_dump(mode="json")), app_id, request.edit_version))).fetchone()
            if row is None:
                raise StudioError(409, "edit_conflict", "Draft was edited; reload before saving", "/edit_version")
            await conn.execute("UPDATE studio.applications SET updated_at=now() WHERE id=%s", (app_id,))
            return row

    async def layout(self, app_id):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id)
            return await (await conn.execute("SELECT layout AS editor_layout,edit_version FROM studio.editor_layouts WHERE application_id=%s", (app_id,))).fetchone()

    async def save_layout(self, app_id, request):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id, lock=True)
            row = await (await conn.execute("UPDATE studio.editor_layouts SET layout=%s,edit_version=edit_version+1 WHERE application_id=%s AND edit_version=%s RETURNING layout AS editor_layout,edit_version",
                                           (Jsonb(request.editor_layout.model_dump(mode="json")), app_id, request.edit_version))).fetchone()
            if row is None:
                raise StudioError(409, "layout_conflict", "Layout was edited; reload before saving", "/edit_version")
            return row

    def compile_config(self, raw, mode="simulate"):
        config = AppConfigSpec.model_validate(raw)
        return compile_workflow(config, catalog=self.catalog, model_profiles=self.profiles.compile_bindings(config, mode), mode=mode)

    async def freeze_draft(self, conn, app_id, edit_version, mode="simulate"):
        draft = await (await conn.execute("SELECT config,edit_version FROM studio.drafts WHERE application_id=%s", (app_id,))).fetchone()
        if draft["edit_version"] != edit_version:
            raise StudioError(409, "edit_conflict", "Requested draft version is no longer current", "/edit_version")
        plan = self.compile_config(draft["config"], mode)
        return plan

    async def save_revision(self, app_id, request):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id, lock=True)
            plan = await self.freeze_draft(conn, app_id, request.edit_version, request.mode)
            layout = await (await conn.execute("SELECT layout FROM studio.editor_layouts WHERE application_id=%s", (app_id,))).fetchone()
            row = await (await conn.execute("SELECT coalesce(max(version),0)+1 AS version FROM studio.revisions WHERE application_id=%s", (app_id,))).fetchone()
            revision_id = new_id()
            await conn.execute("INSERT INTO studio.revisions(id,application_id,version,config,layout,plan,semantic_hash,compiler_version,notes) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                               (revision_id, app_id, row["version"], Jsonb(plan.config.model_dump(mode="json")), Jsonb(layout["layout"]), Jsonb(asdict(plan)), plan.semantic_hash, plan.compiler_version, request.notes))
            await conn.execute("UPDATE studio.applications SET current_revision_id=%s,updated_at=now() WHERE id=%s", (revision_id, app_id))
            return await self.revision_in(conn, app_id, revision_id)

    async def revision_in(self, conn, app_id, revision_id):
        row = await (await conn.execute("SELECT * FROM studio.revisions WHERE application_id=%s AND id=%s", (app_id, revision_id))).fetchone()
        if row is None:
            raise StudioError(404, "revision_not_found", "Revision does not belong to this application")
        return row

    async def revision(self, app_id, revision_id):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id)
            return await self.revision_in(conn, app_id, revision_id)

    async def revisions(self, app_id):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id)
            return await (await conn.execute("SELECT id,version,semantic_hash,compiler_version,notes,created_at,plan->>'mode' AS mode FROM studio.revisions WHERE application_id=%s ORDER BY version", (app_id,))).fetchall()

    async def select_revision(self, app_id, revision_id):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id, lock=True)
            await self.revision_in(conn, app_id, revision_id)
            return await (await conn.execute("UPDATE studio.applications SET current_revision_id=%s,updated_at=now() WHERE id=%s RETURNING *", (revision_id, app_id))).fetchone()

    async def restore(self, app_id, revision_id, edit_version):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id, lock=True)
            revision = await self.revision_in(conn, app_id, revision_id)
            row = await (await conn.execute("UPDATE studio.drafts SET config=%s,edit_version=edit_version+1,updated_at=now() WHERE application_id=%s AND edit_version=%s RETURNING config,edit_version,updated_at", (Jsonb(revision["config"]), app_id, edit_version))).fetchone()
            if row is None:
                raise StudioError(409, "edit_conflict", "Draft changed before restore", "/edit_version")
            await conn.execute("UPDATE studio.editor_layouts SET layout=%s,edit_version=edit_version+1 WHERE application_id=%s", (Jsonb(revision["layout"]), app_id))
            return row

    async def delete(self, app_id):
        async with self.db.transaction() as conn:
            await visible_application(conn, app_id, lock=True)
            active = await (await conn.execute("SELECT 1 FROM studio.runs WHERE application_id=%s AND status IN ('accepted','running') LIMIT 1", (app_id,))).fetchone()
            if active:
                raise StudioError(409, "application_busy", "Application has an active run")
            await conn.execute("UPDATE studio.applications SET deleted_at=now() WHERE id=%s", (app_id,))
