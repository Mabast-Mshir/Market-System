from alembic import context, op


def grant_app(table: str, privileges: str = "SELECT, INSERT, UPDATE, DELETE") -> None:
    """Grant the app role privileges on a table. Role comes from alembic option app_role."""
    role = context.config.get_main_option("app_role") or "sm_app"
    op.execute(f'GRANT {privileges} ON "{table}" TO "{role}"')
