"""Isolated EDA worker for evidence-grounded configurable TMP117 circuits."""
import argparse
import json
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from eg_rag.design.workflow import run_design

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--request',type=Path,required=True);parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    try:
        result=run_design(ROOT,args.request,args.out)
        print(json.dumps(result,ensure_ascii=True));sys.exit(0 if result['passed'] else 1)
    except Exception as exc:
        print(f'TMP117 design failed: {exc}',file=sys.stderr);sys.exit(2)
