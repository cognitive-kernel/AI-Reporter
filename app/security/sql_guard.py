import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class ReadOnlySqlError(ValueError):
    pass


FORBIDDEN_TOKENS = re.compile(
    r"\b(OPENROWSET|OPENDATASOURCE|OPENQUERY|XP_CMDSHELL|SP_EXECUTESQL|"
    r"WAITFOR|DBCC|BACKUP|RESTORE|RECONFIGURE|SHUTDOWN|KILL|BULK\s+INSERT|"
    r"NEXT\s+VALUE\s+FOR|FN_XE_FILE_TARGET_READ_FILE|FN_GET_AUDIT_FILE)\b",
    re.IGNORECASE
)
FORBIDDEN_FUNCTIONS = {
    "OPENROWSET", "OPENDATASOURCE", "OPENQUERY", "XP_CMDSHELL",
    "SP_EXECUTESQL", "FN_XE_FILE_TARGET_READ_FILE", "FN_GET_AUDIT_FILE"
}
SCHEMA_QUALIFIED_FUNCTION_CALL = re.compile(
    r"(?:\\[[^\\]]+\\]|[A-Za-z_][\\w$#]*)\\s*\\.\\s*"
    r"(?:\\[[^\\]]+\\]|[A-Za-z_][\\w$#]*)\\s*\\(",
    re.IGNORECASE,
)
FORBIDDEN_NODES = tuple(getattr(exp, name) for name in
    ("Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter",
     "Command", "Transaction", "Commit", "Rollback", "Grant", "Revoke", "Deny")
    if hasattr(exp, name))


def _without_literals_and_comments(sql):
    sql = re.sub(r"N?'(?:''|[^'])*'", "''", sql, flags=re.IGNORECASE)
    return re.sub(r"/\*.*?\*/|--[^\r\n]*", " ", sql, flags=re.DOTALL)


def validate_read_only_query(sql):
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 20000:
        raise ReadOnlySqlError("Query must contain 1 to 20000 characters")
    sanitized_sql = _without_literals_and_comments(sql)
    if FORBIDDEN_TOKENS.search(sanitized_sql):
        raise ReadOnlySqlError("Query contains a prohibited SQL operation or function")
    if SCHEMA_QUALIFIED_FUNCTION_CALL.search(sanitized_sql):
        raise ReadOnlySqlError("User-defined and schema-qualified SQL functions are prohibited")
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item is not None]
    except ParseError as exc:
        raise ReadOnlySqlError("SQL could not be parsed safely") from exc
    if len(statements) != 1:
        raise ReadOnlySqlError("Exactly one SQL statement is allowed")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise ReadOnlySqlError("Only SELECT queries are allowed")
    if tree.args.get("into") is not None:
        raise ReadOnlySqlError("SELECT INTO is prohibited")
    if FORBIDDEN_NODES and any(isinstance(node, FORBIDDEN_NODES) for node in tree.walk()):
        raise ReadOnlySqlError("Prohibited SQL operation")
    for node in tree.walk():
        if isinstance(node, exp.Table) and node.args.get("catalog") is not None:
            raise ReadOnlySqlError("Cross-database and linked-server references are prohibited")
        if isinstance(node, exp.Func):
            names = {str(node.sql_name()).upper(), str(getattr(node, "name", "")).upper()}
            if names & FORBIDDEN_FUNCTIONS:
                raise ReadOnlySqlError("Prohibited SQL function")
    return tree.sql(dialect="tsql")
