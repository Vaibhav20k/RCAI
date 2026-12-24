# SSRF-safe HTTP diagnostics. The hostname is resolved once, every resolved address is validated, and the TCP
# connection goes to that validated address (TLS still verifies the real hostname), so DNS rebinding cannot swap
# in an internal target between the check and the request. Each redirect hop is validated the same way.
import http.client
import ipaddress
import socket
import ssl
import time
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urljoin, urlsplit

DEFAULT_PORTS = {80, 443, 8080, 8443}
METADATA_NETS = [ipaddress.ip_network("169.254.169.254/32"), ipaddress.ip_network("fd00:ec2::254/128"),
                 ipaddress.ip_network("100.100.100.200/32")]  # AWS/GCP/Azure-style, Alibaba
SECURITY_HEADERS = ["strict-transport-security", "content-security-policy", "x-content-type-options", "x-frame-options"]


class BlockedTarget(Exception):
    pass


class _MetaPolicy(HTMLParser):
    """Finds <meta http-equiv="Content-Security-Policy"> in the page head, the only place browsers accept it."""
    found = in_body = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.in_body = self.in_body or tag == "body"
        if (tag == "meta" and not self.in_body and (a.get("content") or "").strip()
                and (a.get("http-equiv") or "").strip().lower() == "content-security-policy"):
            self.found = True


def _has_meta_policy(content_type: Optional[str], body: bytes) -> bool:
    if "html" not in (content_type or "").lower():
        return False
    p = _MetaPolicy()
    p.feed(body.decode("utf-8", "replace"))  # shortcut: only the first 64 KB is read, raise it if a real head is longer
    return p.found


def validate_target(url: str, allow_private: bool = False, allowed_ports: Optional[Set[int]] = None) -> Dict[str, Any]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedTarget(f"scheme '{parts.scheme}' not allowed (http/https only)")
    if not parts.hostname:
        raise BlockedTarget("URL has no host")
    if parts.username or parts.password:
        raise BlockedTarget("credentials in URLs are not allowed")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (allowed_ports or DEFAULT_PORTS):
        raise BlockedTarget(f"port {port} not allowed")
    t0 = time.perf_counter()
    try:
        infos = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise BlockedTarget(f"DNS resolution failed: {e}") from e
    dns_ms = (time.perf_counter() - t0) * 1000
    addrs = sorted({i[4][0] for i in infos})
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if any(ip in n for n in METADATA_NETS):
            raise BlockedTarget(f"{parts.hostname} resolves to a cloud metadata address ({a})")  # never allowed
        if not allow_private and not ip.is_global:
            raise BlockedTarget(f"{parts.hostname} resolves to non-public address {a}; private targets need explicit admin opt-in")
    return {"scheme": parts.scheme, "host": parts.hostname, "port": port, "addresses": addrs, "dns_ms": round(dns_ms, 2),
            "path": (parts.path or "/") + (f"?{parts.query}" if parts.query else "")}


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._ip = ip

    def connect(self):
        raw = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)  # SNI + cert check use the real name


def _tls_context() -> ssl.SSLContext:
    try:
        import certifi  # ships with httpx; the OS store is incomplete on some Windows/Python builds
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _cert_info(sock) -> Dict[str, Any]:
    cert = sock.getpeercert() if sock else None
    if not cert:
        return {}
    exp = ssl.cert_time_to_seconds(cert["notAfter"])
    issuer = dict(x[0] for x in cert.get("issuer", ()))
    return {"valid": True, "not_after": cert["notAfter"], "days_until_expiry": round((exp - time.time()) / 86400, 1),
            "issuer": issuer.get("organizationName") or issuer.get("commonName"),
            "subject": dict(x[0] for x in cert.get("subject", ())).get("commonName")}


def diagnose(url: str, allow_private: bool = False, timeout: float = 8.0, max_redirects: int = 5,
             method: str = "GET", headers: Optional[Dict[str, str]] = None,
             allowed_ports: Optional[Set[int]] = None) -> Dict[str, Any]:
    """One observation of a URL. A 200 here says the edge answered, not that the application is healthy."""
    hops: List[Dict[str, Any]] = []
    current = url
    result: Dict[str, Any] = {"url": url, "ok": False, "hops": hops}
    for _ in range(max_redirects + 1):
        try:
            t = validate_target(current, allow_private, allowed_ports)
        except BlockedTarget as e:
            result.update({"error_class": "BLOCKED", "error": str(e)})
            return result
        ip = t["addresses"][0]
        ctx = _tls_context()
        conn = (_PinnedHTTPSConnection(t["host"], t["port"], ip, timeout, ctx) if t["scheme"] == "https"
                else _PinnedHTTPConnection(t["host"], t["port"], ip, timeout))
        hop: Dict[str, Any] = {"url": current, "resolved_ip": ip, "dns_ms": t["dns_ms"]}
        t0 = time.perf_counter()
        try:
            conn.connect()
            hop["connect_ms"] = round((time.perf_counter() - t0) * 1000, 2)
            if t["scheme"] == "https":
                hop["tls"] = _cert_info(conn.sock)
            conn.request(method, t["path"], headers={"User-Agent": "rcai-diagnostics/3", **(headers or {})})
            resp = conn.getresponse()
            hop["ttfb_ms"] = round((time.perf_counter() - t0) * 1000, 2)
            body = resp.read(65536)
            present = {h: resp.getheader(h) is not None for h in SECURITY_HEADERS}
            present["content-security-policy"] |= _has_meta_policy(resp.getheader("Content-Type"), body)
            hop.update({"status": resp.status, "total_ms": round((time.perf_counter() - t0) * 1000, 2),
                        "bytes_read": len(body), "content_type": resp.getheader("Content-Type"),
                        "security_headers": present,
                        "csp_test_mode": resp.getheader("Content-Security-Policy-Report-Only") is not None,
                        "server": resp.getheader("Server")})
            hops.append(hop)
            if resp.status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
                current = urljoin(current, resp.getheader("Location"))
                continue
            result.update({"ok": 200 <= resp.status < 400, "status": resp.status, "final_url": current,
                           "total_ms": round(sum(h.get("total_ms", 0) for h in hops), 2), "body_sample": body[:300].decode("utf-8", "replace")})
            return result
        except ssl.SSLCertVerificationError as e:
            hop["tls"] = {"valid": False, "error": e.verify_message}
            hops.append(hop)
            result.update({"error_class": "TLS_INVALID", "error": e.verify_message})
            return result
        except (socket.timeout, TimeoutError):
            hops.append(hop)
            result.update({"error_class": "TIMEOUT", "error": f"no response within {timeout}s"})
            return result
        except (ConnectionRefusedError, ConnectionResetError, OSError) as e:
            hops.append(hop)
            result.update({"error_class": "CONNECTION_REFUSED", "error": str(e)})
            return result
        finally:
            conn.close()
    result.update({"error_class": "TOO_MANY_REDIRECTS", "error": f"more than {max_redirects} redirects"})
    return result
