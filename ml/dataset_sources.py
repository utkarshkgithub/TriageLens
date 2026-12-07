"""Download, normalize, validate, and de-duplicate training/validation vulnerability datasets."""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pyarrow.parquet as pq
from app.pipeline.ast_extractor import GRAMMARS
from tree_sitter import Language, Parser

from evaluation.prepare_testset import code_hash

CACHE_DIR = Path("ml/cache")
HELDOUT_PATH = Path("evaluation/data/heldout_testset.jsonl")
REVIEWBENCH_DIR = Path("evaluation/benchmarks/reviewbench/v1")

# Avoid upstream noisy misassignments of C memory-safety CWEs to managed languages.
MANAGED_MEMORY_CWES = frozenset(
    {"CWE-119", "CWE-120", "CWE-125", "CWE-415", "CWE-416", "CWE-476", "CWE-787"}
)

CWE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "CWE-79": ("html", "script", "innerhtml", "dom", "render", "res.send", "document", "xss", "escape"),
    "CWE-89": ("sql", "select ", "insert ", "update ", "delete ", "query", "cursor", "execute", "jdbc"),
    "CWE-94": ("eval(", "exec(", "function(", "processbuilder", "runtime", "scriptengine", "compile("),
    "CWE-502": ("pickle", "yaml", "marshal", "objectinputstream", "readobject", "deserialize", "unserialize"),
    "CWE-78": ("subprocess", "os.system", "popen", "exec(", "spawn", "shell=true"),
    "CWE-22": ("open(", "path", "readfile", "join(", "../", "file("),
}

DATASET_URLS: dict[str, str] = {
    "primevul_train_paired.jsonl": "https://huggingface.co/datasets/colin/PrimeVul/resolve/main/primevul_train_paired.jsonl",
    "primevul_valid_paired.jsonl": "https://huggingface.co/datasets/colin/PrimeVul/resolve/main/primevul_valid_paired.jsonl",
    "mahdin70_train.parquet": "https://huggingface.co/datasets/mahdin70/cwe_enriched_balanced_bigvul_primevul/resolve/refs%2Fconvert%2Fparquet/default/train/0000.parquet",
    "mahdin70_val.parquet": "https://huggingface.co/datasets/mahdin70/cwe_enriched_balanced_bigvul_primevul/resolve/refs%2Fconvert%2Fparquet/default/validation/0000.parquet",
    "cvefixes_train_0.parquet": "https://huggingface.co/datasets/hitoshura25/cvefixes/resolve/refs%2Fconvert%2Fparquet/default/train/0000.parquet",
    "code_sec_train.parquet": "https://huggingface.co/datasets/ayshajavd/code-security-vulnerability-dataset/resolve/refs%2Fconvert%2Fparquet/default/train/0000.parquet",
    "code_sec_val.parquet": "https://huggingface.co/datasets/ayshajavd/code-security-vulnerability-dataset/resolve/refs%2Fconvert%2Fparquet/default/validation/0000.parquet",
    "github_cr_train_0.parquet": "https://huggingface.co/datasets/ronantakizawa/github-codereview/resolve/refs%2Fconvert%2Fparquet/default/train/0000.parquet",
    "github_cr_val_0.parquet": "https://huggingface.co/datasets/ronantakizawa/github-codereview/resolve/refs%2Fconvert%2Fparquet/default/validation/0000.parquet",
}

LANGUAGE_TO_EXT: dict[str, str] = {
    "c": "c",
    "c++": "cpp",
    "cpp": "cpp",
    "c/c++": "cpp",
    "python": "py",
    "javascript": "js",
    "typescript": "ts",
    "java": "java",
    "go": "go",
}

ALL_TARGET_EXTS = frozenset(LANGUAGE_TO_EXT.values())


