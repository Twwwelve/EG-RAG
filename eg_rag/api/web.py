"""Local browser interface for the persisted circuit knowledge Agent."""

import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .service import AgentService
from ..evaluation import RetrievalEvaluation
from ..observability import Monitor


ASSETS = Path(__file__).resolve().parents[1] / "web"


class AgentHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows SO_REUSEADDR can allow a second listener to shadow a running UI.
    allow_reuse_address = os.name != 'nt'

    def __init__(self, address, config_path):
        super().__init__(address, AgentHandler)
        self.service = AgentService(config_path)

    def server_close(self):
        super().server_close()
        service = getattr(self, 'service', None)
        if service is not None:
            service.executor.shutdown(wait=False, cancel_futures=True)
            service.reviewer.close()
            service.tasks.close()


class AgentHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send(self, body, content_type="application/json; charset=utf-8", status=200, download=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if download:
            self.send_header('Content-Disposition','attachment; filename="'+download+'"')
        if content_type=='image/svg+xml':
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; sandbox")
        self.end_headers()
        self.wfile.write(body)

    def trusted(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            raise ValueError("请通过本机地址打开界面。")
        origin = self.headers.get("Origin")
        if origin and origin not in {"http://" + host for host in hosts}:
            raise ValueError("请求来源不匹配。")

    def do_GET(self):
        try:
            self.trusted()
            route = urlsplit(self.path)
            path = unquote(route.path)
            query = parse_qs(route.query)
            service = self.server.service
            workspace_id = query.get("workspace_id", [None])[0]
            if path == "/api/bootstrap":
                self.send(service.bootstrap(workspace_id))
            elif path == '/api/tasks':
                workspace = service.workspaces.get(workspace_id)
                self.send({'tasks': service.tasks.store.summaries(workspace['id'])})
            elif path.startswith('/api/tasks/'):
                workspace = service.workspaces.get(workspace_id)
                self.send(service.tasks.store.get(path.rsplit('/',1)[1], workspace['id']))
            elif path == "/api/monitor":
                self.send({**service.monitor.dashboard(include_evaluations=False),
                           'model_comparisons':service.monitor.model_comparisons()})
            elif path.startswith('/api/monitor/runs/'):
                self.send(service.monitor.run(path.rsplit('/', 1)[1]))
            elif path == "/api/evaluation/cases":
                self.send({"cases": RetrievalEvaluation(service.knowledge()).cases()})
            elif path.startswith("/api/sessions/"):
                self.send(service.history(path.rsplit("/", 1)[1], workspace_id))
            elif path.startswith("/api/jobs/"):
                workspace = service.workspaces.get(workspace_id)
                remainder = path.removeprefix('/api/jobs/')
                job_id, _, operation = remainder.partition('/')
                if operation == 'stream':
                    service.job(job_id, workspace['id'])
                    self.stream(service.stream_job(job_id, workspace['id']))
                elif not operation:
                    self.send(service.job(job_id, workspace['id']))
                else:
                    self.send({'error': '接口不存在。'}, status=404)
            elif path == "/api/search":
                self.send(service.knowledge(workspace_id).search(query.get("q", [""])[0], limit=12))
            elif path == "/api/document":
                self.document(query.get("path", [""])[0], workspace_id)
            elif path.startswith('/api/designs/'):
                from ..design.chat import DesignArtifacts
                pieces=path.strip('/').split('/')
                store=DesignArtifacts(service.knowledge(workspace_id))
                if len(pieces)==5 and pieces[3]=='files':
                    file,mime=store.file(pieces[2],pieces[4])
                    if pieces[4]=='bundle' and query.get('inspect',[''])[0]=='1':
                        import zipfile
                        with zipfile.ZipFile(file) as archive:
                            self.send({'files':[{'path':f.filename,'bytes':f.file_size} for f in archive.infolist()[:500]],
                                       'truncated':len(archive.infolist())>500})
                        return
                    content=file.read_bytes()
                    if pieces[4]=='preview' and query.get('fit',[''])[0]=='1':
                        from ..design.workflow import preview_bytes
                        content=preview_bytes(content)
                    if pieces[4] in {'pcb_top','pcb_bottom'} and query.get('readable',[''])[0]=='1':
                        from ..design.pcb import preview_bytes
                        content=preview_bytes(content)
                    self.send(content,mime,download=file.name if query.get('download',[''])[0]=='1' else None)
                elif len(pieces)==3:
                    self.send(store.public(store.get(pieces[2])))
                else:raise ValueError('无效的设计文件地址。')
            elif path.startswith("/api/"):
                self.send({"error": "接口不存在。"}, status=404)
            else:
                name = {"/": "index.html", "/app.js": "app.js", "/monitor.js": "monitor.js", "/tasks.js": "tasks.js", "/style.css": "style.css"}.get(path)
                if not name:
                    self.send({"error": "页面不存在。"}, status=404)
                    return
                mime = {"index.html": "text/html", "app.js": "text/javascript", "monitor.js": "text/javascript", "tasks.js": "text/javascript", "style.css": "text/css"}[name]
                self.send((ASSETS / name).read_bytes(), mime + "; charset=utf-8")
        except (ValueError, OSError, sqlite3.Error, ImportError, RuntimeError) as exc:
            self.send({"error": str(exc)}, status=400)

    def stream(self, events):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        try:
            self.connection.settimeout(20)
            for event in events:
                data = ': heartbeat' if event is None else 'data: ' + json.dumps(event, ensure_ascii=False)
                self.wfile.write((data + '\n\n').encode('utf-8'))
                self.wfile.flush()
        except OSError:
            return

    def document(self, relative, workspace_id=None):
        vault = self.server.service.knowledge(workspace_id).vault
        path = (vault / relative).resolve()
        if not path.is_relative_to(vault) or path.suffix.lower() not in {".md", ".pdf"} or not path.is_file():
            raise ValueError("该原文不在当前知识库中，请使用引用中的来源链接。")
        if path.suffix.lower() == ".md":
            self.send({"path": relative, "content": path.read_text(encoding="utf-8-sig")})
        else:
            self.send(path.read_bytes(), "application/pdf")

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1048576 or "application/json" not in self.headers.get("Content-Type", ""):
                raise ValueError("需要有效的 JSON 请求。")
            # Drain a bounded body before rejection; unread data can reset HTTP/1.0
            # connections on Windows before the client receives the error response.
            self.connection.settimeout(10)
            raw = self.rfile.read(size)
            self.trusted()
            if len(raw) != size:
                raise ValueError('请求体不完整。')
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("请求内容必须是对象。")
            service = self.server.service
            route = urlsplit(self.path)
            path = route.path
            workspace_id = parse_qs(route.query).get("workspace_id", [None])[0]
            if path == "/api/messages":
                self.send(service.submit(body.get("question", ""), body.get("session_id"), workspace_id=workspace_id))
            elif path == '/api/sessions/manage':
                if body.get('confirmed') is not True:raise ValueError('请先确认会话清理操作。')
                self.send(service.clean_sessions(body.get('action'),body.get('session_id'),workspace_id))
            elif path == '/api/tasks':
                workspace = service.workspaces.get(workspace_id)
                self.send(service.tasks.create(workspace['id'], body))
            elif path.startswith('/api/tasks/'):
                workspace = service.workspaces.get(workspace_id)
                self.send(service.tasks.action(path.rsplit('/',1)[1], workspace['id'], body))
            elif path == '/api/obsidian/open':
                from ..integrations.obsidian import open_vault
                self.send(open_vault(service.knowledge(workspace_id).vault))
            elif path == '/api/monitor/feedback':
                self.send(service.monitor.feedback(body.get('run_id'), body.get('verdict'), body.get('note', '')))
            elif path == '/api/monitor/review':
                self.send(service.reviewer.submit(body.get('run_id'), service.settings.read(), manual=True))
            elif path == "/api/evaluation/cases":
                self.send(RetrievalEvaluation(service.knowledge()).save(body.get("cases")))
            elif path == "/api/evaluation/run":
                evaluator = RetrievalEvaluation(service.knowledge())
                method = evaluator.compare if body.get('compare') else evaluator.run
                self.send(method(body.get("cases", evaluator.cases()), body.get("k", 5)))
            elif path == "/api/resume":
                if not body.get("session_id"):
                    raise ValueError("请选择需要恢复的会话。")
                self.send(service.submit("", body["session_id"], resume=True, workspace_id=workspace_id))
            elif path == "/api/workspaces":
                workspace = service.workspaces.create(body.get("name"), body.get("directory", ""))
                self.send(service.bootstrap(workspace["id"]))
            elif path == "/api/workspaces/select":
                workspace = service.workspaces.select(body.get("workspace_id"))
                self.send(service.bootstrap(workspace["id"]))
            elif path == "/api/settings":
                self.send(service.settings.save(body))
            elif path == "/api/connection":
                self.send(service.connection())
            elif path == "/api/index":
                self.send(service.knowledge(workspace_id).index())
            else:
                self.send({"error": "接口不存在。"}, status=404)
        except (ValueError, OSError, sqlite3.Error, ImportError, RuntimeError) as exc:
            self.send({"error": str(exc)}, status=400)


def serve(config_path, port=8765):
    with AgentHTTPServer(("127.0.0.1", port), config_path) as server:
        print(f"EG-RAG 已启动：http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n界面服务已停止。")
