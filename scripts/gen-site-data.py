"""Generate web/ assets from live repo state.

Works from any working directory: derives REPO from this script's location,
so the same script runs locally on Windows and on Linux (Vercel build workers).
"""
from __future__ import annotations

import atexit
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WEB = REPO / "web"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from frontmatter_lite import parse_frontmatter  # noqa: E402

# Publication allowlist. A tracked file is public only when its top-level
# root (or its exact root-level filename) appears here.
PUBLIC_ROOTS = {
    ".antigravity", ".claude", ".claude-plugin", ".claude-project",
    ".codebuddy", ".codex", ".codex-plugin", ".cursor", ".cursor-plugin",
    ".gemini", ".github", ".joycode", ".kimi", ".openclaw", ".opencode",
    ".qwen", ".zed", "agent_foundry", "agents", "assets", "community",
    "docs", "hooks", "schemas", "scripts", "skills", "tests", "web",
    "workflows",
}
PUBLIC_ROOT_FILES = {
    "AGENTS.md", "AUTHORSHIP.md", "CHANGELOG.md", "INSTALL.md", "LICENSE",
    "LICENSES.md", "README.md", "SECURITY.md", "claude_code_plugin.json",
    "install.sh", "package.json", "pyproject.toml", "server.json",
    "vercel.json", ".cursor-rules.md",
}

# Local/private state and generated caches. Matching is component-wise, so
# `plans` is excluded at any depth.
EXCLUDED_COMPONENTS = {
    ".git", "__pycache__", ".venv", "node_modules", "graphify-out",
    ".graphify-cache", "cache", "agent_foundry.egg-info",
    "agent_foundry_runtime.egg-info", ".remember", ".impeccable",
    ".playwright-mcp", ".smoke-logs", ".pytest_cache", "dist", "build",
    "catalog", "plans", "transcripts", "receipts",
}
EXCLUDED_PREFIXES = {("docs", "research")}
EXCLUDED_FILES = {
    ".claude/proven-config.json", ".claude/.proven-config-version",
}
EXCLUDED_NAME_SUFFIXES = (".delivery.json", "-transcript.json")

REQUIRED_ROOTS = ("skills", "agents", "scripts", "web")

GENERATED_WEB = {
    "file-content.js", "file-tree.js", "data.json", "graph-rf.json",
    "graph-stats.js", "graph-data.js", "install-data.js", "skill-deps.js",
    "architecture-diagram.html",
}


def is_excluded(rel: Path) -> bool:
    if rel.as_posix() in EXCLUDED_FILES:
        return True
    parts = rel.parts
    if any(part in EXCLUDED_COMPONENTS for part in parts):
        return True
    if any(tuple(parts[:len(prefix)]) == prefix for prefix in EXCLUDED_PREFIXES):
        return True
    return rel.name.endswith(EXCLUDED_NAME_SUFFIXES)


def is_public(rel: Path) -> bool:
    if len(rel.parts) == 1:
        return rel.name in PUBLIC_ROOT_FILES
    return rel.parts[0] in PUBLIC_ROOTS


def _git(base: Path, *args: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(base), *args],
            capture_output=True, check=False,
        )
    except OSError as exc:
        raise SystemExit(f"publication aborted: cannot run git: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(
            f"publication aborted: git {' '.join(args)} failed: {detail}")
    return result.stdout


