import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time


ROOT = Path(__file__).resolve().parent
COURSE = "BV1YE411D7nH"
PAGE_COUNT = 86
REMOTE_BRANCH = f"refs/heads/study-progress-{COURSE}"
LOCAL_REF = f"refs/bili-study/progress-{COURSE}"
PROGRESS_FILE = "progress.json"
EDIT_ID = re.compile(r"[0-9a-f-]{36}")


class SyncError(Exception):
    pass


class MissingBranch(SyncError):
    pass


def encode_json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def valid_page(page):
    return type(page) is int and 1 <= page <= PAGE_COUNT


def valid_edit(edit):
    return (
        isinstance(edit, dict)
        and set(edit) == {"id", "page", "completed"}
        and isinstance(edit["id"], str)
        and EDIT_ID.fullmatch(edit["id"])
        and valid_page(edit["page"])
        and type(edit["completed"]) is bool
    )


def parse_progress(raw):
    state = json.loads(raw)
    if (
        not isinstance(state, dict)
        or state.get("version") != 1
        or state.get("course") != COURSE
        or not isinstance(state.get("completed"), list)
        or not all(map(valid_page, state["completed"]))
        or not isinstance(state.get("applied"), list)
        or not all(isinstance(item, str) and EDIT_ID.fullmatch(item) for item in state["applied"])
    ):
        raise ValueError("进度文件格式不正确。")
    return state


def apply_edits(completed, edits):
    pages = set(completed)
    for edit in edits:
        if edit["completed"]:
            pages.add(edit["page"])
        else:
            pages.discard(edit["page"])
    return sorted(pages)


