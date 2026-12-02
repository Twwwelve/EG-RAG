# 本地 Qwen＋LoRA 服务

本机已使用现有`G:\anaconda3\envs\Deep_Learn`启动Qwen2.5-1.5B-Instruct＋V4 rank16 LoRA，NF4双重量化，CUDA/BF16。未创建环境、安装新依赖或下载模型。Agent界面继续使用原有`.venv`运行环境。

- Agent：`http://127.0.0.1:8765`
- 本地模型：`http://127.0.0.1:8767/v1`，模型名`eg-qwen-lora-v4`
- 健康与模型列表：`/health`、`/v1/models`；标准非流式`POST /v1/chat/completions`。

本机设置已在用户明确授权的本次配置读写例外下添加“本地 Qwen＋LoRA”并设为当前服务。原有DeepSeek配置保留为“原有模型”，设置中的已保存服务列表可来回选择，不删除知识库、项目或旧会话。验证没有调用DeepSeek API。切到DeepSeek后产生的后续问答或评审使用其API。

## 使用与重启

```powershell
.\scripts\start_local_qwen.ps1
.\scripts\start_agent_local.ps1
```

两项服务均以隐藏进程运行，日志保存在`runtime/local-qwen`。已启动时检查端口，不重复占用；首次模型加载需要等待`/health`可用。关机后需重新运行启动脚本，未配置系统开机任务。仅首次或需要重新登记本地配置时运行：

```powershell
.\scripts\run_local_lora.ps1 -Arguments 'scripts/register_local_qwen.py'
```

配置登记程序经现有Configuration加载与原子写入，输出仅含公开配置名，不输出或上传密钥。维护自动审批曾因AGENTS.md禁读真实配置而拒绝登记；用户明确授权本次例外后执行，不以间接方式绕过拒绝。

## 兼容与边界

服务使用标准库HTTP实现，无需FastAPI或uvicorn。仅监听loopback，校验Host/Origin，请求体最多2MB；队列最多4项、显卡串行执行。上下文上限16384 token，单次生成最多2048，超长输入明确拒绝，不静默截断。Agent对local请求超时为300秒，其他API保留原超时。返回真实token usage和finish_reason。

Qwen原生`<tool_call>`转成标准function调用；损坏结构会拒绝，不伪造成功。该适配器训练以单用户工具轨迹为主，所以服务把已完成轮次的最近8条用户/助手消息投影为明确标注的历史数据，本轮工具配对保留；持久化原始历史不变。这不是无限上下文记忆，也不能保证模型理解所有旧条件。历史数据仅发给用户选中的服务。

模型不是可靠的质量裁判。本地专用ID`eg-qwen-lora-v4`不承担自身LLM质量评审，相关记录标为未评估并注明原因；工具错误、用量、执行与引用检查继续记录。DeepSeek原自动评审配置不改。这样避免本地自评占用同一GPU阻塞聊天，也不把未评估当成准确。

## 本次实际验证：链路可用，工程回答尚不可靠

1. 真实服务健康检查与模型列表通过，界面公开状态显示当前为local及两个可选模型服务。原索引可读：65份资料、2505片段；既有会话保持存在。
2. `verify_local_qwen.py`以虚构器件夹具真实运行HTTP→LangGraph→搜索→回读→回答→会话持久化，两轮检查通过：3.3V、0x2A以及重新加载后的历史均正确。它不是实际器件资料验证。
3. `verify_local_agent.py`通过实际界面API使用现有知识库进行I2C公式与续问验证，**没有通过全部检查**：模型仍有漏回读、混淆0.8473所属公式、把电阻增大解释为上升时间缩短等问题。不能把HTTP完成或夹具通过解释成通用工程准确。

部署发现并修复：纯小数查询使用FTS短语精确匹配，避免`0.8473`拆成公共零值召回无关包装表；`read_evidence`多余参数返回可操作错误；local本轮最后工具失败时强制一次修正，仍失败则明确未核实，不能继续交付编造结论。这些保护仍不能识别所有“工具成功但物理结论错误”的情况。

失败与成功原始轨迹留在`runtime/local-qwen`，不提交用户知识库内容。当前可在界面试用与切换，但这份小模型不能作为已验证的通用电路工程替代品；开放资料、跨器件条件和多轮推理还需扩展训练与独立评测。本次没有重新训练，也没有宣称PCB/电路正确性通过。

手动复核：

```powershell
.\.venv\Scripts\python.exe scripts/verify_local_qwen.py
.\.venv\Scripts\python.exe scripts/verify_local_agent.py
```

第二条会在真实知识库中新建专用验证会话，检查不通过就以非零退出，不把失败改成成功。

代码验证：tests共30项通过；checks共146项，140项通过、6项原生EDA前置检查跳过，合计170项通过、6项跳过。DOM异步回归和编译检查通过。模型真实样例的失败不因这些代码检查通过而改变。
