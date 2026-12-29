# Semantic analysis test lab

This isolated SQL Server fixture is designed to test four evidence layers:

1. catalog structure and declared constraints;
2. sampled data distributions and values;
3. cross-table links inferred from record-level overlap despite the absence of foreign keys;
4. consumer-side transformations expressed by `lab.vx` and `lab.px`.

The fixture intentionally uses opaque object and column names. The view and procedure are the application-level evidence: they combine records and calculate a derived position and processing outcome.

## Create the database

Run `tests/fixtures/sqlserver_semantic_lab.sql` in SSMS or sqlcmd with permission to create a database. The script refuses to overwrite an existing `AIReporter_SemanticLab` database.

Do not point this fixture at the production database. It contains synthetic records only.

## Expected analysis

- No foreign keys connect the four base tables.
- The repeated integer values in the join columns provide candidate relationships, not verified foreign keys.
- The view reveals a multi-table aggregation.
- The procedure reveals a final classification rule that cannot be inferred reliably from table names or isolated rows.
- The engine must preserve uncertainty and cite the view/procedure evidence instead of presenting inferred joins as declared constraints.

The fixture is a test dataset, not a production benchmark. Accuracy and latency must be measured against explicit expected relationships and concepts before using the production catalog.