def public_files(base: Path) -> list[Path]:
    """Tracked files that pass the publication allowlist. Fails closed."""
    if _git(base, "rev-parse", "--is-inside-work-tree").strip() != b"true":
        raise SystemExit(f"publication aborted: {base} is not a Git worktree")
    top = Path(_git(base, "rev-parse", "--show-toplevel")
               .decode("utf-8", "replace").strip()).resolve()
    base_real = base.resolve()
    if top != base_real:
        raise SystemExit(
            f"publication aborted: expected Git root {base_real}, found {top}")
    paths: list[Path] = []
    for raw in _git(base, "ls-files", "-z").split(b"\0"):
        if not raw:
            continue
        rel = Path(raw.decode("utf-8", "surrogateescape"))
        if not is_public(rel) or is_excluded(rel):
            continue
        full = base / rel
        resolved = full.resolve()
        try:
            target_rel = Path(resolved).relative_to(base_real)
        except ValueError as exc:
            raise SystemExit(
                f"publication aborted: {rel.as_posix()} resolves outside "
                f"the repository ({resolved})") from exc
        # Check the resolved target, not just leaf symlinks: a directory
        # junction is not reported by Path.is_symlink() on Windows, and it
        # can redirect an allowed path into private content.
        if not is_public(target_rel) or is_excluded(target_rel):
            raise SystemExit(
                f"publication aborted: {rel.as_posix()} resolves to excluded "
                f"or non-public content ({target_rel.as_posix()})")
        if not full.is_file():
            raise SystemExit(
                f"publication aborted: tracked file is missing from the "
                f"worktree: {rel.as_posix()}")
        paths.append(full)
    return paths


# Generated output is staged separately and published only after a complete
# successful run, so a failure cannot leave a half-updated public tree.
STAGE = Path(tempfile.mkdtemp(prefix="af-site-data-"))
atexit.register(shutil.rmtree, STAGE, True)


def write_out(name: str, text: str) -> None:
    (STAGE / name).write_text(text, encoding="utf-8")


def publish_stage() -> None:
    WEB.mkdir(parents=True, exist_ok=True)
    for staged in sorted(STAGE.iterdir()):
        target = WEB / staged.name
        if target.is_symlink():
            raise SystemExit(
                f"publication aborted: refusing to write through symlink {target}")
        shutil.copy2(staged, target)


for _required in REQUIRED_ROOTS:
    if not (REPO / _required).is_dir():
        raise SystemExit(
            f"publication aborted: missing approved source root: {REPO / _required}")

FILES = public_files(REPO)


def _rel(path: Path) -> Path:
    return path.relative_to(REPO)


SKILL_MDS = sorted(
    p for p in FILES
    if p.name == "SKILL.md"
    and len(_rel(p).parts) == 4
    and _rel(p).parts[0] == "skills"
    and _rel(p).parts[1] in ("core", "optional")
)
AGENT_MDS = sorted(
    p for p in FILES
    if p.name == "AGENT.md"
    and len(_rel(p).parts) == 3
    and _rel(p).parts[0] == "agents"
)
if not SKILL_MDS:
    raise SystemExit("publication aborted: no tracked skills found")
if not AGENT_MDS:
    raise SystemExit("publication aborted: no tracked agents found")


def is_generated_web(rel: Path) -> bool:
    return (bool(rel.parts) and rel.parts[0] == "web"
            and (rel.name.endswith("-data.js") or rel.name in GENERATED_WEB))


# ── 1. site-data.js (with body_md) ──
skills = []
for sm in SKILL_MDS:
    text = sm.read_text(encoding="utf-8")
    fm, body = parse_frontmatter(text)
    if not fm:
        continue
    rid = sm.parent.name
    rel = _rel(sm)
    body_b64 = base64.b64encode(body.encode("utf-8")).decode("ascii")
    skills.append({
        "id": rid,
        "name": fm.get("name", rid),
        "description": fm.get("description", ""),
        "category": rel.parts[1],
        "lines": text.count("\n"),
        "version": fm.get("version", "0.1.0"),
        "author": fm.get("author", "Agent Foundry Contributors"),
        "body_md": body_b64,
    })

agents = []
for ap in AGENT_MDS:
    text = ap.read_text(encoding="utf-8")
    fm, body = parse_frontmatter(text)
    if not fm:
        continue
    body_b64 = base64.b64encode(body.encode("utf-8")).decode("ascii")
    agents.append({
        "id": ap.parent.name,
        "name": fm.get("name", ap.parent.name),
        "description": fm.get("description", ""),
        "model": fm.get("model", "inherit"),
        "body_md": body_b64,
    })

