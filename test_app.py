import hashlib
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from openpyxl import load_workbook
from PIL import Image

from app import Handler, LocalServer
from chatgpt import ChatGPT, ISSUER, PERMISSION, b64url, verified_identity, windows_protect
from documents import HEADERS, Document, completed_rows, read_page, workbook_bytes
from net import AppError


def proposal_image(image_type="PNG"):
    with io.BytesIO() as buffer:
        image = Image.new("RGB", (640, 880), "white")
        image.save(buffer, image_type)
        return buffer.getvalue()


def row(item_name="Wall painting", contract_qty=1, actual_qty=4, review_issue="", note=""):
    return {"item_name": item_name, "contract_qty": contract_qty, "actual_qty": actual_qty,
            "note": note, "review_issue": review_issue, "page": 3}


class DocumentTests(unittest.TestCase):
    def test_photo_and_pdf_render(self):
        photo = Document("Site photo.png", proposal_image())
        self.assertEqual(photo.pages, 1)
        self.assertEqual(Image.open(io.BytesIO(photo.image(1, 245))).height, 245)
        pdf = Document("Proposal.pdf", proposal_image("PDF"))
        self.assertEqual(pdf.pages, 1)
        self.assertEqual(Image.open(io.BytesIO(pdf.image(1, 1800))).height, 1800)
        with self.assertRaisesRegex(AppError, "source page"):
            pdf.image(2, 245)

    def test_real_marked_pdf_renders_only_requested_pages(self):
        sample = os.environ.get("CONTRACT_QUANTITIES_SAMPLE")
        if not sample:
            self.skipTest("No local marked proposal path supplied.")
        proposal = Document("Approved Proposal.pdf", Path(sample).read_bytes())
        self.assertGreaterEqual(proposal.pages, 4)
        pages = [proposal.image(number, 2600) for number in (3, 4)]
        self.assertEqual(len(set(pages)), 2)
        self.assertTrue(all(Image.open(io.BytesIO(image)).height >= 2400 for image in pages))
        for image in pages:
            thumbnail = Image.open(io.BytesIO(image))
            thumbnail.thumbnail((650, 650))
            blue = sum(b > 130 and b > r + 45 and b > g + 22 for r, g, b in thumbnail.convert("RGB").getdata())
            self.assertGreater(blue, 50, "The rendered source should include blue handwritten ink")
        self.assertEqual(proposal.image.cache_info().misses, 2)

    def test_workbook_numeric_cells_and_preserved_rows(self):
        updated = [row("Wall painting", 1, 4), row("Wall painting", 3.25, 0), row("=2+2", 2, 2)]
        book = load_workbook(io.BytesIO(workbook_bytes(updated)))
        self.assertEqual(book.sheetnames, ["Actual Quantities"])
        values = list(book.active.values)
        self.assertEqual(values, [HEADERS, ("Wall painting", 1, 4, None), ("Wall painting", 3.25, 0, None),
                                  ("=2+2", 2, 2, None)])
        self.assertEqual(book.active["A4"].data_type, "s")
        self.assertEqual(book.active["C3"].data_type, "n")

    def test_no_notes_and_uncertain_notes(self):
        def response(rows):
            return {"output": [{"type": "message", "content": [
                {"type": "output_text", "text": json.dumps({"rows": rows})}]}]}
        self.assertEqual(completed_rows(response([]), 1), [])
        [candidate] = completed_rows(response([row(actual_qty=None)]), 3)
        self.assertTrue(candidate["review_issue"])
        with self.assertRaises(AppError):
            workbook_bytes([candidate])
        candidate.update(actual_qty=4, review_issue="")
        self.assertEqual(load_workbook(io.BytesIO(workbook_bytes([candidate]))).active["C2"].value, 4)

    def test_text_only_mixed_and_uncertain_annotations(self):
        source_rows = [row(actual_qty=None, note="Verify on site"), row(actual_qty=0, note="Deleted"),
                       row(actual_qty=3, note="=2+2"), row(actual_qty=None, note="Verify", review_issue="Unclear quantity")]
        response = {"output": [{"type": "message", "content": [
                    {"type": "output_text", "text": json.dumps({"rows": source_rows})}]}]}
        note_only, zero, mixed, flagged = completed_rows(response, 3)
        self.assertFalse(note_only["review_issue"])
        self.assertEqual(flagged["review_issue"], "Unclear quantity")
        sheet = load_workbook(io.BytesIO(workbook_bytes([note_only, zero, mixed]))).active
        self.assertEqual(tuple(sheet.values), (HEADERS, ("Wall painting", 1, None, "Verify on site"),
                         ("Wall painting", 1, 0, "Deleted"), ("Wall painting", 1, 3, "=2+2")))
        self.assertEqual(sheet["D4"].data_type, "s")
        with self.assertRaises(AppError):
            workbook_bytes([flagged])
        with self.assertRaises(AppError):
            workbook_bytes([row(actual_qty=None)])

    def test_streamed_model_response_and_request_flags(self):
        response = {"type": "response.completed", "response": {"output": [
            {"type": "message", "content": [{"type": "output_text",
             "text": json.dumps({"rows": [row()]})}]}]}}
        stream = io.BytesIO(b"event: response.completed\n" + b"data: " + json.dumps(response).encode() + b"\n\n")
        with patch("documents.request", return_value=stream) as remote:
            self.assertEqual(read_page(b"sample JPEG", 3, "gpt-6.2-sol", "test-only-token"), [row()])
        payload = remote.call_args.kwargs["data"]
        self.assertTrue(payload["stream"])
        self.assertFalse(payload["store"])
        self.assertEqual(payload["input"][0]["content"][1]["image_url"], "data:image/jpeg;base64,c2FtcGxlIEpQRUc=")


