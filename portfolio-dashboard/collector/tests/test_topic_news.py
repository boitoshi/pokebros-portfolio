"""適時開示（TDNet・EDGAR）由来のトピックス候補のテスト。完全オフライン。"""

import json
import threading
import time
from pathlib import Path

import pytest

from collectors import topic_news
from collectors.topic_candidates import (
    order_topics,
    render_topics_markdown,
    safe_url,
)
from collectors.topic_news import (
    classify_title,
    detect_news_topics,
    edgar_document_url,
    tdnet_document_url,
)
from collectors.wp_publisher import _to_gutenberg
from config.watchlist import WATCHLIST, WatchEntry

FIXTURES = Path(__file__).parent / "fixtures" / "topic_news"
UA = "portfolio-collector-test contact@example.invalid"
TDNET_PREFIX = "https://webapi.yanoshin.jp/webapi/tdnet/list/"
EDGAR_URL = "https://data.sec.gov/submissions/CIK0001045810.json"


def _holdings(*symbols_names: tuple[str, str]) -> dict:
    return {
        "holdings": [{"symbol": symbol, "name": name} for symbol, name in symbols_names]
    }


HELD = _holdings(("7974.T", "任天堂"), ("2432.T", "DeNA"), ("NVDA", "エヌビディア"))


class FakeFetch:
    """URL ごとにフィクスチャを返し、呼び出しを記録する。"""

    def __init__(self, overrides: dict | None = None) -> None:
        self.overrides = overrides or {}
        self.calls: list[tuple[str, dict | None]] = []
        self.timeouts: list[float] = []

    def __call__(self, url: str, *, headers=None, timeout: float = 10) -> dict:
        self.calls.append((url, dict(headers) if headers else None))
        self.timeouts.append(timeout)
        if url in self.overrides:
            value = self.overrides[url]
            if isinstance(value, Exception):
                raise value
            return value
        if url == EDGAR_URL:
            return json.loads((FIXTURES / "edgar.json").read_text(encoding="utf-8"))
        code = url.removeprefix(TDNET_PREFIX).split(".json")[0]
        path = FIXTURES / f"td_{code}.json"
        if not path.exists():
            return {"total_count": 0, "items": []}
        return json.loads(path.read_text(encoding="utf-8"))


def _detect(report_data=HELD, year=2026, month=11, fetch=None, **options):
    options.setdefault("edgar_user_agent", UA)
    options.setdefault("sleep", lambda _seconds: None)
    return detect_news_topics(
        report_data, year, month, fetch_json=fetch or FakeFetch(), **options
    )


def _tdnet_row(pubdate: str, title: str, code="79740") -> dict:
    return {
        "Tdnet": {
            "pubdate": pubdate,
            "company_code": code,
            "company_name": "テスト",
            "title": title,
            "document_url": (
                "https://webapi.yanoshin.jp/rd.php?"
                "https://www.release.tdnet.info/inbs/140120261130000001.pdf"
            ),
        }
    }


def _single(code="7974") -> tuple[WatchEntry, ...]:
    return (WatchEntry(code, "テスト社", "tdnet"),)


