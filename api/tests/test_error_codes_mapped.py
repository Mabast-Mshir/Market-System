"""Every error code the API can raise must be known to the web app (it translates them)."""

import ast
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "supermarket"
WEB_CODES = Path(__file__).resolve().parents[2] / "web" / "src" / "i18n" / "errorCodes.ts"
SNAKE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)+$|^[a-z]+$")

# Strings that look like codes to the scanner but are not error codes.
NOT_ERROR_CODES = {
    "admin",  # a role code passed as role_code="admin"
}

# Codes the static scan cannot see; each must appear in errorCodes.ts too.
# (None today: dict-lookup fallbacks such as import_conflict are found by the tuple rule below.
# Add a code here with a comment if a future raise builds its code dynamically.)
UNSCANNABLE: set[str] = set()


def _const(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _scan() -> set[str]:
    found: set[str] = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "code" and (value := _const(kw.value)):
                        found.add(value)
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if (
                    name in {"_bad", "TenderError"}
                    and node.args
                    and (value := _const(node.args[0]))
                ):
                    found.add(value)
                # ValueError("some_code") is re-wrapped as ValidationFailed(code=str(exc)).
                if name == "ValueError" and node.args and (value := _const(node.args[0])):
                    if SNAKE.match(value) and "_" in value:
                        found.add(value)
            # (message, code) pairs in lookup tables and fallbacks, e.g. the importer's
            # _CONSTRAINT_CONFLICTS and its ("...try again", "import_conflict") default.
            if isinstance(node, ast.Tuple) and len(node.elts) == 2:
                message, code = _const(node.elts[0]), _const(node.elts[1])
                if message and code and " " in message and SNAKE.match(code):
                    found.add(code)
    return found - NOT_ERROR_CODES


def _web_codes() -> set[str]:
    return set(re.findall(r'"([a-z0-9_]+)"', WEB_CODES.read_text()))


def test_every_api_error_code_is_in_the_web_list():
    missing = sorted((_scan() | UNSCANNABLE) - _web_codes())
    assert not missing, f"add to web/src/i18n/errorCodes.ts (and en/ar errors): {missing}"


def test_scanner_finds_the_known_hard_cases():
    found = _scan()
    assert {
        "import_conflict",
        "till_code_reserved",
        "layout_overlap",
        "underpaid",
        "pin_invalid",
    } <= found
