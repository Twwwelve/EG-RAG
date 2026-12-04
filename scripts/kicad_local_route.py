"""KiCad bundled Python worker for routing only explicitly selected PCB nets."""

import argparse
import json
from pathlib import Path

import pcbnew as pcb


LAYERS = {'F.Cu': pcb.F_Cu, 'B.Cu': pcb.B_Cu}


class NoCandidate(ValueError):
    pass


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


def add_trace(board, net, start, end, layer, width_mm, mode):
    middle = bend(start, end, mode % 4)
    for first, last in ((start, middle), (middle, end)):
        if first == last:
            continue
        track = pcb.PCB_TRACK(board)
        track.SetStart(point(first))
        track.SetEnd(point(last))
        track.SetLayer(layer)
        track.SetWidth(pcb.FromMM(width_mm))
        track.SetNet(net)
        board.Add(track)


def add_via(board, net, at, options):
    via = pcb.PCB_VIA(board)
    via.SetViaType(pcb.VIATYPE_THROUGH)
    via.SetLayerPair(pcb.F_Cu, pcb.B_Cu)
    via.SetPosition(point(at))
    via.SetWidth(pcb.FromMM(options['via_diameter_mm']))
    via.SetDrill(pcb.FromMM(options['via_drill_mm']))
    via.SetNet(net)
    board.Add(via)


def route_crossing(board, net, start, end, first_layer, last_layer, options, mode):
    step = end[0] - start[0], end[1] - start[1]
    ratio = (.25, .30, .20, .35)[mode % 4]
    fractions = (ratio, 1 - ratio) if first_layer == last_layer else ((.5, .4, .6, .5)[mode % 4],)
    spots = []
    for fraction in fractions:
        mark = [round(coordinate + fraction * offset) for coordinate, offset in zip(start, step)]
        if mode >= 4:
            axis = 1 if abs(step[0]) >= abs(step[1]) else 0
            mark[axis] += pcb.FromMM(.8 if mode % 2 == 0 else -.8)
        spots.append(tuple(mark))
    points = [start, *spots, end]
    if len(set(points)) != len(points):
        raise NoCandidate('跨层路径的焊盘或过孔转接点重合。')
    active_layer = first_layer
    for index, (left, right) in enumerate(zip(points, points[1:])):
        add_trace(board, net, left, right, active_layer, options['width_mm'], mode)
        if index < len(spots):
            add_via(board, net, right, options)
            active_layer = pcb.B_Cu if active_layer == pcb.F_Cu else pcb.F_Cu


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
        layer = LAYERS[options['layer']]
        other = pcb.B_Cu if layer == pcb.F_Cu else pcb.F_Cu
        cross = 'via_diameter_mm' in options
        if cross and board.GetCopperLayerCount() != 2:
            raise ValueError('当前通孔跨层局部布线支持双层 PCB。')
        if not net or any(zone.GetNetname() == name for zone in board.Zones()):
            raise ValueError('局部布线需要现有且没有铺铜区的网络：' + name)
        connected = [(key, pad) for key, group in pads.items() for pad in group if pad.GetNetname() == name]
        if not 2 <= len(connected) <= 8 or len({key for key, _ in connected}) != len(connected):
            raise ValueError('局部布线需要 2–8 个唯一焊盘：' + name)
        pad_layers = {}
        for _, pad in connected:
            copper = pad.GetLayerSet()
            if copper.Contains(layer):
                pad_layers[position(pad)] = layer
            elif cross and copper.Contains(other):
                pad_layers[position(pad)] = other
            else:
                raise ValueError('所选焊盘无法在指定铜层连接：' + name)
        if {key for key, net_name in plan['after_pins'].items() if net_name == name} != {key for key, _ in connected}:
            raise ValueError('PCB 焊盘与新网表端点不一致：' + name)
        tracks = [track for track in board.GetTracks() if track.GetNetname() == name]
        for track in tracks:
            if (track.IsLocked() or isinstance(track, pcb.PCB_ARC)
                    or (isinstance(track, pcb.PCB_VIA) and (not cross or track.GetViaType() != pcb.VIATYPE_THROUGH))
                    or (not isinstance(track, pcb.PCB_VIA) and track.GetLayer() not in ((layer, other) if cross else (layer,)))):
                raise ValueError('所选网络含有锁定轨迹、圆弧或当前模式不支持的过孔/铜层：' + name)
        for track in tracks:
            board.Remove(track)
        positions = sorted(pad_layers)
        if len(positions) != len(connected):
            raise ValueError('所选网络存在重合焊盘：' + name)
        reached = [positions.pop(0)]
        has_crossed = False
        while positions:
            start, end = min(((a, b) for a in reached for b in positions), key=lambda p: (distance(*p), p))
            first, last = pad_layers[start], pad_layers[end]
            if cross and (not has_crossed or first != last):
                route_crossing(board, net, start, end, first, last, options, mode)
                has_crossed = True
            else:
                add_trace(board, net, start, end, first, options['width_mm'], mode)
            positions.remove(end)
            reached.append(end)
    if not pcb.SaveBoard(str(destination), board):
        raise ValueError('KiCad 无法保存局部布线结果。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('plan', type=Path)
    parser.add_argument('mode', type=int, choices=range(8))
    args = parser.parse_args()
    try:
        reroute(args.source, args.destination, json.loads(args.plan.read_text(encoding='utf-8')), args.mode)
    except NoCandidate as error:
        parser.exit(3, str(error) + '\n')
    except (OSError, ValueError) as error:
        parser.exit(2, str(error) + '\n')
