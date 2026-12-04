"""KiCad bundled Python worker for routing only explicitly selected PCB nets."""

import argparse
import json
from pathlib import Path

import pcbnew as pcb


def point(position):
    return pcb.VECTOR2I(*position)


def position(pad):
    return pad.GetX(), pad.GetY()


def distance(start, end):
    return sum((a - b) ** 2 for a, b in zip(start, end))


def bend(start, end, mode):
    x, y = start
    dx, dy = end[0] - x, end[1] - y
    diagonal = min(abs(dx), abs(dy))
    vx, vy = (diagonal if dx >= 0 else -diagonal), (diagonal if dy >= 0 else -diagonal)
    return ((x + vx, y + vy), (end[0] - vx, end[1] - vy), (end[0], y), (x, end[1]))[mode]


def reroute(source, destination, plan, mode):
    board = pcb.LoadBoard(str(source))
    pads = {}
    for footprint in board.GetFootprints():
        for pad in footprint.Pads():
            key = footprint.GetReference() + '.' + pad.GetNumber()
            pads.setdefault(key, []).append(pad)
    for changed in plan['planned_moves']:
        items = pads.get(changed['pin'], [])
        if len(items) != 1 or items[0].GetNetname() != changed['from_net']:
            raise ValueError('原 PCB 上无法确定唯一的源引脚：' + changed['pin'])
        target = board.FindNet(changed['to_net'])
        if not target:
            raise ValueError('PCB 尚无目标网络：' + changed['to_net'])
        items[0].SetNet(target)

    for name, options in plan['routes'].items():
        net = board.FindNet(name)
        layer = {'F.Cu': pcb.F_Cu, 'B.Cu': pcb.B_Cu}[options['layer']]
        if not net or any(zone.GetNetname() == name for zone in board.Zones()):
            raise ValueError('局部布线需要现有且没有铺铜区的网络：' + name)
        connected = [(key, pad) for key, group in pads.items() for pad in group if pad.GetNetname() == name]
        if (not 2 <= len(connected) <= 8 or len({key for key, _ in connected}) != len(connected)
                or any(not pad.GetLayerSet().Contains(layer) for _, pad in connected)):
            raise ValueError('同层局部布线需要 2–8 个唯一且可在指定铜层连接的焊盘：' + name)
        if {key for key, net_name in plan['after_pins'].items() if net_name == name} != {key for key, _ in connected}:
            raise ValueError('PCB 焊盘与新网表端点不一致：' + name)
        tracks = [track for track in board.GetTracks() if track.GetNetname() == name]
        if any(isinstance(track, (pcb.PCB_VIA, pcb.PCB_ARC)) or track.IsLocked() or track.GetLayer() != layer for track in tracks):
            raise ValueError('所选网络含有锁定走线、过孔、圆弧或其他层：' + name)
        for track in tracks:
            board.Remove(track)
        positions = sorted({position(pad) for _, pad in connected})
        if len(positions) != len(connected):
            raise ValueError('所选网络存在重合焊盘：' + name)
        reached = [positions.pop(0)]
        while positions:
            start, end = min(((a, b) for a in reached for b in positions), key=lambda p: (distance(*p), p))
            middle = bend(start, end, mode)
            for first, last in ((start, middle), (middle, end)):
                if first == last:
                    continue
                track = pcb.PCB_TRACK(board)
                track.SetStart(point(first))
                track.SetEnd(point(last))
                track.SetLayer(layer)
                track.SetWidth(pcb.FromMM(options['width_mm']))
                track.SetNet(net)
                board.Add(track)
            positions.remove(end)
            reached.append(end)
    if not pcb.SaveBoard(str(destination), board):
        raise ValueError('KiCad 无法保存局部布线结果。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('mode', type=int, choices=range(4))
    args = parser.parse_args()
    try:
        reroute(args.source, args.destination, json.loads(args.plan.read_text(encoding='utf-8')), args.mode)
    except (OSError, ValueError) as error:
        parser.exit(2, str(error) + '\n')
