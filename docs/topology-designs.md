# Qualified topology examples

MCP6001R SOT-23-5: output, positive supply, noninverting input, inverting input, negative supply (pins 1–5). Gain = 1 + Rfeedback/Rground. Low-frequency signals, high impedance load; nominal gain only. Source: Microchip DS20001733L, package drawings and typical applications.

TLV75533PDBVR: IN, GND, EN, NC, OUT. EN follows input. Use ceramic capacitors retaining at least 1 µF under bias. Dissipation estimate excludes ground current. Source: TI TLV755P, Pin Configuration and Application Information.

TMP102AIDRLR: SCL, GND, ALERT, ADD0, V+, SDA. Address 0x48, ALERT unused. Assume an open-drain host with matching supply, VOL <=0.4 V at 3 mA, no other pull-ups. Select pull-ups allowing 5% tolerance for the rise-time and sink-current limits. Source: TI TMP102, Pin Configuration and Serial Interface. Functional, thermal and hardware performance require separate validation.

## 实测与复现

在 Windows、KiCad 10 与项目锁定的 Freerouting 上，从 Agent 注册工具直接调用，依次读取原厂 PDF、生成原理图和 PCB、核对导出网表与焊盘、执行 ERC/DRC、打包并校验下载文件。运行 `.venv/Scripts/python -m checks.topology_validation`。依赖标准 KiCad 10 封装库中的 SOT-23-5、SOT-563 和 1×03、1×04 直针座。隔离工作区保存在 artifacts/topology-validation。

| 器件 | 核验输入 | 总耗时 | 网表/焊盘 | ERC/DRC/未连接 |
|---|---|---:|---|---|
| MCP6001R | 3.3 V，0.2–1 V 输入，增益 2，反馈与接地电阻均为 10 kΩ | 10.94 s | 一致 | 0/0/0 |
| TLV75533PDBVR | 5 V 转 3.3 V，50 mA，标称输入/输出电容各 2.2 µF；负载损耗 85 mW | 13.59 s | 一致 | 0/0/0 |
| TMP102AIDRLR | 3.3 V，400 kHz，100 pF，0x48，3.3 kΩ 上拉 | 11.38 s | 一致 | 0/0/0 |

每例为一次正式工具调用，模型输入/输出均为 0 token；交互式模型选型与回复的耗时和 token 未测。TMP102 的 SOT-563 焊盘间距为 0.15 mm，此板按最小间距 0.15 mm 校验，需板厂支持。其余两类按 0.2 mm 校验。电容须按工作电压下的有效容量选型。以上只覆盖列出的拓扑和需求范围。
