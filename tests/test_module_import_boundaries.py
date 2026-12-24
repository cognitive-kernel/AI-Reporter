"""Static architecture guard: internal app modules must not import cyclically."""
import ast
from pathlib import Path


APP_ROOT = Path(__file__).resolve().parents[1] / "app"


def _module_name(path):
    relative = path.relative_to(APP_ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(["app", *parts])


def _internal_imports(path, module_name, known_modules):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()

    package = module_name.split(".") if path.name == "__init__.py" else module_name.split(".")[:-1]
    dependencies = set()
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[:max(0, len(package) - node.level + 1)]
                module = ".".join([*base, *(node.module or "").split(".")]).strip(".")
            else:
                module = node.module or ""
            if module:
                targets.append(module)
                targets.extend(f"{module}.{alias.name}" for alias in node.names)

        for target in targets:
            if target == "app" or target.startswith("app."):
                if target in known_modules:
                    dependencies.add(target)
    return dependencies


def _find_cycles(graph):
    visiting = []
    visited = set()
    cycles = []

    def visit(node):
        if node in visiting:
            index = visiting.index(node)
            cycle = tuple(visiting[index:] + [node])
            if cycle not in cycles:
                cycles.append(cycle)
            return
        if node in visited:
            return
        visiting.append(node)
        for dependency in sorted(graph.get(node, ())):
            visit(dependency)
        visiting.pop()
        visited.add(node)

    for node in sorted(graph):
        visit(node)
    return cycles


def test_app_modules_have_no_static_import_cycles():
    files = sorted(APP_ROOT.rglob("*.py"))
    modules = {_module_name(path): path for path in files}
    graph = {
        module: _internal_imports(path, module, set(modules))
        for module, path in modules.items()
    }

    assert _find_cycles(graph) == []


def test_app_modules_do_not_import_private_symbols_from_other_modules():
    violations = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        module_name = _module_name(path)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            imported_module = node.module or ""
            if node.level:
                package = module_name.split(".")[:-1]
                base = package[:max(0, len(package) - node.level + 1)]
                imported_module = ".".join([*base, imported_module]).strip(".")
            if not imported_module.startswith("app."):
                continue
            for alias in node.names:
                if alias.name.startswith("_") and not alias.name.startswith("__"):
                    violations.append(
                        f"{path.relative_to(APP_ROOT)} imports "
                        f"{imported_module}.{alias.name}"
                    )

    assert violations == []
