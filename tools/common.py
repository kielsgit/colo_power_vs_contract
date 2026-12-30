"""Shared helpers: paths, env loading, Equinix HTTP session with auth + retries."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = Path(__file__).resolve().parent.parent
TMP = ROOT / ".tmp"
CONFIG = ROOT / "config"
TMP.mkdir(exist_ok=True)

load_dotenv(ROOT / ".env")

# Stable file names that hand data from one tool to the next.
RAW_CURRENT = TMP / "raw_current.json"
RAW_TRENDING = TMP / "raw_trending.json"
EVALUATION = TMP / "evaluation.json"
ADVISOR_BRIEF = TMP / "advisor_brief.md"
RECOMMENDATIONS = TMP / "recommendations.json"
TOKEN_CACHE = TMP / "equinix_token.json"

# Equinix returns HTTP 200 with status.type == ERROR for business errors.
OK_STATUS_CODE = 1000


def env(name: str, default: str | None = None, required: bool = False) -> str | None:
    val = os.getenv(name, default)
    if val is not None:
        val = val.strip()
    if required and not val:
        sys.exit(f"Missing required setting {name} in .env")
    return val or default


def api_base() -> str:
    return env("EQUINIX_API_BASE", "https://api.equinix.com").rstrip("/")


def _session() -> requests.Session:
    s = requests.Session()
    retry = Retry(total=4, backoff_factor=1.5, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=("GET", "POST"), respect_retry_after_header=True)
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


def get_token(force: bool = False) -> str:
    """OAuth2 client-credentials token, cached in .tmp until shortly before expiry."""
    if not force and TOKEN_CACHE.exists():
        cached = json.loads(TOKEN_CACHE.read_text())
        if cached.get("expires_at", 0) > time.time() + 60:
            return cached["access_token"]

    url = env("EQUINIX_TOKEN_URL", f"{api_base()}/oauth2/v1/token")
    body = {
        "grant_type": "client_credentials",
        "client_id": env("EQUINIX_CLIENT_ID", required=True),
        "client_secret": env("EQUINIX_CLIENT_SECRET", required=True),
    }
    r = _session().post(url, json=body, timeout=30)
    if r.status_code != 200:
        sys.exit(f"Equinix auth failed ({r.status_code}) at {url}: {r.text[:300]}")
    data = r.json()
    token = data.get("access_token")
    if not token:
        sys.exit(f"Equinix auth response had no access_token: keys={list(data)}")
    ttl = int(data.get("token_timeout") or data.get("expires_in") or 3600)
    TOKEN_CACHE.write_text(json.dumps({"access_token": token, "expires_at": time.time() + ttl}))
    TOKEN_CACHE.chmod(0o600)
    return token


class EquinixClient:
    def __init__(self) -> None:
        self.s = _session()
        self.base = api_base()

    def _call(self, method: str, path: str, **kw) -> dict:
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {get_token(force=attempt == 2)}",
                       "Accept": "application/json"}
            r = self.s.request(method, f"{self.base}{path}", headers=headers, timeout=60, **kw)
            if r.status_code == 401 and attempt == 1:
                continue  # token expired/revoked: refresh once
            break
        try:
            data = r.json()
        except ValueError:
            raise ApiError(f"HTTP {r.status_code}, non-JSON body: {r.text[:200]}")
        # Most endpoints return {payLoad, status}; hierarchy returns a bare JSON array.
        status = (data.get("status") or {}) if isinstance(data, dict) else {}
        if r.status_code != 200 or status.get("type") == "ERROR" or \
                (status.get("statuscode") not in (None, OK_STATUS_CODE)):
            raise ApiError(f"HTTP {r.status_code} status={status.get('statuscode')} msg={status.get('msg')}")
        return data

    def current(self, account_no: str, ibx: str, level_type: str, level_value: str) -> dict:
        return self._call("GET", "/power/v1/current", params={
            "accountNo": account_no, "ibx": ibx, "levelType": level_type, "levelValue": level_value})

    def current_all(self, account_no: str, ibx: str, level_type: str) -> dict:
        return self._call("POST", "/power/v1/current", json={
            "accountNo": account_no, "ibx": ibx, "levelType": level_type})

    def power_hierarchy(self, account_no: str, ibx: str | None = None) -> list:
        params = {"accountNo": account_no}
        if ibx:
            params["ibx"] = ibx
        return self._call("GET", "/smartview/v1/hierarchy/power", params=params)

    def locations(self, permission_code: str, ibxs: list[str] | None = None) -> dict:
        params = {"permissionCode": permission_code, "details": "true"}
        if ibxs:
            params["ibxs"] = ibxs  # sent as repeated ibxs=... (OpenAPI form/explode default)
        return self._call("GET", "/colocations/v2/locations", params=params)

    def trending(self, account_no: str, ibx: str, level_type: str, level_value: str,
                 interval: str, from_ms: int, to_ms: int) -> dict:
        return self._call("GET", "/power/v1/trending", params={
            "accountNo": account_no, "ibx": ibx, "levelType": level_type, "levelValue": level_value,
            "interval": interval, "fromDate": str(from_ms), "toDate": str(to_ms)})


class ApiError(RuntimeError):
    pass


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2, default=str))
    print(f"wrote {path.relative_to(ROOT)}")


def read_json(path: Path):
    if not path.exists():
        sys.exit(f"{path.relative_to(ROOT)} not found - run the previous step first")
    return json.loads(path.read_text())
