-- Gives each part of TaskFlow a database role of its own. Compose runs this as the superuser before
-- the migrations, at every start, so it must be safe to repeat. It also takes over a database from
-- before there were roles, in which the superuser owns everything.
\set ON_ERROR_STOP on
\getenv superuser_password PGPASSWORD
\getenv owner_password OWNER_PASSWORD
\getenv app_password APP_PASSWORD
\getenv worker_password WORKER_PASSWORD

SELECT count(DISTINCT password) < 4 AS shared
FROM unnest(ARRAY[:'superuser_password', :'owner_password', :'app_password', :'worker_password'])
    AS password \gset
\if :shared
    -- Or a worker could sign in as another role.
    DO $$ BEGIN RAISE EXCEPTION 'The four POSTGRES passwords in .env must all be different'; END $$;
\endif

SELECT format('CREATE ROLE %I', name)
FROM unnest(ARRAY['taskflow_owner', 'taskflow_app', 'taskflow_worker']) AS name
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = name) \gexec

-- Every time, so that a password changed in .env takes effect.
ALTER ROLE taskflow_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'owner_password';
ALTER ROLE taskflow_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'app_password';
ALTER ROLE taskflow_worker LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'worker_password';

-- The owner of the database may also create tables in it.
ALTER DATABASE taskflow OWNER TO taskflow_owner;
REVOKE ALL ON DATABASE taskflow FROM PUBLIC;
GRANT CONNECT ON DATABASE taskflow TO taskflow_app, taskflow_worker;

SELECT format('ALTER TABLE %I OWNER TO taskflow_owner', tablename)
FROM pg_tables WHERE schemaname = 'public' AND tableowner <> 'taskflow_owner' \gexec
