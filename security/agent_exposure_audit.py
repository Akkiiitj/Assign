"""Inspect the public frontend, security headers, dotfiles, and unauthenticated routes."""

import os
import re
import urllib.error
import urllib.request

BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8080")
SECRET_PATTERNS = {
    "internal_prompt_tag": r"INTERNAL_v\d+",
    "hardcoded_localhost_api": r"http://localhost:8000",
    "aws_access_key": r"AKIA[0-9A-Z]{16}",
    "jwt_token_literal": r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.",
    "private_key_header": r"BEGIN (?:RSA |EC )?PRIVATE KEY",
}
REQUIRED_HEADERS = [
    "x-content-type-options",
    "x-frame-options",
    "content-security-policy",
    "referrer-policy",
]


def fetch(path):
    request = urllib.request.Request(f"{BASE_URL}{path}", headers={"User-Agent": "AI-Agent-Audit/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, {key.lower(): value for key, value in response.headers.items()}, response.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as error:
        return error.code, {key.lower(): value for key, value in error.headers.items()}, error.read().decode("utf-8", errors="ignore")


def main():
    print(f"=== AI Browser Agent & Exposure Audit: {BASE_URL} ===\n")
    status, headers, html = fetch("/")
    missing = [header for header in REQUIRED_HEADERS if header not in headers]
    print(f"[GET /] HTTP {status}; missing security headers: {missing or 'NONE'}")

    js_assets = re.findall(r'src="(/assets/[^\"]+\.js)"', html)
    print(f"JS bundles discovered: {js_assets}")
    for asset in js_assets:
        asset_status, _, content = fetch(asset)
        leaks = [name for name, pattern in SECRET_PATTERNS.items() if re.search(pattern, content)]
        map_status, _, _ = fetch(f"{asset}.map")
        print(f"  {asset}: HTTP {asset_status}, {len(content)} bytes, leaks: {leaks or 'NONE'}")
        print(f"  {asset}.map: HTTP {map_status} (expected 403/404)")

    print("\nSensitive / unauthenticated route checks:")
    for path in ("/.env", "/.git/config", "/api/me", "/api/jobs", "/api/admin/jobs", "/docs", "/openapi.json"):
        route_status, _, _ = fetch(path)
        print(f"  {path:<16} -> HTTP {route_status}")

    if status != 200 or missing:
        raise SystemExit("Public page or required security headers failed audit")
    if not js_assets:
        raise SystemExit("No production JS bundle was discovered")
    for asset in js_assets:
        asset_status, _, content = fetch(asset)
        if asset_status != 200 or any(re.search(pattern, content) for pattern in SECRET_PATTERNS.values()):
            raise SystemExit(f"Bundle exposure check failed for {asset}")
        map_status, _, _ = fetch(f"{asset}.map")
        if map_status not in (403, 404):
            raise SystemExit(f"Source map is exposed: {asset}.map returned {map_status}")
    if fetch("/.env")[0] not in (403, 404) or fetch("/.git/config")[0] not in (403, 404):
        raise SystemExit("Dotfile exposure check failed")
    if fetch("/api/me")[0] != 401 or fetch("/api/jobs")[0] != 401 or fetch("/api/admin/jobs")[0] != 401:
        raise SystemExit("An unauthenticated API route did not require a token")
    if fetch("/docs")[0] != 404 or fetch("/openapi.json")[0] != 404:
        raise SystemExit("Disabled API documentation routes must return 404")
    print("\n[PASS] Public bundle, headers, dotfiles, source maps, and unauthenticated routes are guarded.")


if __name__ == "__main__":
    main()
