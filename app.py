"""Loopback server for the Contract Quantities Windows utility."""

import argparse
import ctypes
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from chatgpt import ChatGPT
from documents import MAX_FILE, Document, read_page, select_model, workbook_bytes
from net import AppError

ROOT = Path(__file__).resolve().parent
APP_FOLDER = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Contract Quantities"
STATIC = {"/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}


class Workspace:
    """One active document per running instance, with generation-safe background jobs."""

    def __init__(self):
        self.lock = threading.RLock()
        self.document = None
        self.identifier = ""
        self.job = None

    def set_document(self, document):
        with self.lock:
            self.document = document
            self.identifier = secrets.token_urlsafe(24) if document else ""
            self.job = None
            return {"id": self.identifier, "name": document.name, "pages": document.pages, "pdf": document.pdf}

    def get_document(self, identifier):
        if not self.document or identifier != self.identifier:
            raise AppError("This document is no longer open. Choose the file again.", 404)
        return self.document

    def get_job(self):
        with self.lock:
            return dict(self.job) if self.job else {"status": "idle"}

    @staticmethod
    def validated_pages(document, pages):
        if (not isinstance(pages, list) or not pages
                or not all(type(page) is int and 1 <= page <= document.pages for page in pages)):
            raise AppError("Select at least one valid source page.")
        return sorted(set(pages))

    def start(self, identifier, pages, open_reader):
        with self.lock:
            document = self.get_document(identifier)
            pages = self.validated_pages(document, pages)
            if self.job and self.job["status"] == "running":
                raise AppError("An extraction is already in progress.", 409)
            job = {"status": "running", "done": 0, "total": len(pages), "message": "Preparing the document…"}
            self.job = job
            threading.Thread(target=self.extract, args=(job, document, pages, open_reader), daemon=True).start()
            return self.get_job()

    def update_job(self, job, **fields):
        with self.lock:
            if self.job is not job:
                return False
            job.update(fields)
            return True

    def extract(self, job, document, pages, open_reader):
        rows = []
        try:
            read = open_reader()
            for index, number in enumerate(pages):
                if not self.update_job(job, done=index, message=f"Reading page {number}…"):
                    return
                rows.extend(read(document.image(number, 2600), number))
            self.update_job(job, status="done", done=len(pages), rows=rows, message="")
        except AppError as error:
            self.update_job(job, status="error", message=str(error), code=error.status)
        except Exception:
            self.update_job(job, status="error", message="Extraction couldn't finish. Try the file again.", code=500)

    def reset(self):
        with self.lock:
            self.document, self.identifier, self.job = None, "", None


def open_chatgpt_reader(account):
    token, client_id = account.token()
    try:
        model = select_model(token)
    except AppError as error:
        if error.status != 401:
            raise
        token, _ = account.token(force=True, expected=client_id)
        model = select_model(token)

    def read(image, number):
        token, _ = account.token(expected=client_id)
        try:
            return read_page(image, number, model, token)
        except AppError as error:
            if error.status != 401:
                raise
            token, _ = account.token(force=True, expected=client_id)
            return read_page(image, number, model, token)

    return read


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, directory, port):
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.csrf = secrets.token_urlsafe(32)
        self.chatgpt = ChatGPT(directory)
        self.work = Workspace()


