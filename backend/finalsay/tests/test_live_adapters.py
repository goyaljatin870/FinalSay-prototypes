"""Offline fixtures for allow-listed official live notice sources."""

from pathlib import Path
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest

from finalsay.adapters.base import RawNotice
from finalsay.adapters.live import (
    NitjAcademicAdapter,
    IitbAcademicAdapter,
    PublicSiteClient,
    SourceFetchError,
    SourceNotModified,
    ThaparNoticeAdapter,
    VtuExaminationAdapter,
    DuExaminationAdapter,
    MumbaiCircularAdapter,
    _CatalogRows,
    _read_bounded_response,
    _listing_date,
    _pdf_text,
    _publication_date,
    _MumbaiCircularRows,
    _ThaparNoticeLinks,
    validate_source_url,
)

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeClient:
    def __init__(self, page_url, page_body):
        self.page_url = page_url
        self.page_body = page_body
        self.calls = []

    def get(self, url, max_bytes, **_kwargs):
        self.calls.append((url, max_bytes))
        if url == self.page_url:
            content_type = "application/json" if ".json" in url or "get/all" in url else "text/html"
            return url, {"Content-Type": content_type}, self.page_body
        return url, {"Content-Type": "application/pdf"}, b"fixture-pdf"


def test_thapar_page_parser_only_selects_notice_list_links():
    parser = _ThaparNoticeLinks()
    parser.feed((FIXTURES / "thapar-notice-board.html").read_text())
    assert [title for _href, title in parser.links] == [
        "Auxiliary Examination (August, 2026)",
        "AC ODDSEM 2026-27 (UG-II, III, IV, PG)",
    ]


def test_thapar_student_notices_parser_reads_plain_label_and_unordered_list():
    parser = _ThaparNoticeLinks()
    parser.feed((FIXTURES / "thapar-student-notices.html").read_text())
    assert len(parser.links) == 9
    assert parser.links[0] == (
        "/upload/files/TIET-Hostel Retention Notice (EVEN 2026-27).pdf",
        "Hostel Retention Notice (EVEN Sem 2026-27)",
    )
    assert parser.links[4] == ("https://t.ly/thapar_stud", "Student Notice of Thapar University")
    assert parser.links[-1][1] == "New Health Centre Operating Hours"


def test_thapar_student_notices_adapter_fetches_official_pdf_links(monkeypatch):
    import finalsay.adapters.live as live

    page_url = "https://www.thapar.edu/students/pages/student-notices"
    adapter = ThaparNoticeAdapter("thapar", "Thapar University", page_url, {"www.thapar.edu"})
    adapter.client = _FakeClient(
        page_url, (FIXTURES / "thapar-student-notices.html").read_bytes()
    )
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official student notice PDF text.")

    notices = adapter.fetch()

    assert len(notices) == 8
    assert notices[0].metadata["title"] == "Hostel Retention Notice (EVEN Sem 2026-27)"
    assert notices[-1].metadata["title"] == "New Health Centre Operating Hours"
    assert all("Official student notice PDF text" in n.text for n in notices)
    assert adapter.source_listing_count == 8
    assert adapter.source_snapshot_complete is True
    assert adapter.errors == []
    assert adapter.skipped_external_links == ["https://t.ly/thapar_stud"]
    assert all("t.ly" not in url for url, _size in adapter.client.calls)


def test_real_thapar_pdf_fixture_extracts_text_and_ordinal_publication_date():
    from finalsay.services.notice_dates import parse_publication_date

    body = (FIXTURES / "thapar-hostel-retention.pdf").read_bytes()
    text = _pdf_text(body)
    assert "THAPAR INSTITUTE OF ENGINEERING & TECHNOLOGY" in text
    assert "Hostel Retention & Fee Payment" in text
    assert _publication_date(text) == "12th Nov 2026"
    assert parse_publication_date(_publication_date(text)) is not None


def test_thapar_adapter_counts_conditionally_unchanged_pdf_listings():
    page_url = "https://www.thapar.edu/students/pages/student-notices"
    page = b"<p>NOTICE</p><ul><li><a href='/one.pdf'>One</a></li><li><a href='/two.pdf'>Two</a></li></ul>"
    adapter = ThaparNoticeAdapter("thapar", "Thapar University", page_url, {"www.thapar.edu"})
    fake = _FakeClient(page_url, page)

    def unchanged_get(url, max_bytes, **kwargs):
        if url == page_url:
            return fake.get(url, max_bytes, **kwargs)
        raise SourceNotModified(url)

    adapter.client.get = unchanged_get
    assert adapter.fetch() == []
    assert adapter.source_listing_count == 2
    assert adapter.not_modified_count == 2
    assert adapter.errors == []


def test_thapar_adapter_extracts_pdf_text_and_metadata(monkeypatch):
    import finalsay.adapters.live as live

    page_url = "https://www.thapar.edu/students/pages/dean-academics-notice-board"
    adapter = ThaparNoticeAdapter("thapar", "Thapar Institute", page_url, {"www.thapar.edu"})
    adapter.client = _FakeClient(page_url, (FIXTURES / "thapar-notice-board.html").read_bytes())
    monkeypatch.setattr(
        live,
        "_pdf_text",
        lambda _data: "Notice dated: 12 October 2026. The examination timetable is available in this notice.",
    )
    notices = adapter.fetch()

    assert len(notices) == 2
    assert notices[0].metadata["title"] == "Auxiliary Examination (August, 2026)"
    assert notices[0].source_url.endswith("Auxiliary%20Examinations%20Aug.2026.pdf")
    assert "The examination timetable" in notices[0].text
    assert notices[0].metadata["source_date"] == "12 October 2026"


def test_nitj_feed_decodes_entity_and_extracts_pdf(monkeypatch):
    import finalsay.adapters.live as live

    feed_url = "https://www.nitj.ac.in/api/academicnotices/get/all"
    adapter = NitjAcademicAdapter("nitj", "NIT Jalandhar", feed_url, {"www.nitj.ac.in"})
    adapter.client = _FakeClient(feed_url, (FIXTURES / "nitj-academic-notices.json").read_bytes())
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Scholarship application notice body.")
    notices = adapter.fetch()

    assert len(notices) == 1
    assert notices[0].external_id == "NITJ/ACAD/59"
    assert "Scholarship for J&K Students" in notices[0].text
    assert notices[0].metadata["source_date"] == "27/01/2016"
    assert "J&Kstudents.pdf" in notices[0].source_url


def test_iitb_notice_page_extracts_same_site_circular_pdf(monkeypatch):
    import finalsay.adapters.live as live

    page_url = "https://acad.iitb.ac.in/node/440"
    adapter = IitbAcademicAdapter("iitb", "IIT Bombay", page_url, {"acad.iitb.ac.in"})
    adapter.client = _FakeClient(page_url, (FIXTURES / "iitb-academic-notice.html").read_bytes())
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Circular body from the official academic office.")
    notices = adapter.fetch()

    assert len(notices) == 1
    assert notices[0].metadata["title"] == "Submission of Convocation Form for 64th Convocation."
    assert notices[0].source_url.endswith("64th-Convocation-Circular.pdf")
    assert "Circular body" in notices[0].text


