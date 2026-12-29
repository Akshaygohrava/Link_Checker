# Link Checker CLI

A robust, dependency-light Python command-line utility that validates batches of URLs, identifies broken links, handles redirects and authentication boundaries, and produces an actionable diagnostic summary.

---

## Quick Start

### Prerequisites
- Python 3.8+ (tested on Python 3.14)
- `pip`

### 1. Installation
Clone the repository and install the minimal dependencies:

```bash
pip install -r requirements.txt
```

*(Dependencies: `requests` for HTTP checks and `pytest` for the automated test suite).*

### 2. Running the Tool

#### Option A: Checking a file of URLs
```bash
python cli.py --file sample_urls.txt
# or using the short flag
python cli.py -f sample_urls.txt
```

#### Option B: Pasting URLs interactively
Run without arguments, paste URLs one per line, and submit:
```bash
python cli.py
```
> **Tip:** When pasting interactively, press <kbd>Ctrl</kbd>+<kbd>Z</kbd> then <kbd>Enter</kbd> on Windows, or <kbd>Ctrl</kbd>+<kbd>D</kbd> on macOS/Linux to signal end-of-input.

#### Option C: Piping input via Stdin
```bash
# PowerShell
Get-Content sample_urls.txt | python cli.py

# Bash / Zsh
cat sample_urls.txt | python cli.py
```

### 3. Running the Test Suite
All network calls are strictly mocked with offline fixtures, so tests run in less than a second without internet access:

```bash
python -m pytest -v tests/test_checker.py
```

---

## Architectural & Technical Decisions

The design balances accuracy, bandwidth efficiency, and fault tolerance:

| Behavior | Decision | Rationale |
| :--- | :--- | :--- |
| **"Working" Link** | HTTP 2xx direct or resolved redirect | Confirms the client can access the page. |
| **Redirects (3xx)** | Followed up to 5 hops | Normalizes multi-hop redirects (`http` $\to$ `https` $\to$ canonical) and marks final destination as `[REDIRECTED]`. Exceeding 5 hops raises `SERVER_ERROR`. |
| **Auth Required** | HTTP 401 & 403 $\to$ `AUTH_REQUIRED` | Classified as **operational** (non-failure). Internal tools, password-protected portals, or client dashboards are valid links that merely require login. |
| **Request Method** | `HEAD` first $\to$ fallback to `GET` | `HEAD` fetches only headers, saving bandwidth. If a server or WAF rejects `HEAD` with `405`, `403`, or `501`, the tool immediately falls back to `GET` with `stream=True` to avoid downloading large file bodies into memory. |
| **Timeouts** | 10s connect, 15s read | Tuple `(10.0, 15.0)` prevents hanging indefinitely on unresponsive servers while allowing sufficient time for high-latency handshakes. |
| **Deduplication** | Keyed by `(host.lower(), path)` | Strips client-side fragments (`#section`), normalizes hostnames to lowercase, and marks repeats as `[DUPLICATE]` without making redundant network calls. |
| **Validation** | Regex & URL parser | Unencoded spaces, missing schemes, or non-HTTP schemes are flagged as `[INVALID]` before hitting the network. |
| **Resilience** | Isolated `try/except` per URL | A network error, socket drop, or malformed input on one link never halts or disrupts remaining link checks. |

---

## Sample Input and Generated Report

### Sample Input (`sample_urls.txt`)
```text
https://example.com
http://example.com
https://example.com#faq
HTTPS://EXAMPLE.COM/
not-a-valid-url-format
https://example.com/has space/invalid
https://httpbin.org/status/200
https://httpbin.org/redirect/2
https://httpbin.org/status/401
https://httpbin.org/status/403
https://httpbin.org/status/404
https://httpbin.org/status/500
https://nonexistent-domain-for-link-checker-test-xyz.org
```

