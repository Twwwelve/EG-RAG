# 本地 Qwen 底座服务

在项目根目录运行以下命令启动纯底座推理。启动器使用现有 Conda 环境，读取 `runtime/qwen15b`，在 CUDA 上以 NF4 加载 Qwen2.5-1.5B-Instruct。服务启动时会拒绝含 adapter_config.json 的模型目录。

```powershell
.\scripts\start_local_qwen.ps1
```

EG Agent 设置中的“本地模型”使用地址 `http://127.0.0.1:8767/v1` 和模型名 `qwen2.5-1.5b-instruct`。可在 `/health` 确认模型 ID 和就绪状态。需要登记新服务时运行：

```powershell
.\.venv\Scripts\python.exe scripts/register_local_qwen.py
```

从旧版升级时，`scripts/register_local_qwen.py --retire-v4` 仅迁移旧适配器专用配置。如果原来选中了其他模型，继续沿用当前选择。知识库、会话和实验轨迹独立于模型配置。

线上对照沿用同一份公开资料和六道题，运行命令见[电路实测](circuit-trace-evaluation.md)。