class Handler(BaseHTTPRequestHandler):
    server_version = "ContractQuantities"

    def log_message(self, *args):
        pass

    def send_bytes(self, data, media_type, status=200, **headers):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def json(self, value, status=200):
        self.send_bytes(json.dumps(value).encode(), "application/json; charset=utf-8", status)

    def verify_host(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            raise AppError("Open the app from the Windows launcher.", 403)

    def verify_request(self):
        if (self.headers.get("Origin", self.server.origin) != self.server.origin
                or not hmac.compare_digest(self.headers.get("X-Local-Session", "").encode(),
                                           self.server.csrf.encode())):
            raise AppError("Refresh the app and try again.", 403)

    def read_body(self, maximum):
        try:
            count = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise AppError("The request couldn't be read.") from None
        if not 0 <= count <= maximum:
            raise AppError("This file is too large. Choose a file up to 50 MB.", 413)
        self.connection.settimeout(20)
        data = self.rfile.read(count)
        if len(data) != count:
            raise AppError("The upload was interrupted. Choose the file again.")
        return data

    def read_json(self):
        try:
            value = json.loads(self.read_body(2 * 1024 * 1024))
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
        raise AppError("The request couldn't be read. Refresh the app and try again.")

    def dispatch(self, method):
        try:
            self.verify_host()
            method()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except AppError as error:
            try:
                self.json({"error": str(error)}, error.status)
            except (BrokenPipeError, ConnectionResetError):
                pass
        except Exception:
            try:
                self.json({"error": "The app couldn't complete this action. Try again."}, 500)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_GET(self):
        self.dispatch(self.get)

    def get(self):
        url = urlsplit(self.path)
        if url.path == "/":
            template = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
            self.send_bytes(template.replace("__LOCAL_SESSION__", self.server.csrf).encode(), "text/html; charset=utf-8")
        elif url.path in STATIC:
            name, media_type = STATIC[url.path]
            self.send_bytes((ROOT / "web" / name).read_bytes(), media_type)
        elif url.path == "/auth/callback":
            params = {name: entries[0] for name, entries in parse_qs(url.query, max_num_fields=15).items()}
            try:
                self.server.chatgpt.complete(params)
            except AppError:
                pass
            # The redirect clears authorization data from the address bar.
            self.send_bytes(b"", "text/plain", 303, Location="/auth/done")
        elif url.path == "/auth/done":
            self.send_bytes((ROOT / "web" / "signed-in.html").read_bytes(), "text/html; charset=utf-8")
        elif re.fullmatch(r"/page/[\w-]+/\d+/(thumb|preview)", url.path):
            _, _, identifier, number, kind = url.path.split("/")
            with self.server.work.lock:
                document = self.server.work.get_document(identifier)
            image = document.image(int(number), 245 if kind == "thumb" else 1800)
            self.send_bytes(image, "image/jpeg")
        else:
            raise AppError("This page isn't available.", 404)

    def do_POST(self):
        self.dispatch(self.post)

    def post(self):
        self.verify_request()
        chatgpt, work = self.server.chatgpt, self.server.work
        path = urlsplit(self.path).path
        if path == "/api/document":
            name = unquote(self.headers.get("X-Filename", "Document"))
            if not re.search(r"\.(pdf|png|jpe?g)$", name, re.I):
                raise AppError("Choose a PDF, PNG or JPG file.")
            data = self.read_body(MAX_FILE)
            return self.json(work.set_document(Document(name, data)))
        payload = self.read_json()
        if path == "/api/status":
            return self.json(chatgpt.status())
        if path == "/api/login":
            url = chatgpt.begin(self.server.origin + "/auth/callback", payload.get("account"), payload.get("consent"))
            return self.json({"url": url})
        if path == "/api/disconnect":
            return self.json(chatgpt.disconnect())
        if path == "/api/extract":
            if not chatgpt.status()["enabled"]:
                raise AppError("Connect ChatGPT and enable plan usage to extract quantities.", 401)
            return self.json(work.start(payload.get("id"), payload.get("pages"), lambda: open_chatgpt_reader(chatgpt)))
        if path == "/api/progress":
            return self.json(work.get_job())
        if path == "/api/export":
            with work.lock:
                document = work.get_document(payload.get("id"))
            output = workbook_bytes(payload.get("rows"))
            filename = Path(document.name).stem + " - Actual Quantities.xlsx"
            return self.send_bytes(output, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                   Content_Disposition="attachment; filename*=UTF-8''" + quote(filename, safe=""))
        if path == "/api/reset":
            work.reset()
            return self.json({})
        if path == "/api/quit":
            self.json({})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        raise AppError("This action isn't available.", 404)


def claim_app_lock(path):
    """Use a Windows file lock so two running copies cannot refresh the same account."""
    import msvcrt

    handle = path.open("a+b")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return handle
    except OSError:
        handle.close()
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    APP_FOLDER.mkdir(parents=True, exist_ok=True)
    origin_file = APP_FOLDER / "current-session.txt"
    lock = claim_app_lock(APP_FOLDER / "app.lock")
    if not lock:
        for _ in range(20):
            if origin_file.exists():
                origin = origin_file.read_text(encoding="ascii").strip()
                if re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", origin) and not args.no_browser:
                    webbrowser.open(origin)
                return
            time.sleep(0.1)
        return
    with lock, LocalServer(APP_FOLDER, args.port) as server:
        origin_file.write_text(server.origin, encoding="ascii")
        try:
            if args.no_browser:
                print(server.origin, flush=True)
            else:
                threading.Timer(0.15, webbrowser.open, args=(server.origin,)).start()
            server.serve_forever()
        finally:
            origin_file.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        if sys.stderr is not None:
            traceback.print_exc()
        else:
            ctypes.windll.user32.MessageBoxW(None, "Contract Quantities couldn't start. Re-extract the Windows ZIP "
                                              "and try again.", "Contract Quantities", 0x10)
        sys.exit(1)
