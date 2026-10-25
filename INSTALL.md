# Install

Agent Foundry has two independent install lanes. Install one or both.

| Lane | Installs | Requires | Command |
| --- | --- | --- | --- |
| Skills | Skill folders for your harness plus the CLI index | Node 22.14+ | `agent-foundry-install` |
| Runtime | CLI, local daemon, MCP stdio server | Python 3.10-3.14 | `agent-foundry-runtime` |

A skills-only install never runs Python. A runtime-only install never needs
Node. Both lanes can coexist because they expose different command names, so
PATH order does not matter.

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
See [docs/harness-compatibility.md](docs/harness-compatibility.md) for the
path matrix and the dos and don'ts.

## Runtime install (Python 3.10-3.14, no Node)

```bash
pip install agent-foundry-runtime
agent-foundry-runtime init      # writes config.toml and the first skill index
agent-foundry-runtime doctor
uvx agent-foundry-runtime mcp   # MCP stdio server, no install needed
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
python3 scripts/foundry-eval.py     # skill quality gate
./scripts/validate.sh               # skill lint
```

## Uninstall

```bash
npm uninstall -g @youcisla/agent-foundry        # global Node installer, if installed
pip uninstall agent-foundry-runtime             # Python runtime, if installed
rm ~/.claude/plugins/agent-foundry              # plugin symlink (macOS/Linux)
find ~/.claude/skills ~/.agents/skills -maxdepth 1 -type l -lname '*Agent-Foundry*' -delete
rm -rf ~/.config/agent-foundry                  # config, index, logs, daemon token
rm -rf ~/.agent-foundry                         # manual clone, if you made one
```

On Windows, remove the equivalent paths under `%USERPROFILE%` and `%APPDATA%\agent-foundry`.

## Requirements

- Node 22.14+ for the skill installer (skills-only installs need no Python)
- Python 3.10-3.14 for the runtime, daemon, and MCP server (no Node required)
- macOS, Linux, or Windows
- An Anthropic or OpenAI API key (the daemon uses LiteLLM, so any supported model works)