write_out("site-data.js",
    "// Auto-generated from skills/ SKILL.md and agents/ AGENT.md frontmatter.\n"
    "// DO NOT EDIT. Regenerate via scripts/gen-site-data.py.\n\n"
    f"const SKILLS = {json.dumps(skills, indent=2)};\n\n"
    f"const AGENTS = {json.dumps(agents, indent=2)};\n\n"
    f"const SKILL_COUNT = {len(skills)};\n"
    f"const AGENT_COUNT = {len(agents)};\n",
)
print(f"site-data.js: {len(skills)} skills, {len(agents)} agents (with body_md)")

# ── 2. file-tree.js ──
def build_file_tree(base_path: Path, allowed_exts=(".py", ".md", ".html", ".css", ".js", ".toml", ".yaml", ".json", ".sh")):
    """Build a nested dict tree of allowlisted tracked files."""
    tree: dict = {}
    for f in FILES:
        if not f.is_file() or f.suffix not in allowed_exts:
            continue
        rel = f.relative_to(base_path)
        parts = rel.parts
        if is_generated_web(rel):
            continue
        node = tree
        for p in parts[:-1]:
            node = node.setdefault(p, {"__files": {}})
            node = node["__files"]
        filename = parts[-1]
        node[filename] = {
            "path": str(rel).replace("\\", "/"),
            "ext": f.suffix,
        }
    return tree

tree = build_file_tree(REPO)
write_out("file-tree.js",
    "// File tree for the graph canvas file browser.\n"
    "// Generated by scripts/gen-site-data.py.\n\n"
    f"const FILE_TREE = {json.dumps(tree, indent=2)};\n",
)
print(f"file-tree.js: file tree written")

# ── 2b. file-content.js (base64 source, for the in-app viewer) ──
def build_file_content(base_path: Path, allowed_exts=(".py", ".md", ".html", ".css", ".js", ".toml", ".yaml", ".yml", ".json", ".sh", ".txt"), max_bytes=120_000):
    """Embed tracked source contents so file clicks render in-UI."""
    out: dict = {}
    for f in FILES:
        if not f.is_file() or f.suffix not in allowed_exts:
            continue
        rel = f.relative_to(base_path)
        if is_generated_web(rel):
            continue
        try:
            raw = f.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
        except (UnicodeDecodeError, OSError):
            continue
        if len(raw.encode("utf-8")) > max_bytes:
            raw = raw[:max_bytes] + "\n\n… (truncated — open on GitHub for the full file)"
        out[str(rel).replace("\\", "/")] = {
            "ext": f.suffix,
            "b64": base64.b64encode(raw.encode("utf-8")).decode("ascii"),
        }
    return out

file_content = build_file_content(REPO)
write_out("file-content.js",
    "// File contents for the in-app viewer (base64). Generated by scripts/gen-site-data.py.\n"
    "// DO NOT EDIT.\n\n"
    f"const FILE_CONTENT = {json.dumps(file_content, separators=(',', ':'))};\n",
)
print(f"file-content.js: {len(file_content)} files embedded")


# (Diagrams are now interactive React Flow canvases rendered client-side from
#  graph-app/diagram-specs.js — no D2/Mermaid build step.)


# ── 3. graph-data.js + graph-stats.js ──
graph_path = REPO / "graphify-out" / "graph.json"
analysis_path = REPO / "graphify-out" / ".graphify_analysis.json"


def _preserve_committed_graph():
    if not (WEB / "graph-data.js").exists():
        write_out("graph-data.js",
            "// Stub (will be populated by graphify-run.py + gen-site-data.py)\n\n"
            "const GRAPH_NODES = [];\n\nconst GRAPH_EDGES = [];\n",
        )
    if not (WEB / "graph-stats.js").exists():
        empty_stats = {
            "node_count": 0, "edge_count": 0,
            "skill_count": len(skills), "agent_count": len(agents),
            "community_count": 0, "god_nodes": [], "surprising": [],
        }
        write_out("graph-stats.js",
            "const GRAPH_STATS = " + json.dumps(empty_stats, indent=2) + ";\n")
    print("graph-data.js + graph-stats.js: preserved")