class LoginTests(unittest.TestCase):
    def test_oauth_start_state_and_denied_callback(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = ChatGPT(Path(directory))
            url = auth.begin("http://127.0.0.1:1455/auth/callback")
            params = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            self.assertEqual(urlsplit(url).netloc, "auth.openai.com")
            self.assertEqual(params["client_id"], "dynamic_agent_client")
            self.assertIn(PERMISSION, params["scope"].split())
            self.assertEqual(params["code_challenge"], b64url(hashlib.sha256(auth.pending["verifier"].encode()).digest()))
            with self.assertRaisesRegex(AppError, "expired"):
                auth.complete({"error": "access_denied", "state": "not the original state"})
            with self.assertRaisesRegex(AppError, "declined"):
                auth.complete({"error": "access_denied", "state": params["state"]})
            self.assertFalse(auth.status()["enabled"])
            self.assertEqual(ChatGPT(Path(directory)).store["host"], auth.store["host"])
            self.assertNotEqual(windows_protect(b"private token", True), b"private token")

    def test_signed_identity_issuer_audience_and_nonce(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = key.public_key().public_numbers()
        header = b64url(json.dumps({"alg": "RS256", "kid": "test"}).encode())
        claims = b64url(json.dumps({"iss": ISSUER, "sub": "verified", "nonce": "abc",
                                    "aud": "oaiapp_test", "exp": time.time() + 60}).encode())
        signature = b64url(key.sign(f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()))
        jwks = {"keys": [{"kid": "test", "kty": "RSA", "n": b64url(public.n.to_bytes(256, "big")),
                          "e": b64url(public.e.to_bytes(3, "big"))}]}
        with patch("chatgpt.discovery_endpoint", return_value=ISSUER + "/jwks"), patch("chatgpt.get_json", return_value=jwks):
            self.assertEqual(verified_identity(f"{header}.{claims}.{signature}", "oaiapp_test", "abc")["sub"], "verified")
            with self.assertRaises(AppError):
                verified_identity(f"{header}.{claims}.{signature}", "oaiapp_test", "different")
            with self.assertRaises(AppError):
                verified_identity(f"{header}.{claims}.{signature}", "different", "abc")

    def test_revoked_refresh_clears_session_and_preserves_registration(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = ChatGPT(Path(directory))
            record = {"client_id": "test-client", "email": "test@example.invalid", "subject": "account",
                      "access_token": "test-access", "refresh_token": "test-refresh", "expires_at": 0,
                      "scopes": [PERMISSION]}
            auth.store["active"] = "test-client"
            auth.store["accounts"]["test-client"] = record
            with patch("chatgpt.get_json", side_effect=AppError("Expired", 400, "invalid_grant")):
                with self.assertRaisesRegex(AppError, "expired"):
                    auth.token()
            saved = ChatGPT(Path(directory)).status()
            self.assertFalse(saved["connected"])
            self.assertEqual(saved["reconnect"], "test-client")


class MemoryConnection:
    def __init__(self, request):
        self.input = io.BytesIO(request)
        self.output = bytearray()

    def makefile(self, *args):
        return self.input

    def sendall(self, data):
        self.output.extend(data)

    def settimeout(self, seconds):
        pass


class WorkflowTests(unittest.TestCase):
    def test_browser_routes_and_reviewed_excel(self):
        with tempfile.TemporaryDirectory() as directory, LocalServer(Path(directory), 0) as server:
            self.exercise(server)

    def exercise(self, server):
        def send(method, path, payload=b"", **extra):
            headers = {"Host": f"127.0.0.1:{server.server_port}", "Content-Length": str(len(payload)), **extra}
            header_text = "\r\n".join(f"{name}: {value}" for name, value in headers.items())
            wire = MemoryConnection(f"{method} {path} HTTP/1.0\r\n{header_text}\r\n\r\n".encode() + payload)
            Handler(wire, ("127.0.0.1", 1234), server)
            headers, _, raw = bytes(wire.output).partition(b"\r\n\r\n")
            status = int(headers.split(b" ", 2)[1])
            return status, headers, json.loads(raw) if b"Content-Type: application/json" in headers else raw

        def post(path, data=None, photo=None, status=200):
            headers = {"X-Local-Session": server.csrf}
            if photo is None:
                payload = json.dumps(data or {}).encode()
            else:
                headers.update({"X-Filename": "Test.png", "Content-Type": "application/octet-stream"})
                payload = photo
            code, _, raw = send("POST", "/api/" + path, payload, **headers)
            self.assertEqual(code, status, raw if isinstance(raw, dict) else "")
            return raw

        status, _, page = send("GET", "/")
        self.assertEqual(status, 200)
        markup = page.decode()
        self.assertIn("Continue with ChatGPT", markup)
        self.assertIn(server.csrf, markup)
        self.assertEqual(send("POST", "/api/status", b"{}")[0], 403)
        document = post("document", photo=proposal_image())
        self.assertIn(b"Content-Type: image/jpeg", send("GET", f"/page/{document['id']}/1/preview")[1])
        post("extract", {"id": document["id"], "pages": [1]}, status=401)
        with patch.object(server.chatgpt, "status", return_value={"enabled": True}), \
                patch.object(server.chatgpt, "token", return_value=("test-token", "test-client")), \
                patch("app.select_model", return_value="gpt-6.2-sol"), \
                patch("app.read_page", return_value=[dict(row(), page=1)]) as reader:
            post("extract", {"id": document["id"], "pages": [1]})
            deadline = time.monotonic() + 5
            job = post("progress")
            while job["status"] == "running" and time.monotonic() < deadline:
                time.sleep(0.05)
                job = post("progress")
            self.assertEqual(job["status"], "done")
            self.assertEqual(reader.call_count, 1)
        result = job["rows"]
        result[0]["actual_qty"] = 7
        binary = post("export", {"id": document["id"], "rows": result})
        self.assertEqual(load_workbook(io.BytesIO(binary)).active["C2"].value, 7)


if __name__ == "__main__":
    unittest.main()