@dataclass(slots=True)
class CuratedSpec:
    uid: str
    source_name: str
    split_target: Literal["train", "val"]
    file_path: str
    ext: str
    before_code: str
    after_code: str
    vulnerable: bool
    cwe_id: str | None = None
    cwe_name: str = ""
    cwe_description: str = ""
    mitigation: str = ""
    commit_sha: str | None = None
    cve_id: str | None = None
    commit_message: str = ""
    cve_description: str = ""
    reviewer_comment: str = ""
    review_rules: str | None = None
    context_files: dict[str, str] = field(default_factory=dict)
    role_hint: Literal["A", "B", "C", "D"] = "A"
    expected_line: int | None = None
    paired_before_vulnerable: bool = False
    before_hash: str = ""
    after_hash: str = ""

    def __post_init__(self) -> None:
        if not self.after_hash and self.after_code:
            self.after_hash = code_hash(self.after_code)
        if not self.before_hash and self.before_code:
            self.before_hash = code_hash(self.before_code)


def normalize_commit_sha(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = str(raw).split("?")[0].split("#")[0].strip().lower()
    if not cleaned or cleaned in {"none", "null", "not_applicable", "nan"}:
        return None
    return cleaned


def normalize_cve_id(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = str(raw).strip().upper()
    if not cleaned.startswith("CVE-"):
        return None
    return cleaned


def normalize_cwe_id(raw: str | None) -> str | None:
    if not raw:
        return None
    match = re.search(r"CWE-(\d+)", str(raw).upper())
    return f"CWE-{match.group(1)}" if match else None


def clean_cve_description(raw: Any) -> str:
    """Extract plain English sentence from NVD JSON/list-repr description strings."""
    if not raw:
        return ""
    text = str(raw).strip()
    if text.startswith("[") and "'value':" in text:
        try:
            import ast

            parsed = ast.literal_eval(text)
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict) and item.get("value"):
                        return str(item["value"]).strip()
        except Exception:
            pass
    elif text.startswith("[") and '"value":' in text:
        try:
            parsed_json = json.loads(text)
            if isinstance(parsed_json, list):
                for item in parsed_json:
                    if isinstance(item, dict) and item.get("value"):
                        return str(item["value"]).strip()
        except Exception:
            pass
    return text


def diversify_by_cwe(
    specs: list[CuratedSpec],
    cwe_weights: dict[str, float],
    *,
    max_per_cwe_pass: int = 1,
) -> list[CuratedSpec]:
    """Order specs in CWE-weighted round-robin rounds so no single CWE dominates head slices."""
    buckets: dict[str, list[CuratedSpec]] = {}
    for spec in sorted(specs, key=lambda s: s.after_hash):
        key = spec.cwe_id or "__none__"
        buckets.setdefault(key, []).append(spec)
    ordered_keys = sorted(
        buckets.keys(),
        key=lambda k: (-cwe_weights.get(k, 1.0), -len(buckets[k]), k),
    )
    out: list[CuratedSpec] = []
    while any(buckets.values()):
        for key in ordered_keys:
            bucket = buckets[key]
            if not bucket:
                continue
            take = min(max_per_cwe_pass, len(bucket))
            out.extend(bucket[:take])
            del bucket[:take]
    return out


@dataclass
class ExclusionIndex:
    commits: set[str] = field(default_factory=set)
    cves: set[str] = field(default_factory=set)
    code_hashes: set[str] = field(default_factory=set)

    @classmethod
    def from_benchmarks(
        cls,
        heldout_path: Path = HELDOUT_PATH,
        reviewbench_dir: Path = REVIEWBENCH_DIR,
    ) -> ExclusionIndex:
        index = cls()
        if not heldout_path.exists():
            raise FileNotFoundError(f"Missing frozen held-out test split: {heldout_path}")
        for line in heldout_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if commit := normalize_commit_sha(row.get("commit_sha")):
                index.commits.add(commit)
            if cve := normalize_cve_id(row.get("cve_id")):
                index.cves.add(cve)
            if digest := row.get("normalized_code_hash"):
                index.code_hashes.add(str(digest))
            for content in ((row.get("source") or {}).get("files") or {}).values():
                if content:
                    index.code_hashes.add(code_hash(str(content)))

        if reviewbench_dir.is_dir():
            for path in sorted(reviewbench_dir.glob("*.jsonl")):
                for line in path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    for key in ("commit_sha", "base_sha", "head_sha"):
                        if commit := normalize_commit_sha(row.get(key)):
                            index.commits.add(commit)
                    for content in ((row.get("source") or {}).get("files") or {}).values():
                        if content:
                            index.code_hashes.add(code_hash(str(content)))
        return index

    def overlaps(
        self,
        *,
        commit: str | None = None,
        cve: str | None = None,
        codes: tuple[str, ...] = (),
    ) -> bool:
        if commit and normalize_commit_sha(commit) in self.commits:
            return True
        if cve and normalize_cve_id(cve) in self.cves:
            return True
        for text in codes:
            if text and code_hash(text) in self.code_hashes:
                return True
        return False

    def record(
        self,
        *,
        commit: str | None = None,
        cve: str | None = None,
        codes: tuple[str, ...] = (),
    ) -> None:
        if norm_c := normalize_commit_sha(commit):
            self.commits.add(norm_c)
        if norm_v := normalize_cve_id(cve):
            self.cves.add(norm_v)
        for text in codes:
            if text:
                self.code_hashes.add(code_hash(text))


_PARSERS: dict[str, Parser] = {}


def _get_parser(ext: str) -> Parser | None:
    suffix = f".{ext.lstrip('.')}"
    if suffix not in GRAMMARS:
        return None
    if suffix not in _PARSERS:
        import importlib

        _, mod_name, fn_name = GRAMMARS[suffix]
        mod = importlib.import_module(mod_name)
        lang_ptr = getattr(mod, fn_name)()
        _PARSERS[suffix] = Parser(Language(lang_ptr))
    return _PARSERS[suffix]


def valid_syntax(code: str, ext: str) -> bool:
    """Validate snippet syntax for managed languages; verify balanced non-empty code for C/C++."""
    stripped = code.strip()
    if not stripped:
        return False
    if ext in {"py", "js", "ts", "java", "go"}:
        parser = _get_parser(ext)
        if parser is None:
            return False
        tree = parser.parse(code.encode("utf-8", errors="ignore"))
        return not tree.root_node.has_error
    # Standalone C/C++ functions often reference project macros/typedefs; sanity-check structure cleanly.
    return ("{" in stripped and "}" in stripped) or "(" in stripped


def count_changed_lines(before: str, after: str) -> int:
    return sum(
        1
        for line in difflib.unified_diff(before.splitlines(), after.splitlines(), n=1)
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )


def ensure_cached(filename: str, cache_dir: Path = CACHE_DIR) -> Path:
    url = DATASET_URLS[filename]
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / filename
    if target.exists() and target.stat().st_size > 0:
        return target
    tmp = target.with_suffix(target.suffix + ".tmp")
    with urllib.request.urlopen(url, timeout=180) as response, tmp.open("wb") as out:
        while chunk := response.read(1024 * 1024):
            out.write(chunk)
    tmp.replace(target)
    return target


def _iter_parquet_rows(path: Path, columns: list[str], batch_size: int = 512) -> Any:
    pf = pq.ParquetFile(path)
    available = set(pf.schema_arrow.names)
    selected = [col for col in columns if col in available]
    for batch in pf.iter_batches(batch_size=batch_size, columns=selected):
        cols = batch.to_pydict()
        keys = list(cols.keys())
        n = len(cols[keys[0]]) if keys else 0
        for idx in range(n):
            yield {key: cols[key][idx] for key in keys}


def load_primevul_specs(
    split_target: Literal["train", "val"],
    exclusion: ExclusionIndex,
    *,
    cwe_weights: dict[str, float],
    cache_dir: Path = CACHE_DIR,
) -> tuple[list[CuratedSpec], list[CuratedSpec]]:
    filename = "primevul_train_paired.jsonl" if split_target == "train" else "primevul_valid_paired.jsonl"
    path = ensure_cached(filename, cache_dir)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    vul_specs: list[CuratedSpec] = []
    safe_specs: list[CuratedSpec] = []

    for idx in range(0, len(rows) - 1, 2):
        left, right = rows[idx], rows[idx + 1]
        if {left.get("target"), right.get("target")} != {0, 1}:
            continue
        bad, good = (left, right) if left.get("target") == 1 else (right, left)
        if bad.get("commit_id") != good.get("commit_id") or bad.get("cve") != good.get("cve"):
            continue
        bad_code, good_code = str(bad.get("func") or ""), str(good.get("func") or "")
        if not bad_code.strip() or not good_code.strip():
            continue
        if max(len(bad_code), len(good_code)) > 9500:
            continue
        changed = count_changed_lines(good_code, bad_code)
        if not 1 <= changed <= 35:
            continue
        commit = normalize_commit_sha(bad.get("commit_id"))
        cve = normalize_cve_id(bad.get("cve"))
        if exclusion.overlaps(commit=commit, cve=cve, codes=(bad_code, good_code)):
            continue
        cwe = next((c for c in (bad.get("cwe") or []) if normalize_cwe_id(c)), None)
        cwe = normalize_cwe_id(cwe)
        if not cwe:
            continue

        msg = str(bad.get("commit_message") or "").strip()
        desc = clean_cve_description(bad.get("cve_desc"))
        vul_specs.append(
            CuratedSpec(
                uid=f"prime-{split_target}-vul-{bad.get('idx', idx)}",
                source_name="primevul_paired",
                split_target=split_target,
                file_path="src/module.c",
                ext="c",
                before_code=good_code,
                after_code=bad_code,
                vulnerable=True,
                cwe_id=cwe,
                commit_sha=commit,
                cve_id=cve,
                commit_message=msg,
                cve_description=desc,
            )
        )
        safe_specs.append(
            CuratedSpec(
                uid=f"prime-{split_target}-safe-{good.get('idx', idx + 1)}",
                source_name="primevul_paired",
                split_target=split_target,
                file_path="src/module.c",
                ext="c",
                before_code=bad_code,
                after_code=good_code,
                vulnerable=False,
                cwe_id=cwe,
                commit_sha=commit,
                cve_id=cve,
                commit_message=msg,
                cve_description=desc,
                paired_before_vulnerable=True,
            )
        )

    safe_specs.sort(key=lambda s: s.after_hash)
    return diversify_by_cwe(vul_specs, cwe_weights), safe_specs


def load_mahdin70_specs(
    split_target: Literal["train", "val"],
    exclusion: ExclusionIndex,
    *,
    cwe_weights: dict[str, float],
    cache_dir: Path = CACHE_DIR,
) -> tuple[list[CuratedSpec], list[CuratedSpec]]:
    filename = "mahdin70_train.parquet" if split_target == "train" else "mahdin70_val.parquet"
    path = ensure_cached(filename, cache_dir)
    cols = [
        "project",
        "commit_id",
        "func",
        "vul",
        "CVE ID",
        "CWE ID",
        "CWE Name",
        "CWE Description",
        "Potential Mitigation",
    ]
    vul_specs: list[CuratedSpec] = []
    safe_specs: list[CuratedSpec] = []

    for idx, row in enumerate(_iter_parquet_rows(path, cols)):
        code = str(row.get("func") or "")
        if not code.strip() or len(code) > 9000 or not valid_syntax(code, "c"):
            continue
        is_vul = int(row.get("vul") or 0) == 1
        commit = normalize_commit_sha(row.get("commit_id"))
        cve = normalize_cve_id(row.get("CVE ID"))
        cwe = normalize_cwe_id(row.get("CWE ID"))
        if is_vul and not cwe:
            continue
        if exclusion.overlaps(commit=commit, cve=cve, codes=(code,)):
            continue
        spec = CuratedSpec(
            uid=f"mahdin-{split_target}-{idx}",
            source_name="mahdin70",
            split_target=split_target,
            file_path="src/module.c",
            ext="c",
            before_code="",
            after_code=code,
            vulnerable=is_vul,
            cwe_id=cwe if is_vul else None,
            cwe_name=str(row.get("CWE Name") or "").strip(),
            cwe_description=str(row.get("CWE Description") or "").strip(),
            mitigation=str(row.get("Potential Mitigation") or "").strip(),
            commit_sha=commit,
            cve_id=cve,
        )
        (vul_specs if is_vul else safe_specs).append(spec)

    safe_specs.sort(key=lambda s: s.after_hash)
    return diversify_by_cwe(vul_specs, cwe_weights), safe_specs


def load_cvefixes_specs(
    exclusion: ExclusionIndex,
    *,
    cwe_weights: dict[str, float],
    cache_dir: Path = CACHE_DIR,
) -> tuple[list[CuratedSpec], list[CuratedSpec], list[CuratedSpec], list[CuratedSpec]]:
    path = ensure_cached("cvefixes_train_0.parquet", cache_dir)
    cols = [
        "cve_id",
        "hash",
        "cve_description",
        "cwe_id",
        "cwe_name",
        "cwe_description",
        "commit_message",
        "file_paths",
        "language",
        "vulnerable_code",
        "fixed_code",
    ]
    train_vul: list[CuratedSpec] = []
    train_safe: list[CuratedSpec] = []
    val_vul: list[CuratedSpec] = []
    val_safe: list[CuratedSpec] = []

    for idx, row in enumerate(_iter_parquet_rows(path, cols, batch_size=256)):
        ext = LANGUAGE_TO_EXT.get(str(row.get("language") or "").strip().lower())
        if not ext:
            continue
        vul_code = str(row.get("vulnerable_code") or "")
        fix_code = str(row.get("fixed_code") or "")
        if not vul_code.strip() or not fix_code.strip():
            continue
        if max(len(vul_code), len(fix_code)) > 9500:
            continue
        changed = count_changed_lines(fix_code, vul_code)
        if not 1 <= changed <= 35:
            continue
        if not valid_syntax(vul_code, ext) or not valid_syntax(fix_code, ext):
            continue
        cwe = normalize_cwe_id(row.get("cwe_id"))
        if not cwe:
            continue
        commit = normalize_commit_sha(row.get("hash"))
        cve = normalize_cve_id(row.get("cve_id"))
        if exclusion.overlaps(commit=commit, cve=cve, codes=(vul_code, fix_code)):
            continue

        # Deterministic commit/CVE bucket split for train vs val parity without leakage.
        bucket_key = (commit or cve or code_hash(vul_code)).encode("utf-8")
        bucket = int(hashlib.sha256(bucket_key).hexdigest()[:8], 16) % 10
        split_target: Literal["train", "val"] = "val" if bucket == 0 else "train"
        rel_path = f"src/module.{ext}"
        common = dict(
            source_name="cvefixes",
            split_target=split_target,
            file_path=rel_path,
            ext=ext,
            cwe_id=cwe,
            cwe_name=str(row.get("cwe_name") or "").strip(),
            cwe_description=str(row.get("cwe_description") or "").strip(),
            commit_sha=commit,
            cve_id=cve,
            commit_message=str(row.get("commit_message") or "").strip(),
            cve_description=clean_cve_description(row.get("cve_description")),
        )
        v_spec = CuratedSpec(
            uid=f"cvefixes-{split_target}-vul-{idx}",
            before_code=fix_code,
            after_code=vul_code,
            vulnerable=True,
            **common,
        )
        s_spec = CuratedSpec(
            uid=f"cvefixes-{split_target}-safe-{idx}",
            before_code=vul_code,
            after_code=fix_code,
            vulnerable=False,
            paired_before_vulnerable=True,
            **common,
        )
        if split_target == "val":
            val_vul.append(v_spec)
            val_safe.append(s_spec)
        else:
            train_vul.append(v_spec)
            train_safe.append(s_spec)

    train_vul = diversify_by_cwe(train_vul, cwe_weights)
    val_vul = diversify_by_cwe(val_vul, cwe_weights)
    for bucket_list in (train_safe, val_safe):
        bucket_list.sort(key=lambda s: s.after_hash)
    return train_vul, train_safe, val_vul, val_safe


def _passes_managed_cwe_sanity(code: str, cwe_id: str) -> bool:
    if cwe_id in MANAGED_MEMORY_CWES:
        return False
    kws = CWE_KEYWORDS.get(cwe_id)
    if not kws:
        return True
    lower = code.lower()
    return any(kw in lower for kw in kws)


def load_code_security_specs(
    split_target: Literal["train", "val"],
    exclusion: ExclusionIndex,
    *,
    cwe_weights: dict[str, float],
    cache_dir: Path = CACHE_DIR,
) -> tuple[list[CuratedSpec], list[CuratedSpec]]:
    filename = "code_sec_train.parquet" if split_target == "train" else "code_sec_val.parquet"
    path = ensure_cached(filename, cache_dir)
    cols = ["code", "cwe_id", "language", "source", "is_vulnerable"]
    vul_specs: list[CuratedSpec] = []
    safe_specs: list[CuratedSpec] = []

    for idx, row in enumerate(_iter_parquet_rows(path, cols)):
        if str(row.get("source") or "") != "labeled_dataset":
            continue
        ext = LANGUAGE_TO_EXT.get(str(row.get("language") or "").strip().lower())
        if ext not in {"py", "js", "java"}:
            continue
        code = str(row.get("code") or "")
        if not code.strip() or len(code) > 9000 or not valid_syntax(code, ext):
            continue
        if exclusion.overlaps(codes=(code,)):
            continue
        is_vul = bool(row.get("is_vulnerable"))
        cwe = normalize_cwe_id(row.get("cwe_id")) if is_vul else None
        if is_vul:
            if not cwe or not _passes_managed_cwe_sanity(code, cwe):
                continue
        spec = CuratedSpec(
            uid=f"codesec-{split_target}-{idx}",
            source_name="code_security",
            split_target=split_target,
            file_path=f"src/module.{ext}",
            ext=ext,
            before_code="",
            after_code=code,
            vulnerable=is_vul,
            cwe_id=cwe,
        )
        (vul_specs if is_vul else safe_specs).append(spec)

    safe_specs.sort(key=lambda s: s.after_hash)
    return diversify_by_cwe(vul_specs, cwe_weights), safe_specs


def _infer_security_cwe(comment: str, after_code: str) -> str | None:
    text = f"{comment}\n{after_code}".lower()
    mapping: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("CWE-89", ("sql injection", "sqli", "parameterized query")),
        ("CWE-79", ("xss", "cross-site scripting", "innerhtml", "sanitize html")),
        ("CWE-78", ("command injection", "shell=true", "os.system", "subprocess")),
        ("CWE-94", ("code injection", "arbitrary code execution", "eval(")),
        ("CWE-22", ("path traversal", "directory traversal", "../")),
        ("CWE-798", ("hardcoded", "secret", "api key", "private key", "credential")),
        ("CWE-918", ("ssrf", "server-side request forgery")),
        ("CWE-502", ("deserialization", "pickle", "yaml.load")),
        ("CWE-476", ("null pointer", "nullptr", "null deref")),
        ("CWE-190", ("integer overflow", "wraparound")),
        ("CWE-787", ("out-of-bounds write", "buffer overflow", "heap overflow")),
    )
    for cwe, terms in mapping:
        if any(term in text for term in terms):
            return cwe
    return None


