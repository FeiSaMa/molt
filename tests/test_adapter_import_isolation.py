"""V8R-14: adapters/** 的静态导入、socket 与 broker 状态隔离检查。

C-3 要求接入方不修改被接入方内部代码。adapter v0 契约把唯一 molt 接口限定为
公开 `molt` CLI 子进程，禁止 import molt、访问 kernel socket 或读取 broker 状态。

本模块对 `adapters/**/*.py`（含共享 `adapters/conformance/`）做静态 AST 检查：

- 不 import `molt` 或 `molt.*`，含静态可判的 `importlib.import_module`、
  `__import__`、`runpy.run_module` 动态导入与静态 `exec`/`eval` 中的导入；
- 不 import socket/网络模块，不使用 `AF_UNIX` / `socketpair` 等 Unix socket；
- 不引用 broker 状态名（`broker.json`、`broker.lock`、
  `project-session.json`、`project-session.lock`、`kernel.sock`）或
  `MOLT_KERNEL_SOCKET`。

L3 opt-in 探针在独立网络命名空间中只使用 loopback socket 与本地 fixture
HTTP 服务（见 adapters/README.md 与 docs/operations/harness-adapters.md），因此
仅对下列固定 L3 文件放行网络模块导入。即使在这些文件中，molt import、
AF_UNIX/kernel socket 与 broker 状态访问也一律禁止。
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCAN_ROOTS = tuple(
    root for root in (ROOT / "adapters", ROOT / "conformance") if root.is_dir()
)
REQUIRED_SOURCES = (
    "adapters/codex/main.py",
    "adapters/conformance/model.py",
    "adapters/opencode/main.py",
)

L3_NETWORK_ALLOWLIST = frozenset(
    {
        "adapters/codex/l3/transport.py",
        "adapters/l3_support/provider.py",
        "adapters/l3_support/sandbox.py",
        "adapters/l3_support/scenarios.py",
        "adapters/opencode/l3/transport.py",
    }
)

NETWORK_MODULE_ROOTS = frozenset(
    {
        "_socket",
        "aiohttp",
        "asyncio",
        "ftplib",
        "http",
        "httpx",
        "imaplib",
        "paramiko",
        "poplib",
        "requests",
        "socket",
        "socketserver",
        "smtplib",
        "ssl",
        "telnetlib",
        "urllib",
        "webbrowser",
        "websocket",
        "websockets",
        "xmlrpc",
    }
)
NETWORK_SPECIAL_MODULES = ("multiprocessing.connection",)

DYNAMIC_IMPORT_CALLS = frozenset(
    {
        "__import__",
        "builtins.__import__",
        "importlib.__import__",
        "importlib.import_module",
        "runpy.run_module",
    }
)
EXEC_CALLS = frozenset({"builtins.eval", "builtins.exec", "eval", "exec"})

BROKER_STATE_TOKENS = (
    "broker",
    "kernel.sock",
    "kernel_sock",
    "molt_kernel_socket",
    "project-session",
    "project_session",
)
UNIX_SOCKET_TOKENS = ("af_local", "af_unix", "socketpair")


def _is_network_module(module: str) -> bool:
    if any(
        module == item or module.startswith(item + ".")
        for item in NETWORK_SPECIAL_MODULES
    ):
        return True
    return module.split(".")[0] in NETWORK_MODULE_ROOTS


def _static_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value
        if isinstance(node.value, bytes):
            return node.value.decode("utf-8", errors="replace")
        return None
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                return None
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _static_str(node.left)
        right = _static_str(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _static_prefix(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        prefix = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                prefix.append(value.value)
            else:
                break
        return "".join(prefix)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _static_str(node.left)
        if left is not None:
            return left + _static_prefix(node.right)
        return _static_prefix(node.left)
    return ""


def _docstring_constants(tree: ast.AST) -> set[int]:
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    return docstrings


def _sources() -> list[Path]:
    assert SCAN_ROOTS, f"adapter scan roots missing under {ROOT}"
    paths: list[Path] = []
    for root in SCAN_ROOTS:
        assert not root.is_symlink(), f"adapter scan root must not be a symlink: {root}"
        for path in sorted(root.rglob("*.py")):
            assert not path.is_symlink(), f"adapter source must not be a symlink: {path}"
            if path.is_file():
                paths.append(path)
    return paths


def _package_parts(path: Path) -> tuple[str, ...]:
    return path.relative_to(ROOT).parts[:-1]


def _resolve_relative(
    package: tuple[str, ...], level: int, module: str | None
) -> tuple[str, ...] | None:
    if level > len(package):
        return None
    base = package[: len(package) - level + 1]
    if module:
        return base + tuple(module.split("."))
    return base


def _analyze_source(path: Path, findings: dict[str, set[str]]) -> None:
    rel = path.relative_to(ROOT).as_posix()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = _package_parts(path)
    docstrings = _docstring_constants(tree)
    aliases: dict[str, str] = {}

    def add(kind: str, node: ast.AST, message: str) -> None:
        line = getattr(node, "lineno", "?")
        column = getattr(node, "col_offset", "?")
        findings[kind].add(f"{rel}:{line}:{column}: {message}")

    def check_molt(node: ast.AST, module: str, how: str) -> None:
        if module == "molt" or module.startswith("molt."):
            add("molt", node, f"{how} {module}")

    def check_network(node: ast.AST, module: str, how: str) -> None:
        if _is_network_module(module) and rel not in L3_NETWORK_ALLOWLIST:
            add(
                "network",
                node,
                f"{how} {module} (only L3 opt-in probe may use loopback network)",
            )

    def scan_tokens(node: ast.AST, value: str) -> None:
        folded = value.casefold()
        for token in BROKER_STATE_TOKENS:
            if token in folded:
                add("broker", node, f"broker state reference {token!r} in {value!r}")
        for token in UNIX_SOCKET_TOKENS:
            if token in folded:
                add("unix_socket", node, f"Unix socket reference {token!r} in {value!r}")

    # First pass: static imports and alias bindings used by dynamic import calls.
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                check_molt(node, alias.name, "imports")
                check_network(node, alias.name, "imports")
                local = alias.asname or alias.name.split(".")[0]
                aliases[local] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                resolved = _resolve_relative(package, node.level, node.module)
                if resolved is None:
                    continue
                module = ".".join(resolved)
                check_molt(node, module, "imports")
                check_network(node, module, "imports")
                for alias in node.names:
                    if alias.name != "*":
                        local = alias.asname or alias.name
                        aliases[local] = f"{module}.{alias.name}"
            else:
                module = node.module or ""
                check_molt(node, module, "imports")
                check_network(node, module, "imports")
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    aliases[local] = f"{module}.{alias.name}" if module else alias.name

    def callee_name(node: ast.AST) -> str | None:
        parts: list[str] = []
        current = node
        while isinstance(current, ast.Attribute):
            parts.append(current.attr)
            current = current.value
        if not isinstance(current, ast.Name):
            return None
        parts.append(current.id)
        parts.reverse()
        head = aliases.get(parts[0], parts[0])
        return ".".join([head, *parts[1:]])

    # Second pass: dynamic imports, embedded exec/eval imports, tokens and names.
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            callee = callee_name(node.func)
            if callee in DYNAMIC_IMPORT_CALLS:
                argument = node.args[0] if node.args else None
                if argument is None:
                    for keyword in node.keywords:
                        if keyword.arg in {"name", "mod_name"}:
                            argument = keyword.value
                            break
                if argument is not None:
                    value = _static_str(argument)
                    if value is not None:
                        check_molt(node, value, f"dynamic import via {callee}")
                        check_network(node, value, f"dynamic import via {callee}")
                    else:
                        prefix = _static_prefix(argument)
                        if prefix == "molt" or prefix.startswith("molt."):
                            add("molt", node, f"dynamic import prefix {prefix!r} via {callee}")
                        root = prefix.split(".")[0]
                        if root in NETWORK_MODULE_ROOTS and rel not in L3_NETWORK_ALLOWLIST:
                            add(
                                "network",
                                node,
                                f"dynamic import prefix {prefix!r} via {callee}",
                            )
            elif callee in EXEC_CALLS:
                argument = node.args[0] if node.args else None
                code = _static_str(argument) if argument is not None else None
                if code:
                    try:
                        embedded = ast.parse(code, filename=f"{rel}:embedded")
                    except SyntaxError:
                        embedded = None
                    if embedded is not None:
                        for child in ast.walk(embedded):
                            if isinstance(child, ast.Import):
                                for alias in child.names:
                                    check_molt(node, alias.name, f"embedded {callee} import")
                                    check_network(node, alias.name, f"embedded {callee} import")
                            elif isinstance(child, ast.ImportFrom) and not child.level:
                                module = child.module or ""
                                check_molt(node, module, f"embedded {callee} import")
                                check_network(node, module, f"embedded {callee} import")

        if isinstance(node, ast.Constant) and id(node) not in docstrings:
            value = _static_str(node)
            if value is not None:
                scan_tokens(node, value)
        elif isinstance(node, (ast.BinOp, ast.JoinedStr)):
            value = _static_str(node)
            if value is not None:
                scan_tokens(node, value)

        if isinstance(node, ast.Name):
            scan_tokens(node, node.id)
        elif isinstance(node, ast.Attribute):
            scan_tokens(node, node.attr)
        elif isinstance(node, ast.arg):
            scan_tokens(node, node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scan_tokens(node, node.name)
        elif isinstance(node, ast.keyword) and node.arg is not None:
            scan_tokens(node, node.arg)


def _scan() -> dict[str, list[str]]:
    findings: dict[str, set[str]] = {
        "molt": set(),
        "network": set(),
        "broker": set(),
        "unix_socket": set(),
    }
    for path in _sources():
        _analyze_source(path, findings)
    return {key: sorted(values) for key, values in findings.items()}


def test_adapter_sources_are_present_and_cover_conformance() -> None:
    relative = {path.relative_to(ROOT).as_posix() for path in _sources()}
    assert relative, f"no adapter Python sources found under {SCAN_ROOTS}"
    for required in REQUIRED_SOURCES:
        assert required in relative
    assert any(path.startswith("adapters/conformance/") for path in relative)


def test_network_allowlist_is_limited_to_l3_probe_modules() -> None:
    sources = {path.relative_to(ROOT).as_posix() for path in _sources()}
    assert L3_NETWORK_ALLOWLIST <= sources
    for relative in L3_NETWORK_ALLOWLIST:
        assert relative.startswith(
            ("adapters/l3_support/", "adapters/codex/l3/", "adapters/opencode/l3/")
        ), relative


def test_adapters_import_no_molt_modules() -> None:
    findings = _scan()["molt"]
    assert findings == [], "molt imports are forbidden under adapters/**:\n" + "\n".join(findings)


def test_adapters_use_no_sockets_or_network_outside_l3_probe() -> None:
    scanned = _scan()
    findings = scanned["network"] + scanned["unix_socket"]
    assert findings == [], (
        "socket/network use is forbidden outside the fixed L3 probe allowlist:\n"
        + "\n".join(findings)
    )


def test_adapters_read_no_broker_state_or_kernel_socket() -> None:
    findings = _scan()["broker"]
    assert findings == [], (
        "broker state/kernel socket references are forbidden under adapters/**:\n"
        + "\n".join(findings)
    )
