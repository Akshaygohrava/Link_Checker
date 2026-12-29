"""Unit tests for Link Checker core functionality.

All HTTP requests are mocked to test deterministic behavior offline without network access.
Covers: 200 OK, 301/302 redirects, 404, 500, timeouts, connection errors, invalid format,
duplicate detection, auth requirements (401/403), and fallback from HEAD to GET.
"""

from unittest.mock import MagicMock, patch
import pytest
from requests.exceptions import ConnectionError, ConnectTimeout, ReadTimeout, TooManyRedirects

from checker import (
    check_url,
    check_urls,
    get_dedupe_key,
    is_valid_url,
    Result,
    Status,
)


def create_mock_response(status_code: int, url: str, history=None):
    """Helper to create a mock requests.Response."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.url = url
    resp.history = history or []
    return resp


class TestUrlValidation:
    """Tests syntax validation without network overhead."""

    def test_valid_urls(self):
        assert is_valid_url("https://example.com") is True
        assert is_valid_url("http://example.com/path?query=1") is True
        assert is_valid_url("https://sub.domain.org/foo#bar") is True

    def test_invalid_urls_no_scheme(self):
        # Missing scheme must be marked invalid without network call
        assert is_valid_url("example.com") is False
        assert is_valid_url("www.example.com/path") is False

    def test_invalid_urls_unsupported_scheme(self):
        assert is_valid_url("ftp://example.com/file.txt") is False
        assert is_valid_url("file:///etc/passwd") is False

    def test_invalid_urls_spaces(self):
        # Spaces inside URL format are invalid
        assert is_valid_url("https://example .com") is False
        assert is_valid_url("https://example.com/some path") is False
        assert is_valid_url("https:// example.com") is False

    def test_invalid_urls_empty_or_malformed(self):
        assert is_valid_url("") is False
        assert is_valid_url("http://") is False
        assert is_valid_url("not a url at all") is False


class TestDeduplication:
    """Tests normalization and deduplication logic."""

    def test_dedupe_key_host_case_insensitivity(self):
        # Hostnames are case-insensitive
        key1 = get_dedupe_key("https://EXAMPLE.COM/about")
        key2 = get_dedupe_key("https://example.com/about")
        assert key1 == key2

    def test_dedupe_key_strips_fragment(self):
        # Fragments must be stripped
        key1 = get_dedupe_key("https://example.com/doc#section-1")
        key2 = get_dedupe_key("https://example.com/doc#section-2")
        key3 = get_dedupe_key("https://example.com/doc")
        assert key1 == key2 == key3

    def test_dedupe_key_path_preserves_case(self):
        # Paths are case-sensitive in HTTP
        key1 = get_dedupe_key("https://example.com/Page")
        key2 = get_dedupe_key("https://example.com/page")
        assert key1 != key2


class TestCheckUrlResponses:
    """Tests HTTP response code handling and mock network behavior."""

    @patch("requests.Session.head")
    def test_working_200_ok(self, mock_head):
        mock_head.return_value = create_mock_response(200, "https://example.com")

        result = check_url("https://example.com")
        assert result.status == Status.WORKING
        assert result.status_code == 200
        assert result.is_working is True

    @patch("requests.Session.head")
    def test_redirect_to_200(self, mock_head):
        # 3xx redirect chain ending at 200 OK
        redirect_hop = create_mock_response(301, "http://example.com")
        mock_head.return_value = create_mock_response(
            200,
            "https://example.com/",
            history=[redirect_hop],
        )

        result = check_url("http://example.com")
        assert result.status == Status.REDIRECTED
        assert result.status_code == 200
        assert result.final_url == "https://example.com/"
        assert result.is_working is True

    @patch("requests.Session.head")
    def test_not_found_404(self, mock_head):
        mock_head.return_value = create_mock_response(404, "https://example.com/missing")

        result = check_url("https://example.com/missing")
        assert result.status == Status.NOT_FOUND
        assert result.status_code == 404
        assert result.is_working is False

    @patch("requests.Session.head")
    def test_server_error_500(self, mock_head):
        mock_head.return_value = create_mock_response(500, "https://example.com/crash")

        result = check_url("https://example.com/crash")
        assert result.status == Status.SERVER_ERROR
        assert result.status_code == 500
        assert result.is_working is False

    @patch("requests.Session.head")
    def test_server_error_503(self, mock_head):
        mock_head.return_value = create_mock_response(503, "https://example.com/overloaded")

        result = check_url("https://example.com/overloaded")
        assert result.status == Status.SERVER_ERROR
        assert result.status_code == 503
        assert result.is_working is False

    @patch("requests.Session.head")
    def test_auth_required_401(self, mock_head):
        # 401 is AUTH_REQUIRED, explicitly non-failure
        mock_head.return_value = create_mock_response(401, "https://example.com/admin")

        result = check_url("https://example.com/admin")
        assert result.status == Status.AUTH_REQUIRED
        assert result.status_code == 401
        assert result.is_working is True

    @patch("requests.Session.get")
    @patch("requests.Session.head")
    def test_auth_required_403_after_fallback(self, mock_head, mock_get):
        # HEAD returns 403, triggers GET fallback, GET also returns 403
        mock_head.return_value = create_mock_response(403, "https://example.com/private")
        mock_get.return_value = create_mock_response(403, "https://example.com/private")

        result = check_url("https://example.com/private")
        assert mock_head.called
        assert mock_get.called
        assert result.status == Status.AUTH_REQUIRED
        assert result.status_code == 403
        assert result.is_working is True

    @patch("requests.Session.get")
    @patch("requests.Session.head")
    def test_fallback_head_405_to_get_200(self, mock_head, mock_get):
        # Server disallows HEAD (405 Method Not Allowed), but GET succeeds with 200
        mock_head.return_value = create_mock_response(405, "https://example.com/no-head")
        mock_get.return_value = create_mock_response(200, "https://example.com/no-head")

        result = check_url("https://example.com/no-head")
        assert mock_head.called
        assert mock_get.called
        assert result.status == Status.WORKING
        assert result.status_code == 200
        assert result.is_working is True

    @patch("requests.Session.get")
    @patch("requests.Session.head")
    def test_fallback_head_403_to_get_200(self, mock_head, mock_get):
        # WAF/CDN blocks HEAD with 403, but GET succeeds with 200
        mock_head.return_value = create_mock_response(403, "https://example.com/waf-block")
        mock_get.return_value = create_mock_response(200, "https://example.com/waf-block")

        result = check_url("https://example.com/waf-block")
        assert mock_head.called
        assert mock_get.called
        assert result.status == Status.WORKING
        assert result.status_code == 200

    @patch("requests.Session.head")
    def test_connect_timeout(self, mock_head):
        mock_head.side_effect = ConnectTimeout("Connection timed out")

        result = check_url("https://example.com/slow-connect")
        assert result.status == Status.TIMEOUT
        assert result.is_working is False

    @patch("requests.Session.head")
    def test_read_timeout(self, mock_head):
        mock_head.side_effect = ReadTimeout("Read timed out")

        result = check_url("https://example.com/slow-read")
        assert result.status == Status.TIMEOUT
        assert result.is_working is False

    @patch("requests.Session.head")
    def test_connection_error_dns_fail(self, mock_head):
        mock_head.side_effect = ConnectionError("Failed to resolve 'nonexistent.domain.fake'")

        result = check_url("https://nonexistent.domain.fake")
        assert result.status == Status.CONNECTION_ERROR
        assert result.is_working is False

    @patch("requests.Session.head")
    def test_too_many_redirects(self, mock_head):
        mock_head.side_effect = TooManyRedirects("Exceeded 5 redirects")

        result = check_url("https://example.com/infinite-redirect")
        assert result.status == Status.SERVER_ERROR
        assert "5 hops" in result.message
        assert result.is_working is False


class TestCheckUrlsBatchProcessing:
    """Tests batch processing, duplicate skipping, invalid format, and error isolation."""

    @patch("requests.Session.head")
    def test_batch_and_duplicate_handling(self, mock_head):
        mock_head.return_value = create_mock_response(200, "https://example.com/page")

        raw_urls = [
            "https://example.com/page",
            "https://example.com/page#section1",  # duplicate
            "https://EXAMPLE.com/page",          # duplicate (case insensitive host)
            "https://example.com/other",
        ]

        results = list(check_urls(raw_urls))
        assert len(results) == 4

        assert results[0].status == Status.WORKING
        assert results[1].status == Status.DUPLICATE
        assert results[2].status == Status.DUPLICATE
        assert results[3].status == Status.WORKING

        # Only 2 network calls should have been made for the distinct keys
        assert mock_head.call_count == 2

    @patch("requests.Session.head")
    def test_invalid_urls_no_network_call(self, mock_head):
        raw_urls = [
            "not a url",
            "ftp://files.example.com",
            "https://example.com/has space",
            "https://valid.example.com",
        ]
        mock_head.return_value = create_mock_response(200, "https://valid.example.com")

        results = list(check_urls(raw_urls))
        assert len(results) == 4

        assert results[0].status == Status.INVALID
        assert results[1].status == Status.INVALID
        assert results[2].status == Status.INVALID
        assert results[3].status == Status.WORKING

        # Only 1 network call made (for valid URL)
        assert mock_head.call_count == 1

    @patch("requests.Session.head")
    def test_loop_continues_on_failure(self, mock_head):
        # Verify that an unexpected failure on one URL does not crash the loop
        def side_effect(url, **kwargs):
            if "fail" in url:
                raise RuntimeError("Catastrophic error")
            return create_mock_response(200, url)

        mock_head.side_effect = side_effect

        raw_urls = [
            "https://first.example.com",
            "https://fail.example.com",
            "https://last.example.com",
        ]

        results = list(check_urls(raw_urls))
        assert len(results) == 3
        assert results[0].status == Status.WORKING
        assert results[1].status == Status.SERVER_ERROR
        assert results[2].status == Status.WORKING


class TestReporting:
    """Tests formatting of individual result lines and summary tables."""

    def test_format_result_working(self):
        from report import format_result

        res = Result(
            url="https://example.com",
            status=Status.WORKING,
            status_code=200,
            message="HTTP 200 OK",
        )
        line = format_result(res)
        assert "[WORKING]" in line
        assert "https://example.com" in line
        assert "HTTP 200 OK" in line

    def test_format_result_redirected_shows_destination(self):
        from report import format_result

        res = Result(
            url="http://example.com",
            status=Status.REDIRECTED,
            status_code=200,
            final_url="https://example.com/",
            message="Redirected (1 hop) to https://example.com/ (HTTP 200)",
        )
        line = format_result(res)
        assert "[REDIRECTED]" in line
        assert "http://example.com -> https://example.com/" in line

    def test_format_summary_breakdown(self):
        from report import format_summary

        results = [
            Result("https://ok.com", Status.WORKING, 200),
            Result("http://redir.com", Status.REDIRECTED, 200, "https://redir.com"),
            Result("https://auth.com", Status.AUTH_REQUIRED, 401),
            Result("https://dup.com", Status.DUPLICATE),
            Result("https://bad.com", Status.NOT_FOUND, 404),
        ]
        summary = format_summary(results)
        assert "Total Links Processed:   5" in summary
        assert "Working (2xx):        1" in summary
        assert "Redirected:           1" in summary
        assert "Auth Required:        1" in summary
        assert "Duplicate Entries:    1" in summary
        assert "Not Found (404):      1" in summary
        assert "ATTENTION NEEDED (1 broken link found)" in summary

