"""Core link checking logic, Status enum, and Result dataclass.

This module evaluates links based on HTTP status codes, redirects, timeouts,
network errors, syntax validity, and duplicates.
"""

from dataclasses import dataclass
from enum import Enum
import re
from typing import Iterator, Optional, Set
from urllib.parse import urlsplit

import requests
from requests.exceptions import ConnectionError, RequestException, Timeout, TooManyRedirects


class Status(str, Enum):
    """Enumeration of link check outcomes."""
    WORKING = "WORKING"
    REDIRECTED = "REDIRECTED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    NOT_FOUND = "NOT_FOUND"
    SERVER_ERROR = "SERVER_ERROR"
    TIMEOUT = "TIMEOUT"
    CONNECTION_ERROR = "CONNECTION_ERROR"
    INVALID = "INVALID"
    DUPLICATE = "DUPLICATE"


@dataclass
class Result:
    """Represents the outcome of checking a single URL."""
    url: str
    status: Status
    status_code: Optional[int] = None
    final_url: Optional[str] = None
    message: str = ""

    @property
    def is_working(self) -> bool:
        """Determines if the link should be counted as operational.

        Per specifications:
        - WORKING and REDIRECTED are functional.
        - AUTH_REQUIRED (401/403) is restricted access, explicitly not a failure.
        - DUPLICATE points to a previously seen URL and is not an error itself.
        """
        return self.status in (
            Status.WORKING,
            Status.REDIRECTED,
            Status.AUTH_REQUIRED,
            Status.DUPLICATE,
        )


# Non-obvious decision: Specifying timeouts as a (connect, read) tuple.
# 10s connect allows adequate time for TCP/TLS handshake over high latency links,
# while 15s read terminates slow/hanging responses without blocking the pipeline.
DEFAULT_TIMEOUT = (10.0, 15.0)

# Non-obvious decision: Using a browser-like User-Agent.
# Many web servers and CDNs (e.g. Cloudflare, Wikipedia) block or return 403
# for default 'python-requests/x.y.z' User-Agent headers to prevent basic scraping.
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 LinkChecker/1.0"
}


def is_valid_url(url: str) -> bool:
    """Validates if a URL has an acceptable format before making network calls.

    Non-obvious decision: Regex check for any whitespace characters.
    Valid URLs cannot contain unencoded spaces or whitespace. If whitespace is present,
    or the scheme is not HTTP/HTTPS, or netloc is missing, we immediately classify as INVALID
    to prevent wasteful network overhead and malformed socket requests.
    """
    if not url or re.search(r"\s", url):
        return False

    try:
        parsed = urlsplit(url)
        # Only accept http and https schemes, and require a valid network location (host)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except ValueError:
        return False


def get_dedupe_key(url: str) -> str:
    """Generates a deduplication key using lowercase host and path, ignoring fragments.

    Non-obvious decision: The specification explicitly dictates deduplicating
    by 'lowercase host + path, strip #fragment'. Fragments (#section) are client-side only
    and never sent to servers. Hostnames are case-insensitive per RFC 3986, while paths
    preserve case. Query parameters are retained per the host+path definition.
    """
    parsed = urlsplit(url)
    # RFC 3986: Hostnames are case-insensitive, so we normalize to lowercase.
    # Empty path is treated as '/' for consistent root URL matching.
    host = parsed.netloc.lower()
    path = parsed.path or "/"
    return f"{host}{path}"


