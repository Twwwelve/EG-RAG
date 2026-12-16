"""Isolated sharedspice adapter. Only the internal numeric fixtures below are accepted."""
import ctypes as c
import json
import math
from pathlib import Path
import sys

LIBRARY = Path(__file__).resolve().parents[2] / 'tools/kicad/10.0/bin/ngspice.dll'


class Vector(c.Structure):
    _fields_ = [('name', c.c_char_p), ('type', c.c_int), ('flags', c.c_short),
                ('real', c.POINTER(c.c_double)), ('complex', c.c_void_p), ('length', c.c_int)]


def fixture(family, values):
    if not all(type(n) in (float, int) and math.isfinite(n) and 0 <= n <= 1e7 for n in values):
        raise ValueError('Unsupported simulation inputs')
    if family == 'signal_chain':
        low,high,supply,tau,out,positive,negative,*passives = values
        if not 1e-7 <= tau <= .1 or len(passives)%4 or not 4 <= len(passives) <= 28:
            raise ValueError('Invalid signal chain')
        nodes = ['0','vin','out','vdd','sig1','sig2','fb']
        lines = [f'Vin vin 0 PWL(0 {low} {tau} {low} {tau*1.001} {high} {16*tau} {high})',
                 f'Vdd vdd 0 {supply}',
                 f'Eamp {nodes[out]} 0 {nodes[positive]} {nodes[negative]} 1e6']
        for offset in range(0,len(passives),4):
            cap,a,b,value = passives[offset:offset+4]
            kind,suffix = ('C','n') if cap else ('R','')
            lines.append(f'{kind}{offset+1} {nodes[a]} {nodes[b]} {value}{suffix}')
        return [*lines, f'.tran {tau/150} {16*tau}']
    if family == 'amplifier':
        low, high, rg, rf = values
        # Static endpoints of a non-inverting stage, high impedance load.
        return [f'Vin in 0 PWL(0 {low} 1u {low} 2u {high} 3u {high})',
                'Eamp out 0 in fb 1e6', f'Rg fb 0 {rg}', f'Rf out fb {rf}', '.tran 10n 3u']
    if family == 'ldo':
        voltage, load_ma, cap_uf = values
        return [f'Cout out 0 {cap_uf}u IC={voltage}', f'Istep out 0 {load_ma}m', '.tran 5n 1u uic']
    if family == 'i2c_temperature':
        voltage, resistance, capacitance_pf = values
        tau = resistance * capacitance_pf * 1e-12
        return [f'Vdd supply 0 {voltage}', f'Rpu supply out {resistance}',
                f'Cbus out 0 {capacitance_pf}p IC=0', f'.tran {tau/100:.12g} {tau*6:.12g} uic']
    raise ValueError('Unsupported model')


def run(lines):
    lib = c.CDLL(str(LIBRARY))
    # The caller supplies an empty private HOME and working directory before initialization.
    errors = []

    @c.CFUNCTYPE(c.c_int, c.c_char_p, c.c_int, c.c_void_p)
    def output(message, *_):
        if b'error' in message.lower() or b'aborted' in message.lower():
            errors.append(message)
        return 0

    @c.CFUNCTYPE(c.c_int, c.c_int, c.c_bool, c.c_bool, c.c_int, c.c_void_p)
    def stop(*_):
        errors.append(b'exit')
        return 0

    lib.ngSpice_Init.argtypes = [c.c_void_p] * 7
    lib.ngSpice_Circ.argtypes = [c.POINTER(c.c_char_p)]
    lib.ngSpice_Command.argtypes = [c.c_char_p]
    lib.ngGet_Vec_Info.restype = c.POINTER(Vector)
    lib.ngGet_Vec_Info.argtypes = [c.c_char_p]
    deck = (c.c_char_p * (len(lines)+1))(*(line.encode('ascii') for line in lines), None)
    if (lib.ngSpice_Init(output, None, stop, None, None, None, None)
            or lib.ngSpice_Circ(deck) or errors or lib.ngSpice_Command(b'run') or errors):
        raise RuntimeError('ngspice could not complete transient analysis')

    def samples(name):
        data = lib.ngGet_Vec_Info(name)
        if not data or not data.contents.real or not 2 <= data.contents.length <= 10000:
            raise RuntimeError('Invalid output vector')
        return data.contents.real[:data.contents.length]

    t, y = samples(b'time'), samples(b'out')
    if len(t) != len(y) or any(b <= a for a, b in zip(t, t[1:])):
        raise RuntimeError('Invalid sample time')
    return [t, y]


if __name__ == '__main__':
    lines = ['EG-RAG simplified fixture', *fixture(**json.load(sys.stdin)), '.end']
    print(json.dumps({'deck':lines, 'samples':run(lines)}, allow_nan=False))
