"""Command-line interface for the Link Checker.

Accepts URLs via a file path (--file) or standard input (pasted text or piped stream).
"""

import argparse
import sys
from typing import List

from checker import check_urls, Result
from report import format_result, format_summary


def parse_arguments() -> argparse.Namespace:
    """Configures command-line arguments using standard argparse."""
    parser = argparse.ArgumentParser(
        description="Check health of URLs from a file or standard input.",
    )
    parser.add_argument(
        "-f",
        "--file",
        type=str,
        default=None,
        help="Path to a text file containing URLs (one URL per line).",
    )
    return parser.parse_args()


def read_urls(file_path: str = None) -> List[str]:
    """Reads URLs from a file or stdin.

    Non-obvious decision: Checking sys.stdin.isatty().
    When reading from stdin without piping, an interactive user is pasting URLs
    directly into the terminal. Showing a prompt guide helps them understand
    how to signal end-of-file (Ctrl+Z on Windows, Ctrl+D on Unix).
    When piped, no prompt is shown to keep output clean for scripts.
    """
    if file_path:
        try:
            # UTF-8 with replace handles diverse international URL encodings safely
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                return f.readlines()
        except OSError as err:
            print(f"Error opening file '{file_path}': {err}", file=sys.stderr)
            sys.exit(2)

    # Reading from stdin
    if sys.stdin.isatty():
        print(
            "Enter or paste URLs (one per line).\n"
            "Press Ctrl+Z then Enter (Windows) or Ctrl+D (Unix) when finished:\n",
            file=sys.stderr,
        )

    return sys.stdin.readlines()


def main() -> None:
    """Main execution flow for link checking."""
    args = parse_arguments()
    raw_lines = read_urls(args.file)

    results: List[Result] = []

    # Non-obvious decision: Streaming results in real-time.
    # Yielding each result as soon as its HTTP check finishes provides immediate
    # user feedback instead of leaving the terminal unresponsive during long batches.
    for result in check_urls(raw_lines):
        print(format_result(result))
        results.append(result)

    if not results:
        print("No URLs provided to check.", file=sys.stderr)
        sys.exit(0)

    # Print aggregated summary report
    print(format_summary(results))

    # Non-obvious decision: Non-zero exit code on broken links.
    # Exiting with code 1 when non-operational links (404, 5xx, timeout, etc.) exist
    # allows this CLI tool to be integrated directly into CI/CD pipelines and scripts.
    has_failures = any(not r.is_working for r in results)
    sys.exit(1 if has_failures else 0)


if __name__ == "__main__":
    main()