if graph_path.exists() and analysis_path.exists():
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    analysis = json.loads(analysis_path.read_text(encoding="utf-8"))

    # Precompute {stem: relpath} for allowlisted source files ONCE.
    py_by_stem: dict[str, str] = {}
    for candidate in sorted(FILES):
        if candidate.suffix != ".py":
            continue
        rel = candidate.relative_to(REPO)
        py_by_stem.setdefault(candidate.stem, rel.as_posix())

    # Map node IDs to file paths (extracted from the node label / id)
    nodes_js = []
    for n in graph.get("nodes", []):
        label = n.get("label", n.get("id", ""))
        nid = n["id"]
        # Infer file path from node id convention "module_file_function"
        parts = nid.split("_")
        file_path = py_by_stem.get(parts[1], "") if len(parts) >= 2 else ""
        nodes_js.append({
            "id": nid,
            "label": (label[:45] + "…") if len(label) > 45 else label,
            "title": n.get("title", label),
            "group": str(n.get("community", "0")),
            "file": file_path,
        })

    edges_js = []
    for e in graph.get("links", graph.get("edges", [])):
        edges_js.append({
            "from": e.get("source", ""),
            "to": e.get("target", ""),
            "label": e.get("relation", e.get("type", "")),
            "arrows": "to",
        })

    write_out("graph-data.js",
        "// Knowledge graph. Regenerate via graphify-run.py + gen-site-data.py.\n\n"
        f"const GRAPH_NODES = {json.dumps(nodes_js)};\n\n"
        f"const GRAPH_EDGES = {json.dumps(edges_js)};\n",
    )
    print(f"graph-data.js: {len(nodes_js)} nodes, {len(edges_js)} edges")

    stats = {
        "node_count": len(nodes_js),
        "edge_count": len(edges_js),
        "skill_count": len(skills),
        "agent_count": len(agents),
        "community_count": len(analysis.get("communities", {})),
        "god_nodes": [
            {"label": g["label"], "degree": g["degree"]}
            for g in analysis.get("gods", [])
            if g["label"][:1].isupper() or g["label"].endswith("()")
        ][:10],
        "surprising": [
            {"source": s.get("source", ""), "target": s.get("target", ""), "relation": s.get("relation", "")}
            for s in analysis.get("surprises", [])[:10]
        ],
    }
    write_out("graph-stats.js",
        "const GRAPH_STATS = " + json.dumps(stats, indent=2) + ";\n")
    print(f"graph-stats.js: stats written")
else:
    _preserve_committed_graph()


