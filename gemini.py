"""Read contract page images through the Gemini generateContent REST API."""

import base64
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from documents import EXTRACTION_SCHEMA, INSTRUCTIONS, parse_rows
from net import AppError, NoRedirect

DEFAULT_MODEL = "gemini-3.1-flash-lite"
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/"
REFUSAL_REASONS = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY",
                   "IMAGE_PROHIBITED_CONTENT", "MODEL_ARMOR"}


def read_page(image, page, model, api_key):
    if not re.fullmatch(r"gemini-[a-z0-9.-]+", model):
        raise AppError("The site's Gemini model setting is invalid. Contact the site owner.", 503)
    payload = {
        "systemInstruction": {"parts": [{"text": INSTRUCTIONS}]},
        "contents": [{"role": "user", "parts": [
            {"text": f"Extract the handwritten contract annotations on source page {page}."},
            {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(image).decode("ascii")}},
        ]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": EXTRACTION_SCHEMA,
            "maxOutputTokens": 5000,
        },
    }
    request = Request(ENDPOINT + model + ":generateContent", json.dumps(payload).encode(),
                      headers={"x-goog-api-key": api_key, "Content-Type": "application/json",
                               "Accept": "application/json", "User-Agent": "ContractQuantities/1.0"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=100) as response:
            result = json.loads(response.read(2_000_000))
    except HTTPError as error:
        with error:
            fail_request(error, page)
    except (URLError, OSError):
        raise AppError("The app couldn't reach Gemini. Try again in a moment.", 503) from None
    except (ValueError, TypeError):
        raise AppError(f"Gemini returned an unreadable response for page {page}. Try again.", 502) from None
    return gemini_rows(result, page)


def fail_request(error, page):
    if error.code == 429:
        raise AppError("The site's Gemini usage limit was reached. Try again later.", 429) from None
    try:
        details = json.loads(error.read(32768)).get("error", {}).get("details", [])
        bad_key = any(detail.get("reason") == "API_KEY_INVALID" for detail in details)
    except (ValueError, TypeError, AttributeError, OSError):
        bad_key = False
    if bad_key or error.code in {401, 403, 404}:
        raise AppError("The site's Gemini configuration is unavailable. Contact the site owner.", 503) from None
    raise AppError(f"Gemini couldn't process page {page}. Try again.", 502) from None


def gemini_rows(result, page):
    try:
        candidates = result.get("candidates", [])
        candidate = candidates[0] if candidates else {}
        finish = candidate.get("finishReason")
        if result.get("promptFeedback", {}).get("blockReason") or finish in REFUSAL_REASONS:
            raise AppError(f"Gemini declined to read page {page}. You can enter its rows in the review table.", 422)
        if finish != "STOP":
            raise AppError(f"Gemini couldn't finish reading page {page}. Try again.", 502)
        parts = candidate.get("content", {}).get("parts", [])
        answer = "".join(part["text"] for part in parts if "text" in part and not part.get("thought"))
        return parse_rows(answer, page)
    except (ValueError, TypeError, AttributeError, KeyError):
        raise AppError(f"Gemini returned an unreadable response for page {page}. Try again.", 502) from None
