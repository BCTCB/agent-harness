"""Persistent mode-separated accounts; limits change only by explicit user action."""

from .errors import StudioError


class BudgetService:
    def __init__(self, database):
        self.db = database

    async def list(self):
        async with self.db.transaction() as conn:
            return await (await conn.execute("SELECT * FROM studio.budget_accounts ORDER BY id")).fetchall()

    async def changes(self, account_id):
        async with self.db.transaction() as conn:
            exists = await (await conn.execute("SELECT id FROM studio.budget_accounts WHERE id=%s", (account_id,))).fetchone()
            if exists is None:
                raise StudioError(404, "budget_account_not_found", "Budget account does not exist")
            return await (await conn.execute("SELECT * FROM studio.budget_changes WHERE account_id=%s ORDER BY id", (account_id,))).fetchall()

    async def update(self, account_id, request):
        async with self.db.transaction() as conn:
            account = await (await conn.execute("SELECT * FROM studio.budget_accounts WHERE id=%s FOR UPDATE", (account_id,))).fetchone()
            if account is None:
                raise StudioError(404, "budget_account_not_found", "Budget account does not exist")
            if account["edit_version"] != request.edit_version:
                raise StudioError(409, "budget_edit_conflict", "Budget limits changed; reload before adjusting")
            if request.model_limit < account["model_used"] or request.tool_limit < account["tool_used"]:
                raise StudioError(409, "budget_below_usage", "Limits cannot be lower than already reserved usage")
            await conn.execute("INSERT INTO studio.budget_changes(account_id,previous_model_limit,previous_tool_limit,model_limit,tool_limit,model_used,tool_used,authorization_ref) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (account_id, account["model_limit"], account["tool_limit"], request.model_limit, request.tool_limit, account["model_used"], account["tool_used"], request.authorization))
            return await (await conn.execute("UPDATE studio.budget_accounts SET model_limit=%s,tool_limit=%s,edit_version=edit_version+1,updated_at=now() WHERE id=%s RETURNING *", (request.model_limit, request.tool_limit, account_id))).fetchone()