class GitProgress:
    def __init__(self, directory):
        self.directory = directory

    def git(self, *arguments, data=None, accepted=(0,)):
        environment = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", LC_ALL="C")
        if arguments[0] == "commit-tree":
            for role in ("AUTHOR", "COMMITTER"):
                environment[f"GIT_{role}_NAME"] = "Bili Study"
                environment[f"GIT_{role}_EMAIL"] = "bili-study@users.noreply.github.com"
        try:
            result = subprocess.run(
                ["git", *arguments], cwd=self.directory, env=environment,
                input=data if data is not None else b"", capture_output=True, timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as error:
            raise SyncError("找不到 Git，请先安装 Git。") from error
        except subprocess.TimeoutExpired as error:
            raise SyncError("GitHub 连接超时，将自动重试。") from error
        if result.returncode not in accepted:
            details = (result.stdout + result.stderr).decode("utf-8", errors="replace").lower()
            if any(term in details for term in ("authentication", "permission denied", "repository not found", "terminal prompts disabled", "403", "401")):
                raise SyncError("无法访问 GitHub 仓库。请检查 Git 登录和仓库权限。")
            if "couldn't find remote ref" in details:
                raise MissingBranch("找不到本课程的进度分支。")
            if "not a git repository" in details or "does not appear to be a git repository" in details:
                raise SyncError("找不到 Git 仓库或 origin，请从 GitHub 克隆项目后运行。")
            raise SyncError("Git 同步失败。请检查网络和 origin，稍后会自动重试。")
        return result

    def fetch(self):
        try:
            self.git("fetch", "--no-tags", "--no-write-fetch-head", "origin", f"{REMOTE_BRANCH}:{LOCAL_REF}")
        except MissingBranch:
            # A new course gets its own branch on the first edit.
            return None, {"version": 1, "course": COURSE, "completed": [], "applied": []}
        parent = self.git("rev-parse", LOCAL_REF).stdout.decode("ascii").strip()
        try:
            progress = parse_progress(self.git("show", f"{parent}:{PROGRESS_FILE}").stdout)
        except (ValueError, SyncError) as error:
            raise SyncError(f"GitHub 上的进度文件无法读取，请检查 study-progress-{COURSE} 分支。") from error
        return parent, progress

    def push(self, progress, parent=None):
        blob = self.git("hash-object", "-w", "--stdin", data=encode_json(progress)).stdout.strip()
        tree_entry = b"100644 blob " + blob + b"\t" + PROGRESS_FILE.encode("ascii") + b"\n"
        tree = self.git("mktree", data=tree_entry).stdout.decode("ascii").strip()
        parents = ["-p", parent] if parent else []
        revision = self.git("commit-tree", tree, *parents, "-m", "Update study progress").stdout.decode("ascii").strip()
        result = self.git("push", "--porcelain", "origin", f"{revision}:{REMOTE_BRANCH}", accepted=(0, 1))
        if result.returncode == 0:
            return True
        if b"[rejected]" in result.stdout or b"cannot lock ref" in result.stderr:
            return False
        raise SyncError("GitHub 拒绝了进度更新。请检查网络、仓库写权限和分支规则。")

    def initialize(self):
        parent, progress = self.fetch()
        if parent is None and not self.push(progress):
            parent, _ = self.fetch()
            if parent is None:
                raise SyncError("进度分支初始化失败，请重试。")

    def sync(self, edits):
        for _ in range(3):
            parent, progress = self.fetch()
            applied = set(progress["applied"])
            outstanding = [edit for edit in edits if edit["id"] not in applied]
            if not outstanding:
                return progress["completed"]
            progress["completed"] = apply_edits(progress["completed"], outstanding)
            progress["applied"].extend(edit["id"] for edit in outstanding)
            if self.push(progress, parent):
                return progress["completed"]
        raise SyncError("另一台电脑正在更新进度，本机修改会自动重试。")


class StudyState:
    def __init__(self, directory, remote):
        self.file = directory / ".study-data" / f"state-{COURSE}.json"
        self.remote = remote
        self.condition = threading.Condition()
        self.due = None
        self.working = False
        self.error = None
        self.retry_delay = 15
        self.state = self.load()

    def load(self):
        if not self.file.exists():
            return {"completed": [], "pending": [], "lastSynced": None}
        state = json.loads(self.file.read_bytes())
        if (
            not isinstance(state, dict)
            or not isinstance(state.get("completed"), list)
            or not all(map(valid_page, state["completed"]))
            or not isinstance(state.get("pending"), list)
            or not all(map(valid_edit, state["pending"]))
            or "lastSynced" not in state
        ):
            raise ValueError("本地进度文件格式不正确。")
        return state

    def persist(self, state):
        self.file.parent.mkdir(exist_ok=True)
        temporary = self.file.with_suffix(".tmp")
        with temporary.open("wb") as output:
            output.write(encode_json(state))
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(self.file)
        self.state = state

    def snapshot(self):
        with self.condition:
            return {
                "completed": apply_edits(self.state["completed"], self.state["pending"]),
                "pending": len(self.state["pending"]),
                "lastSynced": self.state["lastSynced"],
                "syncing": self.working or (self.due is not None and self.error is None),
                "error": self.error,
            }

    def record(self, edit):
        with self.condition:
            if any(item["id"] == edit["id"] for item in self.state["pending"]):
                return self.snapshot()
            self.persist({**self.state, "pending": [*self.state["pending"], edit]})
            self.request_sync(delay=2)
            return self.snapshot()

    def request_sync(self, delay=0):
        with self.condition:
            next_run = time.monotonic() + delay
            self.due = next_run if self.due is None else min(next_run, self.due)
            self.condition.notify()
            return self.snapshot()

    def run(self):
        while True:
            with self.condition:
                while self.due is None or self.due > time.monotonic():
                    timeout = None if self.due is None else max(0, self.due - time.monotonic())
                    self.condition.wait(timeout)
                self.due = None
                self.working = True
                pending = self.state["pending"]
            try:
                completed = self.remote.sync(pending)
                sent = {edit["id"] for edit in pending}
                with self.condition:
                    self.persist({
                        "completed": completed,
                        "pending": [edit for edit in self.state["pending"] if edit["id"] not in sent],
                        "lastSynced": datetime.now(timezone.utc).isoformat(),
                    })
                    self.error = None
                    self.retry_delay = 15
            except (SyncError, OSError) as error:
                with self.condition:
                    self.error = str(error) if isinstance(error, SyncError) else "本地进度暂时无法写入，将自动重试。"
                    self.request_sync(self.retry_delay)
                    self.retry_delay = min(self.retry_delay * 2, 60)
            finally:
                with self.condition:
                    self.working = False


def make_handler(study, html, port):
    host = f"127.0.0.1:{port}"
    origin = f"http://{host}"
    api = f"/api/{COURSE}"

    class Handler(BaseHTTPRequestHandler):
        def send(self, status, body, content_type="application/json; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") != host:
                self.send_error(403)
            elif self.path in ("/", "/index.html"):
                self.send(200, html, "text/html; charset=utf-8")
            elif self.path == f"{api}/progress":
                self.send(200, encode_json(study.snapshot()))
            elif self.path == "/favicon.ico":
                self.send(204, b"")
            else:
                self.send_error(404)

        do_HEAD = do_GET

        def do_POST(self):
            if self.headers.get("Host") != host or self.headers.get("Origin") != origin:
                self.send_error(403)
                return
            if self.path == f"{api}/sync":
                self.send(200, encode_json(study.request_sync()))
                return
            if self.path != f"{api}/progress":
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 512 or self.headers.get_content_type() != "application/json":
                    raise ValueError
                edit = json.loads(self.rfile.read(size))
                if not valid_edit(edit):
                    raise ValueError
            except (ValueError, UnicodeError):
                self.send_error(400)
                return
            try:
                self.send(200, encode_json(study.record(edit)))
            except OSError:
                self.send(503, encode_json({"error": "无法保存到本机，请重试。"}))

        def log_request(self, code="-", size="-"):
            if str(code).startswith(("4", "5")):
                super().log_request(code, size)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="本地学习进度服务")
    parser.add_argument("--init-progress", action="store_true", help="在 origin 初始化进度分支")
    parser.add_argument("--port", type=int, default=8000, help="本地端口，默认 8000")
    options = parser.parse_args()
    remote = GitProgress(ROOT)
    try:
        if options.init_progress:
            remote.initialize()
            print("GitHub 进度分支已就绪。")
            return
        html = (ROOT / "index.html").read_bytes().replace(b'data-sync="off"', b'data-sync="on"', 1)
        study = StudyState(ROOT, remote)
        with ThreadingHTTPServer(("127.0.0.1", options.port), make_handler(study, html, options.port)) as server:
            threading.Thread(target=study.run, daemon=True).start()
            if study.snapshot()["pending"]:
                study.request_sync()
            print(f"打开 http://127.0.0.1:{options.port}/ 记录学习进度。", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (SyncError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
