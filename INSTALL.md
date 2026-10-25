# Install

Agent Foundry has two independent installs. Install one or both, in any order:
the **runtime** (Python CLI, daemon, MCP server) and the **skill content**
(the skill folders and the index the runtime routes over). Installing one does
not install the other.

| Install | Provides | Requires | Command |
| --- | --- | --- | --- |
| Runtime | CLI, local daemon, MCP stdio server | Python 3.10-3.14 | `pip install agent-foundry-runtime` |
| Content | 41 skill folders for your harness plus the CLI index | Node 22.14+ | `agent-foundry-install` |

A content-only install never runs Python. The Python package is deliberately
content-free: after a bare `pip install`, `init` writes config and an index
whose only entry is the virtual fallback and says so, `doctor` reports the
content check as failed, and `plan` refuses with exit code 5 naming the
installer command. Both installs can coexist because they expose different
command names, so PATH order does not matter.

Last verified: 2026-10-25 against the repository gates (`python scripts/check.py --fast`).

## Skills install (Node 22.14+)

macOS / Linux / Git Bash:

```bash
curl -fsSL https://raw.githubusercontent.com/youcisla/Agent-Foundry/main/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/youcisla/Agent-Foundry/main/scripts/install.ps1 | iex
```

Or run the installer from npm without a global install (any OS). The explicit
`--package` plus bin form selects the Node installer even when the Python
package is also installed:

```bash
npx --yes --package @youcisla/agent-foundry agent-foundry-install
npx --yes --package @youcisla/agent-foundry agent-foundry-install --list
npx --yes --package @youcisla/agent-foundry agent-foundry-install --harness=codex --dry-run
```

A global install exposes the same bin:

```bash
npm install -g @youcisla/agent-foundry
agent-foundry-install --list
```

Every harness gets each skill as a direct child of its real discovery root.
Hermes and OpenClaw are the two documented exceptions: those harnesses define
category folders themselves, so the installer groups their skills under
`agent-foundry/` inside their own root (see the table above). See
[docs/harness-compatibility.md](docs/harness-compatibility.md) for the path
matrix and the dos and don'ts.

## Runtime install (Python 3.10-3.14, no Node)

```bash
pip install agent-foundry-runtime
agent-foundry-runtime init      # writes config.toml and the first skill index
agent-foundry-runtime doctor
uvx agent-foundry-runtime mcp   # MCP stdio server, no install needed
```

This install is runtime only; it ships no skill content. The first `init`
therefore reports `0 real skills` and `plan` refuses (exit code 5) until
content is installed. Add the content with the Node lane above, then rebuild
the runtime index:

```bash
agent-foundry-install
agent-foundry-runtime index      # now indexes the installed skills
agent-foundry-runtime doctor     # content check passes
```

`agent-foundry-runtime serve` creates the daemon bearer token at
`~/.config/agent-foundry/daemon.token`. Then set an API key:

```bash
export ANTHROPIC_API_KEY=sk-...   # macOS / Linux
$env:ANTHROPIC_API_KEY="sk-..."   # Windows PowerShell
```

## Compatibility alias

`agent-foundry` still works as a compatibility alias from either package, so
existing commands keep running. Because two packages can install the same
name, do not rely on it in scripts: use `agent-foundry-install` for the Node
installer and `agent-foundry-runtime` for the Python CLI. The alias is kept
until at least 2027-06-30.

## Harness install

`scripts/install.js` writes each skill as a direct child of the harness's
documented discovery root. It records what it installed in
`.agent-foundry-installed.json` and never deletes user-authored skills.

```bash
npx --yes --package @youcisla/agent-foundry agent-foundry-install --list
npx --yes --package @youcisla/agent-foundry agent-foundry-install --harness=codex --dry-run
npx --yes --package @youcisla/agent-foundry agent-foundry-install --harness=codex
npx --yes --package @youcisla/agent-foundry agent-foundry-install --harness=cursor --copy
```

