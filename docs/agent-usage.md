# LangGraph 器件知识库 Agent

## 配置和启动

可视化界面使用 `.\.venv\Scripts\python.exe -m eg_rag web` 启动，浏览器访问 `http://127.0.0.1:8765`，操作方法见[可视化界面说明](web-interface.md)。下面说明命令行接口。

在项目根目录的 `config.json` 中填写 `api_key`。`api_base` 和 `model` 已提供 DeepSeek 默认值，可按实际账户修改。设置了相应环境变量时优先使用环境变量。

```json
{
  "api_base": "https://api.deepseek.com",
  "api_key": "填写你的密钥",
  "model": "deepseek-flash",
  "thinking": "enabled",
  "max_model_calls": 6,
  "conversation_database": "runtime/conversations.sqlite3"
}
```

上面展示需要关注的字段，修改时保留原配置的其他字段。新环境先创建 `.venv`，然后执行 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。本次已在项目虚拟环境安装 LangGraph 1.2.24、SQLite 检查点适配器 3.1.3 及资料读取依赖。

```powershell
.\.venv\Scripts\python.exe -m eg_rag chat --session temperature-board
```

程序显示当前会话 ID，然后直接输入需求。例如先说“使用 TMP117，主板电源 3.3 V”，再问“这个供电条件是否满足手册要求”。图的模型节点会接收到这两轮消息及之前的可见答复和工具结果。

支持 `/history`、`/resume` 和 `/exit`。关闭程序后再次运行同一命令，继续使用 `temperature-board`。不同会话 ID 各自保存消息。同一会话已有请求运行时，第二个进程会收到会话忙的提示，避免交错写入。

## 单条消息与历史

```powershell
.\.venv\Scripts\python.exe -m eg_rag ask "主板电源为 3.3 V，使用 TMP117" --session temperature-board
.\.venv\Scripts\python.exe -m eg_rag ask "它需要什么去耦电容？" --session temperature-board
.\.venv\Scripts\python.exe -m eg_rag history --session temperature-board
.\.venv\Scripts\python.exe -m eg_rag sessions
```

`ask` 返回 JSON，包括答案、当轮证据、会话 ID 和查询记录路径。省略 `--session` 会创建新的会话并在结果中给出 ID。`history` 展示用户消息、可见答复和待执行节点，`sessions` 列出当前 vault 的会话。

## 失败恢复

模型请求失败后，已完成的图节点保存到检查点。例如工具节点已经完成，下一次模型调用失败，恢复时从模型节点继续。修正配置或网络条件后执行以下命令。

```powershell
.\.venv\Scripts\python.exe -m eg_rag resume --session temperature-board
```

交互窗口内可输入 `/resume`。存在未完成步骤时，新的普通问题会提示先恢复或选用另一个会话 ID。配置中的 `max_model_calls` 控制每轮调用上限，若因轮次不足停止，可调整后恢复。恢复机制按已提交的节点边界工作，正在执行时被终止的外部请求可能在恢复时重新执行。

## 状态与资料的存储

```text
runtime/
├── knowledge.sqlite3          知识库索引
├── conversations.sqlite3      LangGraph 会话检查点及会话目录
├── conversations_locks/       操作系统级会话锁文件
└── runs/                      每次运行的查询记录
```

SQLite 使用 WAL 日志，运行时可能同时存在 `-wal` 和 `-shm` 文件。会话状态由官方 `SqliteSaver` 保存，包括消息、证据、节点进度和调用计数。会话目录只保存会话 ID、vault 和时间。数据库绑定的 vault 由会话记录核对。

图中执行顺序是 `retrieve → model → tools → model → finish`，模型直接回答时进入 finish。每轮检索新的资料，历史工具结果作为历史上下文，系统提示要求对当前技术结论重新核查。会话当前保存完整消息，模型可处理的上下文长度仍受所选服务限制。

DeepSeek 协议要求的 `reasoning_content` 随消息保存在检查点中以支持工具调用，历史展示和查询记录仅输出可见答复及工具信息。API 密钥在请求时读取，不写入会话状态。

## Python 接口

```python
from eg_rag.agent import run_query, resume_query, conversation_history
from eg_rag.tools.knowledge import Knowledge

knowledge = Knowledge("config.json")
knowledge.index()
answer = run_query(knowledge, "使用 TMP117，供电 3.3 V", session_id="temperature-board")
next_answer = run_query(knowledge, "去耦怎么接？", session_id="temperature-board")
history = conversation_history(knowledge, "temperature-board")
```

原有 `ask(knowledge, question, chat=...)` Python 接口继续作为单轮调用入口，使用相同 LangGraph 节点。`run_query` 使用 SQLite 持久化，`resume_query` 恢复待执行步骤。

## 验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m unittest discover -s checks -p '*_flow.py' -v
```

已通过原有 30 项回归、7 项会话检查和 4 项网页服务检查。跨进程验证使用本机模拟模型服务，实际运行独立 CLI 进程。已在网页验证真实 DeepSeek 联通、首轮问答、连续追问和历史引用恢复。工程答案的正确性仍需结合实际器件条件审阅。

LangGraph 的检查点方案参照[官方持久化文档](https://docs.langchain.com/oss/python/langgraph/persistence)。
