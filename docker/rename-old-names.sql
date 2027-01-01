-- Moves a database made before the SkoolHaus rename to the new names, keeping every row.
-- Safe to run any number of times: it does nothing once the names are new, and nothing on
-- a database that started with the new names. Run as the postgres superuser, connected to
-- the "postgres" database (Docker Compose does this on every start, before migrations).
--
--   psql -U postgres -d postgres -f docker/rename-old-names.sql
\set ON_ERROR_STOP on

DO $$
DECLARE
    pair text[];
BEGIN
    FOREACH pair SLICE 1 IN ARRAY ARRAY[
        ['classhive_owner', 'skoolhaus_owner'],
        ['classhive_app', 'skoolhaus_app']
    ] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = pair[1])
           AND NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = pair[2]) THEN
            EXECUTE format('ALTER ROLE %I RENAME TO %I', pair[1], pair[2]);
            -- The local passwords follow the names, as in docker/postgres-init.sql. A server
            -- with passwords of its own sets them again after this, with the new user names.
            EXECUTE format('ALTER ROLE %I PASSWORD %L', pair[2], pair[2]);
            RAISE NOTICE 'role % is now %', pair[1], pair[2];
        END IF;
    END LOOP;
END $$;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_database WHERE datname = 'classhive')
       AND NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'skoolhaus') THEN
        PERFORM pg_terminate_backend(pid) FROM pg_stat_activity
        WHERE datname = 'classhive' AND pid <> pg_backend_pid();
        ALTER DATABASE classhive RENAME TO skoolhaus;
        RAISE NOTICE 'database classhive is now skoolhaus';
    END IF;
END $$;
