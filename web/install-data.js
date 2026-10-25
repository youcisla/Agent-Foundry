const INSTALL_COMMANDS = {
  "core": "npx --yes --package @youcisla/agent-foundry agent-foundry-install",
  "gitClone": "git clone https://github.com/youcisla/Agent-Foundry.git && cd Agent-Foundry && node scripts/install.js --harness=claude-code",
  "claudeCode": "/plugin marketplace add youcisla/Agent-Foundry\n/plugin install agent-foundry",
  "npm": "npm install -g @youcisla/agent-foundry",
  "pypi": "pip install agent-foundry-runtime",
  "mcp": "uvx agent-foundry-runtime mcp",
  "mcpRegistry": "io.github.youcisla/agent-foundry"
};
