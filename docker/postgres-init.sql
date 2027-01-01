-- Two roles: the owner runs migrations; the app role is bound by row-level security.
-- Local passwords only. Real environments get generated secrets (B7).
CREATE ROLE skoolhaus_owner LOGIN PASSWORD 'skoolhaus_owner';
CREATE ROLE skoolhaus_app LOGIN PASSWORD 'skoolhaus_app' NOBYPASSRLS;
ALTER DATABASE skoolhaus OWNER TO skoolhaus_owner;
\connect skoolhaus
ALTER SCHEMA public OWNER TO skoolhaus_owner;
GRANT USAGE ON SCHEMA public TO skoolhaus_app;
ALTER DEFAULT PRIVILEGES FOR ROLE skoolhaus_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO skoolhaus_app;
ALTER DEFAULT PRIVILEGES FOR ROLE skoolhaus_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO skoolhaus_app;
