"""Private loopback review server. No repository files are served as executable assets."""
from __future__ import annotations

import json
import tempfile
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from .comparison import digest
from . import candidates
from .session import Session
from .settings import resolve

STATIC = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


class Workspace:
    def __init__(self, args, cache):
        settings = resolve(args.loaded, getattr(args, "skills_dir", None), config=args.config, profile=args.profile,
                           repo=args.repo, state_dir=args.state_dir, comments=args.comments, advisories=args.advisories)
        self.profiles = settings.profiles
        self.initial = settings.initial
        self.root = settings.state
        self.comments = settings.comments
        self.advisories = settings.advisories
        self.cache = cache
        self.sessions = {}
        self.load(self.initial)

    def load(self, name):
        if name not in self.profiles:
            raise ValueError("Unknown profile")
        target = next(s for s in self.profiles[name] if s.target)
        original = next(s for s in self.profiles[self.initial] if s.target)
        session = Session(name, self.profiles[name], self.root / digest(name)[:16], self.cache,
                          self.comments if target == original else None,
                          self.advisories if target == original else None, previous=self.sessions.get(name))
        self.sessions[name] = session
        return session

    def request(self, route, query, data):
        name = query.get("profile", self.initial)
        if (route == "/snapshot" and data is None) or (route == "/reload" and data is not None):
            if route == "/snapshot" and name in self.sessions:
                session = self.sessions[name]
                session.refresh_warnings()
            else:
                session = self.load(name)
            return dict(profiles=list(self.profiles), candidates=candidates.Report(session).queue(), **session.snapshot())
        session = self.sessions.get(name)
        if not session:
            raise ValueError("Load the profile first")
        if route == "/candidate" and data is None:
            return candidates.Report(session).one(query.get("id"))
        if route == "/details" and data is None:
            return session.details(query)
        if route == "/change" and data is not None:
            result = session.change(data)
            if data.get("action") != "review":
                result["candidates"] = candidates.Report(session).queue()
            return result
        raise ValueError("Unknown request")


class Handler(BaseHTTPRequestHandler):
    timeout = 2

    def send(self, content, mime="application/json", status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host or self.headers.get("Origin", "http://" + host) != "http://" + host:
            self.send_error(403)
            return
        path = urlsplit(self.path)
        if path.path in STATIC and self.command == "GET":
            file, mime = STATIC[path.path]
            self.send(Path(__file__).with_name(file).read_bytes(), mime)
            return
        try:
            data = None
            if self.command == "POST":
                size = int(self.headers.get("Content-Length", "0"))
                if self.headers.get("Content-Type") != "application/json" or not 0 < size <= 1024 * 1024:
                    raise ValueError("Expected up to 1 MiB of JSON")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("Expected a JSON object")
            response = self.server.workspace.request(path.path, dict(parse_qsl(path.query)), data)
            self.send(json.dumps(response, ensure_ascii=False).encode())
        except (ValueError, OSError, TypeError, KeyError) as exc:
            self.send(json.dumps({"error": str(exc)}).encode(), status=400)

    do_POST = do_GET

    def log_message(self, *args):
        pass


def serve(args):
    if args.json and args.candidates is None:
        raise ValueError("--json requires --candidates")
    with tempfile.TemporaryDirectory(prefix="skill-review-") as cache:
        workspace = Workspace(args, Path(cache))
        session = workspace.sessions[workspace.initial]
        if args.candidates is not None or args.adopt is not None or args.withdraw is not None:
            return candidates.command(session, args)
        counts = [(len(session.files), "file", "files"), (len(session.discussions()), "discussion", "discussions"),
                  (len(session.findings), "advisory", "advisories")]
        print(f"{session.name}: " + ", ".join(f"{n} {single if n == 1 else plural}" for n, single, plural in counts))
        print(f"Local discussion file: {session.comment_file}")
        for source in session.sources:
            print(f"  {source['name']} · {source['ref']} · {(source['revision'] or 'local')[:10]}")
        if args.summary:
            for finding in session.findings:
                if finding.get("review_id"):
                    print(f"warning: {finding['path']}:{finding['line']}: {finding['message']}")
            return 0
        # The shared child runner manages process signals on the main thread.
        with HTTPServer(("127.0.0.1", args.port), Handler) as http:
            http.workspace = workspace
            url = f"http://127.0.0.1:{http.server_port}/"
            print(url, flush=True)
            if args.open:
                webbrowser.open(url)
            try:
                http.serve_forever()
            except KeyboardInterrupt:
                pass
    return 0
