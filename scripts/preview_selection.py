"""Reopen one isolated selection run on loopback for interactive testing."""
import argparse
import errno
from functools import lru_cache
from http.client import HTTPConnection
from pathlib import Path
import re
from unittest.mock import patch
import webbrowser
from verify_engineering_facts import ROOT, api_chat, transport
from eg_rag.api.web import ASSETS, AgentHTTPServer, serve


def open_preview(config, port):
    """Bind first so a desktop shortcut never opens a still-starting service."""
    host='127.0.0.1'
    try:
        server=AgentHTTPServer((host,port),config)
    except OSError as exc:
        if exc.errno!=errno.EADDRINUSE and getattr(exc,'winerror',None)!=10048:
            raise
        # Repeated clicks may reuse EG-RAG, never open an unrelated port owner.
        conn=HTTPConnection(host,port,timeout=4)
        try:
            conn.request('GET','/')
            response=conn.getresponse()
            page=(ASSETS/'index.html').read_bytes()
            if response.status!=200 or response.read(len(page)+1)!=page:
                raise RuntimeError('端口已被其他服务占用') from exc
        finally:
            conn.close()
        webbrowser.open(f'http://{host}:{port}/')
        return
    with server:
        webbrowser.open(f'http://{host}:{server.server_port}/')
        server.serve_forever()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run')
    parser.add_argument('--port',default=8766,type=int)
    parser.add_argument('--live',action='store_true',required=True)
    parser.add_argument('--open',action='store_true',help='启动后打开浏览器，已运行时直接打开')
    args=parser.parse_args()
    if not re.fullmatch('[0-9a-f]{12}',args.run):
        parser.error('需指定隔离验证目录编号')
    root=(ROOT/'runtime/isolated-chain').resolve()
    config=(root/args.run/'fixture.json').resolve()
    if not config.is_relative_to(root) or not config.is_file():
        parser.error('缺少隔离验证配置')
    # History and project downloads must work without a configured model.
    get_transport=lru_cache(maxsize=1)(transport)

    def live(messages,config,**kwargs):
        return api_chat(messages,{**config,**get_transport(),'api_base_env':'','model_env':''},**kwargs)

    with patch('eg_rag.api.service.api_chat',live):
        if args.open:
            open_preview(config,args.port)
        else:
            serve(config,args.port)


if __name__=='__main__':
    main()
