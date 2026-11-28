"""Fail-closed SQLGlot validation for the approved Jaffle Shop schema."""

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import traverse_scope

from backend.sql_schema import SCHEMA

MAX_SQL_LENGTH = 10000
MAX_AST_NODES = 500
ALLOWED_NODES = {
    "Select", "With", "CTE", "Subquery", "Table", "TableAlias", "Identifier", "Column", "Star",
    "From", "Join", "Where", "Group", "Having", "Order", "Ordered", "Limit", "Offset", "Distinct",
    "Alias", "Literal", "Null", "Boolean", "Paren", "And", "Or", "Not", "EQ", "NEQ", "GT", "GTE",
    "LT", "LTE", "Is", "In", "Between", "Like", "ILike", "Add", "Sub", "Mul", "Div", "Neg",
    "Count", "Sum", "Avg", "Min", "Max", "Lower", "Upper", "Coalesce", "Round", "Cast", "DataType",
}
ALLOWED_TYPES = {"INT", "BIGINT", "DECIMAL", "DOUBLE", "FLOAT", "TEXT", "VARCHAR", "DATE", "TIMESTAMP"}


class SQLValidationError(ValueError):
    """A safe validation error without user-provided SQL."""


def validate_sql(sql):
    """Validate one SELECT and return canonical PostgreSQL SQL."""
    if not isinstance(sql, str) or not sql.strip() or len(sql) > MAX_SQL_LENGTH:
        raise SQLValidationError("SQL is empty or exceeds the length limit")
    try:
        statements = sqlglot.parse(sql, read="postgres", error_level=sqlglot.ErrorLevel.RAISE)
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            raise SQLValidationError("Exactly one SELECT statement is required")
        tree = statements[0]
        nodes = list(tree.walk())
        if len(nodes) > MAX_AST_NODES:
            raise SQLValidationError("SQL exceeds the complexity limit")
        for node in nodes:
            if type(node).__name__ not in ALLOWED_NODES:
                raise SQLValidationError("SQL contains an unsupported construct")
            if isinstance(node, exp.DataType) and node.this.value.upper() not in ALLOWED_TYPES:
                raise SQLValidationError("SQL contains an unsupported type")
            if isinstance(node, exp.Table) and (node.catalog or (node.db and node.db != "public")):
                raise SQLValidationError("SQL references an unauthorized schema")
        for scope in traverse_scope(tree):
            for source in scope.sources.values():
                if isinstance(source, exp.Table):
                    if not isinstance(source.this, exp.Identifier) or source.name not in SCHEMA:
                        raise SQLValidationError("SQL references an unauthorized table")
        schema = {"public": {name: {column: info[0] for column, info in table["columns"].items()}
                             for name, table in SCHEMA.items()}}
        qualified = qualify(tree, dialect="postgres", db="public", schema=schema,
                            validate_qualify_columns=True, quote_identifiers=True)
        return qualified.sql(dialect="postgres")
    except SQLValidationError:
        raise
    except (SqlglotError, ValueError, TypeError, RecursionError):
        raise SQLValidationError("SQL is invalid or references unknown or ambiguous columns") from None
