"""Small arithmetic language for calculations on user-supplied quantities.

Base dimensions are voltage, current, time and temperature. No executable
expressions, attribute lookup, imports or model-supplied unit definitions.
"""
import ast
from dataclasses import dataclass
from decimal import Decimal, DecimalException, localcontext
import re

ZERO = (0, 0, 0, 0)
BASE = {
    '1': ZERO, '%': ZERO, '倍': ZERO,
    'V': (1,0,0,0), 'A': (0,1,0,0), 's': (0,0,1,0), 'Hz': (0,0,-1,0),
    'Ω': (1,-1,0,0), 'F': (-1,1,1,0), 'H': (1,-1,1,0),
    'W': (1,1,0,0), 'J': (1,1,1,0), 'C': (0,1,1,0),
    '°C': (0,0,0,1), '°C/W': (-1,-1,0,1),
    'V/s': (1,0,-1,0), 'A/s': (0,1,-1,0),
}
SCALES = {'':0, 'p':-12, 'n':-9, 'u':-6, 'µ':-6, 'μ':-6, 'm':-3, 'k':3, 'M':6, 'G':9}
UNITS = {prefix+u: (dims, Decimal(10)**power) for u,dims in BASE.items()
         for prefix,power in SCALES.items() if not prefix or u in ('V','A','s','Hz','Ω','F','H','W','J','C')}
UNITS['%'] = ZERO, Decimal('0.01')
UNITS['℃'] = UNITS['°C']
UNITS['℃/W'] = UNITS['°C/W']
UNIT = '|'.join(map(re.escape, sorted(UNITS.keys()-{'1'}, key=len, reverse=True)))
NUMBER = r'[+\-−]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+\-]?\d+)?'
QUANTITY = re.compile(rf'(?<![\w.])({NUMBER})\s*({UNIT})(?![a-zA-Z])', re.ASCII)


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    dims: tuple

    @classmethod
    def parse(cls, number, unit):
        dims, scale = UNITS[unit]
        if len(number)>36:
            raise ValueError('输入数字过长')
        try:
            value = Decimal(number.replace('−','-'))
        except DecimalException as exc:
            raise ValueError('输入格式无效') from exc
        if not value.is_finite() or abs(value.adjusted())>60:
            raise ValueError('输入超出计算范围')
        return cls(value*scale, dims)


def compute(expression, unit, variables):
    if unit not in UNITS or len(expression)>240 or not re.fullmatch(r'[a-z0-9.+*/() \-]+',expression):
        raise ValueError('表达式或输出单位无效')
    used = set()

    def visit(node):
        if isinstance(node, ast.Name) and node.id in variables:
            used.add(node.id)
            return variables[node.id]
        if isinstance(node, ast.Name) and node.id == 'pi':
            return Quantity(Decimal('3.141592653589793238462643383'), ZERO)
        if isinstance(node, ast.Constant) and type(node.value) is int and 0 <= node.value <= 16:
            return Quantity(Decimal(node.value), ZERO)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            q = visit(node.operand)
            return Quantity(-q.value, q.dims)
        if isinstance(node, ast.BinOp):
            a,b = visit(node.left),visit(node.right)
            if isinstance(node.op, (ast.Add,ast.Sub)):
                if a.dims != b.dims:
                    raise ValueError('加减项量纲不一致')
                return Quantity(a.value+b.value if isinstance(node.op,ast.Add) else a.value-b.value,a.dims)
            if isinstance(node.op, (ast.Mult,ast.Div)):
                sign = 1 if isinstance(node.op,ast.Mult) else -1
                return Quantity(a.value*b.value if sign==1 else a.value/b.value,
                                tuple(x+sign*y for x,y in zip(a.dims,b.dims)))
        raise ValueError('只能使用有效变量和四则运算')

    try:
        with localcontext() as ctx:
            ctx.prec = 36
            ctx.Emin, ctx.Emax = -120, 120
            result = visit(ast.parse(expression,mode='eval').body)
            dims,scale = UNITS[unit]
            if result.dims != dims or not used:
                raise ValueError('输出量纲不符或没有用题设变量')
            value = result.value/scale
            if not value.is_finite() or abs(value.adjusted())>60:
                raise ValueError('结果超出范围')
    except (DecimalException,SyntaxError) as exc:
        raise ValueError('表达式无效或除数为零') from exc
    return {'expression':expression, 'inputs':sorted(used), 'value':str(value), 'unit':unit}


def display(receipt):
    value = Decimal(receipt['value'])
    unit = receipt['unit']
    digits = format(value.normalize(),'.8g')
    if 'e' not in digits.lower() or -6 <= value.adjusted() <= 8:
        digits = format(Decimal(digits),'f')
    return digits + ('' if unit=='1' else ' '+unit)
