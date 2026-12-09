"""Static architecture guards for the System A content factory MVP.

Zero third-party dependencies: ``ast`` / ``re`` / ``pathlib`` / stdlib only, so
the guards can run in CI before the app dependencies are imported. Each guard
returns a list of human-readable violations; an EMPTY list means PASS.

Seven guards (S0.3 + architect's 7 + D-18/D-20):

    G1  shared_core purity            - no subprocess / os.system / network I/O /
                                        real file writes; no A/B/console/fastapi imports
    G2  B side has no torch/render/TTS - (empty package this round, allowlist first)
    G3  import graph is a DAG          - no cycles + layer direction
    G4  T-13 post-label freeze         - label is LAST write_media; no metadata
                                        strip / MD5 rewrite / re-transcode after label
    G5  identity columns NOT NULL      - actor/actor_role/actor_source/occurred_at
    G6  no ai_label_required backfill  - false must be Rejected, never patched to 1
    G7  ASCII-only directory names     - V1.2 pure-English directory tree

The module exposes source-level helpers (``*_source``) so the self-test can
feed deliberately-illegal source strings and PROVE each guard fires, not just
that the compliant repo happens to pass.
"""
from __future__ import annotations

import ast
import re
import tempfile
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[2]  # .../liveHub
SRC = ROOT / "src"

GUARD_IDS = ("G1", "G2", "G3", "G4", "G5", "G6", "G7")
GUARD_LABELS = {
    "G1": "shared_core purity (no subprocess/os.system/network/real file write)",
    "G2": "broadcast_director has no torch/render/TTS/generative calls",
    "G3": "import graph is a DAG + layer direction",
    "G4": "T-13: label is LAST write_media; no post-label strip/transcode/MD5",
    "G5": "identity four columns are NOT NULL",
    "G6": "ai_label_required=false is rejected, never backfilled to 1",
    "G7": "directory names are ASCII-only",
}

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# G1: modules forbidden inside shared_core (pure logic kernel, zero I/O).
G1_BANNED_MODULES = frozenset({
    "content_factory", "broadcast_director", "console",  # dependency iron law P-1
    "fastapi", "apscheduler", "uvicorn",                  # web/scheduling only in A
    "subprocess", "socket", "urllib", "http", "requests", "httpx", "ftplib",
    "torch", "diffusers", "transformers", "obsws",
})
# G1: process-spawn / network calls are matched by QUALIFIED name or prefix only,
# so a harmless `str.replace(...)` is NOT mistaken for `os.replace(...)`.
G1_PROCESS_QUALIFIED = frozenset({
    "os.system", "os.popen", "os.spawnl", "os.spawnv", "os.execv", "os.execve",
    "urlopen", "urlretrieve", "socket.socket",
})
G1_PROCESS_PREFIXES = ("subprocess.", "socket.", "requests.", "httpx.", "urllib.", "http.client.")
# G1: unambiguous file/dir WRITE verbs (str has none of these).
G1_FILE_WRITE_VERBS = frozenset({"write_text", "write_bytes", "mkdir", "unlink", "rmtree"})
# G1: file-mutation calls allowed ONLY via these qualified names (avoid str.replace).
G1_FILE_WRITE_QUALIFIED = frozenset({
    "os.remove", "os.unlink", "os.rename", "os.replace", "os.rmdir", "os.truncate",
    "os.link", "os.symlink", "shutil.rmtree", "shutil.move", "shutil.copy",
    "shutil.copyfile", "shutil.copytree", "pathlib.Path.write_text", "pathlib.Path.write_bytes",
})

# G2: B side must never import/call heavyweight render/TTS/generative stack.
G2_BANNED_MODULES = frozenset({
    "torch", "tensorflow", "diffusers", "transformers", "flashhead", "ming",
    "tts", "TTS", "coqui", "onnxruntime", "cv2", "render", "gtts", "pyttsx3",
})

# G4: T-13 forbidden ffmpeg / byte-mutation tokens (whole src TEXT scan).
G4_FORBIDDEN_TOKENS = ("-map_metadata", "-fflags +bitexact", "map_metadata -1", "hashlib.md5")
# G4: call names forbidden AFTER write_implicit_label in bundle_builder.build().
G4_POST_LABEL_BANNED_CALLS = frozenset({
    "subprocess.run", "subprocess.Popen", "subprocess.check_output", "subprocess.call",
    "os.system", "os.popen", "transcode", "render", "ffmpeg", "hashlib.md5", "md5",
})
# G4: allowed step kinds after the label step (read_only / fs_pointer only).
G4_READONLY_KINDS = frozenset({"read_only", "fs_pointer"})