### Generated Output (`sample_report.txt`)
```text
[WORKING]          https://example.com (HTTP 200 OK)
[DUPLICATE]        http://example.com (Duplicate entry (matches previously evaluated host and path))
[DUPLICATE]        https://example.com#faq (Duplicate entry (matches previously evaluated host and path))
[DUPLICATE]        HTTPS://EXAMPLE.COM/ (Duplicate entry (matches previously evaluated host and path))
[INVALID]          not-a-valid-url-format (Invalid URL format (missing http/https scheme or contains spaces))
[INVALID]          https://example.com/has space/invalid (Invalid URL format (missing http/https scheme or contains spaces))
[WORKING]          https://httpbin.org/status/200 (HTTP 200 OK)
[REDIRECTED]       https://httpbin.org/redirect/2 -> https://httpbin.org/get (Redirected (2 hops) to https://httpbin.org/get (HTTP 200))
[AUTH_REQUIRED]    https://httpbin.org/status/401 (HTTP 401 Authentication/Access Restricted)
[AUTH_REQUIRED]    https://httpbin.org/status/403 (HTTP 403 Authentication/Access Restricted)
[NOT_FOUND]        https://httpbin.org/status/404 (HTTP 404 Not Found)
[SERVER_ERROR]     https://httpbin.org/status/500 (HTTP 500 Server Error)
[CONNECTION_ERROR] https://nonexistent-domain-for-link-checker-test-xyz.org (Connection failed (DNS lookup failure, connection refused, or SSL error))

================================================================================
                             LINK CHECK SUMMARY
================================================================================
Total Links Processed:   13
--------------------------------------------------------------------------------
OPERATIONAL / ACCESSIBLE:
  - Working (2xx):        2
  - Redirected:           1
  - Auth Required:        2  [401/403 - restricted access, non-failure]
  - Duplicate Entries:    3  [skipped re-checking]

BROKEN / ISSUES FOUND:
  - Not Found (404):      1
  - Server Error (5xx):   1
  - Timed Out:            0
  - Connection/DNS Error: 1
  - Invalid Format:       2
================================================================================
OVERALL RESULT: ATTENTION NEEDED (5 broken links found)
================================================================================
```

---

## Technical Evaluation Q&A

### 1. What questions would you ask us before starting?
1. **Network Scope & Target Environments**: Are the links shared with clients primarily public web pages, or do they include internal corporate links (behind client VPNs, staging environments, or internal DNS)?
2. **Acceptable Throughput vs. Rate Limiting**: Is link checking run for lists of 10–50 URLs, or thousands? If thousands, should we incorporate asynchronous concurrency (`aiohttp` / `httpx`), and are there domain-specific rate limits to respect so we don't trigger anti-DDoS IP bans?
3. **Authentication Expectations**: When a client needs to access a link requiring credentials (e.g. SharePoint, Jira, client portal), should the tool accept credentials/headers (Basic Auth, Bearer tokens, or session cookies), or is categorizing as `AUTH_REQUIRED` sufficient?
4. **Output & Integration Formats**: Is human-readable terminal output the only desired presentation, or will this tool feed into CI/CD pipelines, Slack alerts, or database storage requiring structured JSON/CSV output?
5. **Dynamic / Single Page Apps (SPAs)**: Do any target pages return an initial HTTP 200 shell but render a client-side 404 via JavaScript (e.g. React/Vue router)?

---

### 2. What assumptions did you make?
- **Definition of "Working"**: A link is considered working if it directly returns HTTP 2xx, or redirects and successfully settles on HTTP 2xx within 5 hops.
- **Login Requirements Are Not Failures**: HTTP 401 (Unauthorized) and HTTP 403 (Forbidden) indicate that the server exists, the route is mapped, and the resource is intentionally protected. Because team members often share links to password-protected documents or staging tools, flagging them as broken would cause false alarms.
- **Deduplication Scope**: Deduplicating by `lowercase host + path` and stripping `#fragment` reflects how the web functions: fragments are handled purely on the client side by the browser and are never sent over the wire to the server.
- **Safety with Large Payloads**: For the GET fallback, `stream=True` is assumed necessary to avoid buffering multi-gigabyte files (e.g., download links to ISOs or videos) into RAM.
- **Exit Code Convention**: Exit code `0` is returned when all links are accessible (including `AUTH_REQUIRED` and `DUPLICATE`), while exit code `1` is returned when any link is broken (404, 5xx, timeout, DNS error, or invalid format) to support automated pipeline checks.

---

### 3. Which edge cases did you test?
The automated test suite (`tests/test_checker.py`, 27 unit tests) covers:
- **Direct 200 OK**: Normal responsive webpage.
- **Multi-hop Redirects (301/302 $\to$ 200)**: Verifies that final destination URL and hop counts are tracked.
- **Redirect Loops**: Verifies that redirects exceeding 5 hops are caught as `SERVER_ERROR` without getting stuck in an infinite loop.
- **HTTP 404 & 5xx (500, 503)**: Classified as `NOT_FOUND` and `SERVER_ERROR` respectively.
- **HTTP 401 & 403**: Classified as `AUTH_REQUIRED` and validated as `is_working = True`.
- **HEAD Rejection with GET Fallback**:
  - Servers returning 405 Method Not Allowed on HEAD, succeeding with 200 on GET.
  - CDNs/WAFs blocking HEAD with 403 Forbidden, succeeding with 200 on GET.
  - HEAD returning 403, and GET also returning 403 (confirming true `AUTH_REQUIRED`).
