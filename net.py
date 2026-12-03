"""HTTPS calls to the documented OpenAI endpoints."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class AppError(Exception):
    def __init__(self, message, status=400, code=""):
        super().__init__(message)
        self.status = status
        self.code = code


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, *, token=None, form=None, data=None, timeout=20):
    headers = {"Accept": "application/json", "User-Agent": "ContractQuantities/1.0"}
    body = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urlencode(form).encode()
    if data is not None:
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "text/event-stream"
        body = json.dumps(data).encode()
    try:
        return build_opener(NoRedirect()).open(Request(url, body, headers), timeout=timeout)
    except HTTPError as error:
        with error:
            try:
                details = json.loads(error.read(32768))
                problem = details.get("error", {})
                code = problem.get("code", "") if isinstance(problem, dict) else problem
            except (ValueError, AttributeError):
                code = ""
        if error.code == 429 and code == "subscription_sharing_usage_limit_exceeded":
            message = "You reached your ChatGPT plan limit. Open Manage usage for details."
        elif error.code == 429:
            message = "OpenAI is limiting requests right now. Wait a moment and try again, or check Manage usage."
        elif error.code == 401 or code == "invalid_grant":
            message = "Your ChatGPT session expired or was disconnected. Sign in again to continue."
        elif error.code == 403:
            message = "Your ChatGPT account or workspace did not allow this request. Check plan access or reconnect."
        else:
            message = "OpenAI could not complete the request. Try again in a moment."
        raise AppError(message, error.code, code or "") from None
    except (URLError, TimeoutError, OSError):
        raise AppError("The app couldn't reach OpenAI. Check your internet connection and try again.", 503) from None


def get_json(url, **kwargs):
    with request(url, **kwargs) as response:
        try:
            result = json.loads(response.read(2_000_000))
            if isinstance(result, dict):
                return result
        except (ValueError, OSError):
            pass
    raise AppError("OpenAI returned an unreadable response. Try again.", 502)