# ── 3b. graph-rf.json — React Flow (XYFlow) data contract ──
def build_graph_rf():
    """Emit React-Flow-ready graph data: semantic nodes/edges + a deterministic
    community-clustered layout + community meta + the orchestration pipeline."""
    import math

    gpath = REPO / "graphify-out" / "graph.json"
    if not gpath.exists():
        return None
    g = json.loads(gpath.read_text(encoding="utf-8"))
    raw_nodes = g.get("nodes", [])
    raw_links = g.get("links", g.get("edges", []))

    god, surprising = set(), set()
    gs = STAGE / "graph-stats.js"
    if not gs.exists():
        gs = WEB / "graph-stats.js"
    if gs.exists():
        t = gs.read_text(encoding="utf-8")
        a, b = t.find("{"), t.rfind("}")
        try:
            st = json.loads(t[a:b + 1])
            god = {x["label"] for x in st.get("god_nodes", [])}
            surprising = {(x.get("source", ""), x.get("target", "")) for x in st.get("surprising", [])}
        except json.JSONDecodeError:
            pass

    # Collapse duplicate edges (source,target,relation) and accumulate weight.
    agg = {}
    for e in raw_links:
        s, tg, rel = e.get("source", ""), e.get("target", ""), e.get("relation", e.get("type", ""))
        if not s or not tg:
            continue
        k = (s, tg, rel)
        w = float(e.get("weight", 1) or 1)
        if k in agg:
            agg[k]["weight"] += w
        else:
            agg[k] = {"source": s, "target": tg, "relation": rel, "weight": w}
    rf_edges = list(agg.values())
    for e in rf_edges:
        e["weight"] = round(e["weight"], 2)
        e["surprising"] = (e["source"], e["target"]) in surprising or (e["target"], e["source"]) in surprising

    deg = {}
    for e in rf_edges:
        deg[e["source"]] = deg.get(e["source"], 0) + 1
        deg[e["target"]] = deg.get(e["target"], 0) + 1

    def kind_of(n):
        lbl = n.get("label", "")
        if lbl.endswith("()"):
            return "function"
        if re.match(r"^[A-Z][A-Za-z0-9_]*$", lbl):
            return "class"
        if "." in lbl and "/" not in lbl and " " not in lbl:
            return "file"
        return "symbol"

    rf_nodes = []
    for n in raw_nodes:
        nid = n["id"]
        rf_nodes.append({
            "id": nid, "label": n.get("label", nid),
            "title": n.get("norm_label", n.get("label", nid)),
            "file": n.get("source_file", ""), "loc": n.get("source_location", ""),
            "community": int(n.get("community", 0)), "degree": deg.get(nid, 0),
            "kind": kind_of(n), "isGod": n.get("label", "") in god,
        })

    # Deterministic community-clustered phyllotaxis layout (no runtime force sim needed).
    comms = {}
    for n in rf_nodes:
        comms.setdefault(n["community"], []).append(n)
    GA = math.pi * (3 - math.sqrt(5))
    layout, communities = {}, []
    for ci, cid in enumerate(sorted(comms, key=lambda c: -len(comms[c]))):
        cr = 1500 * math.sqrt(ci + 0.6)
        ca = (ci + 0.6) * GA
        cx, cy = cr * math.cos(ca), cr * math.sin(ca)
        members = sorted(comms[cid], key=lambda n: -n["degree"])
        for jj, n in enumerate(members):
            mr = 36 * math.sqrt(jj + 0.5)
            ma = (jj + 0.5) * GA
            layout[n["id"]] = [round(cx + mr * math.cos(ma), 1), round(cy + mr * math.sin(ma), 1)]
        communities.append({"id": cid, "label": members[0]["label"] if members else f"Community {cid}",
                            "size": len(members), "colorIndex": cid, "center": [round(cx, 1), round(cy, 1)]})
    communities.sort(key=lambda c: c["id"])

    pipeline = {
        "nodes": [
            {"id": "prompt", "kind": "input", "label": "Your prompt", "role": None},
            {"id": "af-orchestrator", "kind": "agent", "label": "af-orchestrator", "role": "orchestrator"},
            {"id": "af-planner", "kind": "agent", "label": "af-planner", "role": "planner"},
            {"id": "executor", "kind": "symbol", "label": "executor (LiteLLM)", "role": None},
            {"id": "provider", "kind": "provider", "label": "LLM provider", "role": None},
            {"id": "af-critic", "kind": "agent", "label": "af-critic", "role": "critic"},
            {"id": "db", "kind": "store", "label": "SQLite executions.db", "role": None},
            {"id": "response", "kind": "output", "label": "Response", "role": None},
        ],
        "edges": [
            {"source": "prompt", "target": "af-orchestrator", "relation": "dispatches", "step": 1},
            {"source": "af-orchestrator", "target": "af-planner", "relation": "dispatches", "step": 2},
            {"source": "af-planner", "target": "executor", "relation": "returns", "step": 3},
            {"source": "executor", "target": "provider", "relation": "calls", "step": 4},
            {"source": "provider", "target": "executor", "relation": "returns", "step": 5},
            {"source": "executor", "target": "af-critic", "relation": "dispatches", "step": 6},
            {"source": "af-critic", "target": "db", "relation": "logs", "step": 7},
            {"source": "db", "target": "response", "relation": "returns", "step": 8},
        ],
    }
    return {
        "nodes": rf_nodes, "edges": rf_edges, "layout": layout,
        "communities": communities, "pipeline": pipeline,
        "stats": {"node_count": len(rf_nodes), "edge_count": len(rf_edges),
                  "raw_edge_count": len(raw_links), "community_count": len(communities),
                  "god_count": sum(1 for n in rf_nodes if n["isGod"]),
                  "surprising_count": sum(1 for e in rf_edges if e["surprising"])},
    }


