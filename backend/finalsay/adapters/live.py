"""Public, rate-limited adapters for the supported official notice sources.

Only explicitly supported institutional hosts can be fetched.
Configured URLs, every redirect and every discovered document are checked
against the source adapter's host allowlist and public-IP policy to limit SSRF.
"""

from __future__ import annotations

import hashlib
import html
import http.client
import ipaddress
import json
import re
import socket
import ssl
from threading import Event, Thread
import time
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener
import zlib

from finalsay.adapters.base import InstitutionAdapter, RawNotice
from finalsay import config

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
MAX_HTML_BYTES = 20_000_000
MAX_JSON_BYTES = 3_000_000
MAX_PDF_BYTES = 40_000_000
MAX_NOTICES_PER_SOURCE = 250
MAX_CATALOG_SNAPSHOT_PAGES = 500
CATALOG_SNAPSHOT_PAGES_PER_POLL = 5
MAX_REQUEST_ATTEMPTS = 3
MIN_REQUEST_INTERVAL = 0.5
MAX_RESPONSE_SECONDS = 45
MAX_PDF_RESPONSE_SECONDS = 90
MAX_CONNECT_RESPONSE_SECONDS = 18
MAX_PDF_OPEN_TIMEOUT_SECONDS = 30
RESPONSE_CHUNK_BYTES = 64 * 1024
DEFAULT_REQUEST_TIMEOUT = 45
DNS_LOOKUP_TIMEOUT_SECONDS = 5
DNS_LOOKUP_ATTEMPTS = 3
DNS_CACHE_TTL_SECONDS = 300
NITJ_HOSTS = {"nitj.ac.in", "www.nitj.ac.in", "v1.nitj.ac.in"}
IITB_HOSTS = {"acad.iitb.ac.in"}
VTU_HOSTS = {"vtu.ac.in", "www.vtu.ac.in"}
DU_HOSTS = {"exam.du.ac.in", "misc.exam.du.ac.in", "du.ac.in", "www.du.ac.in"}
MUMBAI_HOSTS = {"mu.ac.in", "www.mu.ac.in"}
THAPAR_HOSTS = {"thapar.edu", "www.thapar.edu"}
THAPAR_NOTICE_BOARDS = (
    "https://www.thapar.edu/students/pages/dean-academics-notice-board",
    "https://www.thapar.edu/students/pages/student-notices",
    "https://www.thapar.edu/students/pages/dean-student-notice-board",
    "https://www.thapar.edu/students/pages/scholarships",
    "https://www.thapar.edu/students/pages/notifications-for-awards-award-criteria",
)
THAPAR_LATEST_UPDATES_URL = "https://www.thapar.edu/misces/latestupdated"
THAPAR_SCHOLARSHIP_LIMIT = 15
THAPAR_LATEST_SUBPAGE_LIMIT = 12
_THAPAR_SKIPPED_LATEST_SLUGS = {
    "faculty-opening",
    "jrf-pa-openings",
    "360-virtual-tour",
    "nirf-data",
}
_PUBLICATION_DATE_RE = re.compile(
    r"\b(?:publication\s+date|published(?:\s+on)?|issued\s+on|date\s+of\s+issue|"
    r"notice\s+date|dated|(?<!last\s)(?<!due\s)(?<!closing\s)(?<!expiry\s)date)\s*[:\-]?\s*"
    r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./]\d{1,2}[./]\d{2,4}|"
    r"\d{1,2}\s*(?:st|nd|rd|th)?[./ -][A-Za-z]{3,9}\.?[.,/ -]\d{2,4}|"
    r"[A-Za-z]{3,9}\.?\s+\d{1,2}\s*(?:st|nd|rd|th)?,?\s+\d{4})",
    re.IGNORECASE,
)
_LISTING_DATE_RE = re.compile(
    r"\b(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}|"
    r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}(?:,\s+\d{1,2}:\d{2}\s*[AP]M)?)\b",
    re.IGNORECASE,
)


def _site_domain(host: str) -> str:
    return host.removeprefix("www.").removeprefix("v1.")


class SourceFetchError(RuntimeError):
    """A configured source could not be fetched safely or reliably."""


class SourceNotModified(RuntimeError):
    """The source confirmed that a previously fetched document is unchanged."""


