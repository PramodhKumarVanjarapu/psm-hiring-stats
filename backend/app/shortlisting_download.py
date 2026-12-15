"""Bounded downloads for resume links supplied to the web API."""
from __future__ import annotations

import ipaddress
import socket
import time
from urllib.parse import parse_qs, urljoin, urlsplit

import requests

from .vendor.resume_tool.app import MAX_BYTES, ResumeError


def public_url(url: str) -> str:
    """Reject local networks, credentials, and non-web URLs, including redirects."""
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username
                or parts.password or parts.port not in {None, 80, 443}):
            raise ValueError
        addresses = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                                       type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(address[4][0]).is_global for address in addresses):
            raise ValueError
    except (ValueError, OSError):
        raise ResumeError("download", "Use a publicly accessible HTTP or HTTPS resume link.") from None
    return url


def _fetch(url: str) -> bytes:
    with requests.Session() as session:
        session.trust_env = False
        for _ in range(6):
            public_url(url)
            with session.get(url, stream=True, allow_redirects=False, timeout=(10, 30),
                             headers={"User-Agent": "HiringFunnel-ResumeShortlisting/1.0"}) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    if not response.headers.get("Location"):
                        raise ResumeError("download", "The resume link redirected without a destination.")
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                declared = response.headers.get("Content-Length", "")
                if declared.isdigit() and int(declared) > MAX_BYTES:
                    raise ResumeError("download", "Resume exceeds the 15 MB download limit.")
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > MAX_BYTES:
                        raise ResumeError("download", "Resume exceeds the 15 MB download limit.")
                return bytes(data)
    raise ResumeError("download", "The resume link redirected too many times.")


def download(url: str) -> bytes:
    """Download a public file, retry transient failures, and support Drive-native Docs."""
    for attempt in range(3):
        try:
            return _fetch(url)
        except requests.HTTPError as exc:
            status = exc.response.status_code
            parts = urlsplit(url)
            file_id = parse_qs(parts.query).get("id", [""])[0]
            if status == 404 and parts.hostname == "drive.google.com" and parts.path == "/uc" and file_id:
                return download(f"https://docs.google.com/document/d/{file_id}/export?format=pdf")
            if status not in {429, 500, 502, 503, 504} or attempt == 2:
                raise ResumeError("download", f"HTTP {status}; check that the resume is shared for viewing.") from None
        except requests.RequestException:
            if attempt == 2:
                raise ResumeError("download", "Resume download failed after 3 attempts. Check the link and try again.") from None
        time.sleep(0.5 * (2 ** attempt))
    raise ResumeError("download", "Resume download failed.")
