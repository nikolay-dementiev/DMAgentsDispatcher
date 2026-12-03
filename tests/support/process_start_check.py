"""Finds every way the source tree could start a process outside the one process starter.

Like the layer checker it reads source text only, so it can be tested on synthetic snippets and
then pointed at the real tree. It is a convention gate: it cannot prove arbitrary dynamic
behaviour, so it also refuses the dynamic doors it knows (`__import__`, `import_module`).
"""

import ast
from collections.abc import Mapping
from dataclasses import dataclass

STARTER_MODULE = "agents_dispatcher/adapters/system/subprocess_starter.py"

# The one stand-alone script that cannot receive an injected starter; see its module docstring.
ALLOWED_OUTSIDE: Mapping[str, str] = {
    "agents_dispatcher/adapters/system/launcher_shim.py": (
        "runs under `python -I -S -B` and cannot import the package; the supervisor writes the "
        "records of what it starts from the lines it reports"
    ),
}

FORBIDDEN_MODULES = frozenset({"subprocess", "pty", "multiprocessing", "asyncio.subprocess"})
FORBIDDEN_OS = frozenset(
    {
        "system",
        "popen",
        "fork",
        "forkpty",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "posix_spawn",
        "posix_spawnp",
        "startfile",
    }
)
FORBIDDEN_ASYNCIO = frozenset({"create_subprocess_exec", "create_subprocess_shell"})
DYNAMIC_IMPORTS = frozenset({"__import__", "import_module"})


@dataclass(frozen=True)
class StartViolation:
    """One place that could start a process."""

    module: str
    line: int
    detail: str


def check_process_starts(sources: Mapping[str, str]) -> list[StartViolation]:
    """Return every process start outside the starter module and the reviewed allow-list."""
    found: list[StartViolation] = []
    for path, text in sorted(sources.items()):
        if path == STARTER_MODULE or path in ALLOWED_OUTSIDE:
            continue
        found.extend(_violations(path, ast.parse(text)))
    return found


def _violations(path: str, tree: ast.AST) -> list[StartViolation]:
    """Return what one module does that starts a process."""
    found: list[StartViolation] = []
    for node in ast.walk(tree):
        detail = _detail(node)
        if detail is not None:
            found.append(StartViolation(path, getattr(node, "lineno", 0), detail))
    return found


def _detail(node: ast.AST) -> str | None:  # noqa: PLR0911 - one answer per kind of node
    """Name what `node` does that starts a process, or None."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            if _forbidden_module(alias.name):
                return f"imports {alias.name}"
    if isinstance(node, ast.ImportFrom):
        return _import_from(node)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        if node.value.id == "os" and node.attr in FORBIDDEN_OS:
            return f"uses os.{node.attr}"
        if node.value.id == "asyncio" and node.attr in FORBIDDEN_ASYNCIO | {"subprocess"}:
            return f"uses asyncio.{node.attr}"
    if isinstance(node, ast.Call):
        return _dynamic(node)
    return None


def _import_from(node: ast.ImportFrom) -> str | None:
    """Name a `from ... import` that reaches a way to start a process."""
    module = node.module or ""
    if _forbidden_module(module):
        return f"imports from {module}"
    names = {alias.name for alias in node.names}
    if module == "os" and names & FORBIDDEN_OS:
        return f"imports os.{min(names & FORBIDDEN_OS)}"
    asyncio_names = names & (FORBIDDEN_ASYNCIO | {"subprocess"})
    if module == "asyncio" and asyncio_names:
        return f"imports asyncio.{min(asyncio_names)}"
    return None


def _dynamic(node: ast.Call) -> str | None:
    """Name a dynamic import of a module that starts processes."""
    function = node.func
    name = function.id if isinstance(function, ast.Name) else getattr(function, "attr", None)
    if name not in DYNAMIC_IMPORTS or not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        if _forbidden_module(first.value):
            return f"imports {first.value} dynamically"
        return None
    return f"{name} with a name that is not a constant"


def _forbidden_module(name: str) -> bool:
    """Return whether `name` is, or sits inside, a module that starts processes."""
    return any(name == module or name.startswith(f"{module}.") for module in FORBIDDEN_MODULES)
