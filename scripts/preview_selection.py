"""Reopen one isolated selection run on loopback for interactive testing."""
import argparse
from pathlib import Path
import re
from unittest.mock import patch
from verify_engineering_facts import ROOT, api_chat, transport
from eg_rag.api.web import serve


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run')
    parser.add_argument('--port',default=8766,type=int)
    parser.add_argument('--live',action='store_true',required=True)
    args=parser.parse_args()
    if not re.fullmatch('[0-9a-f]{12}',args.run):
        parser.error('需指定隔离验证目录编号')
    root=(ROOT/'runtime/isolated-chain').resolve()
    config=(root/args.run/'fixture.json').resolve()
    if not config.is_relative_to(root) or not config.is_file():
        parser.error('缺少隔离验证配置')
    remote=transport()

    def live(messages,config,**kwargs):
        return api_chat(messages,{**config,**remote,'api_base_env':'','model_env':''},**kwargs)

    with patch('eg_rag.api.service.api_chat',live):
        serve(config,args.port)


if __name__=='__main__':
    main()
