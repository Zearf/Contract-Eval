"""Official ChatGPT plan usage login and protected local account storage."""

import base64
import ctypes
import hashlib
import hmac
import json
import secrets
import threading
import time
import uuid
from ctypes import wintypes
from urllib.parse import urlencode, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from net import AppError, get_json, request

ISSUER = "https://auth.openai.com"
DISCOVERY = ISSUER + "/.well-known/openid-configuration"
TOKEN_URL = ISSUER + "/api/accounts/oauth/token"
RESOURCE = "https://api.openai.com/v1"
INITIAL_CLIENT = "dynamic_agent_client"
PERMISSION = "chatgpt.tokens.use.direct"
SCOPES = "openid profile email offline_access resource.invoke " + PERMISSION


def b64url(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class Blob(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def windows_protect(data, protect):
    """Use CurrentUser DPAPI, with any user interface disabled."""
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = Blob(len(data), buffer)
    destination = Blob()
    api = ctypes.WinDLL("crypt32", use_last_error=True)
    function = api.CryptProtectData if protect else api.CryptUnprotectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(destination)):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    try:
        return ctypes.string_at(destination.data, destination.length)
    finally:
        kernel.LocalFree(destination.data)


def discovery_endpoint(name):
    url = get_json(DISCOVERY).get(name, "")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "auth.openai.com" or parts.fragment:
        raise AppError("OpenAI's sign-in configuration could not be verified.", 502)
    return url


def verified_identity(token, client_id, nonce):
    keys = get_json(discovery_endpoint("jwks_uri"))["keys"]
    try:
        encoded_header, encoded_claims, encoded_sig = token.split(".")
        header = json.loads(decode(encoded_header))
        claims = json.loads(decode(encoded_claims))
        algorithms = {"RS256": hashes.SHA256, "RS384": hashes.SHA384, "RS512": hashes.SHA512}
        key = next(item for item in keys if item.get("kid") == header["kid"] and item.get("kty") == "RSA")
        if key.get("alg", header["alg"]) != header["alg"]:
            raise ValueError
        modulus = int.from_bytes(decode(key["n"]), "big")
        exponent = int.from_bytes(decode(key["e"]), "big")
        public_key = rsa.RSAPublicNumbers(exponent, modulus).public_key()
        public_key.verify(decode(encoded_sig), f"{encoded_header}.{encoded_claims}".encode("ascii"),
                          padding.PKCS1v15(), algorithms[header["alg"]]())
        audiences = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        if (claims["iss"] != ISSUER or client_id not in audiences
                or (len(audiences) > 1 and claims.get("azp") != client_id)
                or claims["exp"] <= time.time() or claims.get("nbf", 0) > time.time() + 30
                or not hmac.compare_digest(claims["nonce"], nonce)
                or not isinstance(claims["sub"], str) or not claims["sub"]):
            raise ValueError
        return claims
    except (InvalidSignature, ValueError, TypeError, KeyError, StopIteration, AttributeError):
        raise AppError("The app couldn't verify this ChatGPT sign-in. Please try again.", 401) from None


class ChatGPT:
    def __init__(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        self.file = directory / "accounts.dat"
        self.lock = threading.RLock()
        self.pending = None
        self.message = ""
        self.store = {"host": "urn:uuid:" + str(uuid.uuid4()), "active": None, "accounts": {}}
        if self.file.exists():
            try:
                self.store = json.loads(windows_protect(self.file.read_bytes(), False))
            except (OSError, ValueError):
                self.message = "Saved ChatGPT sign-in couldn't be opened. Sign in again to reconnect."

    def save(self):
        temp = self.file.with_suffix(".tmp")
        temp.write_bytes(windows_protect(json.dumps(self.store).encode(), True))
        temp.replace(self.file)

    def account(self):
        return self.store["accounts"].get(self.store["active"], {})

    def status(self):
        with self.lock:
            account = self.account()
            return {
                "email": account.get("email", ""),
                "connected": bool(account.get("access_token")),
                "enabled": bool(account.get("access_token") and PERMISSION in account.get("scopes", [])),
                "reconnect": self.store["active"],
                "accounts": [{"id": identifier, "label": record["email"]}
                             for identifier, record in self.store["accounts"].items()],
                "pending": bool(self.pending and self.pending["until"] > time.monotonic()),
                "message": self.message,
            }

    def begin(self, callback, identifier=None, consent=False):
        with self.lock:
            account = self.store["accounts"].get(identifier)
            if identifier and not account:
                raise AppError("This saved ChatGPT account is no longer available.")
            self.save()
            attempt = {"state": secrets.token_urlsafe(32), "nonce": secrets.token_urlsafe(32),
                       "verifier": secrets.token_urlsafe(48), "callback": callback,
                       "identifier": identifier, "until": time.monotonic() + 300}
            params = {
                "client_id": account["client_id"] if account else INITIAL_CLIENT,
                "ext_agent_host_id": self.store["host"], "response_type": "code",
                "redirect_uri": callback, "scope": SCOPES, "resource": RESOURCE,
                "state": attempt["state"], "nonce": attempt["nonce"], "code_challenge_method": "S256",
                "code_challenge": b64url(hashlib.sha256(attempt["verifier"].encode()).digest()),
            }
            if account:
                if account.get("id_token"):
                    params["id_token_hint"] = account["id_token"]
                elif "@" in account["email"]:
                    params["login_hint"] = account["email"]
            else:
                params["agent_name_hint"] = "Contract Quantities"
            if consent:
                params["prompt"] = "consent"
            self.pending = attempt
            self.message = ""
            return ISSUER + "/api/accounts/authorize?" + urlencode(params)

    def complete(self, params):
        with self.lock:
            attempt = self.pending
            if (not attempt or attempt["until"] <= time.monotonic()
                    or not hmac.compare_digest(attempt["state"].encode(), params.get("state", "").encode())):
                raise AppError("This sign-in link expired. Start again from the app.")
            self.pending = None
            if params.get("error"):
                self.message = "ChatGPT sign-in was declined or couldn't be completed."
                raise AppError(self.message)
            try:
                self.exchange(attempt, params)
            except AppError as error:
                self.message = str(error)
                raise

    def exchange(self, attempt, params):
        account = self.store["accounts"].get(attempt["identifier"])
        client = params.get("client_id") or (account and account["client_id"])
        if not client or client == INITIAL_CLIENT or (account and client != account["client_id"]) or not params.get("code"):
            raise AppError("OpenAI did not return a valid registration. Start sign-in again.")
        token = get_json(TOKEN_URL, form={"grant_type": "authorization_code", "client_id": client,
                                         "code": params["code"], "code_verifier": attempt["verifier"],
                                         "redirect_uri": attempt["callback"], "resource": RESOURCE})
        identity = verified_identity(token.get("id_token", ""), client, attempt["nonce"])
        if account and identity["sub"] != account["subject"]:
            raise AppError("A different ChatGPT account signed in. Choose Add account to use it.")
        identifier = client
        updated = {"client_id": client, "subject": identity["sub"],
                   "email": identity.get("email") or identity.get("name") or "ChatGPT account"}
        self.set_tokens(updated, token, token.get("scope", ""))
        self.store["accounts"][identifier] = updated
        self.store["active"] = identifier
        self.save()
        if PERMISSION not in updated["scopes"]:
            self.message = "Signed in, but ChatGPT plan usage is disabled. Choose Enable plan usage."

    @staticmethod
    def set_tokens(account, response, scope):
        access = response.get("access_token")
        expiry = response.get("expires_in")
        if (not isinstance(access, str) or not access or not isinstance(expiry, (int, float))
                or expiry <= 0 or response.get("token_type", "").lower() != "bearer"):
            raise AppError("OpenAI did not return an active ChatGPT session.", 502)
        account.update(access_token=access, expires_at=time.time() + expiry, scopes=scope.split())
        for key in ("refresh_token", "id_token"):
            if response.get(key):
                account[key] = response[key]

    def token(self, *, force=False, expected=None):
        with self.lock:
            account = self.account()
            if expected and account.get("client_id") != expected:
                raise AppError("The active ChatGPT account changed. Start extraction again.", 409)
            if not account.get("access_token") or PERMISSION not in account.get("scopes", []):
                raise AppError("Connect ChatGPT and enable plan usage to extract quantities.", 401)
            if force or account["expires_at"] <= time.time() + 60:
                try:
                    result = get_json(TOKEN_URL, form={"grant_type": "refresh_token",
                                      "client_id": account["client_id"], "resource": RESOURCE,
                                      "refresh_token": account.get("refresh_token", "")})
                    self.set_tokens(account, result, result.get("scope", " ".join(account["scopes"])))
                    self.save()
                except AppError as error:
                    if error.status == 401 or error.code == "invalid_grant":
                        self.clear_tokens(account)
                        self.message = "Your ChatGPT session expired. Sign in again to continue."
                        self.save()
                        raise AppError(self.message, 401) from None
                    raise
            if PERMISSION not in account["scopes"]:
                raise AppError("ChatGPT plan usage was disabled. Choose Enable plan usage.", 403)
            return account["access_token"], account["client_id"]

    @staticmethod
    def clear_tokens(account):
        for key in ("access_token", "refresh_token", "id_token", "expires_at", "scopes"):
            account.pop(key, None)

    def disconnect(self):
        with self.lock:
            account = self.account()
            self.pending = None
            self.message = "Disconnected on this device."
            if account.get("refresh_token"):
                for delay in (0, 0.6):
                    time.sleep(delay)
                    try:
                        url = discovery_endpoint("revocation_endpoint")
                        with request(url, form={"token": account["refresh_token"], "token_type_hint": "refresh_token",
                                                "client_id": account["client_id"]}, timeout=6):
                            self.message = "Disconnected from ChatGPT."
                            break
                    except AppError as error:
                        self.message = "Disconnected here. To confirm removal from ChatGPT, open Login connections."
                        if error.status < 500:
                            break
            self.clear_tokens(account)
            self.save()
            return self.status()
