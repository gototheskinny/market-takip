from __future__ import annotations

import random
import ssl
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

BOT_BLOCK_MARKERS = (
    "cf-turnstile",
    "güvenlik doğrulaması yapılıyor",
    "just a moment...",
    "sorry, you have been blocked",
    "error 1015",
    "attention required! | cloudflare",
    "access denied",
)


def _build_fallback_ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    inter_pem = Path(__file__).resolve().parent.parent / "certs" / "sectigo_r36.pem"
    if inter_pem.exists():
        try:
            ctx.load_verify_locations(cafile=str(inter_pem))
        except Exception:
            pass
    return ctx


def _build_ssl_verify() -> ssl.SSLContext | bool:
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return _build_fallback_ssl_context()


class BlockedError(RuntimeError):
    """Raised when a target returns 403 or a CAPTCHA/bot gate."""


def detect_bot_block(text: str | None) -> bool:
    if not text:
        return False
    low = text[:12000].lower()
    return any(m in low for m in BOT_BLOCK_MARKERS)


def block_heavy_resources(page: Any) -> None:
    """Abort heavy non-DOM assets (images, media, fonts) in headless Playwright pages."""
    page.route(
        "**/*",
        lambda route: route.abort()
        if route.request.resource_type in ("image", "media", "font")
        else route.continue_(),
    )


class PoliteHttpClient:
    """Thread-safe per-host polite HTTP client with pacing and backoff."""

    def __init__(self, cfg: dict[str, Any]):
        p = cfg.get("pacing", {})
        self.min_delay: float = float(p.get("min_delay_sec", 0.6))
        self.max_delay: float = float(p.get("max_delay_sec", 1.1))
        self.cdn_min_delay: float = float(p.get("cdn_min_delay_sec", 0.05))
        self.cdn_max_delay: float = float(p.get("cdn_max_delay_sec", 0.15))
        self.timeout: float = float(p.get("timeout_sec", 20.0))
        self.max_retries: int = int(p.get("max_retries", 2))
        self.user_agent: str = p.get("user_agent", "MarketTakip/1.0 (+personal-cankiri-price-tracker)")
        self._last_req: dict[str, float] = {}
        self._locks_guard = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._client = httpx.Client(
            timeout=self.timeout,
            follow_redirects=True,
            verify=_build_ssl_verify(),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            headers={
                "User-Agent": self.user_agent,
                "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
            },
        )

    def _get_host_lock(self, host: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._host_locks.get(host)
            if lock is None:
                lock = threading.Lock()
                self._host_locks[host] = lock
            return lock

    def _pace(self, url: str, is_cdn: bool = False) -> None:
        host = urlparse(url).netloc.lower()
        use_cdn = is_cdn or host.endswith("cloudfront.net")
        min_d = self.cdn_min_delay if use_cdn else self.min_delay
        max_d = self.cdn_max_delay if use_cdn else self.max_delay
        lock = self._get_host_lock(host)
        with lock:
            now = time.monotonic()
            last = self._last_req.get(host)
            if last is not None:
                target = random.uniform(min_d, max_d)
                elapsed = now - last
                if elapsed < target:
                    time.sleep(target - elapsed)
            self._last_req[host] = time.monotonic()

    def get_text(
        self,
        url: str,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> str:
        retries = self.max_retries if max_retries is None else max_retries
        req_timeout = self.timeout if timeout is None else timeout
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            self._pace(url)
            try:
                resp = self._client.get(url, timeout=req_timeout)
                if resp.status_code == 403:
                    raise BlockedError(f"HTTP 403 Yasak: {url}")
                if resp.status_code in (429, 500, 502, 503, 504):
                    if attempt < retries:
                        time.sleep((2 ** attempt) * 2.0)
                        continue
                    if resp.status_code == 429:
                        raise BlockedError(f"HTTP 429 Rate Limit: {url}")
                    resp.raise_for_status()
                resp.raise_for_status()
                text = resp.text
                if detect_bot_block(text):
                    raise BlockedError(f"Bot doğrulaması tespit edildi: {url}")
                return text
            except BlockedError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(1.5)
                    continue
        raise RuntimeError(f"HTTP hatası ({url}): {last_exc}")

    def get_bytes(self, url: str) -> tuple[bytes, str | None]:
        self._pace(url, is_cdn=True)
        resp = self._client.get(url)
        if resp.status_code in (403, 429):
            raise BlockedError(f"HTTP {resp.status_code}: {url}")
        resp.raise_for_status()
        return resp.content, resp.headers.get("Content-Type")

    def post_form(self, url: str, data: dict[str, Any], headers: dict[str, str] | None = None) -> str:
        self._pace(url)
        resp = self._client.post(url, data=data, headers=headers or {})
        if resp.status_code in (403, 429):
            raise BlockedError(f"HTTP {resp.status_code}: {url}")
        resp.raise_for_status()
        if detect_bot_block(resp.text):
            raise BlockedError(f"Bot doğrulaması tespit edildi: {url}")
        return resp.text

    def post_json(self, url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
        self._pace(url)
        resp = self._client.post(url, json=payload, headers=headers or {})
        if resp.status_code in (403, 418, 429):
            raise BlockedError(f"HTTP {resp.status_code}: {url}")
        resp.raise_for_status()
        return resp.json()

    def close(self) -> None:
        self._client.close()
