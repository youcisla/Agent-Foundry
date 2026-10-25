# License ledger

Agent Foundry is MIT-licensed. This ledger records the license status of each
artifact class so a bundled asset never inherits a repository-level assumption.

| Artifact class | License | Notes |
|---|---|---|
| Python package (`agent_foundry/`) | MIT | original work |
| Skills (`skills/`) | MIT, except two optional skills | core and most optional skills are original MIT text; `persistent-memory` and `chrome-devtools-mcp-bridge` are Apache-2.0 as declared in their frontmatter. No copied third-party skill text. |
| Agents (`agents/`) | MIT | original work |
| Web site and generated data (`web/`) | MIT | generated from this repository |
| Vendored code | none | no third-party source is vendored |
| Python dependencies | their own licenses | not vendored; installed by pip from PyPI. `python scripts/gen-sbom.py` records the resolved versions and licenses for a release in `dist/sbom/agent-foundry.cdx.json`; the policy and review records are in [docs/dependencies.md](docs/dependencies.md). |
| Model weights | not distributed | providers serve models under their own terms |

Rule: when a future skill or asset is adapted from an external source, record
its upstream license and attribution in this table before merging.
