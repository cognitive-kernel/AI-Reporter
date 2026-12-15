import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

class ReadOnlySqlError(ValueError):
    pass

FORBIDDEN = {"OPENROWSET", "OPENDATASOURCE", "OPENQUERY", "XP_CMDSHELL", "SP_EXECUTESQL", "EXEC", "EXECUTE"}

def validate_read_only_query(sql):
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 20000:
        raise ReadOnlySqlError("Query must contain 1 to 20000 characters")
    try:
        statements = [item for item in sqlglot.parse(sql, read="tsql") if item is not None]
    except ParseError as exc:
        raise ReadOnlySqlError("SQL could not be parsed safely") from exc
    if len(statements) != 1:
        raise ReadOnlySqlError("Exactly one SQL statement is allowed")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise ReadOnlySqlError("Only SELECT queries are allowed")
    denied = tuple(getattr(exp, name) for name in
        ("Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "Command", "Transaction", "Commit", "Rollback")
        if hasattr(exp, name))
    if any(isinstance(node, denied) for node in tree.walk()):
        raise ReadOnlySqlError("Prohibited SQL operation")
    if any(node.__class__.__name__.casefold() == "into" for node in tree.walk()):
        raise ReadOnlySqlError("SELECT INTO is prohibited")
    for node in tree.walk():
        if isinstance(node, exp.Func):
            names = {str(node.sql_name()).upper(), str(getattr(node, "name", "")).upper()}
            if names & FORBIDDEN:
                raise ReadOnlySqlError("Prohibited SQL function")
        if node.__class__.__name__.casefold() == "nextvaluefor":
            raise ReadOnlySqlError("Sequence advancement is prohibited")
    return tree.sql(dialect="tsql")
