-- Two roles: the owner runs migrations; the app role is bound by row-level security.
-- Local passwords only. Real environments get generated secrets (B7).
CREATE ROLE classhive_owner LOGIN PASSWORD 'classhive_owner';
CREATE ROLE classhive_app LOGIN PASSWORD 'classhive_app' NOBYPASSRLS;
ALTER DATABASE classhive OWNER TO classhive_owner;
\connect classhive
ALTER SCHEMA public OWNER TO classhive_owner;
GRANT USAGE ON SCHEMA public TO classhive_app;
ALTER DEFAULT PRIVILEGES FOR ROLE classhive_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO classhive_app;
ALTER DEFAULT PRIVILEGES FOR ROLE classhive_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO classhive_app;
