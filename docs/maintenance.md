# 维护与 GitHub 同步

2026-12-01 的源码范围、故障清单和验证结果见 [项目审查与修复](project-audit.md)。

[板外接口电气核验](electrical-interfaces.md) 记录了七组隔离工程、持久化与真实模型检索的复验方法和边界。

[P0 工程事实核验](engineering-fact-verification.md) 记录了手册引脚列、回读网表、计算与仿真的核验范围，以及三种真实电路的隔离实测和故障回放。

2026-12-20 的 [PDF 检索、会话恢复和 PCB 工程下载复测](agent-chain-check.md)记录了 DeepSeek 与本地真实检索模型的隔离验收、工程内部检索的统计口径、引脚与仿真结果核验，以及早期 DLL 问题的离线回归命令。

## 源码分层与迁移

仓库根目录保留默认安装入口 `requirements.txt` 和公开配置模板 `config.example.json`。可选依赖按用途放在 `requirements/`。固定题集在 `checks/cases/`，原厂资料的内置清单在 `knowledge-pack/cloud-sources.json`。已有的配置旁自定义清单仍用于批量导入，命令也可通过 `--manifest` 显式指定。

从输入沿调用链定位代码。命令行和 HTTP 在 `eg_rag/api/`，对话图、任务循环及答复验收在 `eg_rag/agent/`。工具注册与检索入口在 `eg_rag/tools/`，KiCad 工程操作在 `eg_rag/design/`。配置由 `eg_rag/config/settings.py` 读取，工作区绑定和会话、任务数据由 `eg_rag/memory/` 管理。运行指标和评测在 `eg_rag/monitoring/`。

原先的 `eg_rag.agent` 和 `eg_rag.tools` Python 接口由同名包继续导出。`eg_rag.knowledge` 和 `eg_rag.task_agent` 转发到分层后的实现，供已有脚本导入。新代码使用对应的实现模块。默认配置仍从仓库根目录解析，相对数据路径仍以所用配置的目录为基准。旧对话沿用已有 SQLite 检查点和节点名，可以使用原有 `history` 和 `resume` 命令。

## 存储分类和验证工程保留

在项目根目录执行 `.\.venv\Scripts\python.exe -B -X utf8 scripts/storage_report.py`。加 `--days 90 --json` 可按 90 天阈值生成结构化统计。默认 30 天，统计文件逻辑大小和最后修改时间，不代表实际占用簇数或上次使用时间。脚本只读取元数据，跳过链接，报告读取错误，不输出私人文件名，不移动或删除文件。

检索权重、运行环境、工具链、项目和运行状态按保留处理。旧下载、历史离线评测和工程验证目录只列为归档评估对象，未修改时间长不代表可以删除。

M0 故障注入、TMP117 参数矩阵和 PCB 集成回归默认只在新建的临时目录写入，正常结束后释放本次测试目录。用户在聊天或任务中生成的工程保持原有保存方式。如需排查并留存新回归文件，在运行回归的 PowerShell 窗口设置 `$env:EG_KEEP_EDA_CHECKS='1'`。此时各套测试在原有 `runtime` 验证目录下按批次新建子目录，矩阵报告随批次保存。恢复默认可设置 `$env:EG_KEEP_EDA_CHECKS='0'`。不会清理历史批次。

## 缓存清理

先关闭正在运行的检查，再在项目根目录运行：

```powershell
# 默认只列出目标
.\scripts\clean-cache.ps1
# 确认列表后清理
.\scripts\clean-cache.ps1 -Apply
```

脚本只遍历源码、测试、流程检查与脚本目录，处理 `__pycache__`、`.pyc` 及根目录检查器缓存。保留虚拟环境、工具链、索引、云端资料缓存、会话检查点、设计输入与生成工程。`runtime/` 同时承担缓存和持久化存储，不能整体视为垃圾删除。

备份时保留本机配置、vault、runtime、workspaces 与 artifacts；它们可能包含私有数据，使用私有备份位置。

## GitHub 同步

项目同步目标为 [Twwwelve/EG-RAG](https://github.com/Twwwelve/EG-RAG)，默认分支为 `main`。使用 `git push origin main` 同步；如果远端已有新提交，先获取并比较，保留远端历史。

每次后续更新：

1. 更新代码及对应文档，运行相关离线检查。
2. 明确列出要提交的源码文件，不使用无差别暂存。
3. 检查暂存差异，不包含 config.json、环境文件、运行记录、用户工程或密钥。
4. 提交后推送到已绑定的 GitHub 分支，核实远端提交；失败时说明尚未同步。

`.gitignore` 已排除本机配置、虚拟环境、工具二进制、缓存与运行数据。忽略规则不能移除远端或历史中已存在的秘密；若以后发现此类情况，应另行处理历史并轮换相应凭据。

项目约定见根目录 AGENTS.md。该约定用于指导后续维护，不是后台自动同步服务。