def _read_bounded_response(
    response, max_bytes: int, *, clock=time.monotonic, max_seconds: int | None = None
) -> bytes:
    """Read a response with both a byte cap and an overall wall-clock bound."""
    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                raise SourceFetchError(f"response exceeded {max_bytes} bytes")
        except ValueError:
            pass

    budget = max_seconds if max_seconds is not None else (
        MAX_PDF_RESPONSE_SECONDS if max_bytes >= 5_000_000 else MAX_RESPONSE_SECONDS
    )
    deadline = clock() + budget
    chunks: list[bytes] = []
    total = 0
    socket_file = getattr(response, "fp", None)
    raw_socket = getattr(getattr(socket_file, "raw", None), "_sock", None)
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            raise SourceFetchError(
                f"response exceeded {budget}-second time limit"
            )
        if raw_socket is not None:
            # urllib can leave a closed socket object attached to a response
            # whose body is already buffered (for example after a server
            # sends ``Connection: close``).  Calling settimeout() on that
            # object raises EBADF before we can consume the buffered body.
            # Keep the socket timeout for live connections, but treat a
            # closed/invalid socket as already detached from network I/O.
            try:
                if raw_socket.fileno() >= 0:
                    raw_socket.settimeout(min(25.0, remaining))
            except (OSError, ValueError):
                pass
        chunk = response.read(min(RESPONSE_CHUNK_BYTES, max_bytes + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > max_bytes:
            raise SourceFetchError(f"response exceeded {max_bytes} bytes")
    raw_bytes = b"".join(chunks)
    encoding = str((getattr(response, "headers", None) or {}).get("Content-Encoding") or "").lower().strip()
    if encoding in {"gzip", "x-gzip", "deflate"}:
        wbits = 16 + zlib.MAX_WBITS if "gzip" in encoding else zlib.MAX_WBITS
        try:
            decomp = zlib.decompressobj(wbits)
            out_chunks: list[bytes] = []
            out_total = 0
            for idx in range(0, len(raw_bytes), RESPONSE_CHUNK_BYTES):
                piece = decomp.decompress(
                    raw_bytes[idx : idx + RESPONSE_CHUNK_BYTES],
                    max_bytes + 1 - out_total,
                )
                out_chunks.append(piece)
                out_total += len(piece)
                if decomp.unconsumed_tail or out_total > max_bytes:
                    raise SourceFetchError(f"response exceeded {max_bytes} bytes")
            tail = decomp.flush()
            if out_total + len(tail) > max_bytes:
                raise SourceFetchError(f"response exceeded {max_bytes} bytes")
            out_chunks.append(tail)
            return b"".join(out_chunks)
        except SourceFetchError:
            raise
        except zlib.error as exc:
            raise SourceFetchError(f"request failed: invalid compressed response ({exc})") from exc
    return raw_bytes


def _host_is_public(host: str) -> bool:
    if not config.get_settings().live_polling_allowed:
        raise SourceFetchError("Live sources are unavailable in offline mode")
    if not host or host.lower() in {"localhost", "localhost.localdomain"}:
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        pass
    answer = None
    last_error: OSError | None = None
    for attempt in range(DNS_LOOKUP_ATTEMPTS):
        resolved = Event()
        result: list[object] = []

        def resolve(host_name: str = host, result=result, resolved=resolved) -> None:
            try:
                result.append(socket.getaddrinfo(host_name, 443, type=socket.SOCK_STREAM))
            except OSError as exc:
                result.append(exc)
            finally:
                resolved.set()

        # getaddrinfo has no portable timeout parameter. Resolve on a daemon
        # thread so an unavailable DNS resolver cannot stall API startup.
        Thread(target=resolve, name=f"finalsay-dns-{host}", daemon=True).start()
        if not resolved.wait(DNS_LOOKUP_TIMEOUT_SECONDS) or not result:
            if DNS_LOOKUP_TIMEOUT_SECONDS >= 1.0 and attempt + 1 < DNS_LOOKUP_ATTEMPTS:
                time.sleep(0.25 * (2**attempt))
                continue
            raise SourceFetchError(
                f"DNS lookup timed out for configured source host {host}"
            )
        answer = result[0]
        if not isinstance(answer, OSError):
            last_error = None
            break
        last_error = answer
        if attempt + 1 < DNS_LOOKUP_ATTEMPTS:
            time.sleep(0.25 * (2**attempt))
    if last_error is not None:
        raise SourceFetchError(
            f"could not resolve configured source host {host}: {last_error}"
        ) from last_error
    assert answer is not None
    addresses = {item[4][0] for item in answer}
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        return False
    return True


def validate_source_url(url: str, allowed_hosts: set[str]) -> str:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise SourceFetchError("source URL must be an HTTPS URL without embedded credentials")
    if parsed.port not in (None, 443):
        raise SourceFetchError("nonstandard source URL ports are not permitted")
    if host not in allowed_hosts:
        raise SourceFetchError("source host is not in this adapter's official-host allowlist")
    if not _host_is_public(host):
        raise SourceFetchError("source host did not resolve exclusively to public IP addresses")
    return host


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


class PublicSiteClient:
    """Small bounded HTTPS client that refuses unsafe hosts and redirects."""

    def __init__(self, allowed_hosts: set[str], user_agent: str = USER_AGENT):
        self.allowed_hosts = allowed_hosts
        self.user_agent = user_agent
        self._robots: dict[str, tuple[bool, object | None]] = {}
        self._robots_errors: dict[str, str] = {}
        self._last_request: dict[str, float] = {}
        self._validated_hosts: dict[str, float] = {}
        self._opener = build_opener(
            HTTPSHandler(context=ssl.create_default_context()), _NoRedirect()
        )

    def _validate_url(self, url: str) -> str:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host or parsed.username or parsed.password:
            raise SourceFetchError("source URL must be an HTTPS URL without embedded credentials")
        if parsed.port not in (None, 443):
            raise SourceFetchError("nonstandard source URL ports are not permitted")
        if host not in self.allowed_hosts:
            raise SourceFetchError("source host is not in this adapter's official-host allowlist")
        cached_at = self._validated_hosts.get(host)
        if cached_at is None or time.monotonic() - cached_at > DNS_CACHE_TTL_SECONDS:
            if not _host_is_public(host):
                raise SourceFetchError("source host did not resolve exclusively to public IP addresses")
            self._validated_hosts[host] = time.monotonic()
        return host

    def _wait_for_host(self, host: str) -> None:
        now = time.monotonic()
        previous = self._last_request.get(host)
        if previous is not None and now - previous < MIN_REQUEST_INTERVAL:
            time.sleep(MIN_REQUEST_INTERVAL - (now - previous))
        self._last_request[host] = time.monotonic()

    def _opener_for_url(self, url: str):
        settings = config.get_settings()
        proxy_url = (settings.scrape_proxy_url or "").strip()
        if not proxy_url:
            return self._opener
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
        scoped = {h.strip().lower() for h in (settings.scrape_proxy_hosts or "").split(",") if h.strip()}
        if scoped and host not in scoped:
            return self._opener
        return build_opener(
            ProxyHandler({"https": proxy_url, "http": proxy_url}),
            HTTPSHandler(context=ssl.create_default_context()),
            _NoRedirect(),
        )

    def _single_get(self, url: str, max_bytes: int, request_headers: dict[str, str] | None = None):
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/json,application/pdf,*/*;q=0.5",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate" if max_bytes < 5_000_000 else "identity",
        }
        headers.update(request_headers or {})
        request = Request(
            url,
            headers=headers,
            method="GET",
        )
        try:
            settings = config.get_settings()
            connect_timeout = max(
                5, int(getattr(settings, "scrape_connect_timeout_seconds", MAX_CONNECT_RESPONSE_SECONDS))
            )
            open_timeout = (
                connect_timeout
                if max_bytes < 5_000_000
                else MAX_PDF_OPEN_TIMEOUT_SECONDS
            )
            response = self._opener_for_url(url).open(request, timeout=open_timeout)
        except HTTPError as exc:
            with exc:
                return exc.code, exc.headers, exc.read(4096)
        except (URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise SourceFetchError(f"request failed: {exc}") from exc
        with response:
            try:
                body = _read_bounded_response(response, max_bytes)
            except SourceFetchError:
                # Size and overall-time bounds are deterministic safeguards;
                # retrying them would only repeat the same unsafe download.
                raise
            except (URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                # A connection can fail after headers arrive (including
                # Errno 9 from a closed/invalid response socket). Normalize
                # stream failures so the bounded retry policy handles them
                # like failures raised while opening the connection.
                raise SourceFetchError(
                    f"request failed while reading response: {exc}"
                ) from exc
            return response.status, response.headers, body

    def _get_with_retries(
        self,
        url: str,
        max_bytes: int,
        host: str,
        request_headers: dict[str, str] | None = None,
    ):
        """Retry transient transport failures and rate/server errors twice."""
        transient_statuses = {429, 500, 502, 503, 504}
        timeout_budget_deadline = time.monotonic() + MAX_RESPONSE_SECONDS
        for attempt in range(MAX_REQUEST_ATTEMPTS):
            self._wait_for_host(host)
            try:
                if request_headers is None:
                    status, headers, body = self._single_get(url, max_bytes)
                else:
                    status, headers, body = self._single_get(
                        url, max_bytes, request_headers
                    )
            except SourceFetchError as exc:
                # Size-limit and validation errors are deterministic and must
                # not trigger another download. Timeout failures use one fast
                # retry within the 45-second per-URL budget so unreachable hosts
                # do not stall an entire poll cycle.
                is_timeout = "timed out" in str(exc).lower()
                max_attempts = 2 if is_timeout else MAX_REQUEST_ATTEMPTS
                if (
                    not str(exc).startswith("request failed")
                    or attempt + 1 >= max_attempts
                    or (is_timeout and time.monotonic() >= timeout_budget_deadline)
                ):
                    raise
                delay = min(2.0, 0.5 * (2**attempt))
                time.sleep(delay)
                continue
            if status not in transient_statuses or attempt + 1 == MAX_REQUEST_ATTEMPTS:
                return status, headers, body
            retry_after = headers.get("Retry-After", "")
            try:
                delay = min(5.0, max(0.0, float(retry_after)))
            except (TypeError, ValueError):
                delay = min(2.0, 0.5 * (2**attempt))
            time.sleep(delay)
        raise AssertionError("retry loop exited unexpectedly")

    def _robots_allows(self, url: str, host: str) -> bool:
        cached_error = self._robots_errors.get(host)
        if cached_error is not None:
            raise SourceFetchError(cached_error)
        cached = self._robots.get(host)
        if cached is None:
            robots_url = f"https://{host}/robots.txt"
            current = robots_url
            try:
                status, headers, body = self._get_with_retries(current, 256_000, host)
            except SourceFetchError as exc:
                self._robots_errors[host] = str(exc)
                raise
            for _ in range(3):
                if status not in (301, 302, 303, 307, 308):
                    break
                destination_url = urljoin(current, headers.get("Location", ""))
                destination = urlsplit(destination_url)
                canonical_host = _site_domain(host)
                if (
                    destination.scheme == "https"
                    and destination.hostname == canonical_host
                    and destination.path in {"", "/"}
                ):
                    # A site's robots endpoint may redirect to its homepage;
                    # that is not a published policy file.
                    status, headers, body = 200, {"Content-Type": "text/html"}, b"<html>robots endpoint redirects to homepage</html>"
                    break
                destination_host = (destination.hostname or "").lower().rstrip(".")
                if (
                    destination.scheme != "https"
                    or destination_host not in self.allowed_hosts
                    or destination.path != "/robots.txt"
                ):
                    status = 403
                    break
                try:
                    self._validate_url(destination_url)
                except SourceFetchError:
                    status = 403
                    break
                current = destination_url
                status, headers, body = self._get_with_retries(current, 256_000, destination_host)
            body_prefix = body.lstrip()[:32].lower()
            is_html = (
                "text/html" in headers.get("Content-Type", "").lower()
                or body_prefix.startswith((b"<!doctype html", b"<html"))
            )
            if status == 200 and not is_html:
                from urllib.robotparser import RobotFileParser

                parser = RobotFileParser(robots_url)
                parser.parse(body.decode("utf-8", "replace").splitlines())
                cached = (True, parser)
            elif status in (301, 302, 303, 307, 308):
                destination = urlsplit(urljoin(current, headers.get("Location", "")))
                canonical_host = _site_domain(host)
                if (
                    destination.scheme == "https"
                    and destination.hostname == canonical_host
                    and destination.path in {"", "/"}
                ):
                    # NITJ redirects robots.txt to its homepage instead of
                    # publishing a policy file; no directives are available.
                    cached = (True, None)
                else:
                    cached = (False, None)
            else:
                # A missing/non-robots endpoint has no published disallow rules.
                cached = (status in (200, 404), None)
            self._robots[host] = cached
        permitted, parser = cached
        if not permitted:
            return False
        if parser is None:
            return True
        return bool(parser.can_fetch(self.user_agent.split("/", 1)[0], url))

    def get(
        self,
        url: str,
        max_bytes: int,
        *,
        check_robots: bool = True,
        request_headers: dict[str, str] | None = None,
        allow_not_modified: bool = False,
    ):
        current = url
        original_host = self._validate_url(current)
        if check_robots and not self._robots_allows(current, original_host):
            raise SourceFetchError("robots.txt disallows this source URL or could not be read")
        checked_robots_hosts = {original_host}
        for _ in range(4):
            host = self._validate_url(current)
            if check_robots and host not in checked_robots_hosts:
                if not self._robots_allows(current, host):
                    raise SourceFetchError("robots.txt disallows this redirect target or could not be read")
                checked_robots_hosts.add(host)
            status, headers, body = self._get_with_retries(
                current, max_bytes, host, request_headers
            )
            if status in (301, 302, 303, 307, 308):
                location = headers.get("Location")
                if not location:
                    raise SourceFetchError(f"HTTP {status} redirect did not include a destination")
                current = urljoin(current, location.strip().replace(" ", "%20"))
                continue
            if status == 304 and allow_not_modified:
                raise SourceNotModified(current)
            if status < 200 or status >= 300:
                raise SourceFetchError(f"source returned HTTP {status}")
            return current, headers, body
        raise SourceFetchError("source exceeded the redirect limit")


class _ThaparNoticeLinks(HTMLParser):
    """Read links from the NOTICE section on Thapar's public notice pages.

    Thapar uses both heading-based ordered lists (the Dean of Academic Affairs
    page) and a plain NOTICE label followed by an unordered list (Student
    Notices). Keep the capture limited to that section so footer/navigation
    links are not treated as notices.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._heading = False
        self._heading_text: list[str] = []
        self._pending_notice_list = False
        self._nav_depth = 0
        self._list_depth = 0
        self._list_tag: str | None = None
        self._anchor: tuple[str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        attrs_map = dict(attrs)
        lower = tag.lower()
        if lower == "nav":
            self._nav_depth += 1
        elif lower in {"h2", "h3", "h4"} and not self._nav_depth:
            self._heading = True
            self._heading_text = []
        elif lower in {"ol", "ul"} and not self._nav_depth and self._pending_notice_list and self._list_depth == 0:
            self._list_depth = 1
            self._list_tag = lower
            self._pending_notice_list = False
        elif lower in {"ol", "ul"} and self._list_depth:
            self._list_depth += 1
        elif lower == "a" and self._list_depth and not self._nav_depth and self._anchor is None:
            self._anchor = (attrs_map.get("href", ""), [])

    def handle_data(self, data: str):
        if self._nav_depth:
            return
        if self._heading:
            self._heading_text.append(data)
        # On /students/pages/student-notices the section label is a plain text
        # node (NOTICE), not an h2/h3/h4 element.
        if not self._list_depth and " ".join(data.split()).upper() in {"NOTICE", "NOTICES"}:
            self._pending_notice_list = True
        if self._anchor is not None:
            self._anchor[1].append(data)

    def handle_endtag(self, tag: str):
        lower = tag.lower()
        if lower == "nav" and self._nav_depth:
            self._nav_depth -= 1
        elif lower in {"h2", "h3", "h4"} and self._heading:
            heading = " ".join(" ".join(self._heading_text).split()).upper()
            self._pending_notice_list = heading in {"NOTICES", "NOTICE"}
            self._heading = False
        elif lower == "a" and self._anchor is not None:
            href, text = self._anchor
            title = " ".join(" ".join(text).split())
            if href and title:
                self.links.append((href, title))
            self._anchor = None
        elif lower in {"ol", "ul"} and self._list_depth:
            self._list_depth -= 1
            if self._list_depth == 0:
                self._list_tag = None


class _ThaparBodyDocumentLinks(HTMLParser):
    """Extract links from Thapar's main content block (``div.txt-wrap`` or non-chrome body).

    Used for companion pages such as Scholarships, Awards Notifications, and
    ``/misces/latestupdated`` -> ``/misces/latestpages/...`` that do not place
    every attachment inside a single ``NOTICE`` list.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.heading: str | None = None
        self.last_updated: str | None = None
        self._skip_depth = 0
        self._saw_txt_wrap = False
        self._txt_wrap_depth = 0
        self._in_heading = False
        self._heading_parts: list[str] = []
        self._anchor: tuple[str, list[str]] | None = None

    def handle_comment(self, data: str):
        if self.last_updated is None:
            match = re.search(r"Last\s+Updated\s*:\s*([A-Za-z0-9,\s/-]+)", data, re.IGNORECASE)
            if match:
                candidate = " ".join(match.group(1).split()).strip()
                if candidate and "1970" not in candidate:
                    self.last_updated = candidate

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        lower = tag.lower()
        attrs_map = dict(attrs)
        if lower in {"nav", "header", "footer"}:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        classes = set((attrs_map.get("class") or "").split())
        if lower == "div":
            if self._txt_wrap_depth > 0:
                self._txt_wrap_depth += 1
            elif "txt-wrap" in classes:
                self._saw_txt_wrap = True
                self._txt_wrap_depth = 1
        if lower == "h2" and "inr-hd" in classes and not self._in_heading:
            self._in_heading = True
            self._heading_parts = []
        elif lower == "a" and self._anchor is None:
            if self._saw_txt_wrap and self._txt_wrap_depth == 0:
                return
            href = attrs_map.get("href", "").strip()
            title = (attrs_map.get("title") or attrs_map.get("aria-label") or "").strip()
            self._anchor = (href, [title] if title else [])

    def handle_data(self, data: str):
        if self._skip_depth:
            return
        if self._in_heading:
            self._heading_parts.append(data)
        if self._anchor is not None:
            self._anchor[1].append(data)

    def handle_endtag(self, tag: str):
        lower = tag.lower()
        if lower in {"nav", "header", "footer"} and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if lower == "h2" and self._in_heading:
            self._in_heading = False
            heading_text = " ".join(" ".join(self._heading_parts).split()).strip()
            if heading_text:
                self.heading = heading_text
        elif lower == "a" and self._anchor is not None:
            href, text = self._anchor
            title = " ".join(" ".join(text).split()).lstrip("•·- \t")
            if href:
                self.links.append((href, title))
            self._anchor = None
        elif lower == "div" and self._txt_wrap_depth > 0:
            self._txt_wrap_depth -= 1


class _PdfNoticeLinks(HTMLParser):
    """Collect titled PDF links from a configured official notice page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._anchor: tuple[str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        if tag.lower() == "a":
            self._anchor = (dict(attrs).get("href", ""), [])

    def handle_data(self, data: str):
        if self._anchor is not None:
            self._anchor[1].append(data)

    def handle_endtag(self, tag: str):
        if tag.lower() == "a" and self._anchor is not None:
            href, text = self._anchor
            title = " ".join(" ".join(text).split())
            if href and title:
                self.links.append((href, title))
            self._anchor = None


class _CatalogRows(HTMLParser):
    """Extract notice links with nearby table/article text and pagination links."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, str, str]] = []
        self.pages: list[str] = []
        self._container: str | None = None
        self._container_depth = 0
        self._container_text: list[str] = []
        self._container_dates: list[str] = []
        self._anchors: list[tuple[str, list[str]]] = []
        self._anchor: tuple[str, list[str]] | None = None
        self._standalone_item = False

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        attrs_map = dict(attrs)
        lower = tag.lower()
        if lower in {"tr", "article"}:
            if self._container is None:
                self._container = lower
                self._container_depth = 1
                self._container_text = []
                self._container_dates = []
                self._anchors = []
            elif self._container == lower:
                self._container_depth += 1
        if lower == "a":
            href = attrs_map.get("href", "").strip()
            title = (attrs_map.get("title") or attrs_map.get("aria-label") or "").strip()
            if self._container is not None:
                self._anchor = (href, [title] if title else [])
            elif href:
                rel = attrs_map.get("rel", "").lower()
                classes = attrs_map.get("class", "").lower().split()
                if "next" in rel or re.search(r"(?:/page/\d+|[?&](?:page|offset)=\d+)", href):
                    self.pages.append(href)
                elif "list-group-item" in classes:
                    self._anchor = (href, [title] if title else [])
                    self._standalone_item = True
        if self._container is not None and lower == "time":
            date_value = attrs_map.get("datetime", "").strip()
            if date_value:
                self._container_dates.append(date_value)

    def handle_data(self, data: str):
        clean = " ".join(data.split())
        if not clean:
            return
        if self._container is not None:
            self._container_text.append(clean)
        if self._anchor is not None:
            self._anchor[1].append(clean)

    def handle_endtag(self, tag: str):
        lower = tag.lower()
        if lower == "a" and self._anchor is not None:
            href, title_parts = self._anchor
            title = " ".join(" ".join(title_parts).split())
            if href and self._standalone_item and self._container is None:
                self.items.append((href, title, title))
            elif href:
                self._anchors.append((href, title))
            self._anchor = None
            self._standalone_item = False
        if self._container == lower and lower in {"tr", "article"}:
            self._container_depth -= 1
            if self._container_depth <= 0:
                text = " ".join(" ".join(self._container_text + self._container_dates).split())
                for href, title in self._anchors:
                    self.items.append((href, title or text[:500], text[:2_000]))
                self._container = None
                self._container_text = []
                self._container_dates = []
                self._anchors = []


class _VtuAttachments(HTMLParser):
    """Collect only links in VTU's post-attachments list, ignoring site-menu PDFs."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._inside = False
        self._anchor: tuple[str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        attrs_map = dict(attrs)
        if tag.lower() == "ul" and "post-attachments" in attrs_map.get("class", "").split():
            self._inside = True
        elif self._inside and tag.lower() == "a":
            self._anchor = (attrs_map.get("href", ""), [])

    def handle_data(self, data: str):
        if self._anchor is not None:
            self._anchor[1].append(data)

    def handle_endtag(self, tag: str):
        if tag.lower() == "a" and self._anchor is not None:
            href, text = self._anchor
            title = " ".join(" ".join(text).split())
            if href:
                self.links.append((href, title))
            self._anchor = None
        elif tag.lower() == "ul" and self._inside:
            self._inside = False


class _DriveConfirmFormParser(HTMLParser):
    """Extract download confirmation form action and hidden inputs cleanly."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.action: str | None = None
        self.params: dict[str, str] = {}
        self._in_form = False

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        attrs_map = dict(attrs)
        lower = tag.lower()
        if lower == "form":
            action = (attrs_map.get("action") or "").strip()
            if action:
                self.action = action
                self.params = {}
                self._in_form = True
        elif self._in_form and lower == "input":
            if (attrs_map.get("type") or "").strip().lower() == "hidden":
                name = (attrs_map.get("name") or "").strip()
                if name:
                    self.params[name] = attrs_map.get("value") or ""

    def handle_endtag(self, tag: str):
        if tag.lower() == "form" and self._in_form:
            self._in_form = False


class _MumbaiHtmlFragmentParser(HTMLParser):
    """Extract clean text and anchor hrefs from a Mumbai DataTables HTML cell."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text_parts: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        if tag.lower() == "a":
            href = (dict(attrs).get("href") or "").strip()
            if href:
                self.links.append(href)

    def handle_data(self, data: str):
        clean = " ".join(data.split())
        if clean:
            self.text_parts.append(clean)


def _strip_html_fragment(fragment: object) -> tuple[str, list[str]]:
    parser = _MumbaiHtmlFragmentParser()
    parser.feed(str(fragment or ""))
    return " ".join(parser.text_parts).strip(), parser.links


class _MumbaiCircularRows(HTMLParser):
    """Extract structured circular-table fields from Mumbai's public register."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, str, str, str, str]] = []
        self._in_row = False
        self._in_cell = False
        self._cells: list[list[str]] = []
        self._current_cell: list[str] = []
        self._anchor: tuple[str, list[str]] | None = None
        self._row_links: list[str] = []

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        attrs_map = dict(attrs)
        lower = tag.lower()
        if lower == "tr":
            self._in_row = True
            self._in_cell = False
            self._cells = []
            self._row_links = []
        elif lower == "td" and self._in_row:
            if self._in_cell:
                self._cells.append(self._current_cell)
            self._in_cell = True
            self._current_cell = []
        elif lower == "a" and self._in_row:
            self._anchor = (attrs_map.get("href", ""), [])

    def handle_data(self, data: str):
        clean = " ".join(data.split())
        if self._in_cell and clean:
            self._current_cell.append(clean)
        if self._anchor is not None:
            self._anchor[1].append(clean)

    def handle_endtag(self, tag: str):
        lower = tag.lower()
        if lower == "a" and self._anchor is not None:
            href, _text = self._anchor
            if href:
                self._row_links.append(href)
            self._anchor = None
        elif lower == "td" and self._in_cell:
            self._cells.append(self._current_cell)
            self._in_cell = False
        elif lower == "tr" and self._in_row:
            if self._in_cell:
                self._cells.append(self._current_cell)
                self._in_cell = False
            cells = [" ".join(cell).strip() for cell in self._cells]
            if len(cells) >= 5 and len(self._row_links) >= 1:
                title, code, date = cells[2], cells[3], cells[4]
                if code and title and code.lower() not in {"unique code", "code"}:
                    department = cells[1] if len(cells) > 1 else ""
                    chosen_link = next(
                        (link for link in reversed(self._row_links) if ".pdf" in link.lower()),
                        self._row_links[-1],
                    )
                    self.items.append((chosen_link, title, code, date, department))
            self._in_row = False


def _listing_date(text: str) -> str | None:
    """Extract a date displayed as catalog metadata rather than notice content."""
    explicit = _publication_date(text)
    if explicit:
        return explicit
    matches = list(_LISTING_DATE_RE.finditer(text[:2_000]))
    if not matches:
        return None
    # DU notice rows often include the deadline in the title and the portal's
    # actual posted timestamp at the end. Prefer that timestamp so a deadline
    # is not displayed or stored as the notice's publication date.
    timestamps = [
        match for match in matches
        if re.search(r",\s*\d{1,2}:\d{2}\s*[AP]M\b", match.group(1), re.IGNORECASE)
    ]
    selected = timestamps[-1] if timestamps else matches[0]
    return " ".join(selected.group(1).split())


def _pdf_text(data: bytes) -> str:
    from finalsay.services.extraction import text_from_pdf

    try:
        return text_from_pdf(
            data,
            max_ocr_pages=3,
            ocr_budget_seconds=20.0,
            fast_ocr=True,
        )[:30_000]
    except TypeError:
        return text_from_pdf(data)[:30_000]


def _publication_date(text: str) -> str | None:
    """Extract an explicitly labelled publication/issue date, not event dates."""
    # OCR can render the superscript ordinal in a labelled date as a quote.
    header = re.sub(r'(\b\d{1,2})["”](?=\s+[A-Za-z]{3,9}\s+\d{4}\b)', r'\1', text[:2_000])
    match = _PUBLICATION_DATE_RE.search(header)
    return " ".join(match.group(1).split()) if match else None


class _LiveAdapter(InstitutionAdapter):
    slug: str
    name: str
    base_url: str
    source_url: str
    allowed_hosts: set[str]
    errors: list[str]

    def __init__(self, slug: str, name: str, source_url: str, allowed_hosts: set[str]):
        self.slug = slug
        self.name = name
        self.source_url = source_url
        self.base_url = f"https://{next(iter(allowed_hosts))}"
        self.allowed_hosts = allowed_hosts
        self.errors = []
        self.not_modified_count = 0
        self.backfill_cursor: str | None = None
        self.backfill_complete = False
        self.backfill_next_cursor: str | None = None
        self.source_snapshot_keys: set[str] = set()
        self.source_snapshot_complete = False
        self.snapshot_cursor: str | None = None
        self.source_snapshot_cursor: str | None = None
        self._drive_access_token: str | None = None
        self.document_validators: dict[str, dict[str, str | None]] = {}
        self.source_listing_count = 0
        self._last_document_not_modified = False
        self._last_post_not_modified = False
        self.client = PublicSiteClient(allowed_hosts)

    @staticmethod
    def _drive_file_id(url: str) -> str | None:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != "drive.google.com" or parsed.username or parsed.password:
            return None
        match = re.fullmatch(r"/file/d/([A-Za-z0-9_-]+)/view/?", parsed.path)
        return match.group(1) if match else None

    @staticmethod
    def _is_google_drive_media_host(host: str) -> bool:
        return host in {"drive.google.com", "drive.usercontent.google.com"} or host.endswith(
            ".googleusercontent.com"
        )

    def _build_drive_raw_notice(
        self,
        url: str,
        title: str,
        date: str | None,
        data: bytes,
        source_etag: str | None,
        source_last_modified: str | None,
    ) -> RawNotice:
        try:
            body = _pdf_text(data)
        except Exception:
            body = ""
        publication_date = date or _publication_date(body)
        fields = [f"Issued by: {self.name}", f"Subject: {title}"]
        if body:
            fields.append(body)
        return RawNotice(
            text="\n".join(fields),
            source_url=url,
            institution_slug=self.slug,
            external_id=url,
            metadata={
                "title": title[:500],
                "source_date": publication_date,
                "attachment_url": url,
                "extraction_quality": "extracted" if body else "unextractable",
                "source_content_sha256": hashlib.sha256(data).hexdigest(),
                "source_etag": source_etag,
                "source_last_modified": source_last_modified,
            },
        )

    def _public_drive_get(
        self, start_url: str, validators: dict[str, str | None]
    ) -> tuple[dict[str, str], bytes]:
        opener = build_opener(
            HTTPSHandler(context=ssl.create_default_context()), _NoRedirect()
        )
        req_headers: dict[str, str] = {"User-Agent": USER_AGENT}
        if validators.get("etag"):
            req_headers["If-None-Match"] = validators["etag"]
        if validators.get("last_modified"):
            req_headers["If-Modified-Since"] = validators["last_modified"]
        current = start_url
        for _hop in range(5):
            parsed = urlsplit(current)
            host = (parsed.hostname or "").lower().rstrip(".")
            if (
                parsed.scheme != "https"
                or parsed.username
                or parsed.password
                or not self._is_google_drive_media_host(host)
                or not _host_is_public(host)
            ):
                raise SourceFetchError("Google Drive redirected outside allowed public hosts")
            headers = req_headers if current == start_url else {"User-Agent": USER_AGENT}
            req = Request(current, headers=headers, method="GET")
            try:
                response = opener.open(req, timeout=DEFAULT_REQUEST_TIMEOUT)
            except HTTPError as exc:
                with exc:
                    if exc.code in {301, 302, 303, 307, 308}:
                        location = exc.headers.get("Location")
                        if not location:
                            raise SourceFetchError("Google Drive redirect missing destination") from exc
                        current = urljoin(current, location.strip())
                        continue
                    if exc.code == 304 and validators:
                        raise SourceNotModified(current) from exc
                    if exc.code in {401, 403}:
                        raise SourceFetchError(
                            "Google Drive denied public read access; configure FINALSAY_GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE or share publicly"
                        ) from exc
                    if exc.code == 404:
                        raise SourceFetchError("Google Drive returned HTTP 404 for the linked official PDF") from exc
                    raise SourceFetchError(f"Google Drive returned HTTP {exc.code}") from exc
            except (URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
                raise SourceFetchError(f"Google Drive request failed: {exc}") from exc
            with response:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        raise SourceFetchError("Google Drive redirect missing destination")
                    current = urljoin(current, location.strip())
                    continue
                if response.status == 304 and validators:
                    raise SourceNotModified(current)
                if response.status != 200:
                    raise SourceFetchError(f"Google Drive returned HTTP {response.status}")
                data = _read_bounded_response(response, MAX_PDF_BYTES)
                return dict(response.headers.items()), data
        raise SourceFetchError("Google Drive redirect limit exceeded")

    def _drive_pdf(self, url: str, title: str, date: str | None = None):
        """Download a catalog-linked Drive PDF through public export or Google's read-only API."""
        self._last_document_not_modified = False
        file_id = self._drive_file_id(url)
        if self.slug != "university-of-delhi" or not file_id:
            return None
        if not config.get_settings().live_polling_allowed:
            raise SourceFetchError("Live sources are unavailable in offline mode")

        validators = self.document_validators.get(url, {})
        credential_file = config.get_settings().google_drive_service_account_file
        if not credential_file:
            try:
                public_target = f"https://drive.google.com/uc?export=download&id={file_id}"
                headers, data = self._public_drive_get(public_target, validators)
                if not data.startswith(b"%PDF-") and b"%PDF-" not in data[:1024]:
                    body_text = data.decode("utf-8", "replace")
                    form_parser = _DriveConfirmFormParser()
                    form_parser.feed(body_text)
                    if form_parser.action and form_parser.params:
                        confirm_url = f"{form_parser.action}?{urlencode(form_parser.params)}"
                        headers, data = self._public_drive_get(confirm_url, {})
                if not data or (not data.startswith(b"%PDF-") and b"%PDF-" not in data[:1024]):
                    raise SourceFetchError("Google Drive response was not a readable PDF")
                return self._build_drive_raw_notice(
                    url,
                    title,
                    date,
                    data,
                    headers.get("ETag") or headers.get("etag"),
                    headers.get("Last-Modified") or headers.get("last-modified"),
                )
            except SourceNotModified:
                self._last_document_not_modified = True
                self.not_modified_count += 1
                return None
            except SourceFetchError as exc:
                self.errors.append(f"{exc}: {url[:200]}")
                return None
            except Exception as exc:  # noqa: BLE001 - one inaccessible Drive file must not stop its source
                self.errors.append(
                    f"Google Drive PDF retrieval failed ({type(exc).__name__}): {str(exc)[:140]}"
                )
                return None
        try:
            if self._drive_access_token is None:
                from google.auth.transport.requests import Request as GoogleAuthRequest
                from google.oauth2.service_account import Credentials

                credentials = Credentials.from_service_account_file(
                    credential_file,
                    scopes=["https://www.googleapis.com/auth/drive.readonly"],
                )
                credentials.refresh(GoogleAuthRequest())
                self._drive_access_token = credentials.token

            import requests

            target = f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media"
            headers = {"Authorization": f"Bearer {self._drive_access_token}"}
            if validators.get("etag"):
                headers["If-None-Match"] = validators["etag"]
            redirected = False
            for attempt in range(4):
                try:
                    response = requests.get(
                        target,
                        headers={} if redirected else headers,
                        stream=True,
                        allow_redirects=False,
                        timeout=(8, 15),
                    )
                except Exception as exc:
                    if attempt < 2:
                        time.sleep(0.5 * (2**attempt))
                        continue
                    raise SourceFetchError(
                        f"Google Drive request failed: {type(exc).__name__}: {str(exc)[:120]}"
                    ) from exc
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    response.close()
                    if not location or attempt >= 3:
                        raise SourceFetchError("Google Drive media redirect was invalid")
                    target = urljoin(target, location)
                    redirect = urlsplit(target)
                    host = (redirect.hostname or "").lower()
                    is_google_media_host = (
                        host == "drive.usercontent.google.com"
                        or host.endswith(".googleusercontent.com")
                    )
                    if redirect.scheme != "https" or not is_google_media_host:
                        raise SourceFetchError("Google Drive redirected outside its media hosts")
                    if not _host_is_public(host):
                        raise SourceFetchError("Google Drive media host did not resolve publicly")
                    redirected = True
                    continue
                if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                    response.close()
                    time.sleep(0.5 * (2**attempt))
                    continue
                if response.status_code == 304 and validators:
                    response.close()
                    self._last_document_not_modified = True
                    self.not_modified_count += 1
                    return None
                if response.status_code != 200:
                    status = response.status_code
                    response.close()
                    if status in {401, 403}:
                        raise SourceFetchError(
                            "Google Drive denied read access; share the official PDF with the "
                            "configured service account or make it publicly readable"
                        )
                    if status == 404:
                        raise SourceFetchError(
                            "Google Drive returned HTTP 404 for the linked official PDF"
                        )
                    raise SourceFetchError(f"Google Drive API returned HTTP {status}")
                with response:
                    content_type = response.headers.get("Content-Type", "").lower()
                    source_etag = response.headers.get("ETag")
                    source_last_modified = response.headers.get("Last-Modified")
                    length = response.headers.get("Content-Length")
                    if length and int(length) > MAX_PDF_BYTES:
                        raise SourceFetchError(f"response exceeded {MAX_PDF_BYTES} bytes")
                    chunks: list[bytes] = []
                    size = 0
                    deadline = time.monotonic() + MAX_RESPONSE_SECONDS
                    for chunk in response.iter_content(chunk_size=RESPONSE_CHUNK_BYTES):
                        if not chunk:
                            continue
                        if time.monotonic() >= deadline:
                            raise SourceFetchError(
                                f"response exceeded {MAX_RESPONSE_SECONDS}-second time limit"
                            )
                        size += len(chunk)
                        if size > MAX_PDF_BYTES:
                            raise SourceFetchError(f"response exceeded {MAX_PDF_BYTES} bytes")
                        chunks.append(chunk)
                    data = b"".join(chunks)
                if not data or ("pdf" not in content_type and not data.startswith(b"%PDF")):
                    raise SourceFetchError("Google Drive response was not a PDF")
                return self._build_drive_raw_notice(
                    url, title, date, data, source_etag, source_last_modified
                )
            raise SourceFetchError("Google Drive media redirect limit exceeded")
        except SourceFetchError as exc:
            self.errors.append(f"{exc}: {url[:200]}")
            return None
        except Exception as exc:  # one inaccessible Drive file must not stop its source
            self.errors.append(
                f"Google Drive PDF retrieval failed ({type(exc).__name__}): {str(exc)[:140]}"
            )
            return None

    def _document(self, url: str, title: str, date: str | None = None, external_id: str | None = None):
        self._last_document_not_modified = False
        try:
            validators = self.document_validators.get(url, {})
            conditional_headers = {}
            if validators.get("etag"):
                conditional_headers["If-None-Match"] = validators["etag"]
            if validators.get("last_modified"):
                conditional_headers["If-Modified-Since"] = validators["last_modified"]
            _final_url, headers, data = self.client.get(
                url,
                MAX_PDF_BYTES,
                request_headers=conditional_headers,
                allow_not_modified=bool(conditional_headers),
            )
        except SourceNotModified:
            self._last_document_not_modified = True
            self.not_modified_count += 1
            return None
        except Exception as exc:  # noqa: BLE001 - one bad attachment must not stop its source
            err_msg = str(exc)
            err_lower = err_msg.lower()
            if "http 404" in err_lower or "http 410" in err_lower or "timed out" in err_lower:
                # Retain catalog metadata as listing-only so dead or stalled links on university portals do not fail the scrape
                fields = [f"Issued by: {self.name}", f"Subject: {title}"]
                return RawNotice(
                    text="\n".join(fields),
                    source_url=url,
                    institution_slug=self.slug,
                    external_id=external_id or url,
                    metadata={
                        "title": title[:500],
                        "source_date": date,
                        "extraction_quality": "listing_only",
                        "attachment_url": url,
                    },
                )
            self.errors.append(
                f"{type(exc).__name__}: {str(exc)[:180]} for attachment {url[:240]}"
            )
            return None
        try:
            content_type = headers.get("Content-Type", "").lower()
            path = urlsplit(url).path.lower()
            body_prefix = data.lstrip()[:64].lower()
            head_sample = data[:1024].lower()
            is_html_body = body_prefix.startswith(
                (b"<!doctype", b"<html", b"<head", b"<body", b"<script", b"<!--")
            ) or (
                "text/html" in content_type
                and not body_prefix.startswith(b"%pdf")
                and any(
                    marker in head_sample
                    for marker in (
                        b"<html",
                        b"<!doctype",
                        b"<head",
                        b"<body",
                        b"<title",
                        b"not found",
                        b"error 404",
                    )
                )
            )
            is_pdf = ("pdf" in content_type or path.endswith(".pdf")) and not is_html_body
            image_suffixes = (".jpg", ".jpeg", ".png")
            is_image = (
                path.endswith(image_suffixes)
                and (content_type.startswith("image/") or "octet-stream" in content_type)
                and not is_html_body
            )
            if not is_pdf and not is_image:
                self.errors.append(f"skipped unsupported notice attachment: {url}")
                return None
            try:
                if is_image:
                    from finalsay.services.extraction import text_from_image

                    body = text_from_image(data, timeout=15)
                else:
                    body = _pdf_text(data)
            except Exception:
                body = ""
            publication_date = date or _publication_date(body)
            fields = [f"Issued by: {self.name}", f"Subject: {title}"]
            if body:
                fields.append(body)
            return RawNotice(
                text="\n".join(fields),
                source_url=_final_url,
                institution_slug=self.slug,
                external_id=external_id or _final_url,
                metadata={
                    "title": title[:500],
                    "source_date": publication_date,
                    "extraction_quality": "extracted" if body else "unextractable",
                    "source_content_sha256": hashlib.sha256(data).hexdigest(),
                    "attachment_url": url,
                    "source_etag": headers.get("ETag"),
                    "source_last_modified": headers.get("Last-Modified"),
                },
            )
        except Exception:  # noqa: BLE001 - one bad PDF must not stop a source
            fields = [f"Issued by: {self.name}", f"Subject: {title}"]
            return RawNotice(
                text="\n".join(fields),
                source_url=_final_url if '_final_url' in locals() else url,
                institution_slug=self.slug,
                external_id=external_id or url,
                metadata={
                    "title": title[:500],
                    "source_date": date,
                    "extraction_quality": "unextractable",
                    "attachment_url": url,
                },
            )


class ThaparNoticeAdapter(_LiveAdapter):
    @staticmethod
    def _is_generic_download_label(label: str) -> bool:
        low = " ".join(label.lower().split())
        return not low or low.startswith(("click here", "download", "view file", "here"))

    def _collect_latest_update_links(
        self,
        seen_pdf_urls: set[str],
        discovered_links: list[tuple[str, str, str | None]],
    ) -> bool:
        """Collect official notice PDFs linked from Thapar's Latest Updates feed."""
        try:
            final_url, headers, body = self.client.get(THAPAR_LATEST_UPDATES_URL, MAX_HTML_BYTES)
        except SourceNotModified:
            return True
        except Exception:
            return False
        content_type = (headers.get("content-type") or headers.get("Content-Type") or "").lower()
        if "application/pdf" in content_type:
            return True
        index_parser = _ThaparBodyDocumentLinks()
        index_parser.feed(body.decode("utf-8", "replace"))

        subpages: list[tuple[str, str]] = []
        seen_subpages: set[str] = set()
        for href, title in index_parser.links:
            clean_href = quote(html.unescape(href).strip(), safe="/%:@?&=+#")
            abs_url = urljoin(final_url, clean_href)
            parsed = urlsplit(abs_url)
            if parsed.hostname not in self.allowed_hosts:
                continue
            path_lower = parsed.path.lower()
            if "/misces/latestpages/" in path_lower:
                slug = path_lower.rstrip("/").rsplit("/", 1)[-1]
                if slug in _THAPAR_SKIPPED_LATEST_SLUGS or abs_url in seen_subpages:
                    continue
                seen_subpages.add(abs_url)
                subpages.append((abs_url, title))
                if len(subpages) >= THAPAR_LATEST_SUBPAGE_LIMIT:
                    break
            elif path_lower.endswith((".pdf", ".jpg", ".jpeg", ".png")) and abs_url not in seen_pdf_urls:
                seen_pdf_urls.add(abs_url)
                discovered_links.append((abs_url, title or "Thapar University Latest Update", index_parser.last_updated))

        all_ok = True
        for sub_url, listing_title in subpages:
            try:
                sub_final, sub_headers, sub_body = self.client.get(sub_url, MAX_HTML_BYTES)
            except SourceNotModified:
                continue
            except Exception:
                all_ok = False
                continue
            sub_ct = (sub_headers.get("content-type") or sub_headers.get("Content-Type") or "").lower()
            if "application/pdf" in sub_ct:
                continue
            sub_parser = _ThaparBodyDocumentLinks()
            sub_parser.feed(sub_body.decode("utf-8", "replace"))
            fallback_title = listing_title or sub_parser.heading or "Thapar University Notice"
            for href, link_title in sub_parser.links:
                clean_href = quote(html.unescape(href).strip(), safe="/%:@?&=+#")
                doc_url = urljoin(sub_final, clean_href)
                if urlsplit(doc_url).hostname not in self.allowed_hosts:
                    continue
                if not doc_url.lower().split("?", 1)[0].endswith((".pdf", ".jpg", ".jpeg", ".png")):
                    continue
                if doc_url in seen_pdf_urls:
                    continue
                seen_pdf_urls.add(doc_url)
                chosen_title = (
                    fallback_title
                    if self._is_generic_download_label(link_title)
                    else link_title
                )
                discovered_links.append((doc_url, chosen_title[:500], sub_parser.last_updated))
        return all_ok

    def fetch(self) -> list[RawNotice]:
        self.errors.clear()
        self.skipped_external_links: list[str] = []
        self.not_modified_count = 0
        self.source_listing_count = 0
        self.source_snapshot_keys = set()
        self.source_snapshot_complete = False

        self.student_board_keys: list[str] = []
        # Gather notice board pages: poll configured source_url first, then companion boards.
        target_urls = [self.source_url]
        for board in THAPAR_NOTICE_BOARDS:
            if board not in target_urls:
                target_urls.append(board)

        discovered_links: list[tuple[str, str, str | None]] = []
        seen_pdf_urls: set[str] = set()
        companion_failed = False

        student_urls: set[str] = set()
        for board_url in target_urls:
            try:
                final_url, headers, body = self.client.get(board_url, MAX_HTML_BYTES)
                content_type = (headers.get("content-type") or headers.get("Content-Type") or "").lower()
                # If a test client returns fixture-pdf for secondary URLs, ignore
                if "application/pdf" in content_type:
                    continue
                decoded = body.decode("utf-8", "replace")
                notice_parser = _ThaparNoticeLinks()
                notice_parser.feed(decoded)
                board_links: list[tuple[str, str]] = list(notice_parser.links)
                body_parser = _ThaparBodyDocumentLinks()
                body_parser.feed(decoded)
                # Structured boards with no NOTICE-list links (e.g. Scholarships,
                # Awards, Dean Student Affairs) expose notice PDFs directly in txt-wrap.
                if not board_links or board_url.endswith(("/scholarships", "/notifications-for-awards-award-criteria", "/dean-student-notice-board")):
                    cap = THAPAR_SCHOLARSHIP_LIMIT if board_url.endswith("/scholarships") else 100
                    existing = {h for h, _t in board_links}
                    added = 0
                    for href, title in body_parser.links:
                        clean_path = href.lower().split("?", 1)[0]
                        if not clean_path.endswith((".pdf", ".jpg", ".jpeg", ".png")):
                            continue
                        if href in existing:
                            continue
                        existing.add(href)
                        board_links.append((href, title or body_parser.heading or "Thapar University Notice"))
                        added += 1
                        if added >= cap:
                            break
                for href, title in board_links:
                    href = quote(html.unescape(href).strip(), safe="/%:@?&=+#")
                    url = urljoin(final_url, href)
                    if urlsplit(board_url).path.rstrip("/") == "/students/pages/student-notices":
                        student_urls.add(url)
                    if url not in seen_pdf_urls:
                        seen_pdf_urls.add(url)
                        discovered_links.append((url, title, body_parser.last_updated if not notice_parser.links else None))
            except SourceNotModified:
                continue
            except Exception as exc:
                if board_url == self.source_url:
                    self.errors.append(f"{board_url}: {exc}")
                else:
                    companion_failed = True

        if not self.errors:
            if not self._collect_latest_update_links(seen_pdf_urls, discovered_links):
                companion_failed = True

        notices = []
        for url, title, date_hint in discovered_links[:MAX_NOTICES_PER_SOURCE]:
            parsed_doc = urlsplit(url)
            if parsed_doc.scheme != "https" or parsed_doc.hostname not in self.allowed_hosts:
                # External short links and legacy plain-HTTP links are intentionally
                # skipped so allowlisted HTTPS scraping stays strict without failing
                # the first-party notice board.
                if parsed_doc.hostname not in self.allowed_hosts:
                    self.skipped_external_links.append(url)
                continue
            if not url.lower().split("?", 1)[0].endswith((".pdf", ".jpg", ".jpeg", ".png")):
                continue
            self.source_listing_count += 1
            self.source_snapshot_keys.add(url)
            if url in student_urls:
                self.student_board_keys.append(url)
            # Thapar lists an obsolete filename for circular AS/AUX/425-B.
            # Keep its listing key stable, even when retrieving the corrected PDF.
            document_url = url
            if url == "https://www.thapar.edu/upload/files/Auxiliary%20Examinations%20August%202025.pdf":
                document_url = "https://www.thapar.edu/upload/files/AuxiliaryExamAugust%202025.pdf"
            notice = self._document(document_url, title, date=date_hint, external_id=url)
            if notice is not None:
                notices.append(notice)
        self.source_snapshot_complete = (
            not companion_failed
            and bool(discovered_links)
            and len(discovered_links) <= MAX_NOTICES_PER_SOURCE
        )
        return notices


class NitjAcademicAdapter(_LiveAdapter):
    @staticmethod
    def _clean_html_desc(raw_desc: str) -> tuple[str, str | None]:
        if not raw_desc:
            return "", None
        parser = _PdfNoticeLinks()
        parser.feed(raw_desc)
        first_doc = next(
            (
                html.unescape(href).strip()
                for href, _t in parser.links
                if html.unescape(href).strip().lower().split("?", 1)[0].endswith((".pdf", ".jpg", ".jpeg", ".png"))
            ),
            None,
        )
        plain = re.sub(r"<[^>]+>", " ", raw_desc)
        plain = html.unescape(plain).replace("\xa0", " ")
        plain = re.sub(r"\s+", " ", plain).strip()
        return plain, first_doc

    def fetch(self) -> list[RawNotice]:
        self.errors.clear()
        self.skipped_external_links: list[str] = []
        self.not_modified_count = 0
        self.source_listing_count = 0
        _final_url, _headers, body = self.client.get(self.source_url, MAX_JSON_BYTES)
        try:
            entries = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SourceFetchError(f"NITJ notice API returned invalid JSON: {exc}") from exc
        if not isinstance(entries, list):
            raise SourceFetchError("NITJ notice API response was not a list")
        self.source_snapshot_keys = set()
        self.source_snapshot_complete = False

        visible_entries: list[dict] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            show_val = entry.get("show")
            if show_val is not None and str(show_val).strip().lower() == "false":
                continue
            visible_entries.append(entry)

        if any(isinstance(e.get("updatedAt") or e.get("createdAt"), str) for e in visible_entries):
            visible_entries.sort(
                key=lambda e: str(e.get("updatedAt") or e.get("createdAt") or ""),
                reverse=True,
            )

        notices = []
        for entry in visible_entries[:MAX_NOTICES_PER_SOURCE]:
            title = html.unescape(str(entry.get("title") or "")).strip()
            raw_url = html.unescape(
                str(entry.get("pdfLink") or entry.get("url") or entry.get("link") or "")
            ).strip()
            desc, desc_doc_url = self._clean_html_desc(str(entry.get("desc") or ""))
            if not raw_url and desc_doc_url:
                raw_url = desc_doc_url
            if not title:
                continue
            external_id = str(entry.get("ref_no") or entry.get("_id") or raw_url or title[:120]).strip()
            raw_date = str(entry.get("date") or "").strip()
            if not raw_date:
                iso_ts = str(entry.get("updatedAt") or entry.get("createdAt") or "").strip()
                raw_date = iso_ts[:10] if len(iso_ts) >= 10 and iso_ts[4:5] == "-" else ""
            date = raw_date or None

            if not raw_url:
                self.source_listing_count += 1
                self.source_snapshot_keys.add(external_id)
                notices.append(
                    RawNotice(
                        text=f"Issued by: {self.name}\nSubject: {title}" + (f"\n{desc}" if desc else ""),
                        source_url=self.source_url,
                        institution_slug=self.slug,
                        external_id=external_id,
                        metadata={
                            "title": title[:500],
                            "source_date": date,
                            "extraction_quality": "listing_only",
                        },
                    )
                )
                continue

            url = urljoin(self.source_url, quote(raw_url, safe="/%:@?&=+#"))
            parsed = urlsplit(url)
            if parsed.hostname not in self.allowed_hosts:
                self.skipped_external_links.append(url)
                continue
            self.source_listing_count += 1
            self.source_snapshot_keys.add(external_id)
            if parsed.path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png")):
                notice = self._document(
                    url,
                    title,
                    date=date,
                    external_id=external_id,
                )
                if notice is not None:
                    if desc and desc not in notice.text:
                        notice.text = f"{notice.text}\n{desc}"
                    notices.append(notice)
                elif not self._last_document_not_modified:
                    notices.append(
                        RawNotice(
                            text=f"Issued by: {self.name}\nSubject: {title}" + (f"\n{desc}" if desc else ""),
                            source_url=url,
                            institution_slug=self.slug,
                            external_id=external_id,
                            metadata={
                                "title": title[:500],
                                "source_date": date,
                                "attachment_url": url,
                                "extraction_quality": "listing_only",
                            },
                        )
                    )
            else:
                notices.append(
                    RawNotice(
                        text=f"Issued by: {self.name}\nSubject: {title}" + (f"\nOfficial listing: {desc}" if desc else ""),
                        source_url=url,
                        institution_slug=self.slug,
                        external_id=external_id,
                        metadata={
                            "title": title[:500],
                            "source_date": date,
                            "extraction_quality": "listing_only",
                        },
                    )
                )
        self.source_snapshot_complete = bool(visible_entries) and len(visible_entries) <= MAX_NOTICES_PER_SOURCE
        return notices


class IitbAcademicAdapter(_LiveAdapter):
    """Fetch configured IIT Bombay Academic Office pages' same-site PDFs."""

    def fetch(self) -> list[RawNotice]:
        self.errors.clear()
        self.not_modified_count = 0
        self.source_listing_count = 0
        final_url, _headers, body = self.client.get(self.source_url, MAX_HTML_BYTES)
        parser = _PdfNoticeLinks()
        parser.feed(body.decode("utf-8", "replace"))
        self.source_snapshot_keys = set()
        self.source_snapshot_complete = False
        notices = []
        seen_urls: set[str] = set()
        for href, title in parser.links:
            if len(notices) >= MAX_NOTICES_PER_SOURCE:
                break
            url = urljoin(final_url, quote(html.unescape(href).strip(), safe="/%:@?&=+#"))
            if not url.lower().split("?", 1)[0].endswith((".pdf", ".jpg", ".jpeg", ".png")):
                continue
            if urlsplit(url).hostname not in IITB_HOSTS:
                self.errors.append(f"skipped cross-host notice link: {url}")
                continue
            if url in seen_urls:
                continue
            seen_urls.add(url)
            self.source_listing_count += 1
            self.source_snapshot_keys.add(url)
            notice = self._document(url, title, external_id=url)
            if notice is not None:
                notices.append(notice)
        self.source_snapshot_complete = bool(seen_urls) and len(seen_urls) <= MAX_NOTICES_PER_SOURCE
        return notices


class _PaginatedCatalogAdapter(_LiveAdapter):
    """Read official listing pages, follow bounded same-site pagination, and ingest PDFs.

    Some university portals keep attachments on third-party file hosts. Those
    documents are deliberately not fetched: the official listing title/date
    and outbound URL are still ingested, and a partial-source error is logged.
    This avoids broadening the download allowlist beyond the institution.
    """

    supports_backfill = True
    include_all_catalog_rows = False

    @staticmethod
    def _normalize_document_url(document_url: str) -> str:
        return document_url

    @staticmethod
    def _page_index(url: str) -> tuple[str, int] | None:
        parsed = urlsplit(url)
        match = re.search(r"/page/(\d+)/?", parsed.path)
        if match:
            return ("path", int(match.group(1)))
        qs = parse_qs(parsed.query)
        offset = qs.get("offset")
        if offset and offset[0].isdigit():
            return ("offset", int(offset[0]))
        page = qs.get("page")
        if page and page[0].isdigit():
            return ("page", int(page[0]))
        return None

    def _next_page(self, current_url: str, candidates: list[str]) -> str | None:
        current = self._page_index(current_url)
        normalized: list[tuple[int, str]] = []
        fallback: list[str] = []
        for href in candidates:
            candidate = urljoin(current_url, html.unescape(href))
            if urlsplit(candidate).hostname not in self.allowed_hosts or candidate == current_url:
                continue
            candidate_index = self._page_index(candidate)
            if current is None and candidate_index is not None:
                if candidate_index[0] == "offset" and candidate_index[1] > 0:
                    normalized.append((candidate_index[1], candidate))
                elif candidate_index[0] in {"path", "page"} and candidate_index[1] > 1:
                    normalized.append((candidate_index[1], candidate))
            elif (
                current is not None
                and candidate_index is not None
                and candidate_index[0] == current[0]
                and candidate_index[1] > current[1]
            ):
                normalized.append((candidate_index[1], candidate))
            elif (
                current is not None
                and candidate_index is not None
                and candidate_index[0] == current[0]
            ):
                # A catalog page may include a previous-page link alongside
                # its next link. Never treat a same-kind cursor at or behind
                # the page we just fetched as a fallback; doing so rewinds
                # persistent backfill and can poll the same pages forever.
                continue
            else:
                fallback.append(candidate)
        if normalized:
            current = self._page_index(current_url)
            page_size = getattr(self, "backfill_page_size", None)
            if current is not None and current[0] == "offset" and page_size:
                available_offsets = {offset for offset, _url in normalized}
                next_offset = current[1] + int(page_size)
                furthest_offset = max(available_offsets)
                if next_offset < furthest_offset and next_offset not in available_offsets:
                    parsed_current = urlsplit(current_url)
                    query = parse_qs(parsed_current.query, keep_blank_values=True)
                    query["offset"] = [str(next_offset)]
                    return urlunsplit((
                        parsed_current.scheme,
                        parsed_current.netloc,
                        parsed_current.path,
                        urlencode(query, doseq=True),
                        parsed_current.fragment,
                    ))
            return min(normalized)[1]
        return fallback[0] if fallback else None

    def _catalog_urls(self, start_url: str, first_html: bytes) -> list[tuple[str, bytes]]:
        """Fetch the current page and a bounded number of backfill pages."""
        pages = [(start_url, first_html)]
        first_parser = _CatalogRows()
        first_parser.feed(first_html.decode("utf-8", "replace"))
        if self.backfill_complete:
            self.backfill_next_cursor = None
            return pages

        cursor = self.backfill_cursor or self._next_page(start_url, first_parser.pages)
        if not cursor:
            self.backfill_next_cursor = None
            self.backfill_complete = True
            return pages
        visited = {start_url}
        page_limit = max(1, int(getattr(self, "backfill_page_limit", 1)))
        for _ in range(page_limit):
            if cursor in visited:
                self.backfill_next_cursor = None
                break
            if urlsplit(cursor).hostname not in self.allowed_hosts:
                self.errors.append("backfill cursor is outside the source host allowlist")
                self.backfill_next_cursor = cursor
                return pages
            try:
                final_url, _headers, body = self.client.get(cursor, MAX_HTML_BYTES)
            except Exception as exc:  # keep the checkpoint so this page can be retried
                self.errors.append(
                    f"backfill page failed for {cursor}: {type(exc).__name__}: {str(exc)[:180]}"
                )
                self.backfill_next_cursor = cursor
                return pages
            visited.add(cursor)
            visited.add(final_url)
            pages.append((final_url, body))
            page_parser = _CatalogRows()
            page_parser.feed(body.decode("utf-8", "replace"))
            cursor = self._next_page(final_url, page_parser.pages)
            self.backfill_next_cursor = cursor
            if cursor is None:
                break
        self.backfill_complete = self.backfill_next_cursor is None
        return pages

    def _complete_catalog_snapshot(self, start_url: str, first_html: bytes) -> None:
        """Collect listing keys in bounded, resumable slices.

        A removal is recorded only after all slices are accumulated and the
        catalog crawl reaches its end. A normal hourly poll reads at most five
        pages here rather than walking hundreds of pages on every run.
        """
        self.source_snapshot_keys = set()
        self.source_snapshot_complete = False
        self.source_snapshot_cursor = None
        current_url = self.snapshot_cursor or start_url
        body = first_html
        if self.snapshot_cursor:
            try:
                current_url, _headers, body = self.client.get(
                    self.snapshot_cursor, MAX_HTML_BYTES
                )
            except Exception as exc:  # keep the checkpoint so this slice retries
                self.errors.append(
                    f"catalog snapshot page failed for {self.snapshot_cursor}: "
                    f"{type(exc).__name__}: {str(exc)[:160]}"
                )
                self.source_snapshot_cursor = self.snapshot_cursor
                return
        visited: set[str] = set()
        for _page_number in range(CATALOG_SNAPSHOT_PAGES_PER_POLL):
            if current_url in visited:
                self.errors.append("catalog snapshot stopped at a repeated pagination URL")
                return
            visited.add(current_url)
            parser = _CatalogRows()
            parser.feed(body.decode("utf-8", "replace"))
            for href, title, _row_text in parser.items:
                notice_url = self._normalize_document_url(
                    urljoin(
                        current_url,
                        quote(html.unescape(href).strip(), safe="/%:@?&=+#"),
                    )
                )
                parsed = urlsplit(notice_url)
                if parsed.hostname not in self.allowed_hosts:
                    # Delhi's official catalog links some notices to Drive.
                    # Index that URL as a catalog key without requesting it;
                    # the fetch path still enforces the host allowlist.
                    if self.include_all_catalog_rows:
                        self.source_snapshot_keys.add(notice_url)
                    continue
                if self.slug == "vtu":
                    if parsed.fragment:
                        notice_url = parsed._replace(fragment="").geturl()
                        parsed = urlsplit(notice_url)
                    if parsed.path.lower().endswith(".pdf") or re.search(
                        r"/\d{4}/\d{1,2}/\d+/?$", parsed.path
                    ):
                        self.source_snapshot_keys.add(notice_url)
                    continue
                looks_like_document = (
                    parsed.path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png"))
                    or "/file/d/" in parsed.path.lower()
                    or any(token in parsed.path.lower() for token in ("attachment", "download", "view"))
                    or any(token in title.lower() for token in ("pdf", "download", "circular"))
                )
                if looks_like_document or self.include_all_catalog_rows:
                    self.source_snapshot_keys.add(notice_url)

            next_url = self._next_page(current_url, parser.pages)
            if next_url is None:
                self.source_snapshot_complete = True
                self.source_snapshot_cursor = None
                return
            if urlsplit(next_url).hostname not in self.allowed_hosts:
                self.errors.append("catalog snapshot pagination left the source host allowlist")
                return
            if _page_number + 1 >= CATALOG_SNAPSHOT_PAGES_PER_POLL:
                self.source_snapshot_cursor = next_url
                return
            try:
                current_url, _headers, body = self.client.get(next_url, MAX_HTML_BYTES)
            except Exception as exc:  # noqa: BLE001 - retain all records, but do not infer removals
                self.errors.append(
                    f"catalog snapshot page failed for {next_url}: "
                    f"{type(exc).__name__}: {str(exc)[:160]}"
                )
                self.source_snapshot_cursor = next_url
                return
        self.errors.append(
            f"catalog snapshot exceeded the {MAX_CATALOG_SNAPSHOT_PAGES}-page safety limit"
        )

    def fetch(self) -> list[RawNotice]:
        self.errors.clear()
        self.not_modified_count = 0
        self.source_listing_count = 0
        final_url, _headers, first_html = self.client.get(self.source_url, MAX_HTML_BYTES)
        self._complete_catalog_snapshot(final_url, first_html)
        pages = self._catalog_urls(final_url, first_html)
        records: dict[str, RawNotice] = {}
        seen_urls: set[str] = set()
        notice_limit = getattr(self, "notice_limit", MAX_NOTICES_PER_SOURCE)
        cap_reached = False
        for page_url, body in pages:
            if cap_reached:
                break
            parser = _CatalogRows()
            parser.feed(body.decode("utf-8", "replace"))
            for href, link_title, row_text in parser.items:
                document_url = self._normalize_document_url(
                    urljoin(page_url, quote(html.unescape(href).strip(), safe="/%:@?&=+#"))
                )
                parsed = urlsplit(document_url)
                looks_like_document = (
                    parsed.path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png"))
                    or "/file/d/" in parsed.path.lower()
                    or any(token in parsed.path.lower() for token in ("attachment", "download", "view"))
                    or any(token in link_title.lower() for token in ("pdf", "download", "circular"))
                )
                # Delhi's official notifications catalog contains authoritative
                # notice rows whose links are not consistently named as PDFs
                # or downloads. Keep those rows as listing-only evidence rather
                # than silently dropping them from the source corpus.
                if not looks_like_document and not self.include_all_catalog_rows:
                    continue
                if len(seen_urls) >= notice_limit and document_url not in seen_urls:
                    cap_reached = True
                    break
                if document_url in seen_urls:
                    continue
                seen_urls.add(document_url)
                self.source_listing_count += 1
                title = (link_title or "").strip()
                if title.lower() in {"pdf", "download", "view", "click here", "read more"}:
                    title = row_text
                title = (title or row_text or "Official notice").strip()[:500]
                publication_date = _listing_date(row_text)
                if publication_date and self.slug == "university-of-delhi":
                    title = _LISTING_DATE_RE.sub("", title).strip(" ,|-")
                    title = re.sub(r"\s+(?:STUDENT|RESULT|REVALUATION)\s*$", "", title, flags=re.IGNORECASE)
                    title = title or "University of Delhi examination notification"
                self._last_document_not_modified = False
                if parsed.hostname in self.allowed_hosts and looks_like_document:
                    notice = self._document(document_url, title, date=publication_date, external_id=document_url)
                else:
                    notice = self._drive_pdf(document_url, title, date=publication_date)
                if notice is None and self._last_document_not_modified:
                    continue
                if notice is None:
                    # Keep notices whose official catalog links to a broken PDF,
                    # but report reduced extraction in the source run.
                    text = f"Issued by: {self.name}\nSubject: {title}\nOfficial listing: {row_text[:2000]}"
                    notice = RawNotice(
                        text=text,
                        source_url=document_url,
                        institution_slug=self.slug,
                        external_id=document_url,
                        metadata={
                            "title": title,
                            "source_date": publication_date,
                            "attachment_url": document_url,
                            "extraction_quality": "listing_only",
                        },
                    )
                records[document_url] = notice
        return list(records.values())


class VtuExaminationAdapter(_PaginatedCatalogAdapter):
    """VTU's public WordPress Examination category and PDF attachments."""

    # Keep the latest page and each backfill page aligned with VTU's 10-post page size.
    notice_limit = 10
    backfill_notice_limit = 10

    def fetch_post(self, post_url: str, title: str, listing_text: str = "") -> RawNotice:
        """Fetch one known VTU post and extract only its official attachments."""
        parsed = urlsplit(post_url)
        if parsed.scheme != "https" or parsed.hostname not in VTU_HOSTS:
            raise SourceFetchError("VTU post must use HTTPS on the official VTU host")
        try:
            detail_url, _headers, detail_body = self.client.get(post_url, MAX_HTML_BYTES)
        except Exception as exc:
            self.errors.append(f"could not fetch post details for {post_url}: {type(exc).__name__}: {str(exc)[:160]}")
            return RawNotice(
                text=f"Issued by: {self.name}\nSubject: {title}\n{listing_text}".strip(),
                source_url=post_url,
                institution_slug=self.slug,
                external_id=post_url,
                metadata={
                    "title": title[:500],
                    "source_date": _listing_date(listing_text),
                    "extraction_quality": "listing_only",
                },
            )
        publication_date = _listing_date(listing_text)
        attachments = _VtuAttachments()
        attachments.feed(detail_body.decode("utf-8", "replace"))
        texts: list[str] = []
        extraction_qualities: list[str] = []
        source_file: str | None = None
        source_etag: str | None = None
        source_last_modified: str | None = None
        unique_attachments: dict[str, str] = {}
        for href, attachment_title in attachments.links:
            normalized = urljoin(detail_url, html.unescape(href))
            current_title = unique_attachments.get(normalized, "")
            if attachment_title.strip() or not current_title:
                unique_attachments[normalized] = attachment_title
        self._last_post_not_modified = False
        checked_attachments = 0
        not_modified_attachments = 0
        for attachment_url, attachment_title in list(unique_attachments.items())[:5]:
            if urlsplit(attachment_url).hostname not in VTU_HOSTS:
                self.errors.append(f"skipped cross-host VTU attachment: {attachment_url[:200]}")
                continue
            checked_attachments += 1
            raw = self._document(
                attachment_url,
                attachment_title or title,
                publication_date,
                external_id=post_url,
            )
            if raw is not None:
                texts.append(raw.text)
                extraction_qualities.append(raw.metadata.get("extraction_quality", "unknown"))
                source_file = source_file or attachment_url
                source_etag = source_etag or raw.metadata.get("source_etag")
                source_last_modified = source_last_modified or raw.metadata.get("source_last_modified")
            elif getattr(self, "_last_document_not_modified", False):
                not_modified_attachments += 1
        if checked_attachments > 0 and not texts and not_modified_attachments == checked_attachments:
            self._last_post_not_modified = True
        if not texts:
            texts = [listing_text or title]
        extraction_quality = (
            "extracted" if "extracted" in extraction_qualities
            else "unextractable" if "unextractable" in extraction_qualities
            else "listing_only"
        )
        return RawNotice(
            text=f"Issued by: {self.name}\nSubject: {title}\n" + "\n".join(texts),
            source_url=post_url,
            institution_slug=self.slug,
            external_id=post_url,
            metadata={
                "title": title[:500],
                "source_date": publication_date,
                "attachment_url": source_file,
                "source_etag": source_etag,
                "source_last_modified": source_last_modified,
                "extraction_quality": extraction_quality,
            },
        )

    def fetch(self) -> list[RawNotice]:
        self.errors.clear()
        self.not_modified_count = 0
        self.source_listing_count = 0
        final_url, _headers, first_html = self.client.get(self.source_url, MAX_HTML_BYTES)
        self._complete_catalog_snapshot(final_url, first_html)
        pages = self._catalog_urls(final_url, first_html)
        records: dict[str, RawNotice] = {}
        seen_posts: set[str] = set()
        for page_index, (page_url, body) in enumerate(pages):
            listing = _CatalogRows()
            listing.feed(body.decode("utf-8", "replace"))
            page_limit = (
                self.notice_limit if page_index == 0 else self.backfill_notice_limit
            )
            processed_from_page = 0
            for href, listing_title, listing_text in listing.items:
                post_url = urljoin(page_url, html.unescape(href))
                parsed = urlsplit(post_url)
                if parsed.hostname not in VTU_HOSTS:
                    continue
                # WordPress also includes a "No Comment" link to the same
                # post with a #respond fragment. Treat it as the post URL so
                # the comment anchor cannot create a duplicate notice/version.
                if parsed.fragment:
                    post_url = parsed._replace(fragment="").geturl()
                    parsed = urlsplit(post_url)
                if parsed.path.lower().endswith(".pdf"):
                    if processed_from_page >= page_limit:
                        break
                    self.source_listing_count += 1
                    notice = self._document(
                        post_url, listing_title, _listing_date(listing_text), post_url
                    )
                    if notice is not None and not getattr(self, "_last_document_not_modified", False):
                        records[post_url] = notice
                    processed_from_page += 1
                    continue
                if not re.search(r"/\d{4}/\d{1,2}/\d+/?$", parsed.path):
                    continue
                if post_url in seen_posts:
                    continue
                if processed_from_page >= page_limit:
                    break
                seen_posts.add(post_url)
                self.source_listing_count += 1
                self._last_post_not_modified = False
                try:
                    notice = self.fetch_post(post_url, listing_title, listing_text)
                except Exception as exc:  # one withdrawn or slow post must not stop the catalog
                    self.errors.append(f"post fetch failed for {post_url}: {type(exc).__name__}: {str(exc)[:180]}")
                    fallback_text = (listing_text or "").strip() or listing_title or "Official notice"
                    notice = RawNotice(
                        text=f"Issued by: {self.name}\nSubject: {listing_title}\n{fallback_text}",
                        source_url=post_url,
                        institution_slug=self.slug,
                        external_id=post_url,
                        metadata={
                            "title": listing_title[:500],
                            "source_date": _listing_date(listing_text or ""),
                            "extraction_quality": "listing_only",
                        },
                    )
                if not self._last_post_not_modified:
                    records[post_url] = notice
                processed_from_page += 1
        return list(records.values())


class DuExaminationAdapter(_PaginatedCatalogAdapter):
    """University of Delhi Examination portal notices and linked documents."""

    # The portal uses 20-item offsets. One current page plus five bounded
    # historical pages processes up to 120 notices per poll and shortens a
    # full replay without making a single poll unbounded.
    notice_limit = 120
    backfill_page_limit = 5
    backfill_page_size = 20
    include_all_catalog_rows = True

    @staticmethod
    def _normalize_document_url(document_url: str) -> str:
        parsed = urlsplit(document_url)
        if parsed.hostname in DU_HOSTS and "/index.php/uploads/" in parsed.path:
            fixed_path = parsed.path.replace("/index.php/uploads/", "/uploads/", 1)
            return parsed._replace(path=fixed_path).geturl()
        return document_url


class MumbaiCircularAdapter(_PaginatedCatalogAdapter):
    """University of Mumbai public circular register."""

    notice_limit = 10

    @staticmethod
    def _parse_ajax_rows(data_rows: object) -> list[tuple[str, str, str, str, str]]:
        parsed_rows: list[tuple[str, str, str, str, str]] = []
        if not isinstance(data_rows, list):
            return parsed_rows
        for row in data_rows:
            if not isinstance(row, list) or len(row) < 6:
                continue
            department, _ = _strip_html_fragment(row[1])
            title, _ = _strip_html_fragment(row[2])
            circular_code, _ = _strip_html_fragment(row[3])
            date_text, _ = _strip_html_fragment(row[4])
            _link_text, links = _strip_html_fragment(row[5])
            if not circular_code or not title or not links:
                continue
            if circular_code.lower() in {"unique code", "code"}:
                continue
            chosen_link = next(
                (link for link in reversed(links) if ".pdf" in link.lower()),
                links[-1],
            )
            parsed_rows.append((chosen_link, title, circular_code, date_text, department))
        return parsed_rows

    def _fetch_ajax_slice(
        self,
        ajax_url: str,
        *,
        start: int = 0,
        length: int = 10,
        search_value: str = "",
    ) -> tuple[int, list[tuple[str, str, str, str, str]]]:
        params: dict[str, object] = {
            "draw": 1,
            "start": max(0, start),
            "length": max(1, length),
            "order[0][column]": 0,
            "order[0][dir]": "desc",
        }
        if search_value:
            params["search[value]"] = search_value
        separator = "&" if "?" in ajax_url else "?"
        target = f"{ajax_url}{separator}{urlencode(params)}"
        _url, _headers, json_bytes = self.client.get(
            target,
            MAX_JSON_BYTES,
            request_headers={"X-Requested-With": "XMLHttpRequest"},
        )
        payload = json.loads(json_bytes.decode("utf-8", "replace"))
        if not isinstance(payload, dict):
            return 0, []
        total = int(payload.get("recordsTotal") or 0)
        return total, self._parse_ajax_rows(payload.get("data"))

    def fetch(self) -> list[RawNotice]:
        self.errors.clear()
        self.not_modified_count = 0
        self.source_listing_count = 0
        final_url, _headers, body = self.client.get(self.source_url, MAX_HTML_BYTES)
        html_text = body.decode("utf-8", "replace")
        parser = _MumbaiCircularRows()
        parser.feed(html_text)
        records_total = 0
        ajax_match = re.search(
            r"""ajax\s*:\s*['"]([^'"]+)['"]""", html_text, re.IGNORECASE
        )
        ajax_mode = False
        parsed_items = list(parser.items)
        recent_items: list[tuple[str, str, str, str, str]] = []
        historical_items: list[tuple[str, str, str, str, str]] = []
        cursor = self.backfill_cursor
        cursor_error = False
        backfill_start = self.notice_limit

        if not parsed_items and ajax_match:
            ajax_url = urljoin(final_url, html.unescape(ajax_match.group(1).strip()))
            if urlsplit(ajax_url).hostname not in MUMBAI_HOSTS:
                raise SourceFetchError("Mumbai circular AJAX endpoint is outside the allowed host list")
            ajax_mode = True
            records_total, recent_items = self._fetch_ajax_slice(
                ajax_url, start=0, length=self.notice_limit
            )
            parsed_items = list(recent_items)
            if not self.backfill_complete:
                if cursor and cursor.startswith("mumbai-offset:"):
                    raw_offset = cursor.removeprefix("mumbai-offset:")
                    if raw_offset.isdigit():
                        backfill_start = max(self.notice_limit, int(raw_offset))
                    else:
                        self.errors.append(f"unsupported Mumbai backfill cursor: {cursor[:80]}")
                        cursor_error = True
                elif cursor and cursor.startswith("mumbai-code:"):
                    code = cursor.removeprefix("mumbai-code:")
                    _filtered_total, matches = self._fetch_ajax_slice(
                        ajax_url, start=0, length=1, search_value=code
                    )
                    # Circulars disappear or filter cleanly; also check row index when present.
                    if matches:
                        # Scan one page around recent items first; otherwise look up row order or continue from notice_limit.
                        idx = next(
                            (i for i, item in enumerate(recent_items) if item[2] == code),
                            None,
                        )
                        backfill_start = idx + 1 if idx is not None else self.notice_limit
                    else:
                        backfill_start = self.notice_limit
                elif cursor and cursor.isdigit():
                    backfill_start = max(self.notice_limit, int(cursor))
                elif cursor:
                    self.errors.append(f"unsupported Mumbai backfill cursor: {cursor[:80]}")
                    cursor_error = True
                if not cursor_error and (records_total == 0 or backfill_start < records_total):
                    total_hist, historical_items = self._fetch_ajax_slice(
                        ajax_url, start=backfill_start, length=self.notice_limit
                    )
                    records_total = max(records_total, total_hist)
            self.source_snapshot_keys = {f"mumbai:{item[2]}" for item in (recent_items + historical_items)}
            # Bounded AJAX slices do not represent the entire register (6000+ rows).
            self.source_snapshot_complete = bool(
                records_total and len(self.source_snapshot_keys) >= records_total
            )
        else:
            self.source_snapshot_keys = {f"mumbai:{item[2]}" for item in parsed_items}
            # This endpoint returns the complete circular register in one table.
            # An empty parse is treated as an unknown page shape, never as proof
            # that every previously collected circular was removed.
            self.source_snapshot_complete = bool(parsed_items)
            recent_items = parsed_items[:self.notice_limit]
            if cursor and cursor.startswith("mumbai-code:"):
                code = cursor.removeprefix("mumbai-code:")
                cursor_index = next(
                    (index for index, item in enumerate(parsed_items) if item[2] == code),
                    None,
                )
                if cursor_index is None:
                    # The portal periodically removes old circular rows. A missing
                    # checkpoint must not pin backfill forever: restart from the
                    # first historical row still present after the latest window.
                    # Stable external IDs make replay idempotent in the database.
                    backfill_start = self.notice_limit
                else:
                    backfill_start = cursor_index + 1
            elif cursor and cursor.isdigit():
                # Migrate previously persisted row-offset cursors once by replacing
                # them with the final code selected by this batch below.
                backfill_start = int(cursor)
            elif cursor:
                self.errors.append(f"unsupported Mumbai backfill cursor: {cursor[:80]}")
                backfill_start = len(parsed_items)
                cursor_error = True
            historical_items = (
                parsed_items[backfill_start : backfill_start + self.notice_limit]
                if not self.backfill_complete and not cursor_error
                else []
            )

        notices: list[RawNotice] = []
        selected_items = recent_items + historical_items
        deduped_items: list[tuple[str, str, str, str, str]] = []
        seen_codes: set[str] = set()
        for item in selected_items:
            if item[2] in seen_codes:
                continue
            seen_codes.add(item[2])
            deduped_items.append(item)
        if cursor_error:
            self.backfill_next_cursor = cursor
        elif ajax_mode:
            if not self.backfill_complete and historical_items:
                next_offset = backfill_start + len(historical_items)
                self.backfill_complete = bool(records_total and next_offset >= records_total)
                self.backfill_next_cursor = None if self.backfill_complete else f"mumbai-offset:{next_offset}"
            elif not self.backfill_complete:
                self.backfill_next_cursor = None
                self.backfill_complete = True
            else:
                self.backfill_next_cursor = None
        elif not self.backfill_complete and historical_items:
            last_index = backfill_start + len(historical_items) - 1
            self.backfill_next_cursor = f"mumbai-code:{historical_items[-1][2]}"
            self.backfill_complete = last_index + 1 >= len(parsed_items)
            if self.backfill_complete:
                self.backfill_next_cursor = None
        elif not self.backfill_complete:
            self.backfill_next_cursor = None
            self.backfill_complete = True
        else:
            self.backfill_next_cursor = None
        for href, title, circular_code, date, department in deduped_items:
            attachment = urljoin(final_url, quote(html.unescape(href).strip(), safe="/%:@?&=+#"))
            if urlsplit(attachment).hostname not in MUMBAI_HOSTS:
                self.errors.append(f"skipped cross-host Mumbai attachment: {attachment[:200]}")
                continue
            # The circular register should link documents. Never turn an image,
            # script, or other upload into a catalog-only notice: the Mumbai
            # portal has exposed rows with non-document upload names, and the
            # generic fallback below would otherwise index them as official
            # notices despite having no extractable notice document.
            path = urlsplit(attachment).path.lower()
            supported_attachment = path.endswith((".pdf", ".jpg", ".jpeg", ".png"))
            suspicious_filename_title = re.search(
                r"(?:zocext|^txt[0-9a-f]{3,}|(?:^|[_-])(?:php\d*|phtml|shtml|phar|pht)(?:[_-]|$))",
                title,
                re.IGNORECASE,
            )
            if not supported_attachment or suspicious_filename_title:
                self.errors.append(f"skipped unsupported or suspicious Mumbai attachment: {attachment[:200]}")
                continue
            publication_date = _listing_date(date)
            self.source_listing_count += 1
            raw = self._document(
                attachment,
                title,
                date=publication_date,
                external_id=f"mumbai:{circular_code}",
            )
            if raw is None and getattr(self, "_last_document_not_modified", False):
                continue
            if raw is None:
                listing = (
                    f"Issued by: {self.name}\nSubject: {title}\n"
                    f"Department: {department}\nCircular code: {circular_code}\n"
                    f"Publication date: {date}"
                )
                raw = RawNotice(
                    text=listing,
                    source_url=attachment,
                    institution_slug=self.slug,
                    external_id=f"mumbai:{circular_code}",
                    metadata={
                        "title": title[:500],
                        "source_date": publication_date,
                        "attachment_url": attachment,
                        "extraction_quality": "listing_only",
                    },
                )
            else:
                raw.text = (
                    f"Issued by: {self.name}\nSubject: {title}\n"
                    f"Department: {department}\nCircular code: {circular_code}\n"
                    f"Publication date: {date}\n{raw.text}"
                )
                raw.metadata["title"] = title[:500]
                raw.metadata["source_date"] = publication_date
            notices.append(raw)
        return notices


class _GenericListNoticeLinks(HTMLParser):
    """Collect notice-like <li> links outside navigation, header, and footer chrome."""

    _NOTICE_URL_HINT = re.compile(
        r"(?:notice|circular|announcement|exam|examination|academic|notification|download)",
        re.IGNORECASE,
    )

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[str, str, str]] = []
        self._skip_depth = 0
        self._li_depth = 0
        self._li_text: list[str] = []
        self._li_anchors: list[tuple[str, str]] = []
        self._anchor: tuple[str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        lower = tag.lower()
        if lower in {"nav", "header", "footer"}:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if lower == "li":
            if self._li_depth == 0:
                self._li_text = []
                self._li_anchors = []
            self._li_depth += 1
        elif lower == "a" and self._li_depth > 0 and self._anchor is None:
            attrs_map = dict(attrs)
            href = attrs_map.get("href", "").strip()
            title = (attrs_map.get("title") or attrs_map.get("aria-label") or "").strip()
            if href:
                self._anchor = (href, [title] if title else [])

    def handle_data(self, data: str):
        if self._skip_depth:
            return
        clean = " ".join(data.split())
        if not clean:
            return
        if self._li_depth > 0:
            self._li_text.append(clean)
        if self._anchor is not None:
            self._anchor[1].append(clean)

    def handle_endtag(self, tag: str):
        lower = tag.lower()
        if lower in {"nav", "header", "footer"} and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if lower == "a" and self._anchor is not None:
            href, title_parts = self._anchor
            title = " ".join(" ".join(title_parts).split())
            if href:
                self._li_anchors.append((href, title))
            self._anchor = None
        elif lower == "li" and self._li_depth:
            self._li_depth -= 1
            if self._li_depth == 0:
                row_text = " ".join(self._li_text)[:2_000]
                for href, title in self._li_anchors:
                    if self._NOTICE_URL_HINT.search(href) or self._NOTICE_URL_HINT.search(title):
                        self.items.append((href, title or row_text[:500], row_text))
                self._li_text = []
                self._li_anchors = []


class GenericHtmlNoticeAdapter(_LiveAdapter):
    """Generic adapter for institutional notice boards and announcement pages.

    Discovers titled PDF documents, circulars, and structured catalog rows on any
    configured official HTTPS institution website.
    """

    notice_limit = 50

    def fetch(self) -> list[RawNotice]:
        self.errors.clear()
        self.skipped_external_links = []
        self.not_modified_count = 0
        self.source_listing_count = 0
        final_url, _headers, body = self.client.get(self.source_url, MAX_HTML_BYTES)
        decoded = body.decode("utf-8", "replace")

        # 1. Look for titled document/PDF links across the page
        pdf_parser = _PdfNoticeLinks()
        pdf_parser.feed(decoded)

        # 2. Look for table/card/list notice rows
        catalog_parser = _CatalogRows()
        catalog_parser.feed(decoded)
        list_parser = _GenericListNoticeLinks()
        list_parser.feed(decoded)
        combined_rows = list(catalog_parser.items) + list(list_parser.items)

        seen_urls: set[str] = set()
        notices: list[RawNotice] = []
        cap_reached = False

        # Process titled PDF / image document links first (filter before slicing so nav links don't crowd out PDFs)
        for href, title in pdf_parser.links:
            if self.source_listing_count >= self.notice_limit:
                cap_reached = True
                break
            raw_href = html.unescape(href).strip()
            if not raw_href or raw_href.startswith(("#", "javascript:", "mailto:")):
                continue
            url = urljoin(final_url, quote(raw_href, safe="/%:@?&=+#"))
            parsed = urlsplit(url)
            if parsed.hostname not in self.allowed_hosts:
                self.skipped_external_links.append(url)
                continue
            path_lower = parsed.path.lower()
            if not path_lower.endswith((".pdf", ".jpg", ".jpeg", ".png")):
                continue
            if url in seen_urls:
                continue
            seen_urls.add(url)
            self.source_listing_count += 1
            publication_date = _publication_date(title)
            notice = self._document(url, title, date=publication_date, external_id=url)
            if notice is not None:
                notices.append(notice)
            elif not self._last_document_not_modified:
                notices.append(
                    RawNotice(
                        text=f"Issued by: {self.name}\nSubject: {title}",
                        source_url=url,
                        institution_slug=self.slug,
                        external_id=url,
                        metadata={
                            "title": title[:500],
                            "source_date": publication_date,
                            "attachment_url": url,
                            "extraction_quality": "listing_only",
                        },
                    )
                )

        # Process catalog and list notice rows for additional notices or listing-only rows
        for href, title, row_text in combined_rows:
            if self.source_listing_count >= self.notice_limit:
                cap_reached = True
                break
            raw_href = html.unescape(href).strip()
            if raw_href.startswith(("#", "javascript:", "mailto:")):
                continue
            url = urljoin(final_url, quote(raw_href, safe="/%:@?&=+#")) if raw_href else final_url
            parsed = urlsplit(url)
            if parsed.hostname not in self.allowed_hosts:
                continue
            if url in seen_urls or url.rstrip("/") == final_url.rstrip("/"):
                continue
            clean_title = (title or row_text or "Official notice").strip()[:500]
            if not clean_title:
                continue
            seen_urls.add(url)
            self.source_listing_count += 1
            publication_date = _listing_date(row_text) or _publication_date(clean_title)

            if parsed.path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png")):
                notice = self._document(url, clean_title, date=publication_date, external_id=url)
            else:
                notice = RawNotice(
                    text=f"Issued by: {self.name}\nSubject: {clean_title}\nOfficial listing: {row_text[:2000]}",
                    source_url=url,
                    institution_slug=self.slug,
                    external_id=url,
                    metadata={
                        "title": clean_title,
                        "source_date": publication_date,
                        "extraction_quality": "listing_only",
                    },
                )
            if notice is not None:
                notices.append(notice)

        self.source_snapshot_keys = seen_urls
        self.source_snapshot_complete = bool(seen_urls) and not cap_reached
        return notices


def validate_scrape_config(
    scrape_type: str, source_url: str | None, *, resolve_host: bool = True
) -> None:
    if scrape_type in {"fixture", "unconfigured"}:
        raise SourceFetchError(f"unsupported scraper type: {scrape_type}")
    allowed = {
        "thapar_html": THAPAR_HOSTS,
        "nitj_api": NITJ_HOSTS,
        "iitb_html": IITB_HOSTS,
        "vtu_examination": VTU_HOSTS,
        "du_examination": DU_HOSTS,
        "mumbai_circulars": MUMBAI_HOSTS,
    }
    if not source_url:
        raise SourceFetchError("a public source URL is required for a live scraper")
    parsed = urlsplit(source_url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or parsed.port not in (None, 443) or not host or parsed.username or parsed.password:
        raise SourceFetchError("source URL must be an HTTPS URL without embedded credentials")

    if scrape_type in allowed:
        if host not in allowed[scrape_type]:
            raise SourceFetchError("source URL must use HTTPS on this adapter's official host")
        if resolve_host:
            validate_source_url(source_url, allowed[scrape_type])
    else:
        # Custom or generic scraper allows any valid public HTTPS institution host
        if resolve_host and not _host_is_public(host):
            raise SourceFetchError("source host did not resolve exclusively to public IP addresses")


def create_live_adapter(institution) -> InstitutionAdapter:  # noqa: ANN001
    scraper = institution.scrape_type
    source_url = institution.source_url or ""
    validate_scrape_config(scraper, source_url)
    if scraper == "thapar_html":
        return ThaparNoticeAdapter(
            institution.slug,
            institution.name,
            source_url,
            THAPAR_HOSTS,
        )
    if scraper == "nitj_api":
        return NitjAcademicAdapter(
            institution.slug,
            institution.name,
            source_url,
            NITJ_HOSTS,
        )
    if scraper == "iitb_html":
        return IitbAcademicAdapter(
            institution.slug,
            institution.name,
            source_url,
            IITB_HOSTS,
        )
    if scraper == "vtu_examination":
        return VtuExaminationAdapter(institution.slug, institution.name, source_url, VTU_HOSTS)
    if scraper == "du_examination":
        return DuExaminationAdapter(institution.slug, institution.name, source_url, DU_HOSTS)
    if scraper == "mumbai_circulars":
        return MumbaiCircularAdapter(institution.slug, institution.name, source_url, MUMBAI_HOSTS)

    # Any other or custom scraper falls back to GenericHtmlNoticeAdapter
    parsed = urlsplit(source_url)
    host = (parsed.hostname or "").lower().rstrip(".")
    base_domain = host.removeprefix("www.")
    allowed_hosts = {host, base_domain, f"www.{base_domain}"}
    return GenericHtmlNoticeAdapter(
        institution.slug,
        institution.name,
        source_url,
        allowed_hosts,
    )

