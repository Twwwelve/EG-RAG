"""Build the fixed TMP117 fixture and exit nonzero unless real checks pass."""
import argparse
import json
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from eg_rag.design.m0 import build

parser=argparse.ArgumentParser()
parser.add_argument('--spec',type=Path,default=ROOT/'designs/tmp117-m0/circuit.json')
parser.add_argument('--out',type=Path,default=ROOT/'artifacts/tmp117-m0')
parser.add_argument('--kicad-home',type=Path)
args=parser.parse_args()
try:
    result=build(ROOT,args.spec,args.out,args.kicad_home)
    print(json.dumps(result,ensure_ascii=True,indent=2))
    sys.exit(0 if result['passed'] else 1)
except Exception as exc:
    print(f'M0 failed: {exc}',file=sys.stderr)
    sys.exit(2)
