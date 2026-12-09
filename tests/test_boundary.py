"""The ``framemark`` package must not depend on any web server code or web framework.

It ships as the pipx-installed CLI, SDK and players, and the trust registry server (kept
separately) depends on it, never the other way round. So no module here may import FastAPI,
Starlette, pydantic, uvicorn, multipart, psycopg, httpx or the server's package
(``framemark_api``, formerly ``framemark.api``), not even inside a function. Logic the server
needs (record formats, ``apply_entry``, ``evaluate_key``, Merkle proofs) lives here, and the
server calls it.
"""

import ast
import subprocess
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent / "framemark"
# Top-level packages only the registry server installs.
WEB_ONLY = {"fastapi", "starlette", "pydantic", "uvicorn", "multipart", "psycopg", "psycopg_pool", "httpx"}
SERVER = ("framemark_api", "framemark.api")


def _is_web(module: str) -> bool:
    return (module.split(".")[0] in WEB_ONLY
            or any(module == s or module.startswith(s + ".") for s in SERVER))


def _core_files() -> list[Path]:
    return sorted(PKG.rglob("*.py"))


def _imports(path: Path) -> list[tuple[int, str]]:
    """Every module ``path`` imports (relative imports resolved), with its line number,
    including imports inside functions."""
    package = ["framemark", *path.relative_to(PKG).parent.parts]
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if isinstance(node, ast.Import):
            found += [(node.lineno, a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[:len(package) - (node.level - 1)]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            found.append((node.lineno, module))
            if module == "framemark":        # ``from framemark import api`` / ``from . import api``
                found += [(node.lineno, f"framemark.{a.name}") for a in node.names]
    return found


def test_core_files_found():
    names = {p.name for p in _core_files()}
    assert {"frame.py", "registry.py", "cli.py", "sdk.py"} <= names


def test_rule_catches_a_web_import():
    """The checks below would see a violation (guards against a rule that matches nothing)."""
    assert _is_web("fastapi.routing") and _is_web("framemark_api.app") and _is_web("framemark.api")
    assert not _is_web("framemark.registry") and not _is_web("cryptography.hazmat")


def test_core_does_not_import_the_server_or_web_packages():
    bad = [f"{p.relative_to(PKG.parent)}:{line}: {mod}"
           for p in _core_files() for line, mod in _imports(p) if _is_web(mod)]
    assert not bad, "framemark imports server code or web packages:\n" + "\n".join(bad)


def test_cli_import_loads_no_web_modules():
    """The same rule at run time: importing the CLI and SDK pulls in nothing from the web side."""
    code = ("import sys, framemark, framemark.cli, framemark.sdk, framemark.registry_client; "
            f"web = {sorted(WEB_ONLY)!r}; "
            "print(sorted(m for m in sys.modules if m.startswith(('framemark_api', 'framemark.api')) "
            "or m.split('.')[0] in web))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                         cwd=PKG.parent)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"
