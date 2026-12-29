"""Enforce the foundation dependency direction without importing application code."""

import ast
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
LAYERS = {
    "domain": {"domain"},
    "ports": {"domain", "ports"},
    "services": {"domain", "ports", "services"},
    "storage": {"domain", "ports", "storage"},
    "security": {"domain", "ports", "security"},
    "api": {"domain", "services", "api"},
    "runtime": {"domain", "ports", "services", "storage", "security", "api", "runtime"},
}
EXTERNAL: dict[str, set[str]] = {
    "domain": set(),
    "ports": set(),
    "services": set(),
    "storage": {"sqlalchemy", "alembic", "psycopg"},
    "security": {"argon2", "cryptography"},
    "api": {"fastapi", "pydantic", "starlette", "anyio"},
}
IMPORT = re.compile(r"(?:\bfrom\s*|\bimport\s*\(|\bimport\s*)[\"']([^\"']+)[\"']")
DYNAMIC_IMPORT = re.compile(r"(?<![.\w$])\bimport\s*\(([^)]*)\)")
STATIC_STRING = re.compile(r"""^\s*(?:"[^"\\]+"|'[^'\\]+')\s*$""")
GLOBAL_FETCH = re.compile(
    r"(?:(?<![.\w$])\bfetch\s*\(|"
    r"\(\s*0\s*,\s*fetch\s*\)|"
    r"=\s*fetch\b(?![\w$])|"
    r"\b(?:globalThis|window|self)\s*(?:\?\.\s*|\.\s*)fetch\b|"
    r"\b(?:globalThis|window|self)\s*\[\s*[\"']fetch[\"']\s*\]|"
    r"\bnew\s+(?:XMLHttpRequest|EventSource)\b)"
)
PLUGIN_EXTERNAL = {
    "bunnyui_meshtastic_mqtt": {"aiomqtt", "paho", "bunnyui_meshtastic", "google"},
    "bunnyui_meshtastic": {"cryptography", "google"},
    # Host radio access, including its hardware SDKs, belongs to the shared package.
    "bunnyui_meshtastic_direct": {"bunnyui_radio_io"},
    "bunnyui_radio_io": {"bleak", "dbus_fast"},
    "bunnyui_meshcore": {"meshcore", "cryptography", "bunnyui_radio_io"},
}
PLUGIN_PACKAGES = frozenset({"bunnyui_fixture", *PLUGIN_EXTERNAL})
PLUGIN_CONTRACTS = frozenset({"domain", "ports"})
# Protocol-neutral host access knows no source, so it cannot use even the public contracts.
CORE_INDEPENDENT_PLUGINS = frozenset({"bunnyui_radio_io"})
TYPE_ONLY_CONTRACTS = frozenset({"types.gen", "types.gen.ts"})
IMPORTER_MODULES = frozenset({"builtins", "importlib"})
IMPORTERS = frozenset({"builtins.__import__", "importlib.__import__", "importlib.import_module"})
# Distinguishes a computed value from a literal None.
UNKNOWN = object()


def _experiment_packages() -> frozenset[str]:
    packages = {"experiments", "bunnyui_protocol_spike", "bunnyui_contract_spike"}
    experiments_dir = ROOT / "experiments"
    if experiments_dir.is_dir():
        for src in experiments_dir.glob("*/src/*"):
            if src.is_dir() and not src.name.startswith((".", "_")):
                packages.add(src.name)
    return frozenset(packages)


EXPERIMENT_PACKAGES = _experiment_packages()


def _literal(node: ast.expr | None) -> object:
    if node is None:
        return None
    try:
        return ast.literal_eval(node)
    except ValueError, TypeError:
        return UNKNOWN