def test_watchlist_matches_agreed_scope() -> None:
    assert [e.code for e in WATCHLIST] == [
        "7974", "2432", "6804", "6875", "6479", "7915", "7867", "7832",
        "3635", "4382", "9602", "9413", "6879", "414A", "NVDA",
    ]  # fmt: skip
    assert "3958" not in {e.code for e in WATCHLIST}
    assert next(e for e in WATCHLIST if e.code == "NVDA").cik == 1045810
    assert WATCHLIST[0].symbol == "7974.T"
    assert WATCHLIST[-1].symbol == "NVDA"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("2027年3月期 第2四半期（中間期）決算短信〔日本基準〕(連結)", "earnings"),
        ("剰余金の配当（中間配当）および期末配当予想に関するお知らせ", "dividend"),
        ("配当予想の修正に関するお知らせ", "dividend"),
        ("2027年３月期通期連結業績予想の修正に関するお知らせ", "forecast"),
        ("第２四半期（中間期）業績予想と実績値との差異に関するお知らせ", "forecast"),
        ("株式会社Nagisaの株式取得及び完全子会社化に向けた譲渡契約の締結", "important"),
        ("投資事業有限責任組合への出資に関するお知らせ", "important"),
        ("米国における投資ファンドの共同設立に関するお知らせ", "important"),
        ("株式の売出しに関するお知らせ", "important"),
        ("本日公表事項に関する補足説明", None),
        ("（訂正）決算短信の一部訂正について", None),
        ("2027年３月期第２四半期 決算説明会資料", None),
        ("自己株式の取得状況に関するお知らせ", None),
        ("自己株式の消却に関するお知らせ", None),
        ("連結子会社からの配当金受領に関するお知らせ", None),
        ("ストック・オプション（第13回新株予約権）の付与に関するお知らせ", None),
        ("従業員持株会向け譲渡制限付株式インセンティブとしての自己株式の処分", None),
        ("2031年満期転換社債型新株予約権付社債の転換価額の調整に関するお知らせ", None),
        ("代表取締役の異動に関するお知らせ", None),
        ("取締役の異動に関するお知らせ", None),
        ("取締役会決議による剰余金の配当に関するお知らせ", "dividend"),
        ("事業計画及び成長可能性に関する事項", None),
    ],
)
def test_classify_title(title: str, expected: str | None) -> None:
    assert classify_title(title) == expected


def test_november_holdings_have_exactly_four_disclosure_candidates() -> None:
    fetch = FakeFetch()
    candidates = _detect(fetch=fetch)
    disclosures = [c for c in candidates if c["kind"] == "disclosure"]
    assert [(c["code"], c["date"]) for c in disclosures] == [
        ("7974.T", "2026-11-05"),
        ("2432.T", "2026-11-10"),
        ("NVDA", "2026-11-17"),
        ("2432.T", "2026-11-30"),
    ]
    nintendo, dena_earnings, nvda, dena_deals = disclosures
    assert nintendo["title"] == "任天堂の開示（決算短信・配当）"
    assert len(nintendo["items"]) == 2
    assert dena_earnings["title"] == "DeNAの開示（決算短信）"
    assert len(dena_earnings["items"]) == 1
    assert dena_deals["title"] == "DeNAの開示（重要事項）"
    assert len(dena_deals["items"]) == 4
    assert not any("補足説明" in i["text"] for i in dena_deals["items"])
    assert any("公開買付け" in i["text"] for i in dena_deals["items"])
    assert any("Nagisa" in i["text"] for i in dena_deals["items"])
    assert nvda["title"] == "エヌビディアの開示（業績開示）"
    assert nvda["question"] == "今回の業績開示で気になった点は何でしたか？"
    assert nvda["items"] == [
        {
            "text": "Form 8-K Item 2.02（業績に関する開示）",
            "url": (
                "https://www.sec.gov/Archives/edgar/data/1045810/"
                "000104581026000088/nvda-20261117.htm"
            ),
        }
    ]
    assert "note" not in nvda
    assert nintendo["note"] and "約1か月" in nintendo["note"]
    # 11/12・11/23 の 8-K（Item 5.02）は入らない
    assert "nvda-20261111.htm" not in str(candidates)
    assert "nvda-20261122.htm" not in str(candidates)
    for candidate in candidates:
        for item in candidate["items"]:
            assert item["url"] is None or safe_url(item["url"])
    # 取得した URL と間隔
    assert (EDGAR_URL, {"User-Agent": UA}) in fetch.calls
    assert len(fetch.calls) == 15


def test_november_watchlist_roll_up_and_no_notice() -> None:
    candidates = _detect()
    (rollup,) = [c for c in candidates if c["kind"] == "watchlist_disclosures"]
    texts = [i["text"] for i in rollup["items"]]
    assert (
        "メガチップス 11/6 2027年３月期第２四半期(中間期)決算短信〔日本基準〕(連結)"
        in texts
    )
    assert "メガチップス 11/6 配当予想の修正に関するお知らせ" in texts
    joined = "\n".join(texts)
    for excluded in ("自己株式", "配当金受領", "補足", "ストック・オプション"):
        assert excluded not in joined
    assert "株式の売出し" in joined  # ミネベアミツミ 11/20
    assert not any(t.startswith("任天堂") for t in texts)  # 保有銘柄は個別候補側
    assert not [c for c in candidates if c["kind"] == "source_notice"]
    assert [c["kind"] for c in order_topics(candidates)] == ["disclosure"] * 4 + [
        "watchlist_disclosures"
    ]


