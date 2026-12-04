"""Redact private values before they enter the public event journal."""

from __future__ import annotations

import json
import re


_EMAIL = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_WINDOWS_PATH = re.compile(
    r"(?i)(?<![\w])(?:"
    r"[a-z]:[\\/][^\\/\s\"'<>，。；;]+(?:[\\/][^\\/\s\"'<>，。；;]+)*"
    r"|(?<!\\)\\\\(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:]+\]|\?)\\[^\\/\s\"'<>，。；;]+"
    r"(?:[\\/][^\\/\s\"'<>，。；;]+)*"
    r")"
)
_HOME_PATH = re.compile(r"(?i)(?<![\w.])/(?:home|users)/[^\s\"'<>，。；;]+")
_URL_SECRET = re.compile(
    r"(?i)([?&](?:api[_-]?key|access[_-]?token|client[_-]?secret|"
    r"password|passwd|token|secret|authorization|key)=)([^&#\s\"']+)"
)
_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|"
    r"password|passwd|token|secret|authorization)\b\s*(?::=?|=(?!=))\s*)"
    r"(\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;&#，；。\"']+)"
)
_TOKEN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})\b"
)
_PRIVATE_KEY = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")
_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN ((?:RSA |EC |OPENSSH )?PRIVATE KEY)-----.*?-----END \1-----",
    re.DOTALL,
)
_EXAMPLE_EMAIL = re.compile(r"(?i)@(?:example\.(?:com|org|net|invalid)|example|test|invalid)$")
_TEST_TOKEN = "ghp_abcdefghijklmnopqrstuvwxyz1234"
_JSON_STRING = re.compile(r'"(?:\\.|[^"\\])*"')
_JSON_CREDENTIAL = re.compile(
    r'(?i)"(?:api[_-]?key|access[_-]?token|client[_-]?secret|password|passwd|token|secret|authorization)"'
    r'\s*:\s*"((?:\\.|[^"\\])*)"'
)
_JSON_MEMBER = re.compile(
    rf'(?P<key>{_JSON_STRING.pattern})\s*:\s*(?P<value>{_JSON_STRING.pattern})',
    re.DOTALL,
)
_JSON_CREDENTIAL_NAMES = frozenset({
    "api_key", "api-key", "access_token", "access-token", "client_secret",
    "client-secret", "password", "passwd", "token", "secret", "authorization",
})
_BACKSLASH = chr(92)
_MATH_DELIMITER = re.compile(
    r"(?<!" + re.escape(_BACKSLASH) + r")(?:\$|"
    + re.escape(_BACKSLASH + "(") + "|"
    + re.escape(_BACKSLASH + "[") + ")"
)
_LATEX_COMMANDS = frozenset({
    "alpha", "approx", "bar", "begin", "beta", "boldsymbol", "cdot", "chi",
    "cos", "delta", "ddot", "div", "dot", "ell", "end", "epsilon", "equiv",
    "eta", "exists", "exp", "forall", "frac", "gamma", "geq", "hat", "hbar",
    "infty", "int", "kappa", "lambda", "left", "leftarrow", "leq", "lim",
    "ln", "mapsto", "mathbb", "mathbf", "mathcal", "mathfrak", "mathrm",
    "mathscr", "mu", "nabla", "neq", "nu", "omega", "operatorname", "oplus",
    "otimes", "overline", "partial", "phi", "pi", "pm", "prod", "propto",
    "psi", "qquad", "quad", "rho", "right", "rightarrow", "sigma", "sim",
    "simeq", "sin", "sqrt", "subset", "sum", "supset", "tan", "tau", "text",
    "theta", "tilde", "times", "to", "varepsilon", "varphi", "vec", "xi",
    "zeta",
})
_LATEX_SEGMENT = re.compile(r"(?i)^([a-z]+)(?:$|[{}^_()$,;=+\-*])")
_REDACTED_VALUE = re.compile(r"(?i)^<redacted(?:-[a-z-]+)?>$")
_PLACEHOLDER_UNQUOTED = re.compile(
    r"(?i)^(?:"
    r"\?(?:\d+)?"
    r"|%s"
    r"|%\([a-z_][a-z0-9_]*\)s"
    r"|:[a-z_][a-z0-9_]*"
    r"|:\d+"
    r"|\$\d+"
    r"|@[a-z_][a-z0-9_]*"
    r"|none|null|nil|undefined|true|false"
    r")$"
)