@pytest.mark.parametrize(
    ("adapter_type", "slug", "host", "url"),
    [
        (VtuExaminationAdapter, "vtu", "vtu.ac.in", "https://vtu.ac.in/category/examination/"),
        (DuExaminationAdapter, "university-of-delhi", "exam.du.ac.in", "https://exam.du.ac.in/exam/index.php/notifications"),
    ],
)
def test_selected_university_catalog_adapters_extract_notices_and_pages(
    adapter_type, slug, host, url, monkeypatch
):
    import finalsay.adapters.live as live

    page_two = url + ("&page=2" if "?" in url else "?page=2")
    html_one = (
        "<table><tr><td>Revised Examination Schedule</td><td>Date: 01 November 2026</td>"
        f'<td><a href="/files/first.pdf">Revised Examination Schedule</a></td></tr></table>'
        f'<a href="{page_two}">2</a>'
    ).encode()
    html_two = (
        '<table><tr><td>Examination timetable</td>'
        '<td><a href="/files/second.pdf">Examination timetable</a></td></tr></table>'
    ).encode()

    class CatalogClient:
        def get(self, target, _limit, **_kwargs):
            if target == url:
                return target, {"Content-Type": "text/html"}, html_one
            if target == page_two:
                return target, {"Content-Type": "text/html"}, html_two
            return target, {"Content-Type": "application/pdf"}, b"fixture"

    adapter = adapter_type(slug, slug, url, {host, "www." + host})
    adapter.catalog_page_limit = 2
    adapter.client = CatalogClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official examination notice body.")

    notices = adapter.fetch()

    assert len(notices) == 2
    assert notices[0].institution_slug == slug
    assert notices[0].metadata["source_date"] == "01 November 2026"
    assert all(notice.source_url.endswith(".pdf") for notice in notices)


def test_delhi_backfill_fetches_five_bounded_pages_and_keeps_next_cursor():
    source_url = "https://exam.du.ac.in/exam/index.php/notifications"
    page_url = lambda offset: f"{source_url}?offset={offset}"

    def page_html(offset):
        next_link = (
            f'<a href="{page_url(offset + 20)}">Next</a>'
            if offset <= 100
            else ""
        )
        return f"<html>{next_link}</html>".encode()

    class OffsetClient:
        def __init__(self):
            self.calls = []

        def get(self, target, _limit, **_kwargs):
            self.calls.append(target)
            offset = int(target.rsplit("=", 1)[1])
            return target, {"Content-Type": "text/html"}, page_html(offset)

    adapter = DuExaminationAdapter(
        "university-of-delhi", "University of Delhi Examination", source_url,
        {"exam.du.ac.in"},
    )
    client = OffsetClient()
    adapter.client = client

    pages = adapter._catalog_urls(source_url, page_html(0))

    assert len(pages) == 6  # current plus five historical pages
    assert client.calls == [page_url(offset) for offset in (20, 40, 60, 80, 100)]
    assert adapter.backfill_next_cursor == page_url(120)
    assert adapter.backfill_complete is False
    assert adapter.notice_limit == 120


def test_delhi_sparse_pagination_advances_by_offset_without_skipping_to_last():
    source_url = "https://exam.du.ac.in/exam/notifications?offset=40"
    candidates = [
        "https://exam.du.ac.in/exam/notifications?offset=20",
        "https://exam.du.ac.in/exam/notifications?offset=40",
        "https://exam.du.ac.in/exam/notifications?offset=20",
        "https://exam.du.ac.in/exam/notifications?offset=420",
    ]
    adapter = DuExaminationAdapter(
        "university-of-delhi", "University of Delhi Examination",
        "https://exam.du.ac.in/exam/index.php/notifications", {"exam.du.ac.in"},
    )

    assert adapter._next_page(source_url, candidates) == (
        "https://exam.du.ac.in/exam/notifications?offset=60"
    )
    assert adapter._next_page(
        "https://exam.du.ac.in/exam/notifications?offset=400", candidates
    ) == "https://exam.du.ac.in/exam/notifications?offset=420"
    assert adapter._next_page(
        "https://exam.du.ac.in/exam/notifications?offset=420", candidates
    ) is None


def test_delhi_catalog_keeps_notice_rows_with_non_document_links():
    source_url = "https://exam.du.ac.in/exam/index.php/notifications"
    listing = (
        "<table>"
        '<tr><td>Notice dated 01 November 2026</td>'
        '<td><a href="/exam/notice/revised-exam-form">Revised examination form deadline</a></td></tr>'
        "</table>"
    ).encode()

    class DelhiCatalogClient:
        def get(self, target, _limit, **_kwargs):
            assert target == source_url
            return target, {"Content-Type": "text/html"}, listing

    adapter = DuExaminationAdapter(
        "university-of-delhi", "University of Delhi Examination", source_url,
        {"exam.du.ac.in"},
    )
    adapter.client = DelhiCatalogClient()

    notices = adapter.fetch()

    assert len(notices) == 1
    assert notices[0].source_url == "https://exam.du.ac.in/exam/notice/revised-exam-form"
    assert notices[0].metadata["title"] == "Revised examination form deadline"
    assert notices[0].metadata["extraction_quality"] == "listing_only"


def test_catalog_snapshot_is_bounded_and_resumes_between_polls():
    source_url = "https://exam.du.ac.in/exam/index.php/notifications"

    def page_url(offset):
        return source_url if offset == 0 else f"{source_url}?offset={offset}"

    def page_html(offset):
        next_link = f'<a href="{page_url(offset + 20)}">Next</a>' if offset < 100 else ""
        row = (
            f'<tr><td><a href="/uploads/{offset}.pdf">Notice {offset}</a></td></tr>'
            if offset < 120 else ""
        )
        return f"<html><table>{row}</table>{next_link}</html>".encode()

    class OffsetClient:
        def __init__(self):
            self.calls = []

        def get(self, target, _limit, **_kwargs):
            self.calls.append(target)
            offset = int(parse_qs(urlsplit(target).query).get("offset", [0])[0])
            return target, {"Content-Type": "text/html"}, page_html(offset)

    adapter = DuExaminationAdapter(
        "university-of-delhi", "University of Delhi Examination", source_url,
        {"exam.du.ac.in"},
    )
    client = OffsetClient()
    adapter.client = client
    adapter._complete_catalog_snapshot(source_url, page_html(0))

    assert len(client.calls) == 4  # the current page plus at most four extra pages
    assert adapter.source_snapshot_complete is False
    assert adapter.source_snapshot_cursor == page_url(100)
    first_slice = set(adapter.source_snapshot_keys)

    adapter.snapshot_cursor = adapter.source_snapshot_cursor
    adapter._complete_catalog_snapshot(source_url, page_html(0))

    assert adapter.source_snapshot_complete is True
    assert adapter.source_snapshot_cursor is None
    assert len(first_slice | adapter.source_snapshot_keys) == 6


def test_delhi_drive_pdf_uses_readonly_api_response(monkeypatch):
    import sys
    import types
    import finalsay.adapters.live as live

    class Response:
        status_code = 200
        headers = {"Content-Type": "application/pdf", "Content-Length": "9"}

        def iter_content(self, chunk_size):
            assert chunk_size == live.RESPONSE_CHUNK_BYTES
            yield b"%PDF-test"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def close(self):
            return None

    requests_module = types.SimpleNamespace(get=lambda _url, **_kwargs: Response())
    import finalsay.config as config

    monkeypatch.setattr(
        config, "get_settings",
        lambda: types.SimpleNamespace(live_polling_allowed=True, google_drive_service_account_file="/tmp/reader.json"),
    )
    adapter = DuExaminationAdapter(
        "university-of-delhi", "University of Delhi Examination",
        "https://exam.du.ac.in/exam/index.php/notifications", {"exam.du.ac.in"},
    )
    adapter._drive_access_token = "test-readonly-token"
    monkeypatch.setitem(sys.modules, "requests", requests_module)
    monkeypatch.setattr(live, "_pdf_text", lambda data: "Certificate Course in Tibetan Language, dated 07 October 2026")

    notice = adapter._drive_pdf(
        "https://drive.google.com/file/d/abc_123/view?usp=drive_link",
        "Certificate Course in Tibetan Language",
    )

    assert notice is not None
    assert notice.source_url.startswith("https://drive.google.com/file/d/abc_123/")
    assert notice.metadata["extraction_quality"] == "extracted"
    assert notice.metadata["source_content_sha256"]
    assert "07 October 2026" in notice.text