def test_nothing_held_puts_everything_in_roll_up() -> None:
    candidates = _detect(report_data={"holdings": []})
    assert [c["kind"] for c in candidates] == ["watchlist_disclosures"]
    texts = [i["text"] for i in candidates[0]["items"]]
    assert any(t.startswith("任天堂 11/5") for t in texts)
    assert any(t.startswith("エヌビディア 11/17") for t in texts)


@pytest.mark.parametrize(
    ("pubdate", "included"),
    [
        ("2026-11-30 23:59:59", True),
        ("2026-12-01 00:00:00", False),
        ("2026-11-01 00:00:00", True),
        ("2026-10-31 23:59:59", False),
    ],
)
def test_month_boundary_uses_jst_pubdate(pubdate: str, included: bool) -> None:
    data = {"total_count": 1, "items": [_tdnet_row(pubdate, "配当予想の修正について")]}
    fetch = FakeFetch({TDNET_PREFIX + "7974.json?limit=300": data})
    candidates = _detect(
        report_data=_holdings(("7974.T", "任天堂")), fetch=fetch, watchlist=_single()
    )
    assert bool(candidates) == included


def test_overall_timeout_skips_remaining_sources_and_reports_them() -> None:
    now = [0.0]

    def clock() -> float:
        now[0] += 40.0
        return now[0]

    fetch = FakeFetch()
    candidates = _detect(fetch=fetch, clock=clock, total_timeout=90)
    assert 0 < len(fetch.calls) < len(WATCHLIST)
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    assert any("時間上限" in i["text"] for i in notice["items"])
    assert "公開前に削除" in notice["title"]
    # 取得できた分は候補に出る
    assert any(c["kind"] == "disclosure" for c in candidates)


def test_deadline_is_rechecked_after_the_interval_sleep() -> None:
    # 上限の確認時点では残り時間があっても、待機で上限を超えたら取得しない
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    fetch = FakeFetch()
    candidates = _detect(
        fetch=fetch,
        clock=lambda: now[0],
        sleep=sleep,
        total_timeout=1.5,
        request_interval=1.0,
    )
    assert len(fetch.calls) == 2
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    assert any("時間上限" in i["text"] for i in notice["items"])


def test_each_request_gets_the_remaining_time_as_its_timeout() -> None:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    fetch = FakeFetch()
    _detect(fetch=fetch, clock=lambda: now[0], sleep=sleep, total_timeout=90)
    assert fetch.timeouts[0] == 90
    assert fetch.timeouts[1] == 89


class _StreamResponse:
    """requests.Response の代わり。本文を chunks から返し、close を記録する。"""

    def __init__(self, chunks, error: Exception | None = None, block=None) -> None:
        self.chunks = chunks
        self.error = error
        self.block = block  # 設定すると、close されるまで本文の途中で止まる
        self.closed = threading.Event()

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def close(self) -> None:
        self.closed.set()

    def raise_for_status(self) -> None:
        if self.error:
            raise self.error

    def iter_content(self, chunk_size: int):
        yield from self.chunks
        if self.block is not None:
            # 少しずつ届き続ける本文。接続が閉じられるまで次のチャンクが来ない
            self.closed.wait(5)
            raise ConnectionError("接続が閉じられました")


def test_default_fetch_gives_up_and_closes_the_connection_at_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 本文が届き続ける応答（requests の timeout は発火しない）を期限で打ち切り、
    # 裏で受信が続かないよう接続を閉じる
    response = _StreamResponse([b'{"items": '], block=True)
    monkeypatch.setattr(topic_news.requests, "get", lambda *_a, **_k: response)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        topic_news._default_fetch_json("https://example.invalid/x.json", timeout=0.2)
    assert time.monotonic() - started < 2
    assert response.closed.wait(2)  # 後始末は別スレッドで進む
    alive = [t for t in threading.enumerate() if t.name == "topic-news-fetch"]
    for thread in alive:
        thread.join(2)
    assert not any(t.is_alive() for t in alive)


