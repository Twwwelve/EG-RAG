# TMP117 PCB：聊天到自动布局、布线与 DRC

在网页的新会话中可以输入：

> 生成 TMP117 电路板：3.3 V、400 kHz、地址 0x49，ALERT 使用 therm 低有效、30/40°C 阈值。使用默认双层板，自动布局布线，并运行原理图核验和 DRC。

Agent 调用 `build_tmp117_pcb`，先完成已有原理图生成与检查，再继续板级流程。只需要原理图时仍使用 `build_tmp117_schematic`。两种工具共用电气参数和知识库规则。

## 当前支持范围

- 单个 TMP117AIDRVR / WSON-6 DRV，加去耦、上拉和外部主机连接器的模块。
- 双层矩形板，默认 32 × 24 mm、1.6 mm 厚。可传 `board_width_mm`（28–60 mm）与 `board_height_mm`（24–60 mm）。没有安装孔、外壳或其他机械结构。
- 外部主机及上拉电源与器件供电电平相同，无其他并联上拉。电气参数范围沿用 [TMP117 需求设计](tmp117-design.md)。
- 本版使用 0.2 mm 线宽/间距、0.6 mm 过孔及 0.3 mm 钻孔、0.5 mm 铜到板边间距。这是本项目的设计假设，仍需对照具体板厂能力验收。

这不是通用元件自动布局器：布局器根据模块的连接与器件角色放置连接器、传感器、去耦和上拉，约束去耦电源焊盘到 V+ 焊盘不超过 2.5 mm，并预先连接短去耦电源线。默认布局的该距离为约 1.74 mm。布局在允许板框内按相对位置计算，ALERT 启用时自动加入第五个连接器引脚与上拉。

## 实际工具链

1. 根据已通过的 KiCad XML 网表加载真实封装，设置每个焊盘网络和符号关联，生成 `.kicad_pcb`。
2. KiCad 导出 DSN，使用 **Freerouting 2.6.0 原生离线 CLI** 布线，限制 20 轮、2 线程，明确禁止线宽缩至 0.2 mm 以下。
3. 将 SES 导回 KiCad，再读取实际板文件的焊盘网络，独立比较原理图网表。
4. 运行 `kicad-cli pcb drc --format json --severity-all --exit-code-violations --schematic-parity`，同时核查违规、未连接项和原理图一致性。
5. 使用 KiCad 导出 PCB 顶面/底面 SVG；更新校验结果、完整项目 ZIP 和 manifest。

布局、焊盘网表和全部已启用 DRC 都通过且没有未连接项、原理图一致性问题时，才把 PCB 标为通过。没有增加 DRC 豁免。默认禁用的 KiCad 检查项保留在原始报告的 `ignored_checks`，不会隐藏它们。

本机复用固定 **KiCad 10.0.8** 的自带 Python 板级绑定，不与 `.venv` / `.venv-eda` 混用。该绑定是版本相关接口；升级 KiCad 时必须重新验收。官方说明见 [KiCad PCB Python bindings](https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/)。布线交换与参数依据 [Freerouting 官方 CLI](https://github.com/freerouting/freerouting/blob/v2.6.0/docs/command_line_arguments.md)，批检查/预览依据 [KiCad 官方 CLI](https://docs.kicad.org/10.0/en/cli/cli.html)。

Freerouting 来自官方 Windows 原生 CLI ZIP，下载 SHA-256 为 `2a93b1521468a2c8f27dadd2ac891b831448968e1ab8d5d3cf390d73b7fec263`。版本、下载来源与解压后程序哈希保存在 `tools/pcb-toolchain.json`，每次执行前核对程序哈希。没有启动布线 REST 服务；遥测关闭，不调用云端布线。路由器运行状态写入项目的 `runtime/pcb-router-state`，不会打包进交付文件。

## 预览与下载

回答卡片默认展示 PCB 顶面，可切换底面和原理图，点击图像放大。这里是实际 KiCad 图层导出，不是概念渲染或 3D 装配图。网页仅加深丝印和板框颜色以适应白色背景，不改变几何与原始下载文件。

“PCB 核验”提供尺寸、层数、走线/过孔数量和去耦距离；“DRC 报告”展示真实错误、警告、未连接与原理图一致性问题。“下载 KiCad 项目”包含原理图、PCB、项目配置、项目本地库、网表、初始化配置、DSN/SES、SVG 及检查报告。解压后在 KiCad 10.0 中打开 `tmp117_m0.kicad_pro`。沿用文件基名是为兼容既有链路，电路参数已可配置。

下载项目使用相对路径的符号/封装库表，已验证移到其他目录后仍可运行 DRC；3D 模型不在本次交付范围。

## TMP117 散热焊盘

按原方案保持散热焊盘浮置且不焊接：局部封装变体保留 7 号铜焊盘，不赋信号网，去除中央锡膏窗口。原厂封装哈希和本地变体哈希记录在 `reports/pcb-footprints.json`。这仍需在实际钢网及组装中落实，不能仅凭 DRC 认定温度精度已验证。

## 检查与限制

```powershell
.\.venv-eda\Scripts\python.exe -m unittest discover -s checks -p pcb_integration_flow.py -v
.\.venv\Scripts\python.exe -m unittest discover -s checks -p tmp117_pcb_flow.py -v
.\.venv\Scripts\python.exe -m unittest discover -s checks -p design_chat_flow.py -v
```

实测覆盖 1.7 V / 地址 0x48 / ALERT 未使用 / 28×24 mm，1.8 V / 400 kHz / therm / 默认板框，5 V / 400 kHz / 地址 0x4B / data-ready / 40×28 mm，以及地址 0x4A 的 ALERT 模式。新回归默认使用临时目录，留存方式见[存储维护](maintenance.md)。历史日志及矩阵在 `runtime/pcb-validation` 和 `runtime/pcb-integration-checks.log`。删除走线后，真实 KiCad DRC 必须返回 5 并报告未连接；篡改焊盘网络必须被独立比较拒绝。

DRC 通过只说明当前连接和几何规则检查通过。EMC、热设计、测温精度、制造组装及实物功能尚未验证，也没有对任意 PCB、其他器件或复杂机械约束作能力承诺。

主要代码：`design/pcb.py` 管理规则、进程、路由和检查，`scripts/pcb_worker.py` 在 KiCad Python 中处理 PCB 对象；原 `design/workflow.py` 根据请求选择是否继续板级流程。已有聊天、知识库、项目目录、会话历史和下载接口继续复用。