def test_drive_file_id_rejects_noncanonical_or_other_hosts():
    adapter = DuExaminationAdapter(
        "university-of-delhi", "University of Delhi Examination",
        "https://exam.du.ac.in/exam/index.php/notifications", {"exam.du.ac.in"},
    )
    assert adapter._drive_file_id("https://drive.google.com/file/d/abc-123/view?x=1") == "abc-123"
    assert adapter._drive_file_id("https://drive.google.com.evil.test/file/d/abc/view") is None
    assert adapter._drive_file_id("https://drive.google.com/uc?id=abc") is None


def test_http_response_read_has_an_overall_time_limit():
    class EndlessResponse:
        headers = {}
        fp = None

        def read(self, size):
            return b"x" * size

    times = iter((0.0, 0.0, 46.0))
    with pytest.raises(SourceFetchError, match="45-second time limit"):
        _read_bounded_response(EndlessResponse(), 200_000, clock=lambda: next(times))


def test_http_response_rejects_oversized_content_length():
    class OversizedResponse:
        headers = {"Content-Length": "1001"}
        fp = None

        def read(self, _size):
            raise AssertionError("must reject size before reading the response")

    with pytest.raises(SourceFetchError, match="exceeded 1000 bytes"):
        _read_bounded_response(OversizedResponse(), 1000)


def test_http_response_reads_buffered_body_when_socket_is_already_closed():
    class ClosedSocket:
        def fileno(self):
            return -1

        def settimeout(self, _timeout):
            raise AssertionError("closed sockets must not be configured")

    class Raw:
        _sock = ClosedSocket()

    class BufferedFile:
        raw = Raw()

    class BufferedResponse:
        headers = {}
        fp = BufferedFile()

        def __init__(self):
            self.chunks = iter((b"buffered notice", b""))

        def read(self, _size):
            return next(self.chunks)

    assert _read_bounded_response(BufferedResponse(), 100) == b"buffered notice"


def test_public_site_client_returns_not_modified_only_for_conditional_fetch(monkeypatch):
    import finalsay.adapters.live as live

    class NotModifiedResponse:
        status = 304
        headers = {}
        fp = None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, _size):
            return b""

    class Opener:
        def open(self, request, timeout):
            assert request.get_header("If-none-match") == '"stable-etag"'
            assert timeout in (18, 45)
            return NotModifiedResponse()

    monkeypatch.setattr(live, "_host_is_public", lambda _host: True)
    client = PublicSiteClient({"vtu.ac.in"})
    client._opener = Opener()

    with pytest.raises(SourceNotModified):
        client.get(
            "https://vtu.ac.in/files/notice.pdf",
            1024,
            check_robots=False,
            request_headers={"If-None-Match": '"stable-etag"'},
            allow_not_modified=True,
        )


def test_document_uses_saved_validator_and_treats_304_as_success():
    adapter = VtuExaminationAdapter(
        "vtu", "VTU", "https://vtu.ac.in/category/examination/", {"vtu.ac.in"}
    )
    url = "https://vtu.ac.in/files/notice.pdf"
    adapter.document_validators[url] = {"etag": '"stable-etag"', "last_modified": None}

    class NotModifiedClient:
        def get(self, target, _limit, **kwargs):
            assert target == url
            assert kwargs["request_headers"] == {"If-None-Match": '"stable-etag"'}
            assert kwargs["allow_not_modified"] is True
            raise SourceNotModified(target)

    adapter.client = NotModifiedClient()

    assert adapter._document(url, "Exam schedule") is None
    assert adapter.errors == []


def test_http_stream_socket_failure_is_retried(monkeypatch):
    import finalsay.adapters.live as live

    monkeypatch.setattr(live, "MIN_REQUEST_INTERVAL", 0)
    monkeypatch.setattr(live.time, "sleep", lambda _seconds: None)

    class Response:
        status = 200
        headers = {}
        fp = None

        def __init__(self, fail_read):
            self.fail_read = fail_read
            self.read_count = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _size):
            self.read_count += 1
            if self.fail_read:
                raise OSError(9, "Bad file descriptor")
            return b"notice body" if self.read_count == 1 else b""

    class Opener:
        def __init__(self):
            self.responses = [Response(True), Response(False)]

        def open(self, _request, timeout):
            assert timeout in (18, 45)
            return self.responses.pop(0)

    client = PublicSiteClient({"vtu.ac.in"})
    client._opener = Opener()

    status, _headers, body = client._get_with_retries(
        "https://vtu.ac.in/notices", 100, "vtu.ac.in"
    )

    assert status == 200
    assert body == b"notice body"


def test_vtu_comment_anchor_does_not_create_duplicate_notice(monkeypatch):
    import finalsay.adapters.live as live

    source_url = "https://vtu.ac.in/category/examination/"
    post_url = "https://vtu.ac.in/2026/11/41981/"
    listing = (
        '<article><a href="/2026/11/41981/">Revised exam timetable</a>'
        '<a href="/2026/11/41981/#respond">No Comment</a></article>'
    ).encode()
    detail = (
        '<ul class="post-attachments"><li><a href="/files/timetable.pdf">PDF</a></li></ul>'
    ).encode()

    class VtuClient:
        def get(self, target, _limit, **_kwargs):
            if target == source_url:
                return target, {"Content-Type": "text/html"}, listing
            if target == post_url:
                return target, {"Content-Type": "text/html"}, detail
            return target, {"Content-Type": "application/pdf"}, b"fixture"

    adapter = VtuExaminationAdapter("vtu", "VTU", source_url, {"vtu.ac.in"})
    adapter.client = VtuClient()
    adapter.backfill_complete = True
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Actual examination timetable text.")

    notices = adapter.fetch()

    assert len(notices) == 1
    assert notices[0].external_id == post_url
    assert notices[0].source_url == post_url


def test_catalog_parser_keeps_third_party_pdf_links_as_listing_metadata():
    parser = _CatalogRows()
    parser.feed(
        '<table><tr><td>Notice dated: 2 Nov 2026</td>'
        '<td><a href="https://drive.google.com/file/d/abc/view">PDF Download</a></td></tr></table>'
    )
    assert len(parser.items) == 1
    assert parser.items[0][0].startswith("https://drive.google.com/")


