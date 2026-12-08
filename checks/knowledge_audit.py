"""Reproduce the public-pack retrieval and constraint probes without any model."""

import json
import math
import statistics
import tempfile
import time
from pathlib import Path

from eg_rag.tools.engineering_retrieval import accept, constraints
from eg_rag.tools.knowledge import Knowledge
from eg_rag.tools.circuit_review import calculate, missing_review


PACK = Path(__file__).resolve().parents[1] / 'knowledge-pack'
QUESTIONS = (
    ('如何估算一阶低通的截止频率？', 'RC一阶低通滤波'),
    ('负载接入后分压点电压如何计算？', '无源分压与负载'),
    ('同相放大器的闭环增益怎么算？', '同相放大与反馈'),
    ('电感纹波电流的峰峰值由哪些量决定？', 'Buck降压与电感纹波'),
    ('总线电容与上拉电阻怎样限制上升时间？', 'I2C上拉与时序'),
    ('TLV7041 输出需要上拉吗？', 'TLV7031与TLV7041阈值检测'),
    ('TLV9002 可以用作传感器缓冲器吗？', 'TLV9002双运放'),
    ('TPS62160 的输入电压范围应如何核对？', 'TPS62160同步降压'),
)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / 'audit.json'
        config.write_text(json.dumps({'vault': str(PACK), 'database': 'index.sqlite3'}), encoding='utf-8')
        kb = Knowledge(config)
        print('index', kb.index())
        correct = [0, 0]
        durations = []
        for run in range(11):
            for question, source in QUESTIONS:
                start = time.perf_counter()
                hits = kb.search(question, strategy='bm25', limit=3)
                elapsed = (time.perf_counter() - start) * 1000
                stems = [Path(hit['path']).stem for hit in hits]
                if run:
                    durations.append(elapsed)
                else:
                    rank = stems.index(source) + 1 if source in stems else None
                    print(question, 'source rank', rank)
                    correct[0] += rank == 1
                    correct[1] += rank is not None
        print('Hit@1, Hit@3, questions', *correct, len(QUESTIONS))
        print('80 warm calls in ms, median, nearest-rank p95',
              round(statistics.median(durations), 2),
              round(sorted(durations)[math.ceil(.95 * len(durations)) - 1], 2))

    for part in ('LM358B', 'TMP117', '2N3904', '1N4148', 'BSS84'):
        print(part, 'query models', constraints(part, '')['models'])
    for query, row in (
        ('TMP117 WSON-6 pin', 'TMP117 SOT-23 pin'),
        ('TMP117的WSON-6封装', 'TMP117 SOT-23 pin'),
        ('TMP117 125 °C', '| TMP117 | -40 °C to 85 °C |'),
        ('TMP117 125 °C', '| TMP117 | -40 °C – 85 °C |'),
    ):
        print(query, row, 'eligible', accept({'text': row}, {'models': ['TMP117']}, constraints(query, '')))

    question = '请复算 4.7 kΩ 上拉电阻在 400 kHz、100 pF 的上升时间'
    for resistance in (4700, 3300):
        values = dict(pullup_ohm=resistance, bus_pf=100, tolerance_pct=5,
                      rise_limit_ns=300, vpull_v=3.3, vol_max_v=.4, iol_ma=3)
        review = {'calculation': calculate('i2c_pullup', values)}
        print(resistance, 'rise ns', round(review['calculation']['result']['worst_rise_ns'], 2),
              'within limits', review['calculation']['result']['within_limits'],
              'review gap', repr(missing_review(question, [review])))


if __name__ == '__main__':
    main()