def test_default_fetch_returns_at_the_limit_even_if_closing_blocks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 受信スレッドがロックを持っていて close が待たされても、呼び出し側は期限で戻る
    release = threading.Event()

    class BlockingClose(_StreamResponse):
        def close(self) -> None:
            release.wait(5)
            super().close()

    response = BlockingClose([b"{"], block=True)
    monkeypatch.setattr(topic_news.requests, "get", lambda *_a, **_k: response)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            topic_news._default_fetch_json(
                "https://example.invalid/x.json", timeout=0.2
            )
        assert time.monotonic() - started < 1
    finally:
        release.set()


def test_default_fetch_reads_json_within_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []

    def fake_get(*_args, **kwargs):
        calls.append(kwargs)
        return _StreamResponse([b'{"items": ', b"[]}"])

    monkeypatch.setattr(topic_news.requests, "get", fake_get)
    assert topic_news._default_fetch_json("https://example.invalid/x.json") == {
        "items": []
    }
    assert calls[0]["timeout"] == 10
    assert calls[0]["stream"] is True


def test_default_fetch_reraises_http_errors_in_the_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = topic_news.requests.HTTPError("503")
    monkeypatch.setattr(
        topic_news.requests, "get", lambda *_a, **_k: _StreamResponse([], error)
    )
    with pytest.raises(topic_news.requests.HTTPError):
        topic_news._default_fetch_json("https://example.invalid/x.json")


def test_default_fetch_rejects_non_object_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        topic_news.requests, "get", lambda *_a, **_k: _StreamResponse([b"[1]"])
    )
    with pytest.raises(ValueError):
        topic_news._default_fetch_json("https://example.invalid/x.json")


def test_bad_port_url_drops_only_that_disclosure() -> None:
    bad = _tdnet_row("2026-11-05 15:30:00", "配当予想の修正について")
    bad["Tdnet"]["document_url"] = "https://www.release.tdnet.info:99999/inbs/1.pdf"
    good = _tdnet_row("2026-11-06 15:30:00", "決算短信〔日本基準〕(連結)")
    data = {"total_count": 2, "items": [bad, good]}
    fetch = FakeFetch({TDNET_PREFIX + "7974.json?limit=300": data})
    candidates = _detect(
        report_data=_holdings(("7974.T", "任天堂")), fetch=fetch, watchlist=_single()
    )
    disclosures = [c for c in candidates if c["kind"] == "disclosure"]
    assert [c["date"] for c in disclosures] == ["2026-11-06"]
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    assert any("許可外" in i["text"] for i in notice["items"])


def test_requests_are_spaced_by_the_interval() -> None:
    sleeps: list[float] = []
    fetch = FakeFetch()
    _detect(fetch=fetch, sleep=sleeps.append)
    assert sleeps == [1.0] * (len(fetch.calls) - 1)


def test_one_source_failure_keeps_other_sources_and_adds_notice() -> None:
    fetch = FakeFetch({TDNET_PREFIX + "7974.json?limit=300": ConnectionError("x")})
    candidates = _detect(fetch=fetch)
    disclosures = [c for c in candidates if c["kind"] == "disclosure"]
    assert [c["code"] for c in disclosures] == ["2432.T", "NVDA", "2432.T"]
    assert any("メガチップス" in i["text"] for c in candidates for i in c["items"])
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    (item,) = notice["items"]
    assert "7974" in item["text"]
    assert "ConnectionError" in item["text"]
    assert item["url"] is None
    assert candidates[-1] is notice


def test_missing_edgar_user_agent_skips_edgar_with_notice() -> None:
    fetch = FakeFetch()
    candidates = _detect(fetch=fetch, edgar_user_agent="")
    assert all("sec.gov" not in url for url, _ in fetch.calls)
    assert not any(c["code"] == "NVDA" for c in candidates)
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    assert any("EDGAR_USER_AGENT" in i["text"] for i in notice["items"])