# G5: frozen identity four columns (baseline 8.3 / D-18).
IDENTITY_COLUMNS = ("actor", "actor_role", "actor_source", "occurred_at")

# G7: directories never checked (tooling / VCS / caches).
# "login-profile" is a Chromium runtime profile inside the vendor/dyhub
# submodule; its generated subdirs ("Code Cache", "Safe Browsing", ...) are
# runtime data, not project source dirs, so they are not G7 violations.
G7_SKIP_DIR_NAMES = frozenset({
    "__pycache__", ".venv", ".git", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "node_modules", ".github", "login-profile",
})
G7_ASCII_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*$")
G7_SOURCE_EXTS = (".py", ".sql", ".yaml", ".yml", ".json", ".txt", ".sh", ".md", ".toml", ".cfg")

# G3: layer direction (stronger than a bare cycle check).
G3_FORBIDDEN_OUT_EDGES = {
    "shared_core": ("content_factory", "broadcast_director", "console", "infra"),
    "infra": ("content_factory", "broadcast_director", "console"),
    # D-B1: B/console must reuse infra.db / idem / timebase / monitor, exactly
    # as content_factory.api already does. Keep the cross-system bans intact.
    "broadcast_director": ("content_factory",),
    "console": ("content_factory", "broadcast_director"),
}


# ---------------------------------------------------------------------------
# Generic AST helpers
# ---------------------------------------------------------------------------