def test_dns_validation_times_out_without_blocking_scrape(monkeypatch):
    import finalsay.adapters.live as live

    release = Event()
    monkeypatch.setattr(live, "DNS_LOOKUP_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(live.socket, "getaddrinfo", lambda *_args, **_kwargs: release.wait())
    try:
        with pytest.raises(SourceFetchError, match="DNS lookup timed out"):
            live.validate_source_url("https://vtu.ac.in/category/examination/", {"vtu.ac.in"})
    finally:
        release.set()


def test_dns_validation_retries_temporary_resolution_errors(monkeypatch):
    import finalsay.adapters.live as live

    calls = []
    sleeps = []

    def resolve(host, port, *, type):
        calls.append((host, port, type))
        if len(calls) == 1:
            raise live.socket.gaierror(live.socket.EAI_AGAIN, "temporary DNS failure")
        return [(None, None, None, None, ("8.8.8.8", 443))]

    monkeypatch.setattr(live.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(live.time, "sleep", sleeps.append)

    assert (
        live.validate_source_url(
            "https://vtu.ac.in/category/examination/", {"vtu.ac.in"}
        )
        == "vtu.ac.in"
    )
    assert len(calls) == 2
    assert sleeps == [0.25]


def test_catalog_parser_captures_delhi_cards_and_offset_pagination():
    parser = _CatalogRows()
    parser.feed(
        '<a class="list-group-item list-group-item-action" '
        'href="https://drive.google.com/file/d/abc/view">'
        '<h6>STUDENT NOTIFICATION 2701-2800</h6><small>04 Nov 2026, 07:43 AM</small>'
        '<small class="badge">STUDENT</small></a>'
        '<a href="https://exam.du.ac.in/exam/notifications?offset=20" rel="next">Next</a>'
    )
    assert len(parser.items) == 1
    assert "2701-2800" in parser.items[0][1]
    assert parser.pages == ["https://exam.du.ac.in/exam/notifications?offset=20"]


def test_catalog_backfill_ignores_backward_numeric_pagination_links():
    adapter = DuExaminationAdapter(
        "university-of-delhi",
        "University of Delhi Examination",
        "https://exam.du.ac.in/exam/notifications",
        {"exam.du.ac.in"},
    )

    current = "https://exam.du.ac.in/exam/notifications?offset=400"
    assert adapter._next_page(
        current,
        [
            "https://exam.du.ac.in/exam/notifications?offset=380",
            "https://exam.du.ac.in/exam/notifications?offset=420",
        ],
    ) == "https://exam.du.ac.in/exam/notifications?offset=420"
    assert adapter._next_page(
        current,
        ["https://exam.du.ac.in/exam/notifications?offset=380"],
    ) is None


def test_catalog_parser_includes_machine_readable_publication_date():
    parser = _CatalogRows()
    parser.feed(
        '<article><a href="/2026/11/41981/">Examination notification</a>'
        '<time datetime="2026-11-06">Nov 6, 2026</time></article>'
    )

    assert len(parser.items) == 1
    assert _listing_date(parser.items[0][2]) == "2026-11-06"


def test_listing_date_prefers_portal_timestamp_over_deadline_in_notice_title():
    row_text = (
        "Notification regarding last date for examination forms is extended upto "
        "15.11.2026. 13 Oct 2026, 07:43 AM STUDENT"
    )
    assert _listing_date(row_text) == "13 Oct 2026, 07:43 AM"


def test_mumbai_parser_extracts_unique_code_title_publication_date_and_pdf():
    parser = _MumbaiCircularRows()
    parser.feed(
        '<table><tr><td>1</td><td>Department of Law</td>'
        '<td><div>Notice - Office Closure on Diwali</div></td><td>211633609200</td>'
        '<td>07/11/2026</td><td><a href="admin/upload/circular/123.pdf">View</a></td></tr></table>'
    )
    assert parser.items == [
        ("admin/upload/circular/123.pdf", "Notice - Office Closure on Diwali", "211633609200", "07/11/2026", "Department of Law")
    ]


def test_mumbai_adapter_extracts_pdf_and_preserves_circular_code(monkeypatch):
    import finalsay.adapters.live as live

    url = "https://mu.ac.in/circular.php"
    body = (
        '<table><tr><td>1</td><td>Department of Law</td>'
        '<td><div>Notice - Office Closure on Diwali</div></td><td>211633609200</td>'
        '<td>07/11/2026</td><td><a href="admin/upload/circular/123.pdf">View</a></td></tr></table>'
    ).encode()

    class MumbaiClient:
        def get(self, target, _limit, **_kwargs):
            if target == url:
                return target, {"Content-Type": "text/html"}, body
            return target, {"Content-Type": "application/pdf"}, b"fixture"

    adapter = MumbaiCircularAdapter("university-of-mumbai", "Mumbai University", url, {"mu.ac.in"})
    adapter.client = MumbaiClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Examination closure notice content.")
    notices = adapter.fetch()
    assert len(notices) == 1
    assert notices[0].external_id == "mumbai:211633609200"
    assert notices[0].metadata["source_date"] == "07/11/2026"
    assert "Department of Law" in notices[0].text
    assert "Examination closure notice content." in notices[0].text


def test_mumbai_backfill_cursor_tracks_circular_code_when_new_rows_are_added(monkeypatch):
    import finalsay.adapters.live as live

    url = "https://mu.ac.in/circular.php"

    def register(codes):
        rows = []
        for index, code in enumerate(codes):
            rows.append(
                f'<tr><td>{index + 1}</td><td>Examinations</td>'
                f'<td>Notice {code}</td><td>{code}</td><td>07/11/2026</td>'
                f'<td><a href="admin/upload/circular/{code}.pdf">View</a></td></tr>'
            )
        return ("<table>" + "".join(rows) + "</table>").encode()

    codes = [f"code-{index}" for index in range(6)]

    class MutableMumbaiClient:
        body = register(codes)

        def get(self, target, _limit, **_kwargs):
            if target == url:
                return target, {"Content-Type": "text/html"}, self.body
            return target, {"Content-Type": "application/pdf"}, b"fixture"

    adapter = MumbaiCircularAdapter("university-of-mumbai", "Mumbai", url, {"mu.ac.in"})
    adapter.notice_limit = 2
    adapter.backfill_cursor = "2"  # persisted pre-fix row-offset checkpoint
    adapter.client = MutableMumbaiClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official circular text.")

    first_batch = adapter.fetch()
    assert adapter.backfill_next_cursor == "mumbai-code:code-3"
    assert adapter.errors == []  # pending historical work is progress, not a fetch failure
    assert {notice.external_id for notice in first_batch} == {
        "mumbai:code-0", "mumbai:code-1", "mumbai:code-2", "mumbai:code-3"
    }

    # A new circular at the front shifts every numeric row offset. The stable
    # cursor must still resume after code-3 and ingest code-4/code-5 next.
    adapter.backfill_cursor = adapter.backfill_next_cursor
    adapter.client.body = register(["new-code", *codes])
    second_batch = adapter.fetch()
    assert {notice.external_id for notice in second_batch} == {
        "mumbai:new-code", "mumbai:code-0", "mumbai:code-4", "mumbai:code-5"
    }
    assert adapter.backfill_complete is True
    assert adapter.backfill_next_cursor is None


def test_mumbai_missing_stable_backfill_cursor_restarts_from_available_history(monkeypatch):
    import finalsay.adapters.live as live

    url = "https://mu.ac.in/circular.php"
    body = (
        '<table><tr><td>1</td><td>Examinations</td><td>Notice A</td>'
        '<td>code-a</td><td>07/11/2026</td><td><a href="a.pdf">PDF</a></td></tr>'
        '<tr><td>2</td><td>Examinations</td><td>Notice B</td>'
        '<td>code-b</td><td>07/11/2026</td><td><a href="b.pdf">PDF</a></td></tr></table>'
    ).encode()

    class MumbaiClient:
        def get(self, target, _limit, **_kwargs):
            return target, {"Content-Type": "text/html"}, body

    adapter = MumbaiCircularAdapter("university-of-mumbai", "Mumbai", url, {"mu.ac.in"})
    adapter.notice_limit = 1
    adapter.backfill_cursor = "mumbai-code:deleted-code"
    adapter.client = MumbaiClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official circular text.")

    notices = adapter.fetch()

    assert {notice.external_id for notice in notices} == {"mumbai:code-a", "mumbai:code-b"}
    assert adapter.backfill_complete is True
    assert adapter.backfill_next_cursor is None
    assert adapter.errors == []


def test_mumbai_adapter_ocr_images_and_skips_suspicious_uploads(monkeypatch):
    import finalsay.adapters.live as live

    url = "https://mu.ac.in/circular.php"
    body = (
        "<table>"
        '<tr><td>1</td><td>Examination</td><td>End semester timetable</td>'
        "<td>211633609200</td><td>07/11/2026</td>"
        '<td><a href="admin/upload/circular/notice.pdf">View</a></td></tr>'
        '<tr><td>2</td><td>Examination</td><td>zocext_zocext_phtml_phtml</td>'
        "<td>822714377999</td><td>29/10/2026</td>"
        '<td><a href="admin/upload/circular/38031zocext_phtml.phtml">View</a></td></tr>'
        '<tr><td>3</td><td>Examination</td><td>Selection Letter - West Zone Inter-University Kabaddi</td>'
        "<td>822714377998</td><td>29/10/2026</td>"
        '<td><a href="admin/upload/circular/selection.jpg">View</a></td></tr>'
        '<tr><td>4</td><td>Examination</td><td>txt9f2c_yjpg</td>'
        "<td>822714377997</td><td>29/10/2026</td>"
        '<td><a href="admin/upload/circular/31196t9f2c_y.jpg">View</a></td></tr>'
        "</table>"
    ).encode()

    class MumbaiClient:
        def get(self, target, _limit, **_kwargs):
            if target == url:
                return target, {"Content-Type": "text/html"}, body
            if target.endswith(".jpg"):
                return target, {"Content-Type": "image/jpeg"}, b"fixture-image"
            return target, {"Content-Type": "application/pdf"}, b"fixture"

    adapter = MumbaiCircularAdapter("university-of-mumbai", "Mumbai University", url, {"mu.ac.in"})
    adapter.client = MumbaiClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official examination notice text.")
    monkeypatch.setattr(
        "finalsay.services.extraction.text_from_image",
        lambda _data, *, timeout=None: "OCR text from official selection letter.",
    )

    notices = adapter.fetch()

    assert len(notices) == 2
    assert any(notice.source_url.endswith("notice.pdf") for notice in notices)
    image_notice = next(notice for notice in notices if notice.source_url.endswith("selection.jpg"))
    assert "OCR text from official selection letter" in image_notice.text
    assert any("skipped unsupported or suspicious Mumbai attachment" in error for error in adapter.errors)


def test_document_fetch_error_log_includes_attachment_url():
    url = "https://mu.ac.in/admin/upload/circular/large-notice.pdf"
    adapter = MumbaiCircularAdapter(
        "university-of-mumbai", "Mumbai University", "https://mu.ac.in/circular.php", {"mu.ac.in"}
    )

    class FailedClient:
        def get(self, _target, _limit, **_kwargs):
            raise SourceFetchError("response exceeded 20000000 bytes")

    adapter.client = FailedClient()

    assert adapter._document(url, "Large official circular") is None
    assert url in adapter.errors[0]
    assert "response exceeded" in adapter.errors[0]


def test_vtu_adapter_follows_post_and_extracts_only_its_attachments(monkeypatch):
    import finalsay.adapters.live as live

    listing_url = "https://vtu.ac.in/category/examination/"
    post_url = "https://vtu.ac.in/2026/11/41981/"
    pdf_url = "https://vtu.ac.in/wp-content/uploads/2026/11/notice.pdf"
    listing = (
        '<article><div class="entry-day">06</div><div class="entry-month">Nov 2026</div>'
        f'<h2><a href="{post_url}">Examination Schedule Revised</a></h2></article>'
    ).encode()
    detail = (
        '<ul class="post-attachments"><li><a href="/wp-content/uploads/2026/11/notice.pdf"></a>'
        '<a href="/wp-content/uploads/2026/11/notice.pdf">Revised examination schedule</a></li></ul>'
        '<a href="/wp-content/uploads/2020/10/vtu_logo.pdf">site menu decoy</a>'
    ).encode()

    class VtuClient:
        def get(self, url, _limit, **_kwargs):
            if url == listing_url:
                return url, {"Content-Type": "text/html"}, listing
            if url == post_url:
                return url, {"Content-Type": "text/html"}, detail
            return url, {"Content-Type": "application/pdf"}, b"%PDF-fake"

    adapter = VtuExaminationAdapter("vtu", "VTU", listing_url, {"vtu.ac.in", "www.vtu.ac.in"})
    adapter.client = VtuClient()
    downloaded = []

    def fake_document(url, title, date=None, external_id=None):
        downloaded.append((url, title, date, external_id))
        return RawNotice(
            text="Official extracted examination timetable PDF content.",
            source_url=url,
            institution_slug="vtu",
            external_id=external_id,
            metadata={"title": title, "source_date": date},
        )

    monkeypatch.setattr(adapter, "_document", fake_document)
    notices = adapter.fetch()
    assert len(notices) == 1
    assert notices[0].source_url == post_url
    assert notices[0].metadata["source_date"] == "06 Nov 2026"
    assert "Official extracted examination timetable PDF content." in notices[0].text
    assert downloaded == [(pdf_url, "Revised examination schedule", "06 Nov 2026", post_url)]


def test_scrape_url_allowlist_rejects_unapproved_hosts_and_non_https():
    with pytest.raises(SourceFetchError):
        validate_source_url("https://127.0.0.1/admin", {"www.thapar.edu"})
    with pytest.raises(SourceFetchError):
        validate_source_url("http://www.thapar.edu/notices", {"www.thapar.edu"})


def test_fixture_scraper_type_is_not_available_for_live_sources():
    from finalsay.adapters.live import validate_scrape_config

    with pytest.raises(SourceFetchError, match="unsupported scraper type"):
        validate_scrape_config("fixture", None, resolve_host=False)


def test_public_host_validation_rejects_private_dns(monkeypatch):
    import finalsay.adapters.live as live

    monkeypatch.setattr(
        live.socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("127.0.0.1", 443))],
    )
    with pytest.raises(SourceFetchError, match="public IP"):
        validate_source_url("https://www.thapar.edu/notices", {"www.thapar.edu"})


