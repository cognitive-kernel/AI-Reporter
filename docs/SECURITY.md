# Security model

- AI-Reporter has no runtime, import, package, process, or network dependency on Personal-AI-assistant.
- Use a dedicated SQL login with only CONNECT, required metadata visibility, and SELECT grants. Never use administrator credentials.
- ApplicationIntent=ReadOnly is a routing hint, not an authorization boundary. Database permissions enforce read-only behavior.
- Catalog discovery uses SELECT statements against SQL Server catalog views. No stored procedure, trigger, or generated DDL is executed.
- Generated SQL must pass a T-SQL AST check and be one SELECT statement. Parser validation does not replace least-privilege permissions.
- Metadata snapshots are stored locally in SQLite. Credentials and table row data are not stored.
- Encrypted module definitions, server-level configuration, SQL Agent jobs, linked-server configuration and external systems may be unavailable. Scan failures are explicitly reported.
- Do not expose the unauthenticated local API to untrusted networks.