def _dotted(node: ast.AST) -> str:
    """Return a dotted name for a Name/Attribute expression ('' otherwise)."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _iter_py(root: Path) -> Iterable[Path]:
    """All .py files under root, skipping tooling/venv caches."""
    for p in sorted(root.rglob("*.py")):
        if any(part in G7_SKIP_DIR_NAMES for part in p.parts):
            continue
        yield p


def _module_name(py: Path, src_root: Path) -> str:
    """src/shared_core/foo.py -> 'shared_core.foo'; __init__.py -> package."""
    rel = py.relative_to(src_root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _parse_source(source: str) -> ast.Module:
    return ast.parse(source, filename="<violation-sample>")


def collect_imports_from_source(source: str) -> set[str]:
    """All imported module names (absolute + relative, relative kept as '.x')."""
    out: set[str] = set()
    for node in ast.walk(_parse_source(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import
                prefix = "." * node.level
                out.add(prefix + (node.module or ""))
            elif node.module:
                out.add(node.module)
    return out


def collect_imports(path: str | Path) -> set[str]:
    """qa contract: collect_imports(path) -> set[str]."""
    return collect_imports_from_source(Path(path).read_text(encoding="utf-8"))


def _top_module(name: str) -> str:
    return name.lstrip(".").split(".", 1)[0]


def _banned_module_hits(imports: set[str], banned: frozenset[str]) -> list[str]:
    hits = []
    for name in sorted(imports):
        top = _top_module(name)
        if top in banned or name in banned:
            hits.append(name)
    return hits


def find_banned_calls_from_source(
    source: str,
    process_qualified: frozenset[str] = G1_PROCESS_QUALIFIED,
    process_prefixes: tuple[str, ...] = G1_PROCESS_PREFIXES,
    file_write_verbs: frozenset[str] = G1_FILE_WRITE_VERBS,
    file_write_qualified: frozenset[str] = G1_FILE_WRITE_QUALIFIED,
) -> list[str]:
    """Return calls that spawn processes / touch network / write files.

    Design note (avoids false positives on the real repo):
      * process/network calls are caught by qualified name OR prefix (e.g.
        ``subprocess.run``), NEVER by a bare short name like ``run``;
      * file writes are caught by an unambiguous verb (``write_text``...) or a
        qualified name (``os.replace``), NEVER by a bare ``replace`` — otherwise
        ``str.replace`` in shared_core/variable_template.py would be flagged.
    """
    hits: list[str] = []
    for node in ast.walk(_parse_source(source)):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        short = name.rsplit(".", 1)[-1]
        # `open(path, 'w'|'a'|'x'|'+')` = real file write (read modes are legal).
        if short == "open" and _open_is_write(node):
            hits.append(f"L{node.lineno}: open(..., write-mode)")
            continue
        if name in process_qualified or any(name.startswith(pre) for pre in process_prefixes):
            hits.append(f"L{node.lineno}: {name}(...) [process/network]")
            continue
        if short in file_write_verbs or name in file_write_qualified:
            hits.append(f"L{node.lineno}: {name}(...) [file write]")
    return hits


def _open_is_write(node: ast.Call) -> bool:
    """Detect open() in a write/append/create mode; read is allowed."""
    mode = None
    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
        mode = node.args[1].value
    for kw in node.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            mode = kw.value.value
    return bool(mode) and any(c in mode for c in "wax+")


def build_import_graph(root: str | Path) -> dict[str, set[str]]:
    """qa contract: build_import_graph(root) -> {module: {project-internal deps}}.

    root is the project root (uses root/'src'). Only edges that resolve to a
    known in-project module are kept, so third-party/stdlib imports are ignored.
    """
    src_root = Path(root) / "src"
    if not src_root.exists():
        src_root = Path(root)
    known: dict[str, Path] = {}
    for py in _iter_py(src_root):
        mod = _module_name(py, src_root)
        if mod:
            known[mod] = py
    graph: dict[str, set[str]] = {m: set() for m in known}
    for mod, py in known.items():
        package = mod.rsplit(".", 1)[0] if "." in mod else mod
        tree = _parse(py)
        for node in ast.walk(tree):
            deps: list[str] = []
            if isinstance(node, ast.Import):
                deps = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:  # relative: resolve against current package
                    base_parts = package.split(".")
                    up = node.level - 1
                    base_parts = base_parts[:len(base_parts) - up] if up else base_parts
                    base = ".".join(base_parts)
                    cand = ".".join(x for x in (base, node.module or "") if x)
                    deps = [cand]
                    if node.module is None:  # from . import b -> pkg.b
                        deps += [f"{base}.{a.name}" for a in node.names if a.name != "*"]
                elif node.module:
                    deps = [node.module]
                    deps += [f"{node.module}.{a.name}" for a in node.names if a.name != "*"]
            for dep in deps:
                if dep in known and dep != mod:
                    graph[mod].add(dep)
    return graph


def assert_no_cycle(graph: dict[str, set[str]]) -> list[list[str]]:
    """qa contract: return every detected cycle path (Kahn peel + DFS detail).

    graph[m] = {modules m imports} = outgoing edges m -> dep. A finite DAG
    always has a sink (a node with no outgoing edges into the remaining set),
    so repeatedly peeling sinks is a correct topo-sort. Any nodes left over
    are on (or reachable from) a cycle.
    """
    remaining = {m: set(d for d in deps if d in graph) for m, deps in graph.items()}
    while True:
        sinks = [m for m, deps in remaining.items() if not deps]
        if not sinks:
            break
        for s in sinks:
            del remaining[s]
        for deps in remaining.values():
            deps.difference_update(sinks)
    cyc_nodes = set(remaining)
    if not cyc_nodes:
        return []
    # Emit concrete cycle paths via DFS over the remaining subgraph.
    cycles: list[list[str]] = []
    rem = set(remaining)

    def dfs(start: str, node: str, path: list[str], visited: set[str]) -> bool:
        for d in graph.get(node, ()):
            if d not in rem:
                continue
            if d == start:
                cycles.append(path + [d])
                return True
            if d not in visited:
                visited.add(d)
                if dfs(start, d, path + [d], visited):
                    return True
        return False

    for start in remaining:
        if not any(start in c for c in cycles):
            dfs(start, start, [start], {start})
    return cycles


def calls_after(path: str | Path, sentinel: str, banned_calls: Iterable[str]) -> list[str]:
    """qa contract: calls made AFTER the first `sentinel` call, filtered by ban."""
    banned = set(banned_calls)
    all_calls: list[tuple[int, str]] = []
    for node in ast.walk(_parse(Path(path))):
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name:
                all_calls.append((node.lineno, name))
    sent_lines = [ln for ln, name in all_calls if name == sentinel or name.endswith("." + sentinel)]
    if not sent_lines:
        return []
    after = min(sent_lines)
    hits: list[str] = []
    for ln, name in all_calls:
        if ln <= after:
            continue
        short = name.rsplit(".", 1)[-1]
        for b in banned:
            if name == b or name.endswith("." + b) or short == b:
                hits.append(f"L{ln}: {name}(...)")
                break
    return hits


def find_banned_calls_after_source(source: str, sentinel: str,
                                   banned_calls: frozenset[str]) -> list[str]:
    """Source-level variant of calls_after for self-test / inline samples."""
    all_calls: list[tuple[int, str]] = []
    for node in ast.walk(_parse_source(source)):
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name:
                all_calls.append((node.lineno, name))
    sent = [ln for ln, name in all_calls if name == sentinel or name.endswith("." + sentinel)]
    if not sent:
        return []
    after = min(sent)
    hits = []
    for ln, name in all_calls:
        if ln > after and (name in banned_calls or name.rsplit(".", 1)[-1] in banned_calls
                           or any(name.endswith("." + b) for b in banned_calls)):
            hits.append(f"L{ln}: {name}(...)")
    return hits


# ---------------------------------------------------------------------------
# Guard-specific source-level predicates (used by guards AND self-test)
# ---------------------------------------------------------------------------

def pipeline_steps_from_source(source: str) -> list[tuple[str, str]] | None:
    """Extract PIPELINE_STEPS = ((name, kind), ...) via literal_eval; None if absent."""
    for node in ast.walk(_parse_source(source)):
        target = None
        value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "PIPELINE_STEPS":
                target, value = True, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "PIPELINE_STEPS":
                target, value = True, node.value
        if target and value is not None:
            try:
                raw = ast.literal_eval(value)
            except (ValueError, TypeError, SyntaxError):
                return None
            return [(str(n), str(k)) for n, k in raw]
    return None


def check_pipeline_order_source(source: str) -> list[str]:
    """T-13 (a): label must be the LAST write_media step."""
    steps = pipeline_steps_from_source(source)
    if steps is None:
        return ["PIPELINE_STEPS missing or not a literal (cannot prove label is last write_media)"]
    write_idx = [i for i, (_, k) in enumerate(steps) if k == "write_media"]
    names = [n for n, _ in steps]
    errs: list[str] = []
    if "label" not in names:
        errs.append("no 'label' step in PIPELINE_STEPS")
    elif not write_idx or names[write_idx[-1]] != "label":
        errs.append("T-13: label is NOT the last write_media step")
    label_i = names.index("label") if "label" in names else -1
    if label_i >= 0:
        for n, k in steps[label_i + 1:]:
            if k == "write_media":
                errs.append(f"T-13: media write step '{n}' appears after label")
            elif k not in G4_READONLY_KINDS:
                errs.append(f"T-13: step '{n}' has unknown kind '{k}' after label")
    return errs


def check_forbidden_tokens_source(source: str) -> list[str]:
    """T-13 (c): absolutely-forbidden ffmpeg/byte-mutation tokens in any source text."""
    return [f"token {t!r}" for t in G4_FORBIDDEN_TOKENS if t in source]


def split_ddl_columns(create_body: str) -> list[str]:
    """Split a CREATE TABLE (...) body on top-level commas (paren-depth aware)."""
    parts, buf, depth = [], [], 0
    for ch in create_body:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if "".join(buf).strip():
        parts.append("".join(buf).strip())
    return parts


def check_identity_ddl_source(source: str) -> list[str]:
    """G5: the four identity columns in audit_event must each be NOT NULL."""
    m = re.search(r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+audit_event\s*\((.*?)\)\s*;",
                  source, re.S | re.I)
    if not m:
        return ["audit_event CREATE TABLE not found"]
    cols = split_ddl_columns(m.group(1))
    defs: dict[str, str] = {}
    for col in cols:
        cm = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s+(.*)$", col, re.S)
        if cm:
            defs[cm.group(1)] = cm.group(2)
    errs = []
    for name in IDENTITY_COLUMNS:
        body = defs.get(name)
        if body is None:
            errs.append(f"identity column '{name}' missing in audit_event")
        elif not re.search(r"\bNOT\s+NULL\b", body, re.I):
            errs.append(f"identity column '{name}' lacks NOT NULL")
    return errs


def find_ai_label_backfill_source(source: str) -> list[str]:
    """G6: detect assigning/patching ai_label_required to a truthy value.

    A dict literal ``\"ai_label_required\": True`` (building a fresh contract)
    is legal; only subscript/attr assignment or setdefault/update is a backfill.
    """
    hits: list[str] = []
    tree = _parse_source(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            for t in targets:
                if value is None:
                    continue
                key = _dict_key(t)
                if key == "ai_label_required" and _is_truthy_patch(value):
                    hits.append(f"L{node.lineno}: assignment backfills ai_label_required")
        if isinstance(node, ast.Call) and _dotted(node.func).endswith("setdefault"):
            if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "ai_label_required":
                if len(node.args) > 1 and _is_truthy_patch(node.args[1]):
                    hits.append(f"L{node.lineno}: setdefault backfills ai_label_required")
    return hits


def _dict_key(node: ast.AST) -> str | None:
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return str(node.slice.value)
    return None


def _is_truthy_patch(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and node.value in (1, True, "1"):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):  # x | 1
        return True
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):  # x or True / x or 1
        return any(isinstance(v, ast.Constant) and v.value in (1, True) for v in node.values)
    return False


def check_ascii_dirname(name: str) -> bool:
    """G7: a single directory name is ASCII-only (skip tooling dirs)."""
    if name in G7_SKIP_DIR_NAMES or name.startswith("."):
        return True
    return bool(G7_ASCII_RE.match(name))


# ---------------------------------------------------------------------------
# Seven guards over a project root
# ---------------------------------------------------------------------------

def _find(root: Path, rel: str) -> Path | None:
    p = root / rel
    return p if p.exists() else None


def _iter_dir(root: Path, rel: str) -> Iterable[Path]:
    d = root / rel
    if not d.exists():
        return []
    return (p for p in sorted(d.rglob("*.py")) if not any(x in G7_SKIP_DIR_NAMES for x in p.parts))


def guard_1_shared_core_purity(root: Path) -> list[str]:
    out: list[str] = []
    for py in _iter_dir(root, "src/shared_core"):
        src = py.read_text(encoding="utf-8")
        for hit in _banned_module_hits(collect_imports_from_source(src), G1_BANNED_MODULES):
            out.append(f"G1 {py.relative_to(root)}: forbidden import '{hit}'")
        for hit in find_banned_calls_from_source(src):
            out.append(f"G1 {py.relative_to(root)}: forbidden call {hit}")
    return out


def guard_2_b_side_no_torch(root: Path) -> list[str]:
    out: list[str] = []
    for py in _iter_dir(root, "src/broadcast_director"):
        src = py.read_text(encoding="utf-8")
        for hit in _banned_module_hits(collect_imports_from_source(src), G2_BANNED_MODULES):
            out.append(f"G2 {py.relative_to(root)}: forbidden module '{hit}'")
        for tok in ("torch.", "diffusers.", "model.generate", "tts(", "synthesize("):
            if tok in src:
                out.append(f"G2 {py.relative_to(root)}: forbidden generative call/token {tok!r}")
    return out


def guard_3_import_acyclic(root: Path) -> list[str]:
    out: list[str] = []
    graph = build_import_graph(root)
    for cyc in assert_no_cycle(graph):
        out.append("G3 import cycle: " + " -> ".join(cyc))
    for mod, deps in graph.items():
        layer = mod.split(".", 1)[0]
        banned = G3_FORBIDDEN_OUT_EDGES.get(layer, ())
        for dep in deps:
            top = dep.split(".", 1)[0]
            if top in banned:
                out.append(f"G3 layer violation: {mod} -> {dep} (forbidden direction)")
    return out


def guard_4_t13_post_label(root: Path) -> list[str]:
    out: list[str] = []
    bb = _find(root, "src/content_factory/bundle_builder.py")
    if bb is None:
        return out
    src = bb.read_text(encoding="utf-8")
    for e in check_pipeline_order_source(src):
        out.append(f"G4 {bb.relative_to(root)}: {e}")
    for e in check_forbidden_tokens_source(src):
        out.append(f"G4 {bb.relative_to(root)}: forbidden {e}")
    for hit in calls_after(bb, "write_implicit_label", G4_POST_LABEL_BANNED_CALLS):
        out.append(f"G4 {bb.relative_to(root)}: post-label write {hit}")
    # Whole-src token scan (no metadata strip anywhere, incl. other modules).
    for py in _iter_dir(root, "src"):
        s = py.read_text(encoding="utf-8")
        for e in check_forbidden_tokens_source(s):
            out.append(f"G4 {py.relative_to(root)}: forbidden {e}")
    # de-duplicate identical findings
    return sorted(set(out))


def guard_5_identity_not_null(root: Path) -> list[str]:
    ddl = _find(root, "migrations/001_init.sql")
    if ddl is None:
        return []
    errs = check_identity_ddl_source(ddl.read_text(encoding="utf-8"))
    return [f"G5 migrations/001_init.sql: {e}" for e in errs]


def guard_6_no_ai_label_backfill(root: Path) -> list[str]:
    out: list[str] = []
    for py in _iter_dir(root, "src"):
        src = py.read_text(encoding="utf-8")
        for hit in find_ai_label_backfill_source(src):
            out.append(f"G6 {py.relative_to(root)}: {hit}")
    return out


def guard_7_ascii_dirnames(root: Path) -> list[str]:
    out: list[str] = []
    scopes = ("src", "config", "requirements", "deploy", "scripts", "tests",
              "migrations", "vendor", "bundles", "reports", ".github")
    for scope in scopes:
        base = root / scope
        if not base.exists():
            continue
        for d in sorted(base.rglob("*")):
            if any(part in G7_SKIP_DIR_NAMES for part in d.parts):
                continue
            if d.is_dir() and not check_ascii_dirname(d.name):
                out.append(f"G7 non-ASCII directory: {d.relative_to(root)}")
            elif d.is_file() and not d.name.startswith(".") and d.suffix in G7_SOURCE_EXTS:
                if not check_ascii_dirname(d.stem):
                    out.append(f"G7 non-ASCII filename: {d.relative_to(root)}")
    return out


_GUARD_FUNCS = {
    "G1": guard_1_shared_core_purity,
    "G2": guard_2_b_side_no_torch,
    "G3": guard_3_import_acyclic,
    "G4": guard_4_t13_post_label,
    "G5": guard_5_identity_not_null,
    "G6": guard_6_no_ai_label_backfill,
    "G7": guard_7_ascii_dirnames,
}


def check_guard(guard_id: str, project_root: str | Path | None = None) -> list[str]:
    """qa contract: check_guard(id, root) -> list[violation]. EMPTY == PASS."""
    if guard_id not in _GUARD_FUNCS:
        raise ValueError(f"unknown guard id: {guard_id}")
    root = Path(project_root) if project_root is not None else ROOT
    return _GUARD_FUNCS[guard_id](root)


# ---------------------------------------------------------------------------
# Self-test: prove each guard FIRES on a deliberately-illegal mini-project.
# ---------------------------------------------------------------------------

def _write(p: Path, content: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def _build_violation_project(gid: str, base: Path) -> None:
    """Create a minimal in-memory (tempdir) project containing ONE violation."""
    if gid == "G1":
        _write(base / "src/shared_core/evil.py", "import subprocess\n")
    elif gid == "G2":
        _write(base / "src/broadcast_director/heavy.py", "import torch\n")
    elif gid == "G3":
        _write(base / "src/pkg/__init__.py", "")
        _write(base / "src/pkg/a.py", "from pkg import b\n")
        _write(base / "src/pkg/b.py", "from pkg import a\n")
    elif gid == "G4":
        _write(base / "src/content_factory/bundle_builder.py",
               "def build():\n"
               "    write_implicit_label(m, p, w, c)\n"
               '    subprocess.run(["ffmpeg", "-i", "x", "-map_metadata", "-1", "y"])\n')
    elif gid == "G5":
        _write(base / "migrations/001_init.sql",
               "CREATE TABLE IF NOT EXISTS audit_event (\n"
               "  actor TEXT NOT NULL, actor_role TEXT NOT NULL,\n"
               "  actor_source TEXT, occurred_at INTEGER NOT NULL); -- @LIB ALL\n")
    elif gid == "G6":
        _write(base / "src/shared_core/content_contract.py",
               "def validate_v2(c):\n"
               '    c["ai_label_required"] = c.get("ai_label_required") or True\n'
               "    return c\n")
    elif gid == "G7":
        _write(base / "src/content_factory/中文目录/evil.py", "x = 1\n")


def self_test() -> dict[str, bool]:
    """Return {gid: True} iff that guard DETECTS its own violation sample.

    This is the anti-false-green proof: a guard that always returns [] would
    fail here even if the compliant repo passes.
    """
    result: dict[str, bool] = {}
    for gid in GUARD_IDS:
        with tempfile.TemporaryDirectory(prefix="cf-guard-") as td:
            base = Path(td)
            _build_violation_project(gid, base)
            hits = check_guard(gid, base)
            result[gid] = len(hits) > 0
    return result