def test_html_404_page_at_robots_path_is_not_parsed_as_robot_rules(monkeypatch):
    client = PublicSiteClient({"www.nitj.ac.in"})
    monkeypatch.setattr(
        client,
        "_single_get",
        lambda *_args, **_kwargs: (200, {"Content-Type": "text/plain"}, b"<!doctype html><html>not found</html>"),
    )
    assert client._robots_allows("https://www.nitj.ac.in/notices", "www.nitj.ac.in") is True


def test_canonical_robots_redirect_to_site_home_is_treated_as_no_policy(monkeypatch):
    client = PublicSiteClient({"www.nitj.ac.in"})
    monkeypatch.setattr(
        client,
        "_single_get",
        lambda *_args, **_kwargs: (301, {"Location": "https://nitj.ac.in/"}, b""),
    )
    assert client._robots_allows("https://www.nitj.ac.in/notices", "www.nitj.ac.in") is True


def test_public_client_retries_transient_status_then_returns_success(monkeypatch):
    client = PublicSiteClient({"www.thapar.edu"})
    responses = [
        (503, {"Retry-After": "0"}, b"temporarily unavailable"),
        (200, {"Content-Type": "text/html"}, b"<html>notices</html>"),
    ]
    calls = []
    monkeypatch.setattr(client, "_single_get", lambda url, limit: (calls.append(url), *responses.pop(0))[1:])
    monkeypatch.setattr(client, "_wait_for_host", lambda _host: None)
    monkeypatch.setattr("finalsay.adapters.live.time.sleep", lambda _delay: None)

    status, _headers, body = client._get_with_retries(
        "https://www.thapar.edu/notices", 1000, "www.thapar.edu"
    )
    assert status == 200
    assert body == b"<html>notices</html>"
    assert len(calls) == 2


def test_public_client_stops_after_bounded_transient_failures(monkeypatch):
    client = PublicSiteClient({"www.thapar.edu"})
    calls = []
    monkeypatch.setattr(
        client,
        "_single_get",
        lambda *_args: (calls.append(1), (503, {}, b"busy"))[1],
    )
    monkeypatch.setattr(client, "_wait_for_host", lambda _host: None)
    monkeypatch.setattr("finalsay.adapters.live.time.sleep", lambda _delay: None)

    status, _headers, _body = client._get_with_retries(
        "https://www.thapar.edu/notices", 1000, "www.thapar.edu"
    )
    assert status == 503
    assert len(calls) == 3