def test_row_cap_warning_only_when_oldest_is_not_before_the_month() -> None:
    def rows(oldest: str) -> dict:
        items = [
            _tdnet_row("2026-11-20 15:00:00", "配当予想の修正") for _ in range(299)
        ]
        return {"total_count": 300, "items": items + [_tdnet_row(oldest, "他")]}

    url = TDNET_PREFIX + "7974.json?limit=300"
    for oldest, warned in [
        ("2026-12-02 10:00:00", True),
        ("2026-11-03 10:00:00", True),
        ("2025-05-01 10:00:00", False),
    ]:
        candidates = _detect(
            fetch=FakeFetch({url: rows(oldest)}), watchlist=_single(), report_data={}
        )
        notices = [c for c in candidates if c["kind"] == "source_notice"]
        assert bool(notices) == warned, oldest
        if warned:
            assert "取りこぼしている可能性" in notices[0]["items"][0]["text"]


def test_disallowed_document_host_is_dropped_with_notice() -> None:
    bad = _tdnet_row("2026-11-05 15:30:00", "配当予想の修正について")
    bad["Tdnet"]["document_url"] = (
        "https://webapi.yanoshin.jp/rd.php?https://evil.example/a.pdf"
    )
    fetch = FakeFetch({TDNET_PREFIX + "7974.json?limit=300": {"items": [bad]}})
    candidates = _detect(
        fetch=fetch, watchlist=_single(), report_data=_holdings(("7974.T", "任天堂"))
    )
    assert [c["kind"] for c in candidates] == ["source_notice"]
    assert "許可外" in candidates[0]["items"][0]["text"]


@pytest.mark.parametrize(
    "url",
    [
        "http://www.release.tdnet.info/a.pdf",
        "https://evil.example/a.pdf",
        "https://www.release.tdnet.info.evil.example/a.pdf",
        "https://user@www.release.tdnet.info/a.pdf",
        "https://www.sec.gov:99999/a.htm",
        "https://www.sec.gov:443/a.htm",
        "https://www.sec.gov/a b",
        "https://www.sec.gov/a)(b",
        "javascript:alert(1)",
        None,
    ],
)
def test_safe_url_rejects(url) -> None:
    assert safe_url(url) is None
    md = render_topics_markdown(
        [{"title": "t", "fact": "f", "items": [{"text": "文言", "url": url}]}]
    )
    assert "](" not in md
    assert "- 文言" in md


def test_url_helpers() -> None:
    raw = (
        "https://webapi.yanoshin.jp/rd.php?"
        "https://www.release.tdnet.info/inbs/140120261027557139.pdf"
    )
    assert tdnet_document_url(raw) == (
        "https://www.release.tdnet.info/inbs/140120261027557139.pdf"
    )
    assert (
        tdnet_document_url("https://webapi.yanoshin.jp/rd.php?https://x.test/a") is None
    )
    assert edgar_document_url(1045810, "0001045810-26-000088", "nvda-20261117.htm") == (
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000088/"
        "nvda-20261117.htm"
    )


def test_rendered_items_become_gutenberg_list_with_links() -> None:
    markdown_text = render_topics_markdown(_detect())
    assert "- [任天堂" not in markdown_text  # 任天堂は「開示」候補の見出し側に出る
    blocks = _to_gutenberg(markdown_text)
    assert "<!-- wp:list -->" in blocks and "<ul>" in blocks
    assert '<li><a href="https://www.release.tdnet.info/inbs/' in blocks
    assert (
        '<a href="https://www.sec.gov/Archives/edgar/data/1045810/'
        '000104581026000088/nvda-20261117.htm">Form 8-K Item 2.02' in blocks
    )
    assert "約1か月" in blocks


def test_tdnet_rows_from_another_company_are_dropped_and_reported() -> None:
    # 発表主体の証券コードが要求先と違う行は、要求先の開示として扱わない
    other = _tdnet_row(
        "2026-11-05 15:30:00", "決算短信〔日本基準〕(連結)", code="24320"
    )
    own = _tdnet_row("2026-11-06 15:30:00", "配当予想の修正について", code="79740")
    data = {"total_count": 2, "items": [other, own]}
    fetch = FakeFetch({TDNET_PREFIX + "7974.json?limit=300": data})
    candidates = _detect(
        report_data=_holdings(("7974.T", "任天堂")), fetch=fetch, watchlist=_single()
    )
    disclosures = [c for c in candidates if c["kind"] == "disclosure"]
    assert [c["date"] for c in disclosures] == ["2026-11-06"]
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    assert any("証券コードが一致しない" in i["text"] for i in notice["items"])


