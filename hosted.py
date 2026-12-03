"""Multi-user WSGI entry point for Contract Quantities."""

import hmac
import json
import os
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from threading import Lock
from urllib.parse import quote, unquote, urlsplit

from app import ROOT, STATIC, Workspace
from documents import Document, workbook_bytes
from estimates import Estimate, estimate_workbook_bytes, match_estimate, read_estimate
from gemini import DEFAULT_MODEL, read_page
from net import AppError

COOKIE = "contract_session"
SESSION_TTL = 30 * 60
UPLOAD_LIMIT_MB = 15
UPLOAD_LIMIT = UPLOAD_LIMIT_MB * 1024 * 1024
MAX_PROPOSALS = 12
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SECURITY_HEADERS = [
    ("Cache-Control", "no-store"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Content-Type-Options", "nosniff"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
]


@dataclass
class Visitor:
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    work: Workspace = field(default_factory=Workspace)
    touched: float = field(default_factory=time.monotonic)
    estimate: Estimate | None = None
    estimate_id: str = ""

    def get_estimate(self, identifier):
        if self.estimate is None or identifier != self.estimate_id:
            raise AppError("The estimate changed or is no longer open. Select it again.", 409)
        return self.estimate


class ProposalBatch:
    def __init__(self, documents):
        self.name = documents[0].name
        self.pdf = len(documents) > 1 or documents[0].pdf
        self.sources = []
        self.page_refs = []
        for document in documents:
            self.sources.append({"name": document.name, "start": len(self.page_refs) + 1,
                                 "pages": document.pages, "pdf": document.pdf})
            self.page_refs.extend((document, number) for number in range(1, document.pages + 1))
        self.pages = len(self.page_refs)

    def image(self, number, size):
        if not 1 <= number <= self.pages:
            raise AppError("That source page is unavailable.", 404)
        document, original_page = self.page_refs[number - 1]
        return document.image(original_page, size)


def proposal_document(name, data):
    if not re.search(r"\.(pdf|png|jpe?g)$", name, re.I):
        raise AppError("Choose a PDF, PNG or JPG proposal.")
    return Document(name, data)


def proposal_batch(environ, page_limit):
    content_type = environ.get("CONTENT_TYPE", "")
    if not content_type.lower().startswith("multipart/form-data;") or not content_type.isascii() or "\r" in content_type or "\n" in content_type:
        raise AppError("Choose one or more proposal files.")
    body = read_body(environ, UPLOAD_LIMIT + 65536)
    envelope = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type.encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    parts = list(envelope.iter_parts())
    if envelope.defects or not 1 <= len(parts) <= MAX_PROPOSALS:
        raise AppError(f"Choose between 1 and {MAX_PROPOSALS} proposal files.")
    documents, total_bytes, total_pages = [], 0, 0
    for part in parts:
        name, data = part.get_filename(), part.get_payload(decode=True)
        if not name or not data or part.get_param("name", header="content-disposition") != "file":
            raise AppError("One of the proposal files couldn't be read.")
        total_bytes += len(data)
        if total_bytes > UPLOAD_LIMIT:
            raise AppError("The combined proposal files must be 15 MB or smaller.", 413)
        document = proposal_document(name, data)
        total_pages += document.pages
        if total_pages > page_limit:
            raise AppError(f"Choose proposals with at most {page_limit} pages combined.")
        documents.append(document)
    return ProposalBatch(documents)


def json_result(payload, status=200):
    return status, "application/json; charset=utf-8", json.dumps(payload).encode(), []


def read_body(environ, limit):
    try:
        count = int(environ.get("CONTENT_LENGTH") or "0")
    except ValueError:
        raise AppError("The request couldn't be read.") from None
    if not 0 <= count <= limit:
        raise AppError("The request is too large. Choose a file up to 15 MB.", 413)
    data = environ["wsgi.input"].read(count)
    if len(data) != count:
        raise AppError("The upload was interrupted. Please try again.")
    return data


def read_json(environ):
    try:
        result = json.loads(read_body(environ, 2 * 1024 * 1024))
    except ValueError:
        raise AppError("The request couldn't be read. Please try again.") from None
    if not isinstance(result, dict):
        raise AppError("The request couldn't be read. Please try again.")
    return result


class HostedSite:
    def __init__(self, origin, api_key="", model=DEFAULT_MODEL, max_pages=30, pages_per_hour=120):
        self.origin = origin.rstrip("/")
        parts = urlsplit(self.origin)
        is_local = parts.hostname in {"127.0.0.1", "localhost"}
        if (parts.scheme != "https" and not (parts.scheme == "http" and is_local)
                or not parts.hostname or parts.path or parts.query or parts.fragment
                or parts.username or parts.password):
            raise ValueError("APP_ORIGIN must be the HTTPS address of this site, without a path.")
        if not 1 <= max_pages <= pages_per_hour:
            raise ValueError("MAX_DOCUMENT_PAGES must be positive and no greater than MAX_PAGES_PER_HOUR.")
        self.host = parts.netloc.lower()
        self.secure = parts.scheme == "https"
        self.api_key, self.model = api_key.strip(), model.strip()
        self.max_pages, self.pages_per_hour = max_pages, pages_per_hour
        self.visitors = {}
        self.reservations = deque()
        self.lock = Lock()

    def visitor(self, environ, create=False):
        cookies = SimpleCookie()
        try:
            cookies.load(environ.get("HTTP_COOKIE", ""))
        except CookieError:
            pass
        token = cookies[COOKIE].value if COOKIE in cookies else ""
        now = time.monotonic()
        with self.lock:
            expired = [key for key, visitor in self.visitors.items()
                       if now - visitor.touched > SESSION_TTL and visitor.work.get_job()["status"] != "running"]
            for key in expired:
                del self.visitors[key]
            if token in self.visitors:
                visitor = self.visitors[token]
                visitor.touched = now
                return visitor, []
            if not create:
                raise AppError("Your browser session expired. Refresh the page and upload the document again.", 401)
            if len(self.visitors) >= 16:
                raise AppError("The site has reached its active session limit. Try again later.", 503)
            token = secrets.token_urlsafe(32)
            visitor = self.visitors[token] = Visitor()
            secure = "; Secure" if self.secure else ""
            headers = [("Set-Cookie", f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict{secure}")]
            return visitor, headers

    @staticmethod
    def require_idle(work):
        if work.get_job()["status"] == "running":
            raise AppError("Wait for this document to finish before starting another one.", 409)

    def open_reader(self):
        return lambda image, number: read_page(image, number, self.model, self.api_key)

    def start(self, visitor, identifier, estimate_id=None):
        if not self.api_key:
            raise AppError("The site owner needs to configure extraction before it can run.", 503)
        work = visitor.work
        with self.lock, work.lock:
            self.require_idle(work)
            document = work.get_document(identifier)
            if estimate_id is not None:
                visitor.get_estimate(estimate_id)
            if sum(user.work.get_job()["status"] == "running" for user in self.visitors.values()) >= 3:
                raise AppError("Extraction is busy. Try again in a moment.", 429)
            now = time.monotonic()
            while self.reservations and now - self.reservations[0][0] >= 3600:
                self.reservations.popleft()
            if sum(count for _, count in self.reservations) + document.pages > self.pages_per_hour:
                raise AppError("This site reached its hourly extraction limit. Try again later.", 429)
            job = work.start(identifier, list(range(1, document.pages + 1)), self.open_reader)
            if estimate_id is not None:
                work.job["estimate_id"] = estimate_id
            self.reservations.append((now, document.pages))
            return job

    def __call__(self, environ, start_response):
        try:
            health_check = environ.get("REQUEST_METHOD") == "GET" and environ.get("PATH_INFO") == "/health"
            if not health_check and environ.get("HTTP_HOST", "").lower() != self.host:
                raise AppError("Open this app at its configured web address.", 403)
            status, media_type, data, headers = self.route(environ)
        except AppError as error:
            status, media_type, data, headers = json_result({"error": str(error)}, error.status)
        start_response(f"{status} {HTTPStatus(status).phrase}",
                       [("Content-Type", media_type), ("Content-Length", str(len(data))),
                        *SECURITY_HEADERS, *headers])
        return [data]

    def route(self, environ):
        path = environ["PATH_INFO"]
        method = environ["REQUEST_METHOD"]
        if method == "GET" and path == "/health":
            return json_result({"status": "ok"})
        if method == "GET" and path in STATIC:
            name, media_type = STATIC[path]
            return 200, media_type, (ROOT / "web" / name).read_bytes(), []
        if method == "GET" and path == "/":
            visitor, headers = self.visitor(environ, create=True)
            markup = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
            markup = markup.replace("__LOCAL_SESSION__", visitor.csrf).replace('data-app-mode="local"', 'data-app-mode="hosted"')
            return 200, "text/html; charset=utf-8", markup.encode(), headers
        if method == "GET" and re.fullmatch(r"/page/[\w-]+/\d+/preview", path):
            visitor, _ = self.visitor(environ)
            _, _, identifier, number, _ = path.split("/")
            with visitor.work.lock:
                document = visitor.work.get_document(identifier)
            return 200, "image/jpeg", document.image(int(number), 1800), []
        if method == "POST" and path.startswith("/api/"):
            visitor, _ = self.visitor(environ)
            if (environ.get("HTTP_ORIGIN", self.origin) != self.origin
                    or not hmac.compare_digest(environ.get("HTTP_X_LOCAL_SESSION", "").encode(), visitor.csrf.encode())):
                raise AppError("Refresh the app and try again.", 403)
            return self.post(environ, path, visitor)
        raise AppError("This page isn't available.", 404)

    def post(self, environ, path, visitor):
        work = visitor.work
        if path == "/api/document":
            name = unquote(environ.get("HTTP_X_FILENAME", ""))
            document = proposal_document(name, read_body(environ, UPLOAD_LIMIT))
            if document.pages > self.max_pages:
                raise AppError(f"Choose a PDF with at most {self.max_pages} pages.")
            with work.lock:
                self.require_idle(work)
                return json_result(work.set_document(document))
        if path == "/api/proposals":
            document = proposal_batch(environ, self.max_pages)
            with work.lock:
                self.require_idle(work)
                result = work.set_document(document)
                return json_result(dict(result, files=document.sources))
        if path == "/api/estimate":
            name = unquote(environ.get("HTTP_X_FILENAME", ""))
            estimate = read_estimate(name, read_body(environ, UPLOAD_LIMIT))
            with work.lock:
                self.require_idle(work)
                visitor.estimate, visitor.estimate_id = estimate, secrets.token_urlsafe(24)
                work.job = None
                return json_result({"id": visitor.estimate_id, "name": estimate.name, "items": estimate.items()})
        payload = read_json(environ)
        if path == "/api/status":
            return json_result({"enabled": bool(self.api_key), "max_pages": self.max_pages,
                                "max_upload_mb": UPLOAD_LIMIT_MB, "max_proposals": MAX_PROPOSALS})
        if path == "/api/extract":
            return json_result(self.start(visitor, payload.get("id"), payload.get("estimate_id")))
        if path == "/api/progress":
            with work.lock:
                work.get_document(payload.get("id"))
                job = work.get_job()
                if job["status"] == "done" and job.get("estimate_id"):
                    estimate = visitor.get_estimate(job["estimate_id"])
                else:
                    return json_result(job)
            return json_result(dict(job, rows=match_estimate(job["rows"], estimate)))
        if path == "/api/export":
            with work.lock:
                document = work.get_document(payload.get("id"))
                estimate = visitor.get_estimate(payload["estimate_id"]) if "estimate_id" in payload else None
            if estimate is not None:
                output = estimate_workbook_bytes(estimate, payload.get("rows"), payload.get("measure"))
                filename = f"{Path(estimate.name).stem} - Measure {payload['measure']}.xlsx"
            else:
                output = workbook_bytes(payload.get("rows"))
                filename = Path(document.name).stem + " - Actual Quantities.xlsx"
            return 200, XLSX, output, [("Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename, safe=""))]
        if path == "/api/reset":
            with work.lock:
                self.require_idle(work)
                work.reset()
                visitor.estimate, visitor.estimate_id = None, ""
            return json_result({})
        raise AppError("This action isn't available.", 404)


origin = os.getenv("APP_ORIGIN") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:8000"
application = HostedSite(
    origin, api_key=os.getenv("GEMINI_API_KEY", ""), model=os.getenv("GEMINI_MODEL", DEFAULT_MODEL),
    max_pages=int(os.getenv("MAX_DOCUMENT_PAGES", "30")),
    pages_per_hour=int(os.getenv("MAX_PAGES_PER_HOUR", "120")),
)


if __name__ == "__main__":
    from wsgiref.simple_server import make_server

    address = urlsplit(origin)
    if address.hostname not in {"localhost", "127.0.0.1"} or address.scheme != "http":
        raise SystemExit("Use a production WSGI server for hosting. This entry point is for local preview.")
    with make_server("127.0.0.1", address.port or 80, application) as server:
        print(f"Open {origin}", flush=True)
        server.serve_forever()