def _split_unbalanced_suffix(value: str) -> tuple[str, str]:
    """Separate trailing syntax closers or literal line-break escapes from an unquoted token."""
    pairs = {")": "(", "]": "[", "}": "{"}
    end = len(value)
    while end > 0:
        if end >= 2 and value[end - 2] == _BACKSLASH and value[end - 1] in {"n", "r", "t"}:
            end -= 2
            continue
        if value[end - 1] == ":":
            end -= 1
            continue
        closer = value[end - 1]
        if closer in pairs:
            opener = pairs[closer]
            if value[:end].count(closer) > value[:end].count(opener):
                end -= 1
                continue
        break
    return value[:end], value[end:]


def _is_placeholder_secret(raw_value: str) -> bool:
    if len(raw_value) >= 2 and raw_value[0] == raw_value[-1] and raw_value[0] in {"'", '"'}:
        inner = raw_value[1:-1]
        return inner == "" or bool(_REDACTED_VALUE.fullmatch(inner))
    core, _ = _split_unbalanced_suffix(raw_value)
    if not core:
        return True
    return bool(_REDACTED_VALUE.fullmatch(core) or _PLACEHOLDER_UNQUOTED.fullmatch(core))


def _redact_secret_match(match: re.Match[str]) -> str:
    raw_value = match.group(2)
    if _is_placeholder_secret(raw_value):
        return match.group()
    if len(raw_value) >= 2 and raw_value[0] == raw_value[-1] and raw_value[0] in {"'", '"'}:
        return f"{match.group(1)}<redacted>"
    _, suffix = _split_unbalanced_suffix(raw_value)
    return f"{match.group(1)}<redacted>{suffix}"


def sanitize_public_text(value: str) -> str:
    """Keep the surrounding evidence while removing likely personal data."""
    value = _PRIVATE_KEY_BLOCK.sub("<redacted-private-key>", value)
    value = _URL_SECRET.sub(_redact_secret_match, value)
    value = _ASSIGNMENT.sub(_redact_secret_match, value)
    value = _TOKEN.sub("<redacted-token>", value)
    value = _PRIVATE_KEY.sub("<redacted-private-key>", value)
    value = _EMAIL.sub("<redacted-email>", value)
    text = value
    value = _WINDOWS_PATH.sub(
        lambda match: (
            match.group()
            if _MATH_DELIMITER.search(text, 0, match.start()) and _is_latex_command_path(match)
            else "<redacted-path>"
        ),
        text,
    )
    return _HOME_PATH.sub("<redacted-path>", value)


def sanitize_public_payload(value: object) -> object:
    if isinstance(value, str):
        return sanitize_public_text(value)
    if isinstance(value, list):
        for index, item in enumerate(value):
            value[index] = sanitize_public_payload(item)
        return value
    if isinstance(value, dict):
        for key, item in value.items():
            value[key] = sanitize_public_payload(item)
        return value
    return value


def _is_latex_command_path(match: re.Match[str]) -> bool:
    """Avoid interpreting TeX control words in math context as Windows paths."""
    value = match.group()
    drive = re.match(r"(?i)^[a-z]:\\(.+)$", value)
    if drive:
        segments = drive.group(1).split("\\")
    else:
        unc = re.match(r"(?i)^\\\\([a-z]+)\\(.+)$", value)
        if not unc:
            return False
        host = unc.group(1)
        if len(host) > 1 and host.lower() not in _LATEX_COMMANDS:
            return False
        segments = unc.group(2).split("\\")
    if any("/" in segment for segment in segments):
        return False
    for segment in segments:
        command = _LATEX_SEGMENT.match(segment)
        if not command or command.group(1).lower() not in _LATEX_COMMANDS:
            return False
    return True