def test_alphanumeric_tdnet_code_matches_its_five_character_form() -> None:
    row = _tdnet_row("2026-11-13 16:00:00", "決算短信〔ＩＦＲＳ〕(連結)", code="414A0")
    fetch = FakeFetch({TDNET_PREFIX + "414A.json?limit=300": {"items": [row]}})
    candidates = _detect(
        report_data=_holdings(("414A.T", "オーバーラップHD")),
        fetch=fetch,
        watchlist=_single("414A"),
    )
    assert [c["kind"] for c in candidates] == ["disclosure"]


def test_malformed_edgar_filing_date_is_isolated_from_other_sources() -> None:
    # NVDA を保有していない月に壊れた提出日が来ても、TDNet の候補は失われない
    edgar = json.loads((FIXTURES / "edgar.json").read_text(encoding="utf-8"))
    recent = edgar["filings"]["recent"]
    index = recent["items"].index("2.02,9.01")
    recent["filingDate"][index] = "2026-11-99"
    fetch = FakeFetch({EDGAR_URL: edgar})
    candidates = _detect(report_data=_holdings(("7974.T", "任天堂")), fetch=fetch)
    assert any(c["kind"] == "disclosure" for c in candidates)
    (summary,) = [c for c in candidates if c["kind"] == "watchlist_disclosures"]
    assert all("エヌビディア" not in i["text"] for i in summary["items"])
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    assert any("提出日（2026-11-99）" in i["text"] for i in notice["items"])


def test_does_not_sleep_when_the_wait_would_pass_the_overall_limit() -> None:
    now = [0.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    def fetch_and_advance(url: str, *, headers=None, timeout: float = 10) -> dict:
        now[0] += 89.5  # 1件目の取得で残り0.5秒になる
        return FakeFetch()(url, headers=headers, timeout=timeout)

    candidates = _detect(
        fetch=fetch_and_advance, clock=lambda: now[0], sleep=sleep, total_timeout=90
    )
    assert sleeps == []  # 待機1秒は残り0.5秒を超えるので、待たずに打ち切る
    assert now[0] <= 90
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    assert any("時間上限" in i["text"] for i in notice["items"])


def test_unreadable_tdnet_rows_are_reported_not_silently_dropped() -> None:
    broken = {"Tdnet": {"title": "決算短信", "company_code": "79740"}}  # pubdate なし
    good = _tdnet_row("2026-11-06 15:30:00", "決算短信〔日本基準〕(連結)")
    data = {"items": [broken, "not-a-row", good]}
    fetch = FakeFetch({TDNET_PREFIX + "7974.json?limit=300": data})
    candidates = _detect(
        report_data=_holdings(("7974.T", "任天堂")), fetch=fetch, watchlist=_single()
    )
    assert [c["kind"] for c in candidates] == ["disclosure", "source_notice"]
    notice = candidates[-1]
    assert any("形式を読めない行が2件" in i["text"] for i in notice["items"])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("accessionNumber", None),
        ("accessionNumber", "not-an-accession"),
        ("primaryDocument", None),
        ("primaryDocument", ""),
        ("primaryDocument", "../x.htm"),
    ],
)
def test_edgar_filing_with_invalid_document_fields_is_excluded(field, value) -> None:
    edgar = json.loads((FIXTURES / "edgar.json").read_text(encoding="utf-8"))
    recent = edgar["filings"]["recent"]
    recent[field][recent["items"].index("2.02,9.01")] = value
    fetch = FakeFetch({EDGAR_URL: edgar})
    candidates = _detect(fetch=fetch)
    nvda = [c for c in candidates if c["code"] == "NVDA"]
    assert nvda == []
    urls = [i["url"] for c in candidates for i in c.get("items", []) if i["url"]]
    assert all("None" not in url for url in urls)
    (notice,) = [c for c in candidates if c["kind"] == "source_notice"]
    assert any("URL が不正" in i["text"] for i in notice["items"])