- **Timeouts**: Connect timeouts (10s) and read timeouts (15s) separated and classified as `TIMEOUT`.
- **DNS / Network Drop**: Connection failures and non-existent domains classified as `CONNECTION_ERROR`.
- **Malformed URL Inputs**: Missing schemes (`example.com`), unencoded spaces (`https://site.com/foo bar`), and non-HTTP schemes (`ftp://`, `file://`) marked `INVALID` with **zero** network requests made.
- **Deduplication Normalization**: Case insensitivity in host (`EXAMPLE.COM` vs `example.com`), identical paths, and different fragments (`#step1` vs `#step2`) marked `DUPLICATE` with zero additional network requests.
- **Fault Tolerance**: Throwing arbitrary unhandled exceptions inside the processing loop to verify that remaining URLs continue to be evaluated uninterrupted.

---

### 4. Can a link fail in your tool but still work in someone's browser? Why?
**Yes, absolutely.** Here are the key reasons:

1. **Client-Side Single Page Apps (SPAs) & JavaScript Rendering**:
   - Our tool only evaluates HTTP status codes. If a server uses client-side routing, it might return HTTP 200 with an empty HTML template, and JavaScript in the browser renders the actual page (or redirects to a client-side 404). Conversely, some sites return 404 on direct HTTP requests if they expect an existing client-side session or service worker.
2. **Anti-Bot and WAF Challenges (Cloudflare, Akamai, Datadome)**:
   - Modern anti-bot services evaluate browser fingerprints (TLS JA3/JA4 fingerprints, HTTP/2 header order, Canvas rendering, and JavaScript challenges). Even with a browser-like User-Agent, Python's `requests` lacks a JavaScript runtime and may receive HTTP 403 Forbidden or 429 Too Many Requests, whereas a human in Chrome passes effortlessly.
3. **Existing Browser Cookies, Session State & SSO**:
   - A user's browser may hold active session cookies or SAML/OAuth tokens for internal tools (Google Workspace, Notion, Jira). The CLI tool sends unauthenticated requests and might receive a 401 or redirect to a login portal.
4. **Internal Corporate VPN & Split-Tunnel DNS**:
   - If an employee is on a corporate VPN with private DNS resolution, an intranet link (e.g. `http://dashboard.internal/`) works in their browser. If the CLI tool is executed on a runner or machine outside the VPN, it will fail with `CONNECTION_ERROR` (DNS resolution failure).
5. **Corporate SSL/TLS Certificates**:
   - Many enterprises install custom root CA certificates on employee laptops for SSL inspection. Python's `requests` uses its own bundled Mozilla certificates (`certifi`) and will fail with `SSLError` unless configured to trust the corporate root CA.
6. **Geo-blocking and IP Reputation**:
   - Some servers block requests coming from cloud provider IP ranges (AWS, GCP, DigitalOcean) while allowing residential ISP IP addresses.

---

### 5. What would you improve with more time?
1. **Asynchronous / Concurrent Checking**:
   - Refactor the checking engine using `asyncio` and `aiohttp` or `httpx` with a configurable worker pool (e.g., `--concurrency 10`). This would reduce execution time for 500 links from minutes to seconds while preventing socket exhaustion.
2. **Configurable Machine-Readable Exports**:
   - Add `--format json` and `--format csv` flags so results can be directly consumed by automated scripts, saved as artifacts, or ingested into reporting dashboards.
3. **Optional Headless Browser Verification**:
   - Integrate an optional `--browser` flag using Playwright or Chromium to verify JavaScript-heavy SPAs and bypass basic Cloudflare/WAF challenges.
4. **Retry Logic with Exponential Backoff**:
   - Add automatic retry for transient network glitches, 429 Rate Limits (respecting `Retry-After` headers), and temporary 503 Overloaded states.
5. **Corporate Environment Support**:
   - Add flags for proxy configuration (`--proxy`) and custom corporate CA certificates (`--ca-bundle` or integration with the OS trust store via `truststore`).

---

## AI & Resource Disclosure
In accordance with assignment guidelines:
- **AI Tool Used**: Google Antigravity IDE (powered by Gemini models).
- **How AI Was Utilized**: AI assisted in scaffolding initial project structure, drafting the parameterized test suite in `tests/test_checker.py`, and formulating comprehensive edge-case analysis.
- **Human Review & Verification**: Every architectural decision (tuple timeouts, HEAD-to-GET fallback with `stream=True`, deduplication key structure, and exception isolation) was verified through automated pytest test suites and manual CLI end-to-end testing against live endpoints.
