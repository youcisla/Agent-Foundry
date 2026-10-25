// Skill dependency map.
const SKILL_DEPS = {
  "anti-slop": [],
  "api-design": [],
  "automation-pick": [],
  "bottleneck-gating": [
    "measure-first",
    "verify-first"
  ],
  "budget-guard": [
    "execution-observability",
    "fallback-model-routing",
    "measure-first"
  ],
  "cache-identity": [
    "context-optimization",
    "execution-observability",
    "measure-first"
  ],
  "constraint-then-solve": [],
  "context-optimization": [],
  "cron-troubleshoot": [],
  "e2e-test-strategy": [],
  "engram-routing": [],
  "execution-observability": [],
  "fallback-model-routing": [
    "budget-guard",
    "execution-observability",
    "structured-output-contract"
  ],
  "feedback-loop": [],
  "judge-integrity": [
    "execution-observability",
    "feedback-loop",
    "structured-output-contract"
  ],
  "knowledge-extract": [],
  "landscape-first": [
    "bottleneck-gating",
    "measure-first",
    "pushback-when-wrong"
  ],
  "measure-first": [
    "bottleneck-gating",
    "pushback-when-wrong",
    "verify-first"
  ],
  "plan-before-code": [],
  "plan-then-act": [
    "plan-before-code"
  ],
  "prompt-discipline": [],
  "pushback-when-wrong": [
    "measure-first",
    "show-your-work",
    "verify-first"
  ],
  "quality-protocol": [
    "constraint-then-solve",
    "plan-before-code",
    "plan-then-act",
    "re-verify-findings",
    "read-before-build",
    "verify-first"
  ],
  "re-verify-findings": [
    "pushback-when-wrong",
    "verify-first"
  ],
  "read-before-build": [],
  "session-closeout": [],
  "session-distill": [
    "knowledge-extract"
  ],
  "show-your-work": [],
  "structured-output-contract": [],
  "verify-first": [
    "measure-first",
    "re-verify-findings",
    "read-before-build"
  ],
  "workflow-decompose": [],
  "agent-memory-vault": [],
  "agent-team-standards": [],
  "autonomous-briefing": [],
  "book-to-skill": [],
  "chrome-devtools-mcp-bridge": [],
  "design-language": [],
  "funnel-pr-guard": [],
  "persistent-memory": [],
  "sql-migration-trio": [],
  "token-compression": []
};