def test_generic_scraper_allows_public_https_and_extracts_notices(monkeypatch):
    import finalsay.adapters.live as live
    from finalsay.adapters.live import validate_scrape_config, create_live_adapter

    monkeypatch.setattr(live, "_host_is_public", lambda _host: True)
    validate_scrape_config("generic_html", "https://newuniv.edu.in/notices", resolve_host=False)

    class DummyInst:
        slug = "new-univ"
        name = "New University"
        source_url = "https://newuniv.edu.in/notices"
        scrape_type = "generic_html"

    adapter = create_live_adapter(DummyInst())
    assert adapter.slug == "new-univ"
    assert "newuniv.edu.in" in adapter.allowed_hosts

    sample_html = b"""
    <html>
      <body>
        <h2>Notice Board</h2>
        <a href="/docs/exam_schedule.pdf">Final Examination Schedule 2026</a>
      </body>
    </html>
    """
    monkeypatch.setattr(adapter.client, "get", lambda _url, _max: ("https://newuniv.edu.in/notices", {}, sample_html))
    monkeypatch.setattr(adapter, "_document", lambda url, title, **_kw: live.RawNotice(
        text=f"Subject: {title}\\nExam details here.",
        source_url=url,
        institution_slug="new-univ",
        external_id=url,
        metadata={"title": title, "extraction_quality": "extracted"},
    ))
    notices = adapter.fetch()
    assert len(notices) == 1
    assert notices[0].metadata["title"] == "Final Examination Schedule 2026"
    assert notices[0].source_url == "https://newuniv.edu.in/docs/exam_schedule.pdf"


def test_generic_scraper_filters_nav_links_and_handles_304_without_errors(monkeypatch):
    import finalsay.adapters.live as live
    from finalsay.adapters.live import GenericHtmlNoticeAdapter

    adapter = GenericHtmlNoticeAdapter(
        "new-univ",
        "New University",
        "https://newuniv.edu.in/notices",
        {"newuniv.edu.in"},
    )
    nav_links = "".join(f'<a href="/page-{i}">Nav {i}</a>' for i in range(60))
    html_bytes = (
        f"<html><body>{nav_links}"
        '<a href="/docs/unchanged.pdf">Unchanged Schedule</a>'
        '<a href="/docs/latest.pdf">Latest Schedule</a>'
        "</body></html>"
    ).encode()
    adapter.document_validators["https://newuniv.edu.in/docs/unchanged.pdf"] = {
        "etag": '"e1"',
        "last_modified": None,
    }

    class FakeClient:
        def get(self, url, _max, **_kw):
            if url == "https://newuniv.edu.in/notices":
                return url, {"Content-Type": "text/html"}, html_bytes
            if url.endswith("unchanged.pdf"):
                raise SourceNotModified(url)
            return url, {"Content-Type": "application/pdf"}, b"%PDF-1.4 fake"

    adapter.client = FakeClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official notice body")

    notices = adapter.fetch()
    assert adapter.errors == []
    assert adapter.source_listing_count == 2
    assert adapter.not_modified_count == 1
    assert len(notices) == 1
    assert notices[0].source_url == "https://newuniv.edu.in/docs/latest.pdf"


def test_validate_scrape_config_skips_dns_when_resolve_host_false(monkeypatch):
    import finalsay.adapters.live as live

    monkeypatch.setattr(
        live,
        "_host_is_public",
        lambda _host: (_ for _ in ()).throw(AssertionError("DNS must not run when resolve_host=False")),
    )
    live.validate_scrape_config(
        "vtu_examination", "https://vtu.ac.in/category/examination/", resolve_host=False
    )
    live.validate_scrape_config(
        "generic_html", "https://customcollege.edu/notices", resolve_host=False
    )


def test_document_timeout_falls_back_to_listing_only_without_poll_failure():
    url = "https://vtu.ac.in/wp-content/uploads/2026/12/slow.pdf"
    adapter = VtuExaminationAdapter(
        "vtu", "VTU", "https://vtu.ac.in/category/examination/", {"vtu.ac.in"}
    )

    class TimeoutClient:
        def get(self, _target, _limit, **_kwargs):
            raise SourceFetchError("request failed: The read operation timed out")

    adapter.client = TimeoutClient()
    notice = adapter._document(url, "Slow Timetable")
    assert notice is not None
    assert notice.metadata["extraction_quality"] == "listing_only"
    assert adapter.errors == []


def test_soft_404_html_on_pdf_is_skipped_and_deadline_not_treated_as_pub_date():
    import finalsay.adapters.live as live

    url = "https://vtu.ac.in/wp-content/uploads/2026/12/missing.pdf"
    adapter = VtuExaminationAdapter(
        "vtu", "VTU", "https://vtu.ac.in/category/examination/", {"vtu.ac.in"}
    )

    class Soft404Client:
        def get(self, target, _limit, **_kwargs):
            return target, {"Content-Type": "text/html"}, b"<!DOCTYPE html><html><title>404 Not Found</title></html>"

    adapter.client = Soft404Client()
    notice = adapter._document(url, "Missing Notice")
    assert notice is None
    assert any("skipped unsupported notice attachment" in err for err in adapter.errors)
    assert live._publication_date("Last date for submission: 15.11.2026") is None


def test_delhi_normalizes_index_php_uploads_and_ingests_image_notice(monkeypatch):
    import finalsay.adapters.live as live

    source_url = "https://exam.du.ac.in/exam/index.php/notifications"
    html_bytes = (
        "<table>"
        '<tr><td><a href="uploads/2901-3000.pdf">Result 2901-3000</a></td></tr>'
        '<tr><td><a href="uploads/aqw.jpeg">Practical Marks Notice</a></td></tr>'
        "</table>"
    ).encode()
    requested = []

    class DuClient:
        def get(self, url, _limit, **_kwargs):
            requested.append(url)
            if url == source_url:
                return url, {"Content-Type": "text/html"}, html_bytes
            if url.endswith(".jpeg"):
                return url, {"Content-Type": "image/jpeg"}, b"\xff\xd8\xff\xe0fake-jpeg"
            return url, {"Content-Type": "application/pdf"}, b"%PDF-1.7 fake"

    adapter = DuExaminationAdapter(
        "university-of-delhi", "DU", source_url, {"exam.du.ac.in"}
    )
    adapter.client = DuClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Result gazette extracted body.")
    monkeypatch.setattr(
        "finalsay.services.extraction.text_from_image",
        lambda _data, **_kw: "Submission of practical marks circular text.",
    )

    notices = adapter.fetch()

    assert "https://exam.du.ac.in/exam/uploads/2901-3000.pdf" in requested
    assert "https://exam.du.ac.in/exam/uploads/aqw.jpeg" in requested
    assert all("/index.php/uploads/" not in u for u in requested)
    assert len(notices) == 2
    assert {n.metadata["extraction_quality"] for n in notices} == {"extracted"}


def test_delhi_public_drive_pdf_extracts_and_caches_etag(monkeypatch):
    import finalsay.adapters.live as live
    import finalsay.config as config

    monkeypatch.setattr(
        config,
        "get_settings",
        lambda: type("S", (), {"live_polling_allowed": True, "google_drive_service_account_file": None})(),
    )
    adapter = DuExaminationAdapter(
        "university-of-delhi",
        "University of Delhi Examination",
        "https://exam.du.ac.in/exam/index.php/notifications",
        {"exam.du.ac.in"},
    )
    drive_url = "https://drive.google.com/file/d/public_file_1/view?usp=drive_link"
    calls = []

    def fake_public_get(start_url, validators):
        calls.append((start_url, validators))
        if validators.get("etag") == '"drive-etag-1"':
            raise SourceNotModified(start_url)
        return {"ETag": '"drive-etag-1"', "Last-Modified": "Mon, 30 Nov 2026 07:00:00 GMT"}, b"%PDF-1.4\nfake"

    monkeypatch.setattr(adapter, "_public_drive_get", fake_public_get)
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Notification Ref No Exam VII/2026/03 Dated 16 Nov 2026")

    first = adapter._drive_pdf(drive_url, "Exam Form Extension")
    assert first is not None
    assert first.metadata["extraction_quality"] == "extracted"
    assert first.metadata["source_etag"] == '"drive-etag-1"'
    assert adapter.errors == []

    adapter.document_validators[drive_url] = {"etag": '"drive-etag-1"', "last_modified": None}
    second = adapter._drive_pdf(drive_url, "Exam Form Extension")
    assert second is None
    assert adapter._last_document_not_modified is True
    assert adapter.not_modified_count == 1
    assert len(calls) == 2