def sensitive_categories(
    value: str, *, scan_paths: bool = True, markdown_math: bool = False,
) -> set[str]:
    """Classify text while keeping syntax escapes from looking like UNC paths."""
    regex_definition = value.startswith("_WINDOWS_PATH = re.compile(")
    value = value.replace("token" + "=" + _TEST_TOKEN, "test-token-placeholder")
    value = value.replace(_TEST_TOKEN, "")
    categories = set()
    if any(not _EXAMPLE_EMAIL.search(match.group()) for match in _EMAIL.finditer(value)):
        categories.add("email")
    if scan_paths:
        paths = [] if regex_definition else list(_WINDOWS_PATH.finditer(value))
        if markdown_math:
            paths = [
                item for item in paths
                if not (_MATH_DELIMITER.search(value, 0, item.start()) and _is_latex_command_path(item))
            ]
        if paths or _HOME_PATH.search(value):
            categories.add("absolute_path")
    if (
        any(not _is_placeholder_secret(match.group(2)) for match in _URL_SECRET.finditer(value))
        or any(not _is_placeholder_secret(match.group(2)) for match in _ASSIGNMENT.finditer(value))
    ):
        categories.add("credential")
    if _PRIVATE_KEY.search(value):
        categories.add("private_key")
    if _TOKEN.search(value):
        categories.add("token")
    return categories


def added_line_categories(value: str, path: str) -> set[str]:
    """Classify one added line using the file's text syntax where it matters."""
    suffix = path.lower().rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    if suffix == "json":
        categories = sensitive_categories(value, scan_paths=False)
        if any(
            not _is_placeholder_secret(f'"{match.group(1)}"')
            for match in _JSON_CREDENTIAL.finditer(value)
        ):
            categories.add("credential")
        decoded: list[str] = []
        for match in _JSON_STRING.finditer(value):
            try:
                item = json.loads(match.group())
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(item, str):
                decoded.append(item)
        if decoded:
            for item in decoded:
                math_context = bool(_MATH_DELIMITER.search(item))
                categories.update(sensitive_categories(item, markdown_math=math_context))
        else:
            # Malformed or non-string JSON syntax stays conservative for paths too.
            categories.update(sensitive_categories(value))
        return categories
    math_context = bool(_MATH_DELIMITER.search(value))
    return sensitive_categories(value, markdown_math=math_context)


def added_json_findings(document: str, added_lines: dict[int, str]) -> set[tuple[int, str]]:
    """Classify changed JSON lines using parsed string and member boundaries."""
    findings: set[tuple[int, str]] = set()
    for line_number, line in added_lines.items():
        findings.update((line_number, category) for category in added_line_categories(line, "file.json"))
    try:
        json.loads(document)
    except (json.JSONDecodeError, TypeError):
        return findings

    def line_at(offset: int) -> int:
        return document.count("\n", 0, offset) + 1

    for match in _JSON_STRING.finditer(document):
        line_number = line_at(match.start())
        if line_number not in added_lines:
            continue
        try:
            value = json.loads(match.group())
        except json.JSONDecodeError:
            continue
        if not isinstance(value, str):
            continue
        math_context = bool(_MATH_DELIMITER.search(value))
        findings.update(
            (line_number, category)
            for category in sensitive_categories(value, markdown_math=math_context)
        )

    for member in _JSON_MEMBER.finditer(document):
        try:
            key = json.loads(member.group("key"))
        except json.JSONDecodeError:
            continue
        if not isinstance(key, str) or key.lower() not in _JSON_CREDENTIAL_NAMES:
            continue
        try:
            member_value = json.loads(member.group("value"))
        except json.JSONDecodeError:
            member_value = None
        if isinstance(member_value, str) and (
            member_value == "" or bool(_REDACTED_VALUE.fullmatch(member_value))
        ):
            continue
        key_line = line_at(member.start("key"))
        value_line = line_at(member.start("value"))
        if key_line in added_lines:
            findings.add((key_line, "credential"))
        if value_line in added_lines:
            findings.add((value_line, "credential"))
    return findings
