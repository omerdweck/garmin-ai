"""
SQL injection, checked in the source: a query text is a constant.

Values go in as parameters. The only things that may be glued into a query
are other constants of the same file and calls to its own small helpers given
constants (`_local('hour')` in admin_reports.py). A variable inside text(),
execute() or a query helper fails this test. Migrations are left out: they
run once, on nobody's input.
"""

import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent / "app"
FILES = sorted(APP.rglob("*.py"))
RAW_CALLS = {"text", "literal_column", "exec_driver_sql", "DDL"}


def _name(call: ast.Call) -> str:
    f = call.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def _constants(tree: ast.Module) -> set[str]:
    """Module names assigned exactly once, from a constant text."""
    seen: dict[str, list] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            seen.setdefault(node.id, []).append(node)
    known: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if len(seen.get(name, [])) == 1 and _fixed(node.value, known, set()):
                known.add(name)
    return known


def _local_constants(function: ast.FunctionDef, constants: set[str]) -> set[str]:
    """Names inside a function that only ever hold fixed text (`bucket = "at" if days <= 7 else "hour"`)."""
    stores = [n.id for n in ast.walk(function) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
    arguments = {a.arg for a in ast.walk(function) if isinstance(a, ast.arg)}
    return {
        n.targets[0].id
        for n in ast.walk(function)
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
        and stores.count(n.targets[0].id) == 1 and n.targets[0].id not in arguments
        and _fixed(n.value, constants, set())
    }


def _fixed(node, constants: set[str], helpers: set[str]) -> bool:
    """True when the text can only ever be what is written in the file."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Name):
        return node.id in constants
    if isinstance(node, ast.JoinedStr):
        return all(_fixed(v, constants, helpers) for v in node.values)
    if isinstance(node, ast.FormattedValue):
        return _fixed(node.value, constants, helpers)
    if isinstance(node, ast.IfExp):
        return _fixed(node.body, constants, helpers) and _fixed(node.orelse, constants, helpers)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _fixed(node.left, constants, helpers) and _fixed(node.right, constants, helpers)
    if isinstance(node, ast.Call):
        return (
            isinstance(node.func, ast.Name) and node.func.id in helpers
            and all(_fixed(a, constants, helpers) for a in [*node.args, *(k.value for k in node.keywords)])
        )
    return False


def built_sql(source: str) -> list[str]:
    tree = ast.parse(source)
    constants = _constants(tree)
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    # A helper that only returns fixed text around its own arguments.
    helpers = {
        name for name, f in functions.items()
        if len(returns := [n for n in ast.walk(f) if isinstance(n, ast.Return)]) == 1
        and returns[0].value is not None
        and _fixed(returns[0].value, constants | {a.arg for a in f.args.args}, set())
    }
    # A function handing its own `sql` argument to text(): its callers are checked instead.
    passes = {
        name for name, f in functions.items()
        if "sql" in {a.arg for a in f.args.args}
        and not any(isinstance(n, ast.Name) and n.id == "sql" and isinstance(n.ctx, ast.Store) for n in ast.walk(f))
    }
    inside = {id(n): name for name in passes for n in ast.walk(functions[name])}

    here = {id(n): _local_constants(f, constants) for f in functions.values() for n in ast.walk(f)}

    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _name(node)
        if name in RAW_CALLS and node.args:
            query = node.args[0]
            if isinstance(query, ast.Name) and query.id == "sql" and id(node) in inside:
                continue
        elif name in ("execute", "exec") and node.args and isinstance(node.args[0], (ast.JoinedStr, ast.BinOp)):
            query = node.args[0]
        elif isinstance(node.func, ast.Name) and name in passes:
            at = [a.arg for a in functions[name].args.args].index("sql")
            by_name = [k.value for k in node.keywords if k.arg == "sql"]
            query = by_name[0] if by_name else (node.args[at] if len(node.args) > at else None)
        else:
            continue
        if query is None or not _fixed(query, constants | here.get(id(node), set()), helpers):
            found.append(f"line {node.lineno}: {ast.unparse(node)[:120]}")
    return found


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(APP)))
def test_no_query_is_built_from_a_variable(path):
    assert built_sql(path.read_text()) == []


def test_the_check_sees_the_queries_there_are():
    source = (APP / "services" / "admin_reports.py").read_text()
    assert source.count("_rows(") > 10 and "text(sql)" in source


@pytest.mark.parametrize("bad", [
    'def f(s, x):\n    s.exec(text(f"SELECT {x}"))',
    'def f(s, x):\n    s.exec(text("SELECT " + x))',
    'def f(s, x):\n    s.exec(text("SELECT %s" % x))',
    'def f(s, x):\n    s.exec(text("SELECT {}".format(x)))',
    'def f(s, x):\n    q = "SELECT " + x\n    s.exec(text(q))',
    'def f(s, x):\n    s.execute(f"SELECT {x}")',
    'def _rows(s, sql):\n    return s.exec(text(sql))\ndef f(s, x):\n    _rows(s, f"SELECT {x}")',
    'def _rows(s, sql):\n    sql += "x"\n    return s.exec(text(sql))',
    'def _col(c):\n    return f"lower({c})"\ndef f(s, x):\n    s.exec(text(f"SELECT {_col(x)}"))',
    'def f(s, x):\n    c = "a" if x else x\n    s.exec(text(f"SELECT {c}"))',
    'def f(s, x):\n    c = "a"\n    c = x\n    s.exec(text(f"SELECT {c}"))',
    'Q = "a"\ndef f(s, x):\n    global Q\n    Q = x\n    s.exec(text(Q))',
])
def test_the_check_catches(bad):
    assert built_sql(bad)


@pytest.mark.parametrize("good", [
    'def f(s, x):\n    s.exec(text("SELECT :x").bindparams(x=x))',
    'T = "(a + b)"\ndef f(s):\n    s.exec(text(f"SELECT {T}"))',
    'def f(s, x):\n    c = "a" if x else "b"\n    s.exec(text(f"SELECT {c}"))',
    'def _col(c):\n    return f"lower({c})"\ndef f(s):\n    s.exec(text(f"SELECT {_col(\'name\')}"))',
])
def test_the_check_allows(good):
    assert built_sql(good) == []
