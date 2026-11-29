import argparse
import json
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

from .chat import chat_console
from ..agent import conversation_history, resume_query, run_query
from ..knowledge import Knowledge
from ..memory.conversations import Conversations
from ..configuration import Configuration
from ..workspaces import Workspaces


def main():
    # Windows shells may otherwise use GBK and fail on datasheet symbols such as µ.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Obsidian 器件知识库检索与 API 问答")
    parser.add_argument("--config", default=str(Path(__file__).resolve().parents[2] / "config.json"))
    parser.add_argument("--workspace", help="项目 ID，共享知识库并使用项目绑定的操作文件夹")
    commands = parser.add_subparsers(dest="command", required=True)
    web = commands.add_parser("web", help="启动可视化聊天界面")
    web.add_argument("--port", type=int, default=8765)
    commands.add_parser("index", help="增量同步 Markdown 和 PDF 索引")
    commands.add_parser("install-circuit-notes", help="将公共电路笔记安装到 Obsidian 并建立索引")
    search = commands.add_parser("search", help="本地检索，返回 JSON")
    search.add_argument("query")
    search.add_argument("--part", default="", help="精确型号词过滤，例如 TMP117")
    search.add_argument("--limit", type=int, default=5)
    read = commands.add_parser("read", help="按证据 ID 读取内容")
    read.add_argument("chunk_id")
    query = commands.add_parser("ask", help="通过模型 API 和本地工具回答问题")
    query.add_argument("question")
    query.add_argument("--session", help="继续指定会话，省略时创建新会话")
    chat = commands.add_parser("chat", help="交互式多轮对话，自动保存会话")
    chat.add_argument("--session", help="继续已有会话，省略时创建新会话")
    history = commands.add_parser("history", help="查看已保存的会话内容和待恢复步骤")
    history.add_argument("--session", required=True)
    resume = commands.add_parser("resume", help="从检查点恢复失败或中断的查询")
    resume.add_argument("--session", required=True)
    commands.add_parser("sessions", help="列出当前知识库的会话")
    fetch = commands.add_parser('fetch', help='读取云端网页或 PDF，自动提取与索引')
    fetch.add_argument('url')
    fetch.add_argument('--query', default='')
    fetch.add_argument('--page', type=int)
    fetch.add_argument('--limit', type=int, default=5)
    fetch.add_argument('--refresh', action='store_true')
    sync = commands.add_parser('sync-sources', help='批量读取电子电路云端资料清单')
    sync.add_argument('--manifest', help='JSON 清单路径，默认配置文件旁的 cloud-sources.json')
    sync.add_argument('--refresh', action='store_true')
    sync.add_argument('--limit', type=int)
    commands.add_parser('sources', help='列出已提取和索引的云端资料')
    args = parser.parse_args()
    if args.command in {"ask", "chat"} and not args.session:
        args.session = uuid4().hex
    try:
        if args.command == "web":
            from .web import serve
            serve(args.config, args.port)
            return 0
        overrides = None
        if args.workspace:
            workspace = Workspaces(Configuration(args.config)).get(args.workspace)
            overrides = Workspaces(Configuration(args.config)).overrides(workspace)
        knowledge = Knowledge(args.config, overrides=overrides)
        if args.command == 'install-circuit-notes':
            print(json.dumps(knowledge.install_circuit_notes(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "chat":
            return chat_console(knowledge, args.session)
        if args.command == "history":
            result = conversation_history(knowledge, args.session)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "sessions":
            print(json.dumps(Conversations(knowledge).list(), ensure_ascii=False, indent=2))
            return 0
        # Synchronize first so edited or deleted notes cannot remain current evidence.
        status = knowledge.index() if args.command not in {"ask", "resume"} else None
        if args.command == "index":
            result = status
        elif args.command == "search":
            result = knowledge.search(args.query, args.limit, args.part)
        elif args.command == "read":
            result = knowledge.read(args.chunk_id)
        elif args.command == 'fetch':
            result = knowledge.read_url(args.url, query=args.query, page=args.page, limit=args.limit, refresh=args.refresh)
        elif args.command == 'sync-sources':
            result = knowledge.sync_sources(args.manifest, refresh=args.refresh, limit=args.limit)
        elif args.command == 'sources':
            result = knowledge.list_sources()
        elif args.command == "resume":
            result = resume_query(knowledge, args.session)
        else:
            result = run_query(knowledge, args.question, session_id=args.session)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == 'sync-sources' and result['failed']:
            return 1
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        if getattr(args, "session", None):
            print(f"会话 ID：{args.session}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
