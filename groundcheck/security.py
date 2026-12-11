"""Security controls for the web app (standard library only).

Threat model and the reasoning behind each control: see SECURITY.md.

  Headers        strict Content-Security-Policy, no framing, no sniffing, no referrer,
                 locked-down browser features, cross-origin isolation, HSTS over HTTPS
  Host check     only known host names are served -> blocks DNS-rebinding attacks
  CSRF           state-changing requests must be JSON and same-origin
                 (Origin / Sec-Fetch-Site checked) -> other websites can't drive the app
  Access key     required whenever the app is reachable from other machines (or with --auth):
                 constant-time comparison, HttpOnly + SameSite=Strict signed session cookie,
                 login attempts limited per address
  Rate limits    token bucket per client address; heavy endpoints cost more
  Concurrency    a fixed number of requests in flight; extra ones get 503 immediately
  Audit log      security events (blocked, rejected, failed login) are logged without content
"""
from __future__ import annotations

import hmac
import ipaddress
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from hashlib import sha256

log = logging.getLogger("groundcheck.security")

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1", "[::1]"}
SESSION_COOKIE = "gc_session"
SESSION_TTL = 12 * 3600
LOGIN_ATTEMPTS = 5            # per address per LOGIN_WINDOW
LOGIN_WINDOW = 300

CSP = "; ".join([
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "style-src-attr 'unsafe-inline'",      # width/colour of bars set from data; no <style> or script injection
    "img-src 'self' data:",
    "connect-src 'self'",
    "font-src 'self'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "object-src 'none'",
])

BASE_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), "
                          "microphone=(), payment=(), usb=(), interest-cohort=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Permitted-Cross-Domain-Policies": "none",
}


def is_loopback(host: str) -> bool:
    h = host.strip("[]")
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


@dataclass
class SecurityConfig:
    bind_host: str = "127.0.0.1"
    port: int = 8080
    tls: bool = False
    auth: bool | None = None                    # None = automatic (on when reachable from the network)
    token: str | None = None
    allowed_hosts: set = field(default_factory=set)
    rate: float = 40.0                          # requests per second per address (sustained)
    burst: float = 200.0
    max_inflight: int = 64
    public: bool = False                        # open to anyone; every visitor gets a private workspace
    behind_proxy: bool = False                  # trust X-Forwarded-For / -Proto from a hosting proxy (Render)

    def __post_init__(self):
        if self.public:
            self.auth = False
        elif self.auth is None:
            self.auth = not is_loopback(self.bind_host)
        if self.auth and not self.token:
            self.token = secrets.token_urlsafe(18)
        self.allowed_hosts = {h.lower() for h in self.allowed_hosts} | LOOPBACK_NAMES
        if self.bind_host not in ("0.0.0.0", "::", ""):
            self.allowed_hosts.add(self.bind_host.lower())
        self.secret = secrets.token_bytes(32)    # signs session cookies; new each start

    @property
    def any_host(self) -> bool:
        """Bound to all interfaces with no explicit names: any Host is accepted, but auth is enforced."""
        return self.bind_host in ("0.0.0.0", "::", "") and len(self.allowed_hosts) == len(LOOPBACK_NAMES)


class RateLimiter:
    """Token bucket per client address."""

    def __init__(self, rate: float, burst: float):
        self.rate, self.burst = rate, burst
        self.buckets: dict = {}
        self.lock = threading.Lock()

    def allow(self, key: str, cost: float = 1.0):
        """-> (allowed, seconds to wait)"""
        now = time.monotonic()
        with self.lock:
            tokens, last = self.buckets.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens >= cost:
                self.buckets[key] = (tokens - cost, now)
                return True, 0.0
            self.buckets[key] = (tokens, now)
            if len(self.buckets) > 10_000:                      # bound memory
                self.buckets = {k: v for k, v in self.buckets.items() if now - v[1] < 60}
            return False, round((cost - tokens) / self.rate, 1)


class Sessions:
    """Signed, server-side session ids for the access-key login."""

    def __init__(self, secret: bytes):
        self.secret = secret
        self.live: dict = {}
        self.lock = threading.Lock()
        self.failures: dict = {}

    def _sign(self, sid: str) -> str:
        return hmac.new(self.secret, sid.encode(), sha256).hexdigest()[:32]

    def create(self) -> str:
        sid = secrets.token_urlsafe(24)
        with self.lock:
            now = time.time()
            self.live = {k: v for k, v in self.live.items() if v > now}
            self.live[sid] = now + SESSION_TTL
        return f"{sid}.{self._sign(sid)}"

    def valid(self, cookie_value: str | None) -> bool:
        if not cookie_value or "." not in cookie_value:
            return False
        sid, sig = cookie_value.rsplit(".", 1)
        if not hmac.compare_digest(sig, self._sign(sid)):
            return False
        with self.lock:
            exp = self.live.get(sid)
            return bool(exp and exp > time.time())

    def end(self, cookie_value: str | None) -> None:
        if cookie_value and "." in cookie_value:
            with self.lock:
                self.live.pop(cookie_value.rsplit(".", 1)[0], None)

    def login_allowed(self, addr: str) -> bool:
        now = time.time()
        with self.lock:
            recent = [t for t in self.failures.get(addr, []) if now - t < LOGIN_WINDOW]
            self.failures[addr] = recent
            return len(recent) < LOGIN_ATTEMPTS

    def record_failure(self, addr: str) -> None:
        with self.lock:
            self.failures.setdefault(addr, []).append(time.time())


def check_token(given: str | None, expected: str | None) -> bool:
    if not given or not expected:
        return False
    return hmac.compare_digest(given.encode(), expected.encode())


def parse_cookies(header: str | None) -> dict:
    out = {}
    for part in (header or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def host_allowed(cfg: SecurityConfig, host_header: str | None) -> bool:
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):                                # [::1]:8080
        name = host.split("]")[0] + "]"
    else:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return cfg.any_host or name in cfg.allowed_hosts or name.strip("[]") in cfg.allowed_hosts


def same_origin(cfg: SecurityConfig, headers, https: bool | None = None) -> bool:
    """For state-changing requests from browsers. Non-browser clients send neither header."""
    origin = headers.get("Origin")
    if origin:
        scheme = "https" if (cfg.tls if https is None else https) else "http"
        return origin.lower() == f"{scheme}://{(headers.get('Host') or '').lower()}"
    site = headers.get("Sec-Fetch-Site")
    if site:
        return site in ("same-origin", "none")
    return True


def audit(event: str, addr: str, detail: str = "") -> None:
    log.warning("%s from %s %s", event, addr, detail)
