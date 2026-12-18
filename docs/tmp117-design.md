# TMP117 需求设计与有限自动修复

聊天工具 `build_tmp117_schematic` 现根据结构化需求生成电路，不再局限于固定 3.3 V 样例。它依次读取知识库事实、检查需求、计算外围、编译连接、调用 KiCad、比较回读网表和执行 ERC。出现支持的连接/NC 错误时作局部修复并复验，最多两次。每轮文件与报告保留，不能通过修改需求、关闭规则或增加豁免获得通过。

## 使用

在聊天框输入：

> 设计 TMP117：1.8 V，400 kHz，地址 0x49，ALERT 为 therm 模式、低有效，温度下限 30°C、上限 40°C。依据知识库选择外围，生成原理图并核验。

接着可以说“供电改成 3.3 V，地址改成 0x4B，其他保持不变”。每次产生新的设计目录和结果卡片，旧结果保留。

卡片可以查看需求核验、网表核验、ERC、修复记录与初始化配置，并下载完整项目。点击预览可放大，PDF 保留完整图纸；预览仅调整 SVG 视口，不改历史 CAD、PDF 或其哈希。

## 已支持参数

| 参数 | 范围及含义 |
|---|---|
| `supply_v` | 1.7–5.5 V；工作温度上限大于 70°C 时至少 1.8 V |
| `temperature_min_c/max_c` | −55 至 150°C，默认 −40 至 85°C |
| `i2c_speed_hz` | 1000–400000 Hz，由主机设置；不生成硬件时钟 |
| `address` | 七位地址 `0x48/0x49/0x4a/0x4b`，ADD0 分别接地、电源、SDA、SCL |
| `alert_mode` | `disabled`、`alert`、`therm`、`data_ready` |
| `alert_active_low` | 默认低有效；高有效需要 POL 位配置 |
| `alert_low_c/high_c` | alert/therm 上下限；生成寄存器写入值和量化后的实际温度 |
| `bus_capacitance_pf` | 大于 0、不超过 400 pF；未提供时假设为 100 pF |
| `pullup_ohms` | 可指定，或在允许范围自动选择 E24 值；校验 ±5% 公差 |

依据是 [TI TMP117 Rev. D](https://www.ti.com/lit/ds/symlink/tmp117.pdf)，供电/时序在第 5–7、20 页，地址第 21 页，寄存器第 27、29 页，外围第 33 页。已核验机器规则位于 Obsidian 的 `器件/TMP117设计规则.md`；JSON 事实及原始手册有哈希锁定。改动机器事实需重新核验并更新 `designs/tmp117/rules.lock.json`，缺少规则或快照不一致时不生成。用户新增的普通笔记不会静默改写这些电气约束。

上拉计算使用 `Rmin=(V−0.4V)/3mA` 和 `Rmax=tr/(ln(0.7/0.3)×Cb)`，按 ±5% 公差留裕量，100 kHz 以下 tr 为 1000 ns，否则为 300 ns。若没有可行阻值则拒绝该组合，不能擅自修改用户的电压、速率或电容。ALERT 单独上拉并通过第五个连接器引脚接主机输入。

主机电平和上拉电源当前假设与器件供电相同、没有其他并联上拉。不同电平、总线缓冲器、电平转换、DSBGA 封装、其他器件或任意拓扑尚未支持。现已接入该模块的 [PCB 布局、布线和 DRC](tmp117-pcb.md)，通过 `build_tmp117_pcb` 调用。

## ALERT 软件配置

输出 `firmware-init.json` 说明七位地址、主机速率、上电等待、阈值写入及配置寄存器读改写。只处理 T/nA、POL、DR/Alert 位，保留转换/平均设置，不解锁 EEPROM。先等待上电稳定、写阈值和配置，再启用主机中断。系统没有实际烧录器件或验证中断时序；图纸通过不能代替软件配置和实物验收。

## 修复与验证

修复器处理生成图纸中的错接标签、引脚断线和缺失/漂移的 NC 标记，保留原始失败轮次，按原连接意图补回局部线段和标记。无法解释的元件属性、库绑定或 ERC 错误会停止并保留未通过状态，不假设所有 ERC 错误都能自动修好。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s checks -p tmp117_design_flow.py -v
.\.venv-eda\Scripts\python.exe -m unittest discover -s checks -p tmp117_cad_flow.py -v
.\.venv\Scripts\python.exe -m unittest discover -s checks -p design_chat_flow.py -v
```

验收包含：1.7 V/70°C、1.8 V、3.3 V、5 V，四个地址，未使用/alert/therm/data-ready 模式的真实 KiCad 样例；故意接错 SCL 并删除 ALERT NC 后，第一轮失败、一次修复后通过；篡改元件值后停止且不增加 ERC 豁免。新回归默认使用临时目录，留存方式见[存储维护](maintenance.md)。历史完整报告在 `runtime/tmp117-validation`，概览为 `matrix.json`。

设计模式仍复用原 LangGraph 会话与 SQLite 历史。工具适配位于 `design/chat.py`；需求和电气约束在 `design/tmp117.py`；EDA 检查循环在 `design/workflow.py`；有限局部修复在 `design/repair.py`；EDA 子进程由 `scripts/design_tmp117.py` 启动。原 M0 CLI 和历史下载记录保持兼容。