def _reconstruct_from_diff_context(diff_context: str) -> tuple[str, str]:
    before_lines: list[str] = []
    after_lines: list[str] = []
    for raw in diff_context.splitlines():
        if raw.startswith(("@@", "diff ", "--- ", "+++ ")):
            continue
        if raw.startswith("-"):
            before_lines.append(raw[1:])
        elif raw.startswith("+"):
            after_lines.append(raw[1:])
        elif raw.startswith(" "):
            text = raw[1:]
            before_lines.append(text)
            after_lines.append(text)
    return "\n".join(before_lines), "\n".join(after_lines)


def load_github_codereview_specs(
    split_target: Literal["train", "val"],
    exclusion: ExclusionIndex,
    *,
    cache_dir: Path = CACHE_DIR,
) -> tuple[list[CuratedSpec], list[CuratedSpec]]:
    filename = "github_cr_train_0.parquet" if split_target == "train" else "github_cr_val_0.parquet"
    path = ensure_cached(filename, cache_dir)
    cols = [
        "before_code",
        "reviewer_comment",
        "after_code",
        "diff_context",
        "file_path",
        "comment_line",
        "language",
        "quality_score",
        "comment_type",
        "is_negative",
        "pr_title",
        "repo_name",
    ]
    pos_specs: list[CuratedSpec] = []
    neg_specs: list[CuratedSpec] = []

    for idx, row in enumerate(_iter_parquet_rows(path, cols)):
        ext = LANGUAGE_TO_EXT.get(str(row.get("language") or "").strip().lower())
        if not ext or ext not in ALL_TARGET_EXTS:
            continue
        before = str(row.get("before_code") or "")
        after = str(row.get("after_code") or "")
        diff_ctx = str(row.get("diff_context") or "")
        if (not before.strip() or before.strip() == after.strip()) and diff_ctx.strip():
            recon_before, recon_after = _reconstruct_from_diff_context(diff_ctx)
            if recon_before.strip() and recon_after.strip():
                before, after = recon_before, recon_after
        if not after.strip() or not before.strip() or max(len(before), len(after)) > 9000:
            continue
        if before.strip() == after.strip():
            continue
        changed = count_changed_lines(before, after)
        if not 1 <= changed <= 45:
            continue
        if exclusion.overlaps(codes=(before, after)):
            continue

        rel_path = str(row.get("file_path") or f"src/module.{ext}").lstrip("/")
        if ".." in rel_path or not rel_path.endswith(f".{ext}"):
            rel_path = f"src/module.{ext}"

        is_neg = bool(row.get("is_negative"))
        ctype = str(row.get("comment_type") or "").strip().lower()
        comment = str(row.get("reviewer_comment") or "").strip()
        quality = float(row.get("quality_score") or 0.0)
        line_no = row.get("comment_line")
        pr_title = str(row.get("pr_title") or "").strip()

        if is_neg:
            neg_specs.append(
                CuratedSpec(
                    uid=f"ghcr-{split_target}-neg-{idx}",
                    source_name="github_codereview",
                    split_target=split_target,
                    file_path=rel_path,
                    ext=ext,
                    before_code=before,
                    after_code=after,
                    vulnerable=False,
                    commit_message=pr_title,
                    role_hint="B" if idx % 3 == 0 else "A",
                )
            )
        elif ctype in {"bug", "security"} and quality >= 0.25 and len(comment) >= 25:
            inferred_cwe = _infer_security_cwe(comment, after) if ctype == "security" else None
            # Only tag Role A security when a concrete CWE can be grounded; otherwise keep in Role B logic.
            role: Literal["A", "B"] = "A" if (ctype == "security" and inferred_cwe is not None) else "B"
            pos_specs.append(
                CuratedSpec(
                    uid=f"ghcr-{split_target}-pos-{idx}",
                    source_name="github_codereview",
                    split_target=split_target,
                    file_path=rel_path,
                    ext=ext,
                    before_code=before,
                    after_code=after,
                    vulnerable=True,
                    cwe_id=inferred_cwe if role == "A" else None,
                    commit_message=pr_title,
                    reviewer_comment=comment,
                    role_hint=role,
                    expected_line=int(line_no) if isinstance(line_no, int) and line_no >= 1 else None,
                )
            )

    pos_specs.sort(key=lambda s: s.after_hash)
    neg_specs.sort(key=lambda s: s.after_hash)
    return pos_specs, neg_specs