_rf = build_graph_rf()
if _rf is not None:
    write_out("graph-rf.json", json.dumps(_rf, separators=(",", ":")))
    print(f"graph-rf.json: {_rf['stats']['node_count']} nodes, {_rf['stats']['edge_count']} edges, "
          f"{_rf['stats']['community_count']} communities")
else:
    print("graph-rf.json: graph.json absent — preserving committed file")

# ── 4. install-data.js ──
install_data = {
    "core": "npx --yes --package @youcisla/agent-foundry agent-foundry-install",
    "gitClone": "git clone https://github.com/youcisla/Agent-Foundry.git && cd Agent-Foundry && node scripts/install.js --harness=claude-code",
    "claudeCode": "/plugin marketplace add youcisla/Agent-Foundry\n/plugin install agent-foundry",
    "npm": "npm install -g @youcisla/agent-foundry",
    "pypi": "pip install agent-foundry-runtime",
    "mcp": "uvx agent-foundry-runtime mcp",
    "mcpRegistry": "io.github.youcisla/agent-foundry",
}
write_out("install-data.js",
    "const INSTALL_COMMANDS = " + json.dumps(install_data, indent=2) + ";\n")
print("install-data.js: written")

# ── 5. skill-deps.js ──
deps_map = {}
all_skill_ids = set()
for sm in SKILL_MDS:
    all_skill_ids.add(sm.parent.name)
for sm in SKILL_MDS:
    text = sm.read_text(encoding="utf-8")
    body = text.split("---", 2)[-1] if text.count("---") >= 2 else text
    rid = sm.parent.name
    mentioned = sorted({
        sid for sid in all_skill_ids
        if sid != rid and (f"`{sid}`" in body or f"see {sid}" in body or f"({sid})" in body)
    })
    deps_map[rid] = mentioned
write_out("skill-deps.js",
    "// Skill dependency map.\n"
    f"const SKILL_DEPS = {json.dumps(deps_map, indent=2)};\n")
total_with_deps = sum(1 for v in deps_map.values() if v)
print(f"skill-deps.js: {total_with_deps}/{len(all_skill_ids)} skills have cross-references")

# ── 6. adapters-data.js — preserve if exists ──
if not (WEB / "adapters-data.js").exists():
    write_out("adapters-data.js", "const ADAPTERS = [];\n")
print("adapters-data.js: preserved")

# ── 7. data.json — single source polled by the reactive store (store.js) ──
import time

_gstats = {}
_gs = STAGE / "graph-stats.js"
if not _gs.exists():
    _gs = WEB / "graph-stats.js"
if _gs.exists():
    _txt = _gs.read_text(encoding="utf-8")
    _i, _j = _txt.find("{"), _txt.rfind("}")
    if _i != -1 and _j != -1:
        try:
            _gstats = json.loads(_txt[_i:_j + 1])
        except json.JSONDecodeError:
            _gstats = {}
data_json = {
    "skills": skills,
    "agents": agents,
    "skill_count": len(skills),
    "agent_count": len(agents),
    "graph_stats": _gstats,
}
write_out("data.json", json.dumps(data_json, separators=(",", ":")))
print("data.json: written (reactive store source)")

publish_stage()
print(f"published {len(list(STAGE.iterdir()))} generated files to {WEB}")

subprocess.run(
    [sys.executable, str(REPO / "scripts" / "gen-catalog-static.py")],
    check=True,
)

print("done.")
