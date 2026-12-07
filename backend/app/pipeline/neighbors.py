"""Deterministic 1-hop import and symbol neighbor selection without LLM calls."""

import posixpath
import re
from collections.abc import Iterable, Mapping
from pathlib import PurePosixPath

from app.pipeline.diff_cleaner import excluded, safe_path

CODE_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".java",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".hpp",
    ".go",
    ".cs",
    ".rs",
    ".php",
}
IMPORT_PATTERNS = (
    re.compile(r"""^\s*from\s+([.\w]+)\s+import\b""", re.M),
    re.compile(r"""^\s*import\s+([\w.]+)""", re.M),
    re.compile(r"""\bfrom\s+["']([^"']+)["']"""),
    re.compile(r"""\brequire\(\s*["']([^"']+)["']\s*\)"""),
    re.compile(r"""^\s*#include\s+"([^"]+)\"""", re.M),
    re.compile(r"""^\s*(?:use|mod)\s+([\w:]+)""", re.M),
    re.compile(r"""^\s*using\s+([\w.]+)\s*;""", re.M),
)
GO_IMPORT_STR = re.compile(r"""^\s*(?:\w+\s+)?"([^"]+)"\s*$""", re.M)
IDENT_TOKEN = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{3,}\b")
IGNORED_TOKENS = {
    "self",
    "this",
    "true",
    "false",
    "null",
    "none",
    "return",
    "import",
    "export",
    "default",
    "const",
    "function",
    "class",
    "async",
    "await",
    "public",
    "private",
    "protected",
    "static",
    "void",
    "string",
    "number",
    "boolean",
    "from",
    "with",
    "else",
    "elif",
    "while",
    "match",
    "case",
    "struct",
    "interface",
    "type",
    "impl",
    "package",
}


def _resolve_relative(base_file: str, spec: str) -> set[str]:
    parent = str(PurePosixPath(base_file).parent)
    if spec.startswith(".") and "/" in spec:
        joined = posixpath.normpath(posixpath.join("" if parent == "." else parent, spec))
        candidates = {joined}
        for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".py", ".go", ".rs", ".cs", ".h", ".hpp"):
            candidates.add(joined + ext)
            candidates.add(posixpath.join(joined, "index" + ext))
        return {c for c in candidates if not c.startswith("..")}
    if spec.startswith("."):
        dots = len(spec) - len(spec.lstrip("."))
        rel = spec.lstrip(".").replace(".", "/")
        anc = PurePosixPath(base_file).parents
        base_dir = str(anc[min(dots - 1, len(anc) - 1)])
        prefix = "" if base_dir == "." else base_dir
        joined = posixpath.normpath(posixpath.join(prefix, rel))
        return {joined + ".py", posixpath.join(joined, "__init__.py")}
    return set()


def _extract_clues(changed_files: Mapping[str, str]) -> tuple[set[str], set[str], set[str]]:
    exact_paths: set[str] = set()
    module_fragments: set[str] = set()
    identifiers: set[str] = set()
    for path, content in changed_files.items():
        for pattern in IMPORT_PATTERNS:
            for match in pattern.findall(content):
                if match.startswith("."):
                    exact_paths.update(_resolve_relative(path, match))
                normalized = match.replace("::", "/").replace(".", "/").strip("/")
                if normalized:
                    module_fragments.add(normalized.lower())
                    module_fragments.update(
                        part.lower() for part in normalized.split("/") if len(part) >= 3
                    )
        if path.endswith(".go") and "import" in content:
            for match in GO_IMPORT_STR.findall(content):
                parts = [p.lower() for p in match.split("/") if len(p) >= 3]
                module_fragments.update(parts)
                if len(parts) >= 2:
                    module_fragments.add("/".join(parts[-2:]))
        if path.endswith((".c", ".h", ".cc", ".cpp", ".hpp")):
            for match in re.findall(r"""#include\s+"([^"]+)\"""", content):
                parent = str(PurePosixPath(path).parent)
                exact_paths.add(
                    posixpath.normpath(posixpath.join("" if parent == "." else parent, match))
                )
        for token in IDENT_TOKEN.findall(content):
            lower = token.lower()
            if lower not in IGNORED_TOKENS:
                identifiers.add(lower)
    return exact_paths, module_fragments, identifiers


def select_neighbor_paths(
    changed_files: Mapping[str, str],
    tree_paths: Iterable[str],
    *,
    max_files: int = 15,
) -> list[str]:
    """Rank untouched repository files by deterministic import and symbol overlap."""
    if not changed_files or max_files < 1:
        return []
    exact_paths, module_fragments, identifiers = _extract_clues(changed_files)
    changed_dirs = {PurePosixPath(p).parent.as_posix() for p in changed_files}
    scored: list[tuple[int, str]] = []
    for raw_path in tree_paths:
        if raw_path in changed_files or not safe_path(raw_path) or excluded(raw_path):
            continue
        posix = PurePosixPath(raw_path)
        if posix.suffix.lower() not in CODE_EXTENSIONS:
            continue
        score = 0
        if raw_path in exact_paths:
            score += 100
        no_ext = raw_path[: -len(posix.suffix)].lower() if posix.suffix else raw_path.lower()
        stem = posix.stem.lower()
        if any(no_ext == frag or no_ext.endswith("/" + frag) for frag in module_fragments):
            score += 60
        elif stem in module_fragments:
            score += 35
        if stem not in {"index", "main", "init", "__init__", "mod", "lib", "utils", "types"}:
            if stem in identifiers:
                score += 20
        parts = {p.lower() for p in posix.parts[:-1]}
        score += 8 * len(parts & module_fragments)
        if posix.parent.as_posix() in changed_dirs and score > 0:
            score += 10
        if (
            any(part in {"test", "tests", "__tests__", "spec"} for part in parts)
            and raw_path not in exact_paths
        ):
            score -= 25
        if score > 0:
            scored.append((score, raw_path))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [path for _, path in scored[:max_files]]
