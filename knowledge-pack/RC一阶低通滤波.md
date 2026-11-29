# RC 一阶低通滤波器与截止频率
抑制高频噪声可以先考虑无源 RC。电阻串联，电容从输出到地。理想电压源和高阻负载下，时间常数 τ = RC，截止频率 fc = 1/(2πRC)，该频点电压增益约为直流的 0.707。R 用 Ω、C 用 F。
10 kΩ 和 10 nF 给出 100 µs 和约 1.59 kHz。接入低阻负载会改变直流增益和极点；ADC 前端还需核对采样建立时间、源阻抗与抗混叠指标。
来源：[ADI，Phase Relations in Active Filters，图 6](https://www.analog.com/en/resources/analog-dialogue/articles/phase-relations-in-active-filters.html)。