| Target | Skill root |
| --- | --- |
| `claude-code` | `~/.claude/skills/` |
| `claude-project` | `<project>/.claude/skills/` |
| `codex` | `~/.agents/skills/` |
| `cursor` | `~/.cursor/skills/` |
| `hermes` | `~/.hermes/skills/agent-foundry/` |
| `gemini-cli` | `~/.gemini/skills/` + extension |
| `opencode` | `~/.config/opencode/skills/` |
| `antigravity` | `~/.gemini/config/skills/`, `~/.gemini/antigravity-cli/skills/`, `~/.agents/skills/` |
| `codebuddy` | `~/.codebuddy/skills/` |
| `joycode` | `~/.joycode/skills/` |
| `qwen` | `~/.qwen/skills/` |
| `kimi` | `~/.kimi-code/skills/` + `~/.agents/skills/` |
| `openclaw` | `~/.openclaw/skills/agent-foundry/` + `~/.agents/skills/` |
| `zed` | `~/.agents/skills/` |

Every run also refreshes `~/.config/agent-foundry/skills/`, the dedicated root
the CLI indexer ranks. Keeping it separate prevents `agent-foundry-runtime plan`
from matching unrelated skills installed by other packages.

## Manual install

Runtime only (no Node):

```bash
pip install agent-foundry-runtime
agent-foundry-runtime init
```

Skills only (no Python), from a checkout:

```bash
git clone https://github.com/youcisla/Agent-Foundry.git ~/.agent-foundry
cd ~/.agent-foundry
node scripts/install.js --harness=claude-code
```

Claude Code: one link per skill, directly under the skills root:

```bash
mkdir -p ~/.claude/skills
for d in "$PWD"/skills/*/*; do
  [ -f "$d/SKILL.md" ] && ln -s "$d" "$HOME/.claude/skills/$(basename "$d")"
done
```

Cross-tool root read by Codex, Zed, Gemini, Kimi, and others:

```bash
mkdir -p ~/.agents/skills
for d in "$PWD"/skills/*/*; do
  [ -f "$d/SKILL.md" ] && ln -s "$d" "$HOME/.agents/skills/$(basename "$d")"
done
```

## Use it

In Claude Code:

```text
/plan "audit this API"          # rank the skills that match
/af   "build a react component" # plan + execute the top skill
```

Or from the CLI (Python runtime):

```bash
agent-foundry-runtime plan "kill generic AI slop"
agent-foundry-runtime run  "refactor the API design"
agent-foundry-runtime doctor            # health-check config, index, daemon, API key
agent-foundry-runtime --help
```

## Verify the install

```bash
agent-foundry-runtime doctor        # config / index / daemon / API key
python scripts/check.py --fast      # docs, catalog, content and version gates
```

## Uninstall

The installer does not delete skills for you. Each installed root contains
`.agent-foundry-installed.json`; that manifest lists exactly the entries the
installer owns, so remove those and nothing else.

```bash
# Remove the managed skills for one harness root (bash/Git Bash).
root="$HOME/.claude/skills"
python -c "import json,os,shutil,sys; m=json.load(open(os.path.join(sys.argv[1],'.agent-foundry-installed.json'))); [shutil.rmtree(os.path.join(sys.argv[1],s)) for s in m['skills']]; os.remove(os.path.join(sys.argv[1],'.agent-foundry-installed.json'))" "$root"
```

Repeat with the other roots you installed (the table above lists them), then:

```bash
npm uninstall -g @youcisla/agent-foundry  # or uninstall the npx cache entry
pip uninstall agent-foundry-runtime       # if the runtime was installed
rm -rf ~/.config/agent-foundry            # config, index, logs, daemon token
rm -rf ~/.agent-foundry                   # manual clone, if you made one
```

On Windows, the same paths live under `%USERPROFILE%` and
`%APPDATA%<sep>agent-foundry`; delete the managed entries named in each
root's manifest file rather than the whole skills directory.

## Requirements

- Node 22.14+ for the skill installer (skills-only installs need no Python)
- Python 3.10-3.14 for the runtime, daemon, and MCP server (no Node required)
- macOS, Linux, or Windows
- An Anthropic or OpenAI API key (the daemon uses LiteLLM, so any supported model works)
