-- Runtime role: no superuser, no BYPASSRLS. Grants are applied by the Alembic migrations.
CREATE ROLE helpdeck_app LOGIN PASSWORD 'helpdeck_app';