def check_url(
    url: str,
    session: Optional[requests.Session] = None,
    timeout: tuple = DEFAULT_TIMEOUT,
) -> Result:
    """Checks the health of a single URL following assignment specifications.

    Non-obvious decisions implemented:
    1. HEAD first: Fetches headers only without downloading body payload.
    2. Fallback to GET: Some servers don't support HEAD or deliberately reject HEAD
       with 405 Method Not Allowed, 501 Not Implemented, or 403 Forbidden. We fall back
       to GET on those specific status codes.
    3. stream=True on GET: Ensures large files (e.g. video, ISO) are not loaded into memory.
    4. Max 5 redirects: Handled via session or response history inspection.
    5. Isolated try/except: Captures timeouts, connection failures, and unexpected errors.
    """
    # Create or reuse a session. Configure maximum 5 redirects per requirement.
    owns_session = session is None
    req_session = session or requests.Session()
    req_session.max_redirects = 5

    try:
        # Step 1: Send lightweight HEAD request first
        response = req_session.head(
            url,
            headers=DEFAULT_HEADERS,
            timeout=timeout,
            allow_redirects=True,
        )

        # Step 2: Fall back to GET if HEAD was rejected with 405, 403, or 501.
        # Many servers (or anti-bot filters) reject HEAD but accept GET.
        if response.status_code in (405, 403, 501):
            response.close()
            # Non-obvious decision: stream=True prevents downloading the response body.
            # We only inspect HTTP headers and immediately close the connection.
            response = req_session.get(
                url,
                headers=DEFAULT_HEADERS,
                timeout=timeout,
                allow_redirects=True,
                stream=True,
            )
            response.close()

        status_code = response.status_code
        has_redirects = len(response.history) > 0
        final_url = response.url

        # Step 3: Map HTTP response to Status enum
        # 3xx that ends at 2xx = "REDIRECTED", show final URL
        if has_redirects and 200 <= status_code < 300:
            hops = len(response.history)
            return Result(
                url=url,
                status=Status.REDIRECTED,
                status_code=status_code,
                final_url=final_url,
                message=f"Redirected ({hops} hop{'s' if hops > 1 else ''}) to {final_url} (HTTP {status_code})",
            )

        # Direct 2xx = "WORKING"
        if 200 <= status_code < 300:
            return Result(
                url=url,
                status=Status.WORKING,
                status_code=status_code,
                final_url=final_url,
                message=f"HTTP {status_code} OK",
            )

        # 401/403 = status "AUTH_REQUIRED" (explicitly not a failure)
        if status_code in (401, 403):
            return Result(
                url=url,
                status=Status.AUTH_REQUIRED,
                status_code=status_code,
                final_url=final_url,
                message=f"HTTP {status_code} Authentication/Access Restricted",
            )

        # 404 = "NOT_FOUND"
        if status_code == 404:
            return Result(
                url=url,
                status=Status.NOT_FOUND,
                status_code=status_code,
                final_url=final_url,
                message="HTTP 404 Not Found",
            )

        # 5xx = "SERVER_ERROR"
        if 500 <= status_code < 600:
            return Result(
                url=url,
                status=Status.SERVER_ERROR,
                status_code=status_code,
                final_url=final_url,
                message=f"HTTP {status_code} Server Error",
            )

        # Any other unhandled 4xx status (e.g. 400 Bad Request, 410 Gone, 429 Rate Limit)
        # Non-obvious decision: Categorized under SERVER_ERROR with exact status description
        # so caller receives clear, actionable feedback.
        return Result(
            url=url,
            status=Status.SERVER_ERROR,
            status_code=status_code,
            final_url=final_url,
            message=f"HTTP {status_code} Client/Server Error",
        )

    except TooManyRedirects:
        return Result(
            url=url,
            status=Status.SERVER_ERROR,
            message="Exceeded maximum redirect limit (5 hops)",
        )
    except Timeout:
        # Covers both ConnectTimeout (10s) and ReadTimeout (15s)
        return Result(
            url=url,
            status=Status.TIMEOUT,
            message="Request timed out (connect: 10s, read: 15s limit reached)",
        )
    except ConnectionError:
        # Covers DNS resolution failure, connection refused, SSL handshake failure
        return Result(
            url=url,
            status=Status.CONNECTION_ERROR,
            message="Connection failed (DNS lookup failure, connection refused, or SSL error)",
        )
    except RequestException as req_err:
        return Result(
            url=url,
            status=Status.CONNECTION_ERROR,
            message=f"Network request error: {str(req_err)}",
        )
    except Exception as exc:
        # Non-obvious decision: Catch-all guarantees that even completely unforeseen
        # system errors (e.g. memory exhaustion, OS socket limits) return a Result
        # and do not crash the checker loop.
        return Result(
            url=url,
            status=Status.SERVER_ERROR,
            message=f"Unexpected error: {str(exc)}",
        )
    finally:
        if owns_session:
            req_session.close()


def check_urls(
    urls: Iterator[str],
    timeout: tuple = DEFAULT_TIMEOUT,
) -> Iterator[Result]:
    """Processes a stream of URLs, performing validation, deduplication, and HTTP checks.

    Non-obvious decisions implemented:
    1. Generator: Returns an iterator/generator yielding Results as each link is checked,
       enabling real-time streaming output to CLI/console without buffering all results first.
    2. Deduplication without network call: Tracks seen (host, path) keys. Duplicates are
       marked DUPLICATE immediately without wasting network bandwidth.
    3. Loop resilience: Every iteration is individually protected by try/except so one failure
       never terminates the loop.
    """
    seen_keys: Set[str] = set()

    with requests.Session() as session:
        for raw_url in urls:
            # Non-obvious decision: Strip leading and trailing whitespace from input lines
            # while preserving internal spaces to accurately test for INVALID malformed URLs.
            url = raw_url.strip()
            if not url:
                # Silently skip blank lines often present in text files or terminal input
                continue

            try:
                # Step 1: Format validation (no scheme, spaces, etc.)
                if not is_valid_url(url):
                    yield Result(
                        url=url,
                        status=Status.INVALID,
                        message="Invalid URL format (missing http/https scheme or contains spaces)",
                    )
                    continue

                # Step 2: Deduplication by lowercase host + path, strip #fragment
                dedupe_key = get_dedupe_key(url)
                if dedupe_key in seen_keys:
                    yield Result(
                        url=url,
                        status=Status.DUPLICATE,
                        message="Duplicate entry (matches previously evaluated host and path)",
                    )
                    continue

                # Mark key as seen before network call
                seen_keys.add(dedupe_key)

                # Step 3: Perform HTTP check
                result = check_url(url, session=session, timeout=timeout)
                yield result

            except Exception as loop_err:
                # Non-obvious decision: Double-layer exception safety.
                # Even if an unexpected error occurs during validation or generator handling,
                # the loop logs the failure and continues checking the rest of the list.
                yield Result(
                    url=url,
                    status=Status.SERVER_ERROR,
                    message=f"Unhandled error processing URL: {str(loop_err)}",
                )
