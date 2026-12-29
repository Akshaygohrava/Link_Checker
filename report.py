"""Reporting module for Link Checker.

Produces clean, human-readable terminal output for per-link results
and an aggregated summary report.
"""

from collections import Counter
from typing import List

from checker import Result, Status


def format_result(result: Result) -> str:
    """Formats an individual Result into a readable, aligned status line.

    Non-obvious decision: Using bracketed, fixed-width status tags like [WORKING]
    and [REDIRECTED] ensures easy visual scanning on any terminal. For redirected links,
    we explicitly display 'url -> final_url' so the user immediately sees the destination.
    """
    tag = f"[{result.status.value}]".ljust(18)

    # For redirected links, show the transition from origin to destination
    if result.status == Status.REDIRECTED and result.final_url:
        link_display = f"{result.url} -> {result.final_url}"
    else:
        link_display = result.url

    return f"{tag} {link_display} ({result.message})"


def format_summary(results: List[Result]) -> str:
    """Generates an aggregated summary report from a list of Results.

    Non-obvious decision: Separating operational links (WORKING, REDIRECTED,
    AUTH_REQUIRED, DUPLICATE) from broken links (NOT_FOUND, SERVER_ERROR, TIMEOUT,
    CONNECTION_ERROR, INVALID). In enterprise client sharing, password-protected
    or internal SSO pages (401/403) are valid working links that merely require login,
    so treating them as operational prevents false alarm reports to clients.
    """
    counts = Counter(r.status for r in results)
    total = len(results)

    working = counts[Status.WORKING]
    redirected = counts[Status.REDIRECTED]
    auth_required = counts[Status.AUTH_REQUIRED]
    duplicates = counts[Status.DUPLICATE]

    not_found = counts[Status.NOT_FOUND]
    server_error = counts[Status.SERVER_ERROR]
    timeout = counts[Status.TIMEOUT]
    connection_error = counts[Status.CONNECTION_ERROR]
    invalid = counts[Status.INVALID]

    # Total failures are URLs that a client definitely cannot access
    failures = not_found + server_error + timeout + connection_error + invalid

    divider = "=" * 80
    thin_divider = "-" * 80

    lines = [
        "",
        divider,
        "                             LINK CHECK SUMMARY",
        divider,
        f"Total Links Processed:   {total}",
        thin_divider,
        "OPERATIONAL / ACCESSIBLE:",
        f"  - Working (2xx):        {working}",
        f"  - Redirected:           {redirected}",
        f"  - Auth Required:        {auth_required}  [401/403 - restricted access, non-failure]",
        f"  - Duplicate Entries:    {duplicates}  [skipped re-checking]",
        "",
        "BROKEN / ISSUES FOUND:",
        f"  - Not Found (404):      {not_found}",
        f"  - Server Error (5xx):   {server_error}",
        f"  - Timed Out:            {timeout}",
        f"  - Connection/DNS Error: {connection_error}",
        f"  - Invalid Format:       {invalid}",
        divider,
    ]

    if failures == 0:
        lines.append("OVERALL RESULT: SUCCESS (All links operational or access-controlled)")
    else:
        lines.append(f"OVERALL RESULT: ATTENTION NEEDED ({failures} broken link{'s' if failures > 1 else ''} found)")

    lines.append(divider)
    return "\n".join(lines)