class DynamicImports(ast.NodeVisitor):
    """Resolve literal dynamic imports, and report every use that could hide its target.

    An import function must be called directly with literal arguments. Assigning, passing,
    or reflecting on it, or on a module that provides it, is reported instead of traced.
    Entry points and other `importlib` helpers stay available. This finds accidental
    coupling. It does not contain hostile code.
    """

    def __init__(self, module: str, tree: ast.AST) -> None:
        self.package = module.split(".")[:-1]
        self.origins = {"__import__": "builtins.__import__", "__builtins__": "builtins"}
        self.found: list[tuple[int, str]] = []
        self.unresolved: list[int] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self._bind_modules(node)
            elif isinstance(node, ast.ImportFrom):
                self._bind_members(node)
        self.visit(tree)

    def _bind_modules(self, node: ast.Import) -> None:
        for item in node.names:
            top = item.name.split(".")[0]
            if top in IMPORTER_MODULES:
                self.origins[item.asname or top] = item.name if item.asname else top

    def _bind_members(self, node: ast.ImportFrom) -> None:
        base = "" if node.level else node.module or ""
        for item in node.names:
            if item.name == "*" and base == "importlib":
                self.origins["import_module"] = "importlib.import_module"
            elif item.name in {"import_module", "__import__"}:
                # The name keeps its meaning when another module passes it on.
                owner = "importlib" if item.name == "import_module" else "builtins"
                self.origins[item.asname or item.name] = f"{owner}.{item.name}"
            elif base.split(".")[0] in IMPORTER_MODULES:
                self.origins[item.asname or item.name] = f"{base}.{item.name}"

    def _origin(self, node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return self.origins.get(node.id)
        if isinstance(node, ast.Attribute):
            base = self._origin(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load) and self._origin(node) in IMPORTERS | IMPORTER_MODULES:
            self.unresolved.append(node.lineno)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        origin = self._origin(node)
        if origin is None:
            self.generic_visit(node)
        elif origin in IMPORTERS or "__dict__" in origin.split("."):
            self.unresolved.append(node.lineno)

    def visit_Call(self, node: ast.Call) -> None:
        origin = self._origin(node.func)
        if origin not in IMPORTERS:
            self.generic_visit(node)
            return
        targets = self._targets(node, relative_name=origin == "importlib.import_module")
        if targets is None:
            self.unresolved.append(node.lineno)
        else:
            self.found.extend((node.lineno, target) for target in targets)
        for argument in (*node.args, *node.keywords):
            self.visit(argument)

    def _targets(self, node: ast.Call, *, relative_name: bool) -> list[str] | None:
        parameters = (
            ("name", "package")
            if relative_name
            else ("name", "globals", "locals", "fromlist", "level")
        )
        if len(node.args) > len(parameters) or any(
            isinstance(argument, ast.Starred) for argument in node.args
        ):
            return None
        values: dict[str, ast.expr] = dict(zip(parameters, node.args, strict=False))
        for keyword in node.keywords:
            if keyword.arg is None:
                return None
            values[keyword.arg] = keyword.value
        name = _literal(values.get("name"))
        if not isinstance(name, str):
            return None
        package: list[str] | None = self.package
        members: list[str] = []
        if relative_name:
            stem = name.lstrip(".")
            level = len(name) - len(stem)
            package = self._package(values.get("package"))
        else:
            stem = name
            requested = 0 if "level" not in values else _literal(values["level"])
            listed = _literal(values.get("fromlist"))
            if type(requested) is not int or requested < 0:
                return None
            level = requested
            if listed is not None:
                if not isinstance(listed, (list, tuple)):
                    return None
                for member in cast(Sequence[object], listed):
                    if not isinstance(member, str):
                        return None
                    members.append(member)
        prefix: list[str] = []
        if level:
            if package is None or level > len(package):
                return None
            prefix = package[: len(package) - level + 1]
        target = ".".join([*prefix, *([stem] if stem else [])])
        if not target:
            return None
        return [f"{target}.{member}" for member in members] or [target]

    def _package(self, node: ast.expr | None) -> list[str] | None:
        if isinstance(node, ast.Name) and node.id == "__package__":
            return self.package
        value = _literal(node)
        return value.split(".") if isinstance(value, str) and value else None


def imports(module: str, source: str) -> list[tuple[int, str]]:
    """List static imports and the dynamic imports whose target is a literal."""
    tree = ast.parse(source)
    result = DynamicImports(module, tree).found
    parts = module.split(".")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            result.extend((node.lineno, item.name) for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(parts[: -node.level] + ([base] if base else []))
            result.extend((node.lineno, f"{base}.{item.name}") for item in node.names)
    return result


def _core_layers(package: str, layer: str, *, plugin: bool) -> frozenset[str]:
    if not plugin:
        return frozenset(LAYERS[layer])
    return frozenset() if package in CORE_INDEPENDENT_PLUGINS else PLUGIN_CONTRACTS


def python_violations(module: str, source: str, *, plugin: bool = False) -> list[str]:
    parts = module.split(".")
    layer = parts[1] if len(parts) > 1 else "runtime"
    allowed = _core_layers(parts[0], layer, plugin=plugin)
    violations: list[str] = []
    for line, name in imports(module, source):
        imported = name.split(".")
        top = imported[0]
        if top in EXPERIMENT_PACKAGES:
            violations.append(f"line {line}: application code cannot import experiments")
        elif top == "bunnyui":
            if len(imported) < 2 or imported[1] not in allowed:
                violations.append(f"line {line}: {module} cannot import {name}")
        elif not plugin and top in PLUGIN_PACKAGES:
            if layer != "runtime":
                violations.append(f"line {line}: concrete plugin import outside composition")
        elif top not in sys.stdlib_module_names and not (
            (plugin and top == parts[0])
            or (plugin and top in PLUGIN_EXTERNAL.get(parts[0], set()))
            or (not plugin and (layer == "runtime" or top in EXTERNAL[layer]))
        ):
            violations.append(f"line {line}: {module} cannot import {name}")
    violations.extend(
        f"line {line}: {module} must call a dynamic import directly with a literal target"
        for line in DynamicImports(module, ast.parse(source)).unresolved
    )
    return violations


def _resolve_target(target: str, sources: dict[str, str]) -> str | None:
    while target:
        if target in sources:
            return target
        init = f"{target}.__init__"
        if init in sources:
            return init
        target = target.rpartition(".")[0]
    return None


def import_graph(sources: dict[str, str]) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {module: set() for module in sources}
    for module, source in sources.items():
        for _, target in imports(module, source):
            resolved = _resolve_target(target, sources)
            if resolved is not None:
                graph[module].add(resolved)
    return graph


def cycles(graph: dict[str, set[str]]) -> list[str]:
    active: list[str] = []
    visited: set[str] = set()
    found: list[str] = []

    def visit(node: str) -> None:
        if node in active:
            found.append("Import cycle: " + " -> ".join([*active[active.index(node) :], node]))
            return
        if node in visited:
            return
        visited.add(node)
        active.append(node)
        for target in sorted(graph.get(node, set())):
            visit(target)
        active.pop()

    for node in sorted(graph):
        visit(node)
    return found


def _strip_js_comments(source: str) -> str:
    """Replace JS/TS and HTML comments with spaces while preserving string literals."""
    output: list[str] = []
    index = 0
    length = len(source)
    while index < length:
        char = source[index]
        if char in {"'", '"', "`"}:
            quote = char
            output.append(char)
            index += 1
            while index < length:
                current = source[index]
                output.append(current)
                index += 1
                if current == "\\" and index < length:
                    output.append(source[index])
                    index += 1
                elif current == quote or (quote != "`" and current == "\n"):
                    break
        elif char == "/" and index + 1 < length and source[index + 1] == "/":
            output.append(" ")
            index += 2
            while index < length and source[index] != "\n":
                index += 1
        elif char == "/" and index + 1 < length and source[index + 1] == "*":
            output.append(" ")
            index += 2
            while index + 1 < length and source[index : index + 2] != "*/":
                if source[index] == "\n":
                    output.append("\n")
                index += 1
            index += 2
        elif source[index : index + 4] == "<!--":
            output.append(" ")
            index += 4
            while index < length and source[index : index + 3] != "-->":
                if source[index] == "\n":
                    output.append("\n")
                index += 1
            index += 3
        else:
            output.append(char)
            index += 1
    return "".join(output)


def _frontend_roots(path: Path) -> tuple[Path, Path, int, str] | None:
    parts = path.parts
    if "src" not in parts:
        return None
    root = len(parts) - 1 - parts[::-1].index("src")
    src_root = Path(*parts[: root + 1]).resolve()
    if root >= 2 and parts[root - 2 : root] == ("apps", "web"):
        repo_root = Path(*parts[: root - 2]).resolve()
    else:
        repo_root = ROOT.resolve()
    layer = parts[root + 1] if len(parts) > root + 2 else "composition"
    return repo_root, src_root, root, layer


def _is_application_api(resolved: Path, relative_src: tuple[str, ...]) -> bool:
    """Recognize API modules by name, so that a new shared `*-api` needs no registration.

    Directories and compound suffixes count too, as in `x-api/index` and `x-api.svelte.ts`.
    """
    names = (part.split(".", 1)[0] for part in relative_src or (resolved.name,))
    return any(name == "api" or name.endswith("-api") for name in names)


def frontend_violations(path: Path, source: str) -> list[str]:
    roots = _frontend_roots(path)
    if roots is None:
        return []
    repo_root, src_root, root, layer = roots
    parts = path.parts
    allowed = {
        "features": {"shared", "ui", "live", "rendering", "contracts"},
        "rendering": {"rendering", "shared", "ui", "contracts"},
        "ui": {"ui", "shared", "contracts"},
        "shared": {"shared", "contracts"},
        "live": {"shared", "live", "contracts"},
    }
    cleaned = _strip_js_comments(source)
    violations: list[str] = []
    for match in DYNAMIC_IMPORT.finditer(cleaned):
        if not STATIC_STRING.fullmatch(match.group(1)):
            violations.append(f"{path}: computed dynamic imports are forbidden by boundary checks")
    if layer in {"ui", "rendering"} and GLOBAL_FETCH.search(cleaned):
        violations.append(f"{path}: UI primitives and renderers cannot call network APIs directly")
    contracts_root = repo_root / "contracts"
    experiments_root = repo_root / "experiments"
    for target in IMPORT.findall(cleaned):
        if not target.startswith("."):
            continue
        clean_target = target.split("?", 1)[0].split("#", 1)[0]
        resolved = (path.parent / clean_target).resolve()
        if resolved.suffix == ".css":
            continue
        if resolved.is_relative_to(experiments_root) or "experiments" in resolved.parts:
            violations.append(f"{path}: application code cannot import experiments")
            continue
        relative_src: tuple[str, ...] = ()
        if resolved.is_relative_to(contracts_root) and resolved != contracts_root:
            destination = "contracts"
        elif resolved.is_relative_to(src_root):
            relative_src = resolved.relative_to(src_root).parts
            destination = relative_src[0] if relative_src else "composition"
        else:
            destination = "outside"
        same_feature = (
            layer == destination == "features"
            and len(parts) > root + 3
            and len(relative_src) >= 3
            and parts[root + 2] == relative_src[1]
        )
        if layer in allowed and destination not in allowed[layer] and not same_feature:
            violations.append(f"{path}: {layer} cannot import {target}")
        if layer in {"ui", "rendering"} and _is_application_api(resolved, relative_src):
            violations.append(f"{path}: UI primitives and renderers cannot call application APIs")
        if (
            layer in {"ui", "rendering"}
            and destination == "contracts"
            and resolved.name not in TYPE_ONLY_CONTRACTS
        ):
            violations.append(
                f"{path}: UI primitives and renderers cannot import generated API clients"
            )
    return violations


def main() -> None:
    violations: list[str] = []
    sources: dict[str, str] = {}
    plugin_roots = sorted(path for path in (ROOT / "plugins").iterdir() if path.is_dir())
    for base, plugin in [(ROOT / "backend/src", False), *((path, True) for path in plugin_roots)]:
        for path in sorted(base.rglob("*.py")):
            module = ".".join(path.relative_to(base).with_suffix("").parts)
            sources[module] = path.read_text()
            violations.extend(python_violations(module, sources[module], plugin=plugin))
    violations.extend(cycles(import_graph(sources)))
    for path in sorted((ROOT / "apps/web/src").rglob("*")):
        if path.suffix in {".ts", ".svelte"}:
            violations.extend(frontend_violations(path, path.read_text()))
    if violations:
        raise SystemExit("Dependency boundary violations:\n" + "\n".join(violations))
    print("Dependency boundaries passed (Python layers, public plugins, and UI features).")


if __name__ == "__main__":
    main()
