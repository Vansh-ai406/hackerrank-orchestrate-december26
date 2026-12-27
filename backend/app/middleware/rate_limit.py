"""In-memory sliding-window rate limiting middleware with anti-spoofing proxy parsing."""

from __future__ import annotations

import ipaddress
import threading
import time
from collections import defaultdict, deque

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware


def parse_trusted_networks(cidrs: tuple[str, ...] | list[str]) -> list[ipaddress._BaseNetwork]:
    networks: list[ipaddress._BaseNetwork] = []
    for raw in cidrs:
        try:
            networks.append(ipaddress.ip_network(raw.strip(), strict=False))
        except ValueError:
            continue
    return networks


def _is_trusted_ip(raw_ip: str, trusted_nets: list[ipaddress._BaseNetwork]) -> bool:
    try:
        ip_obj = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    return any(ip_obj in net for net in trusted_nets)


def extract_client_ip(
    request: Request,
    *,
    trust_proxy_headers: bool,
    trusted_networks: list[ipaddress._BaseNetwork],
) -> str:
    """Resolve client IP without allowing untrusted peers to spoof X-Forwarded-For."""
    peer_ip = request.client.host if request.client else "127.0.0.1"
    if not trust_proxy_headers or not _is_trusted_ip(peer_ip, trusted_networks):
        return peer_ip

    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        hops = [part.strip() for part in forwarded.split(",") if part.strip()]
        valid_hops: list[str] = []
        for hop in hops:
            try:
                ipaddress.ip_address(hop)
                valid_hops.append(hop)
            except ValueError:
                continue
        for hop in reversed(valid_hops):
            if not _is_trusted_ip(hop, trusted_networks):
                return hop
        if valid_hops:
            return valid_hops[0]

    real_ip = request.headers.get("X-Real-IP", "").strip()
    if real_ip:
        try:
            ipaddress.ip_address(real_ip)
            return real_ip
        except ValueError:
            pass
    return peer_ip


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        requests_per_minute: int = 120,
        trust_proxy_headers: bool = False,
        trusted_proxy_cidrs: tuple[str, ...] = (),
    ) -> None:
        super().__init__(app)
        self.requests_per_minute = max(1, requests_per_minute)
        self.trust_proxy_headers = trust_proxy_headers
        self.trusted_networks = parse_trusted_networks(
            trusted_proxy_cidrs or ("127.0.0.1/32", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._request_counter = 0

    def _client_identifier(self, request: Request) -> str:
        return extract_client_ip(
            request,
            trust_proxy_headers=self.trust_proxy_headers,
            trusted_networks=self.trusted_networks,
        )

    async def dispatch(self, request: Request, call_next):
        if request.url.path in {"/health", "/ready"}:
            return await call_next(request)
        client_id = self._client_identifier(request)
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            self._request_counter += 1
            if self._request_counter % 256 == 0:
                stale_keys = [
                    key
                    for key, q in self._buckets.items()
                    if not q or q[-1] < cutoff
                ]
                for key in stale_keys:
                    del self._buckets[key]

            bucket = self._buckets[client_id]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= self.requests_per_minute:
                return JSONResponse(
                    status_code=429,
                    headers={"Retry-After": "60"},
                    content={"detail": "Rate limit exceeded. Retry shortly."},
                )
            bucket.append(now)
        return await call_next(request)