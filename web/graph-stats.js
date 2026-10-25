const GRAPH_STATS = {
  "node_count": 1259,
  "edge_count": 3006,
  "skill_count": 41,
  "agent_count": 3,
  "community_count": 95,
  "god_nodes": [
    {
      "label": "create_app()",
      "degree": 52
    },
    {
      "label": "execute()",
      "degree": 52
    },
    {
      "label": "init_db()",
      "degree": 49
    },
    {
      "label": "Config",
      "degree": 48
    },
    {
      "label": "run_loop()",
      "degree": 42
    },
    {
      "label": "resume_loop()",
      "degree": 34
    },
    {
      "label": "ExecuteRequest",
      "degree": 32
    },
    {
      "label": "build_index()",
      "degree": 29
    },
    {
      "label": "PolicyAction",
      "degree": 28
    }
  ],
  "surprising": [
    {
      "source": "ConfigContractTests",
      "target": "PlannerConfig",
      "relation": "uses"
    },
    {
      "source": "DaemonTests",
      "target": "Config",
      "relation": "uses"
    },
    {
      "source": "LoopSessionTests",
      "target": "Config",
      "relation": "uses"
    },
    {
      "source": "ModelCatalogTests",
      "target": "Config",
      "relation": "uses"
    },
    {
      "source": "run_once()",
      "target": "execute()",
      "relation": "calls"
    }
  ]
};
