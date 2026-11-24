"""Tiny client for the Audiences API (standard library only).

This returns RAW API data. Nothing here is safe to show a person or the model:
everything must go through guardrails.py first.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = os.environ.get("AUDIENCE_API_URL", "http://127.0.0.1:8788")
# The kit documents this sandbox key; set AUDIENCE_API_KEY to override it.
API_KEY = os.environ.get("AUDIENCE_API_KEY", "sk_test_audiences_2026")


class ApiError(Exception):
    def __init__(self, status: int, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status, self.message, self.detail = status, message, detail or {}


def _call(method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
    url = BASE_URL + path
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "")}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("X-Api-Key", API_KEY)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read())
        except ValueError:
            payload = {}
        raise ApiError(e.code, payload.get("error", f"HTTP {e.code}"), payload) from None
    except urllib.error.URLError as e:
        raise ApiError(0, f"Audiences API unreachable at {BASE_URL}: {e.reason}") from None


def get(path: str, **params) -> dict:
    return _call("GET", path, params)


def post(path: str, body: dict) -> dict:
    return _call("POST", path, body=body)


def patch(path: str, body: dict) -> dict:
    return _call("PATCH", path, body=body)