def test_nitj_live_notice_api_sorts_newest_skips_hidden_and_handles_templates(monkeypatch):
    import json
    import finalsay.adapters.live as live

    feed_url = "https://www.nitj.ac.in/api/notice/get/all"
    payload = json.dumps([
        {
            "_id": "old-visible",
            "title": "Old Notice",
            "pdfLink": "https://v1.nitj.ac.in/files/old.pdf",
            "show": "True",
            "updatedAt": "2024-01-01T00:00:00Z",
        },
        {
            "_id": "hidden-draft",
            "title": "Hidden Draft",
            "pdfLink": "https://nitj.ac.in/files/hidden.pdf",
            "show": "False",
            "updatedAt": "2026-12-01T12:00:00Z",
        },
        {
            "_id": "new-template",
            "title": "Seating Plan Template",
            "desc": "End semester datesheet published",
            "pdfLink": "https://www.nitj.ac.in/template/index.html?id=123",
            "show": "True",
            "updatedAt": "2026-11-30T10:00:00Z",
        },
        {
            "_id": "new-poster",
            "title": "Helpline Poster",
            "pdfLink": "https://nitj.ac.in/files/poster.jpg",
            "show": "True",
            "updatedAt": "2026-12-01T10:00:00Z",
        },
    ]).encode()

    adapter = NitjAcademicAdapter("nit-jalandhar", "NIT Jalandhar", feed_url, live.NITJ_HOSTS)
    adapter.client = _FakeClient(feed_url, payload)
    monkeypatch.setattr(
        "finalsay.services.extraction.text_from_image",
        lambda _data, **_kw: "Tele-MANAS 24x7 helpline circular text.",
    )
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Old pdf text")

    notices = adapter.fetch()

    assert [n.external_id for n in notices] == ["new-poster", "new-template", "old-visible"]
    assert notices[0].metadata["source_date"] == "2026-12-01"
    assert notices[0].metadata["extraction_quality"] == "extracted"
    assert notices[1].metadata["extraction_quality"] == "listing_only"
    assert adapter.errors == []


def test_generic_scraper_extracts_list_notices_outside_nav(monkeypatch):
    from finalsay.adapters.live import GenericHtmlNoticeAdapter

    adapter = GenericHtmlNoticeAdapter(
        "custom-uni", "Custom Uni", "https://custom.edu/notices", {"custom.edu"}
    )
    html_bytes = b"""
    <html><body>
      <nav><ul><li><a href="/notices/about-menu">Menu Link</a></li></ul></nav>
      <ul class="notice-list">
        <li><a href="/circulars/hostel-2026">Hostel Allotment Circular 2026</a> (01 Dec 2026)</li>
      </ul>
    </body></html>
    """
    monkeypatch.setattr(adapter.client, "get", lambda _url, _max: ("https://custom.edu/notices", {}, html_bytes))

    notices = adapter.fetch()
    assert len(notices) == 1
    assert notices[0].source_url == "https://custom.edu/circulars/hostel-2026"
    assert "Hostel Allotment Circular 2026" in notices[0].text
    assert adapter.errors == []


def test_offline_source_check_stops_before_dns(monkeypatch):
    from finalsay.config import get_settings
    import socket

    monkeypatch.setattr(get_settings(), "offline", True)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("Unexpected DNS lookup"))
    with pytest.raises(SourceFetchError, match="offline mode"):
        validate_source_url("https://www.thapar.edu/notices", {"www.thapar.edu"})


def test_mumbai_datatables_ajax_fetches_recent_and_advances_backfill_offset(monkeypatch):
    import json
    from urllib.parse import parse_qs
    import finalsay.adapters.live as live

    url = "https://mu.ac.in/circular.php"
    shell_html = (
        '<html><table id="dataTable"><thead><tr><th>Sr</th></tr></thead><tbody></tbody></table>'
        "<script>$('#dataTable').DataTable({ serverSide: true, ajax: 'circular_data.php' });</script>"
        "</html>"
    ).encode()

    ajax_rows_by_start = {
        "0": [
            [
                1,
                '<span class="mu-circular-dept">Human Resource</span>',
                '<div class="mu-circular-title">Recent Circular One</div>',
                '<span class="mu-circular-code">111111</span>',
                "15/12/2026",
                '<a href="admin/upload/circular/recent-1.pdf">View</a>',
            ]
        ],
        "1": [
            [
                2,
                '<span class="mu-circular-dept">Science</span>',
                '<div class="mu-circular-title">Older Circular Two</div>',
                '<span class="mu-circular-code">222222</span>',
                "14/12/2026",
                '<a href="admin/upload/circular/older-2.pdf">View</a>',
            ]
        ],
    }

    class AjaxClient:
        def __init__(self):
            self.calls = []

        def get(self, target, _limit, **_kwargs):
            self.calls.append(target)
            if target == url:
                return target, {"Content-Type": "text/html"}, shell_html
            if "circular_data.php" in target:
                start = parse_qs(urlsplit(target).query).get("start", ["0"])[0]
                return target, {"Content-Type": "application/json"}, json.dumps({
                    "draw": 1,
                    "recordsTotal": 50,
                    "recordsFiltered": 50,
                    "data": ajax_rows_by_start.get(start, []),
                }).encode()
            return target, {"Content-Type": "application/pdf"}, b"%PDF-1.4 fake"

    adapter = MumbaiCircularAdapter("university-of-mumbai", "Mumbai University", url, {"mu.ac.in"})
    adapter.notice_limit = 1
    client = AjaxClient()
    adapter.client = client
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official Mumbai circular text.")

    notices = adapter.fetch()

    assert {n.external_id for n in notices} == {"mumbai:111111", "mumbai:222222"}
    assert adapter.backfill_next_cursor == "mumbai-offset:2"
    assert adapter.backfill_complete is False
    assert adapter.source_snapshot_complete is False
    assert adapter.errors == []


