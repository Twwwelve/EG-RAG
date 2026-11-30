# 源码检查范围

2026-12-01，覆盖 Git 跟踪的第一方代码及本轮新增检查文件。逐文件解析 Python、检查 JavaScript 语法及 HTML ID，PowerShell 通过原生解析器检查，CSS 纳入文本清点。运行数据、用户知识库、配置密钥、虚拟环境和工具二进制不在源码审查范围。

共 82 个文件、10,996 行。静态检查不能证明所有分支正确；主链路和复现问题结合隔离回归验证，发现及处理见 [审查清单](project-audit.md)。

| 文件 | 行数 | 静态检查 |
| --- | ---: | --- |
| [checks/automatic_monitor_flow.py](../checks/automatic_monitor_flow.py) | 47 | AST 语法通过 |
| [checks/circuit_knowledge_flow.py](../checks/circuit_knowledge_flow.py) | 125 | AST 语法通过 |
| [checks/conversation_flow.py](../checks/conversation_flow.py) | 151 | AST 语法通过 |
| [checks/design_chat_flow.py](../checks/design_chat_flow.py) | 154 | AST 语法通过 |
| [checks/engineering_flow.py](../checks/engineering_flow.py) | 41 | AST 语法通过 |
| [checks/harness_flow.py](../checks/harness_flow.py) | 124 | AST 语法通过 |
| [checks/lora_data_flow.py](../checks/lora_data_flow.py) | 115 | AST 语法通过 |
| [checks/m0_flow.py](../checks/m0_flow.py) | 91 | AST 语法通过 |
| [checks/observability_flow.py](../checks/observability_flow.py) | 108 | AST 语法通过 |
| [checks/obsidian_flow.py](../checks/obsidian_flow.py) | 20 | AST 语法通过 |
| [checks/pcb_integration_flow.py](../checks/pcb_integration_flow.py) | 73 | AST 语法通过 |
| [checks/project_audit_flow.py](../checks/project_audit_flow.py) | 136 | AST 语法通过 |
| [checks/quality_flow.py](../checks/quality_flow.py) | 78 | AST 语法通过 |
| [checks/retrieval_flow.py](../checks/retrieval_flow.py) | 37 | AST 语法通过 |
| [checks/task_http_flow.py](../checks/task_http_flow.py) | 71 | AST 语法通过 |
| [checks/task_mode_flow.py](../checks/task_mode_flow.py) | 180 | AST 语法通过 |
| [checks/tmp117_cad_flow.py](../checks/tmp117_cad_flow.py) | 70 | AST 语法通过 |
| [checks/tmp117_design_flow.py](../checks/tmp117_design_flow.py) | 49 | AST 语法通过 |
| [checks/tmp117_pcb_flow.py](../checks/tmp117_pcb_flow.py) | 29 | AST 语法通过 |
| [checks/ui_async_flow.js](../checks/ui_async_flow.js) | 45 | Node 语法通过 |
| [checks/web_flow.py](../checks/web_flow.py) | 119 | AST 语法通过 |
| [checks/workspace_flow.py](../checks/workspace_flow.py) | 180 | AST 语法通过 |
| [eg_rag/__init__.py](../eg_rag/__init__.py) | 1 | AST 语法通过 |
| [eg_rag/__main__.py](../eg_rag/__main__.py) | 7 | AST 语法通过 |
| [eg_rag/agent.py](../eg_rag/agent.py) | 135 | AST 语法通过 |
| [eg_rag/api/__init__.py](../eg_rag/api/__init__.py) | 1 | AST 语法通过 |
| [eg_rag/api/chat.py](../eg_rag/api/chat.py) | 41 | AST 语法通过 |
| [eg_rag/api/cli.py](../eg_rag/api/cli.py) | 111 | AST 语法通过 |
| [eg_rag/api/service.py](../eg_rag/api/service.py) | 134 | AST 语法通过 |
| [eg_rag/api/web.py](../eg_rag/api/web.py) | 203 | AST 语法通过 |
| [eg_rag/circuit_review.py](../eg_rag/circuit_review.py) | 117 | AST 语法通过 |
| [eg_rag/configuration.py](../eg_rag/configuration.py) | 61 | AST 语法通过 |
| [eg_rag/conversation_graph.py](../eg_rag/conversation_graph.py) | 250 | AST 语法通过 |
| [eg_rag/design/__init__.py](../eg_rag/design/__init__.py) | 1 | AST 语法通过 |
| [eg_rag/design/chat.py](../eg_rag/design/chat.py) | 147 | AST 语法通过 |
| [eg_rag/design/m0.py](../eg_rag/design/m0.py) | 164 | AST 语法通过 |
| [eg_rag/design/pcb.py](../eg_rag/design/pcb.py) | 131 | AST 语法通过 |
| [eg_rag/design/repair.py](../eg_rag/design/repair.py) | 74 | AST 语法通过 |
| [eg_rag/design/tmp117.py](../eg_rag/design/tmp117.py) | 142 | AST 语法通过 |
| [eg_rag/design/workflow.py](../eg_rag/design/workflow.py) | 94 | AST 语法通过 |
| [eg_rag/engineering_retrieval.py](../eg_rag/engineering_retrieval.py) | 181 | AST 语法通过 |
| [eg_rag/evaluation.py](../eg_rag/evaluation.py) | 113 | AST 语法通过 |
| [eg_rag/harness.py](../eg_rag/harness.py) | 154 | AST 语法通过 |
| [eg_rag/integrations/__init__.py](../eg_rag/integrations/__init__.py) | 1 | AST 语法通过 |
| [eg_rag/integrations/cloud.py](../eg_rag/integrations/cloud.py) | 184 | AST 语法通过 |
| [eg_rag/integrations/kicad.py](../eg_rag/integrations/kicad.py) | 52 | AST 语法通过 |
| [eg_rag/integrations/llm.py](../eg_rag/integrations/llm.py) | 69 | AST 语法通过 |
| [eg_rag/integrations/obsidian.py](../eg_rag/integrations/obsidian.py) | 29 | AST 语法通过 |
| [eg_rag/integrations/onnx_runtime.py](../eg_rag/integrations/onnx_runtime.py) | 15 | AST 语法通过 |
| [eg_rag/knowledge.py](../eg_rag/knowledge.py) | 335 | AST 语法通过 |
| [eg_rag/memory/__init__.py](../eg_rag/memory/__init__.py) | 1 | AST 语法通过 |
| [eg_rag/memory/conversations.py](../eg_rag/memory/conversations.py) | 115 | AST 语法通过 |
| [eg_rag/memory/runs.py](../eg_rag/memory/runs.py) | 33 | AST 语法通过 |
| [eg_rag/memory/tasks.py](../eg_rag/memory/tasks.py) | 96 | AST 语法通过 |
| [eg_rag/monitoring.py](../eg_rag/monitoring.py) | 60 | AST 语法通过 |
| [eg_rag/observability.py](../eg_rag/observability.py) | 168 | AST 语法通过 |
| [eg_rag/project_files.py](../eg_rag/project_files.py) | 91 | AST 语法通过 |
| [eg_rag/quality.py](../eg_rag/quality.py) | 187 | AST 语法通过 |
| [eg_rag/retrieval.py](../eg_rag/retrieval.py) | 86 | AST 语法通过 |
| [eg_rag/task_agent.py](../eg_rag/task_agent.py) | 394 | AST 语法通过 |
| [eg_rag/tools.py](../eg_rag/tools.py) | 119 | AST 语法通过 |
| [eg_rag/web/app.js](../eg_rag/web/app.js) | 941 | Node 语法通过 |
| [eg_rag/web/index.html](../eg_rag/web/index.html) | 373 | HTML 解析及 ID 唯一性通过 |
| [eg_rag/web/monitor.js](../eg_rag/web/monitor.js) | 106 | Node 语法通过 |
| [eg_rag/web/style.css](../eg_rag/web/style.css) | 1718 | 文本清点 |
| [eg_rag/web/tasks.js](../eg_rag/web/tasks.js) | 140 | Node 语法通过 |
| [eg_rag/workspaces.py](../eg_rag/workspaces.py) | 101 | AST 语法通过 |
| [scripts/build_tmp117_m0.py](../scripts/build_tmp117_m0.py) | 21 | AST 语法通过 |
| [scripts/clean-cache.ps1](../scripts/clean-cache.ps1) | 23 | PowerShell 解析通过 |
| [scripts/design_tmp117.py](../scripts/design_tmp117.py) | 17 | AST 语法通过 |
| [scripts/lora_data.py](../scripts/lora_data.py) | 181 | AST 语法通过 |
| [scripts/lora_diagnose.py](../scripts/lora_diagnose.py) | 50 | AST 语法通过 |
| [scripts/lora_local.py](../scripts/lora_local.py) | 145 | AST 语法通过 |
| [scripts/pcb_worker.py](../scripts/pcb_worker.py) | 125 | AST 语法通过 |
| [scripts/prepare_retrieval_models.py](../scripts/prepare_retrieval_models.py) | 74 | AST 语法通过 |
| [scripts/validate_agent_harness.py](../scripts/validate_agent_harness.py) | 64 | AST 语法通过 |
| [scripts/validate_engineering_answers.py](../scripts/validate_engineering_answers.py) | 39 | AST 语法通过 |
| [scripts/validate_engineering_retrieval.py](../scripts/validate_engineering_retrieval.py) | 37 | AST 语法通过 |
| [tests/test_cli_e2e.py](../tests/test_cli_e2e.py) | 78 | AST 语法通过 |
| [tests/test_cloud.py](../tests/test_cloud.py) | 181 | AST 语法通过 |
| [tests/test_knowledge.py](../tests/test_knowledge.py) | 122 | AST 语法通过 |
| [tests/test_llm.py](../tests/test_llm.py) | 120 | AST 语法通过 |
