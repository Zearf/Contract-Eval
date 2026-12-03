import io
import json
import re
import time
import unittest
from http.cookies import SimpleCookie
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from wsgiref.util import setup_testing_defaults

from openpyxl import load_workbook
from PIL import Image

from gemini import DEFAULT_MODEL, ENDPOINT, read_page
from hosted import HostedSite
from net import AppError


def test_pdf(page_count):
    image = Image.new("RGB", (400, 500), "white")
    data = io.BytesIO()
    image.save(data, "PDF", save_all=True, append_images=[image] * (page_count - 1))
    return data.getvalue()


def gemini_response(rows):
    return io.BytesIO(json.dumps({"candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"thought": True, "text": "internal reasoning"},
        {"text": json.dumps({"rows": rows})},
    ]}}]}).encode())


class Browser:
    def __init__(self, site):
        self.site = site
        status, headers, page = self.request("GET", "/")
        assert status == 200
        cookie = SimpleCookie(dict(headers)["Set-Cookie"])
        assert cookie["contract_session"]["httponly"]
        assert cookie["contract_session"]["secure"]
        self.cookie = "contract_session=" + cookie["contract_session"].value
        self.csrf = re.search(rb'name="local-session" content="([^"]+)"', page)[1].decode()
        assert b'data-app-mode="hosted"' in page

    def request(self, method, path, payload=b"", **extra):
        env = {}
        setup_testing_defaults(env)
        env.update({"REQUEST_METHOD": method, "PATH_INFO": path, "HTTP_HOST": "contracts.example",
                    "wsgi.input": io.BytesIO(payload), "CONTENT_LENGTH": str(len(payload)),
                    "HTTP_COOKIE": getattr(self, "cookie", ""), "HTTP_X_LOCAL_SESSION": getattr(self, "csrf", "")})
        env.update(extra)
        response = []
        value = b"".join(self.site(env, lambda status, headers: response.extend([status, headers])))
        return int(response[0].split()[0]), response[1], value

    def post(self, path, payload=None):
        status, headers, data = self.request("POST", "/api/" + path, json.dumps(payload or {}).encode())
        if dict(headers)["Content-Type"].startswith("application/json"):
            return status, json.loads(data)
        return status, data

    def upload(self, data):
        status, _, raw = self.request("POST", "/api/document", data, HTTP_X_FILENAME="Proposal.pdf")
        return status, json.loads(raw)


class HostingTests(unittest.TestCase):
    def test_entire_document_export_and_session_isolation(self):
        site = HostedSite("https://contracts.example", "test-key", max_pages=3, pages_per_hour=3)
        first, second = Browser(site), Browser(site)
        status, document = first.upload(test_pdf(3))
        self.assertEqual(status, 200)
        identifier = document["id"]
        self.assertEqual(first.request("GET", f"/page/{identifier}/1/preview")[0], 200)
        self.assertEqual(second.request("GET", f"/page/{identifier}/1/preview")[0], 404)
        self.assertEqual(second.post("progress", {"id": identifier})[0], 404)
        self.assertEqual(second.post("export", {"id": identifier, "rows": []})[0], 404)
        self.assertEqual(first.request("POST", "/api/status", b"{}", HTTP_ORIGIN="https://other.example")[0], 403)
        result = {"item_name": "Wall painting", "contract_qty": 1, "actual_qty": None, "note": "Verify on site",
                  "review_issue": ""}
        opener = Mock()
        opener.open.side_effect = [gemini_response([]), gemini_response([]), gemini_response([result])]
        with patch("gemini.build_opener", return_value=opener):
            status, job = first.post("extract", {"id": identifier})
            self.assertEqual(status, 200)
            self.assertEqual(job["total"], 3)
            deadline = time.monotonic() + 5
            while job["status"] == "running" and time.monotonic() < deadline:
                time.sleep(.02)
                _, job = first.post("progress", {"id": identifier})
            self.assertEqual(job["status"], "done", job)
            self.assertEqual(opener.open.call_count, 3)
            for page, call in enumerate(opener.open.call_args_list, 1):
                request = call.args[0]
                self.assertEqual(request.full_url, ENDPOINT + DEFAULT_MODEL + ":generateContent")
                self.assertEqual(request.get_header("X-goog-api-key"), "test-key")
                body = json.loads(request.data)
                self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
                schema = body["generationConfig"]["responseJsonSchema"]
                self.assertIn("note", schema["properties"]["rows"]["items"]["required"])
                parts = body["contents"][0]["parts"]
                self.assertIn(f"source page {page}.", parts[0]["text"])
                self.assertEqual(parts[1]["inlineData"]["mimeType"], "image/jpeg")
                self.assertTrue(parts[1]["inlineData"]["data"])
            self.assertEqual(job["rows"], [dict(result, page=3)])
        status, excel = first.post("export", {"id": identifier, "rows": job["rows"]})
        self.assertEqual(status, 200)
        self.assertEqual(tuple(load_workbook(io.BytesIO(excel)).active.values),
                         (("Item Name", "Contract Qty", "Actual Quantity", "Note"), ("Wall painting", 1, None, "Verify on site")))
        self.assertEqual(first.post("extract", {"id": identifier})[0], 429)
        self.assertEqual(first.post("reset")[0], 200)
        self.assertEqual(first.request("GET", f"/page/{identifier}/1/preview")[0], 404)

    def test_missing_service_key_and_oversize_document(self):
        browser = Browser(HostedSite("https://contracts.example", max_pages=2))
        self.assertFalse(browser.post("status")[1]["enabled"])
        self.assertEqual(browser.upload(test_pdf(3))[0], 400)
        status, document = browser.upload(test_pdf(1))
        self.assertEqual(status, 200)
        self.assertEqual(browser.post("extract", {"id": document["id"]})[0], 503)
        self.assertEqual(browser.post("quit")[0], 404)

    def test_gemini_errors_do_not_return_partial_or_empty_rows(self):
        def http_error(status, payload):
            return HTTPError(ENDPOINT, status, "provider error", {}, io.BytesIO(json.dumps(payload).encode()))

        cases = (
            (http_error(429, {}), 429, "usage limit"),
            (http_error(400, {"error": {"details": [{"reason": "API_KEY_INVALID"}]}}), 503, "configuration"),
            (io.BytesIO(b'{"promptFeedback":{"blockReason":"SAFETY"}}'), 422, "declined"),
            (io.BytesIO(b'{"candidates":[{"finishReason":"MAX_TOKENS"}]}'), 502, "finish"),
        )
        for remote_result, status, message in cases:
            with self.subTest(status=status, message=message):
                opener = Mock()
                if isinstance(remote_result, Exception):
                    opener.open.side_effect = remote_result
                else:
                    opener.open.return_value = remote_result
                with patch("gemini.build_opener", return_value=opener):
                    with self.assertRaisesRegex(AppError, message) as raised:
                        read_page(b"page", 3, DEFAULT_MODEL, "test-key")
                    self.assertEqual(raised.exception.status, status)


if __name__ == "__main__":
    unittest.main()