def test_public_client_caches_robots_failure_and_bounds_timeout_retries(monkeypatch):
    import finalsay.adapters.live as live

    monkeypatch.setattr(live, "MIN_REQUEST_INTERVAL", 0)
    monkeypatch.setattr(live.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(live, "_host_is_public", lambda _host: True)

    calls = []

    def timeout_get(url, _max_bytes, *_args):
        calls.append(url)
        raise SourceFetchError("request failed: <urlopen error timed out>")

    client = PublicSiteClient({"exam.du.ac.in"})
    client._single_get = timeout_get

    with pytest.raises(SourceFetchError, match="timed out"):
        client._get_with_retries("https://exam.du.ac.in/robots.txt", 256_000, "exam.du.ac.in")
    assert len(calls) == 2

    calls.clear()
    with pytest.raises(SourceFetchError, match="timed out"):
        client.get("https://exam.du.ac.in/exam/index.php/notifications", 1000)
    first_robots_attempts = len(calls)
    assert first_robots_attempts == 2

    # Second request to the same unreachable host fails immediately from cache.
    with pytest.raises(SourceFetchError, match="timed out"):
        client.get("https://exam.du.ac.in/exam/uploads/notice.pdf", 1000)
    assert len(calls) == first_robots_attempts


def test_drive_confirm_form_parser_handles_reordered_input_attributes():
    from finalsay.adapters.live import _DriveConfirmFormParser

    parser = _DriveConfirmFormParser()
    parser.feed(
        '<form id="download-form" action="https://drive.usercontent.google.com/download">'
        '<input value="file_1" name="id" type="hidden">'
        '<input name="confirm" type="hidden" value="t">'
        '<input value="abc-uuid" type="hidden" name="uuid">'
        "</form>"
    )
    assert parser.action == "https://drive.usercontent.google.com/download"
    assert parser.params == {"id": "file_1", "confirm": "t", "uuid": "abc-uuid"}


def test_thapar_adapter_discovers_latest_updates_and_scholarships_without_footer_leak(monkeypatch):
    import finalsay.adapters.live as live

    pages = {
        "https://www.thapar.edu/students/pages/student-notices": (
            b'<html><body><div class="txt-wrap"><p>NOTICE</p><ul>'
            b'<li><a href="/upload/files/Hostel%20AllocationNotice_tejas.pdf">Hostel allocation Notice</a></li>'
            b'</ul></div><footer id="footer"><a href="/upload/files/Privacy%20PolicyTIET.pdf">Privacy Policy</a></footer></body></html>'
        ),
        "https://www.thapar.edu/students/pages/dean-academics-notice-board": b"<html><body></body></html>",
        "https://www.thapar.edu/students/pages/dean-student-notice-board": b"<html><body></body></html>",
        "https://www.thapar.edu/students/pages/scholarships": (
            b'<html><body><div class="txt-wrap">'
            b'<p><a href="/upload/files/Notice%20MCM%202026-27.pdf">&bull;Notice for TIET MCM 2026-27</a></p>'
            b'</div><footer id="footer"><a href="/upload/files/Holiday%20List.pdf">Holidays</a></footer></body></html>'
        ),
        "https://www.thapar.edu/students/pages/notifications-for-awards-award-criteria": (
            b'<html><body><div class="txt-wrap">'
            b'<a href="http://www.thapar.edu/upload/files/Award%20Criteria.pdf">Award Criteria</a>'
            b'</div></body></html>'
        ),
        "https://www.thapar.edu/misces/latestupdated": (
            b'<html><body><div class="txt-wrap">'
            b'<a href="/misces/latestpages/tentative-list-of-medal-prize-winner-students-for-the-session-2025-26">'
            b'Final list of students for medals and prizes for the session 2025-26</a>'
            b'<a href="/misces/latestpages/faculty-opening">Faculty Openings</a>'
            b'</div><footer id="footer"><a href="/upload/files/GRC.pdf">GRC</a></footer></body></html>'
        ),
        "https://www.thapar.edu/misces/latestpages/tentative-list-of-medal-prize-winner-students-for-the-session-2025-26": (
            b'<html><body><div class="txt-wrap">'
            b'<!--<small><i>Last Updated: December 12, 2026  </i></small>-->'
            b'<h2 class="inr-hd">Final list of students for medals and prizes for the session 2025-26</h2>'
            b'<a href="/upload/files/Final%20list%202025-26.pdf">Click here to download the file</a>'
            b'</div><footer id="footer"><a href="/upload/files/GRC.pdf">GRC</a></footer></body></html>'
        ),
    }

    class MultiBoardClient:
        def get(self, url, _max_bytes, **_kwargs):
            if url in pages:
                return url, {"Content-Type": "text/html"}, pages[url]
            return url, {"Content-Type": "application/pdf"}, b"%PDF-1.4\n%%EOF"

    adapter = ThaparNoticeAdapter(
        "thapar-institute",
        "Thapar Institute",
        "https://www.thapar.edu/students/pages/student-notices",
        {"www.thapar.edu"},
    )
    adapter.client = MultiBoardClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official notice body without footer.")

    notices = adapter.fetch()
    urls = {n.source_url for n in notices}
    by_url = {n.source_url: n for n in notices}

    assert "https://www.thapar.edu/upload/files/Hostel%20AllocationNotice_tejas.pdf" in urls
    assert "https://www.thapar.edu/upload/files/Notice%20MCM%202026-27.pdf" in urls
    medal_url = "https://www.thapar.edu/upload/files/Final%20list%202025-26.pdf"
    assert medal_url in urls
    assert by_url[medal_url].metadata["title"] == "Final list of students for medals and prizes for the session 2025-26"
    assert by_url[medal_url].metadata["source_date"] == "December 12, 2026"
    assert not any("Privacy" in u or "Holiday" in u or "GRC" in u for u in urls)
    assert adapter.source_snapshot_complete is True
    assert adapter.errors == []


def test_thapar_adapter_companion_failure_keeps_snapshot_incomplete(monkeypatch):
    import finalsay.adapters.live as live

    class PartialFailureClient:
        def get(self, url, _max_bytes, **_kwargs):
            if url.endswith("/student-notices"):
                return (
                    url,
                    {"Content-Type": "text/html"},
                    b'<p>NOTICE</p><ul><li><a href="/upload/files/A.pdf">Notice A</a></li></ul>',
                )
            if url.endswith("/scholarships"):
                raise SourceFetchError("request failed: <urlopen error timed out>")
            if url.endswith(".pdf"):
                return url, {"Content-Type": "application/pdf"}, b"%PDF-1.4\n%%EOF"
            return url, {"Content-Type": "text/html"}, b"<html><body></body></html>"

    adapter = ThaparNoticeAdapter(
        "thapar-institute",
        "Thapar Institute",
        "https://www.thapar.edu/students/pages/student-notices",
        {"www.thapar.edu"},
    )
    adapter.client = PartialFailureClient()
    monkeypatch.setattr(live, "_pdf_text", lambda _data: "Official body.")

    notices = adapter.fetch()
    assert len(notices) == 1
    assert adapter.errors == []
    assert adapter.source_snapshot_complete is False


def test_public_site_client_decompresses_gzip_and_enforces_uncompressed_cap():
    import gzip

    class FakeResp:
        def __init__(self, body: bytes):
            self.headers = {"Content-Encoding": "gzip"}
            self.fp = None
            self._body = body
            self._pos = 0

        def read(self, n: int) -> bytes:
            chunk = self._body[self._pos : self._pos + n]
            self._pos += len(chunk)
            return chunk

    ok_payload = gzip.compress(b"<html>hello</html>")
    assert _read_bounded_response(FakeResp(ok_payload), 1024) == b"<html>hello</html>"

    bomb_payload = gzip.compress(b"A" * 5000)
    with pytest.raises(SourceFetchError, match="exceeded 1000 bytes"):
        _read_bounded_response(FakeResp(bomb_payload), 1000)

def test_thapar_repairs_broken_auxiliary_attachment_without_changing_record_key(monkeypatch):
    url = "https://www.thapar.edu/students/pages/student-notices"
    adapter = ThaparNoticeAdapter("thapar", "Thapar", url, {"www.thapar.edu"})
    page = b'<p>NOTICE</p><ul><li><a href="/upload/files/Auxiliary Examinations August 2025.pdf">Auxiliary Examination (August 2025)</a></li></ul>'
    adapter.client = _FakeClient(url, page)
    monkeypatch.setattr("finalsay.adapters.live._pdf_text", lambda _: "Dated: July 22, 2025")
    notice = adapter.fetch()[0]
    assert notice.source_url.endswith("/AuxiliaryExamAugust%202025.pdf")
    assert notice.external_id.endswith("/Auxiliary%20Examinations%20August%202025.pdf")
    assert adapter.student_board_keys == [notice.external_id]
    assert notice.metadata["extraction_quality"] == "extracted"
