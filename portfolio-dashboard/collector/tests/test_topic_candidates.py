"""DB 由来の月次トピックス候補と下書き経路のテスト。"""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest

import main
from collectors.db_writer import DbWriter
from collectors.template_engine import MarkdownTemplateEngine
from collectors.topic_candidates import (
    detect_db_topics,
    order_topics,
    render_topics_markdown,
)


def _purchase(code, day, *, shares=1.0, price=6764.0, foreign=None, rate=None):
    return {
        "code": code,
        "seq": 1,
        "purchased_at": day,
        "shares": shares,
        "price": price,
        "price_foreign": foreign,
        "exchange_rate": rate,
    }


@pytest.fixture
def report_data() -> dict:
    return {
        "prev_month": {"year": 2026, "month": 5, "slug": "pokemon-investment-202605"},
        "holdings": [
            {
                "symbol": "7974.T",
                "name": "任天堂",
                "currency": "JPY",
                "shares": 10,
                "purchase_history": [
                    _purchase("7974.T", "2026-06-29", shares=3.0),
                    _purchase("7974.T", "2023-06-28"),
                ],
            },
            {
                "symbol": "2432.T",
                "name": "DeNA",
                "currency": "JPY",
                "purchase_history": [_purchase("2432.T", "2024-10-02")],
            },
            {
                "symbol": "NVDA",
                "name": "エヌビディア",
                "currency": "USD",
                "shares": 6,
                "purchase_history": [_purchase("NVDA", "2024-07-10")],
            },
        ],
    }


@pytest.fixture
def db() -> Iterator[DbWriter]:
    writer = DbWriter(":memory:")
    try:
        writer.conn.execute("""
            CREATE TABLE dividends (
                date TEXT, code TEXT, name TEXT, shares REAL, total_jpy REAL,
                UNIQUE (date, code)
            )
        """)
        writer.conn.executemany(
            "INSERT INTO dividends VALUES (?, ?, ?, ?, ?)",
            [
                ("2026-05-31", "7974.T", "任天堂", 7, 1),
                ("2026-06-30", "NVDA", "エヌビディア", 5, 203),
                ("2026-06-29", "7974.T", "任天堂", 7, 1239),
                ("2026-06-29", "2432.T", "DeNA", 9, 594),
                ("2026-07-01", "7974.T", "任天堂", 7, 2),
                ("2025-06-29", "7974.T", "任天堂", 7, 3),
                ("2025-10-06", "NVDA", "エヌビディア", 5, 180),
            ],
        )
        yield writer
    finally:
        writer.close()


def test_june_topics_match_expected_db_rows(report_data, db) -> None:
    assert [
        (row["date"], row["code"], row["shares"], row["total_jpy"])
        for row in db.get_dividends_for_month(2026, 6)
    ] == [
        ("2026-06-29", "2432.T", 9, 594),
        ("2026-06-29", "7974.T", 7, 1239),
        ("2026-06-30", "NVDA", 5, 203),
    ]
    purchase, anniversary, *dividends = detect_db_topics(report_data, db, 2026, 6)
    assert (purchase["kind"], purchase["code"], purchase["date"]) == (
        "purchase",
        "7974.T",
        "2026-06-29",
    )
    assert purchase["fact"] == "2026-06-29に3株（単価: 6,764円）を買い付けました。"
    assert (anniversary["kind"], anniversary["code"], anniversary["date"]) == (
        "anniversary",
        "7974.T",
        "2026-06-28",
    )
    assert anniversary["title"] == "任天堂の保有が3年になりました"
    assert "2023-06-28" in anniversary["fact"]
    assert [
        (row["kind"], row["code"], row["date"], row["fact"]) for row in dividends
    ] == [
        (
            "dividend",
            "2432.T",
            "2026-06-29",
            "2026-06-29の受取配当は594円（円換算）です。",
        ),
        (
            "dividend",
            "7974.T",
            "2026-06-29",
            "2026-06-29の受取配当は1,239円（円換算）です。",
        ),
        (
            "dividend",
            "NVDA",
            "2026-06-30",
            "2026-06-30の受取配当は203円（円換算）です。",
        ),
    ]


def test_november_has_no_topics(report_data, db) -> None:
    assert db.get_dividends_for_month(2026, 11) == []
    candidates = detect_db_topics(report_data, db, 2026, 11)
    assert candidates == []
    assert render_topics_markdown(candidates) == ""


@pytest.mark.parametrize("undated", [False, True])
def test_first_purchase_uses_foreign_price_and_groups_rows(db, undated) -> None:
    history = [
        _purchase("NVDA", "2026-08-19", price=0.0, foreign=210.5, rate=160.0),
        _purchase(
            "NVDA", "2026-08-01", price=0.0, foreign=208.27, rate=162.35, shares=2
        ),
        _purchase("NVDA", "2026-09-01", price=0.0, foreign=218.0, rate=167.0),
    ]
    if undated:
        history.append(_purchase("NVDA", ""))
        history.append(_purchase("NVDA", "2026-08-32"))
    data = {
        "holdings": [
            {
                "symbol": "NVDA",
                "name": "エヌビディア",
                "currency": "USD",
                "purchase_history": history,
            }
        ]
    }
    (candidate,) = detect_db_topics(data, db, 2026, 8)
    assert candidate["kind"] == "first_purchase"
    assert candidate["date"] == "2026-08-01"
    assert candidate["title"] == (
        "エヌビディアの記録上の初回買付" if undated else "エヌビディアの初回買付"
    )
    assert "初回買付を決めたきっかけ" in candidate["question"]
    assert ("記録上の初回" in candidate["question"]) == undated
    assert candidate["fact"] == (
        "2026-08-01に2株（単価: 208.27 USD、為替は1 USD = 162.35円）、"
        "2026-08-19に1株（単価: 210.5 USD、為替は1 USD = 160円）を買い付けました。"
    )
    rendered = render_topics_markdown([candidate])
    assert rendered.startswith(f"### {candidate['title']}\n\n")
    assert rendered.endswith(candidate["question"])
    assert "配当なし" not in rendered


def test_december_has_year_end_topic_without_other_records(db) -> None:
    (candidate,) = detect_db_topics({}, db, 2026, 12)
    assert candidate["kind"] == "year_end"
    assert candidate["date"] == "2026-12-31"
    assert candidate["fact"]


@pytest.mark.parametrize("entrypoint", ["collect_and_publish", "generate_blog_draft"])
@pytest.mark.parametrize("scenario", ["topics", "empty", "disabled", "failure"])
def test_drafts_resolve_topics_even_without_ai(
    entrypoint, scenario, report_data, db, tmp_path, monkeypatch, capsys
) -> None:
    month = 11 if scenario == "empty" else 6
    monkeypatch.setattr(main, "TOPICS_ENABLED", scenario != "disabled")
    monkeypatch.setattr(main, "OUTPUT_DIR", str(tmp_path))
    detect = Mock(wraps=main.detect_db_topics)
    if scenario == "failure":
        detect.side_effect = RuntimeError("テスト用の取得エラー")
    monkeypatch.setattr(main, "detect_db_topics", detect)

    collector = main.PortfolioDataCollector.__new__(main.PortfolioDataCollector)
    collector.db_writer = db
    monkeypatch.setattr(db, "get_ai_comments", Mock(return_value={}))
    collector.report_generator = Mock(
        get_monthly_report_data=Mock(return_value=report_data)
    )
    collector.sheets_sync = Mock()
    collector.benchmark_collector = Mock()
    monkeypatch.setattr(collector, "collect_monthly_data", Mock(return_value=True))
    collector.ai_comment = collector.wp_publisher = collector.embed_generator = None
    collector.template_engine = MarkdownTemplateEngine(
        str(Path(__file__).resolve().parents[1] / "templates")
    )
    expected_legacy = collector.template_engine.render("blog_template.md", report_data)

    assert getattr(collector, entrypoint)(2026, month)
    rendered = (tmp_path / f"blog_draft_2026_{month:02d}.md").read_text(
        encoding="utf-8"
    )
    if scenario == "topics":
        assert "start:native-topics" in rendered
        assert "### 任天堂の買い増し" in rendered
        assert "6,764円" in rendered
        assert rendered.index("end:native-topics") < rendered.index("start:native-tail")
    else:
        assert rendered == expected_legacy
    if scenario == "disabled":
        detect.assert_not_called()
        assert "topics" not in report_data
    else:
        detect.assert_called_once_with(report_data, db, 2026, month)
    if scenario == "failure":
        assert "テスト用の取得エラー" in capsys.readouterr().out


def test_dividend_check_flags_missing_dividend_only_in_october(report_data, db) -> None:
    candidates = detect_db_topics(report_data, db, 2026, 10)
    assert [c["kind"] for c in candidates] == ["anniversary", "dividend_check"]
    check = candidates[-1]
    assert (check["kind"], check["code"], check["date"]) == (
        "dividend_check",
        "NVDA",
        "2026-10-31",
    )
    assert check["title"] == "エヌビディアの配当の記録を確認（公開前に削除）"
    assert "2025-10-06" in check["fact"]
    assert "記録はありません" in check["fact"]
    # 前年に記録がない月・今年も記録済みの月は出ない
    assert detect_db_topics(report_data, db, 2026, 11) == []
    june_kinds = {c["kind"] for c in detect_db_topics(report_data, db, 2026, 6)}
    assert june_kinds == {"purchase", "anniversary", "dividend"}


def test_dividend_check_clears_once_this_year_is_recorded(report_data, db) -> None:
    db.conn.execute(
        "INSERT INTO dividends VALUES ('2026-10-07', 'NVDA', 'エヌビディア', 5, 190)"
    )
    kinds = [c["kind"] for c in detect_db_topics(report_data, db, 2026, 10)]
    assert kinds == ["anniversary", "dividend"]


def test_dividend_check_ignores_codes_not_held(db) -> None:
    assert detect_db_topics({"holdings": []}, db, 2026, 10) == []


def test_order_topics_keeps_phase1_order_and_puts_year_end_last() -> None:
    kinds = [
        "year_end", "source_notice", "watchlist_disclosures", "disclosure",
        "dividend_check", "dividend", "anniversary", "purchase",
    ]  # fmt: skip
    ordered = order_topics([{"kind": kind, "n": n} for n, kind in enumerate(kinds)])
    assert [c["kind"] for c in ordered] == kinds[::-1]
    same = [{"kind": "dividend", "n": n} for n in range(3)]
    assert order_topics(same) == same


def _collector(db, report_data):
    collector = main.PortfolioDataCollector.__new__(main.PortfolioDataCollector)
    collector.db_writer = db
    return collector


@pytest.mark.parametrize(
    ("db_on", "news_on", "expect_db", "expect_news"),
    [
        (True, False, True, False),
        (False, True, False, True),
        (True, True, True, True),
        (False, False, False, False),
    ],
)
def test_resolve_topics_flags_are_independent(
    db_on, news_on, expect_db, expect_news, report_data, db, monkeypatch
) -> None:
    monkeypatch.setattr(main, "TOPICS_ENABLED", db_on)
    monkeypatch.setattr(main, "TOPICS_NEWS_ENABLED", news_on)
    monkeypatch.setattr(main, "EDGAR_USER_AGENT", "ua")
    news = Mock(
        return_value=[
            {
                "kind": "disclosure",
                "code": "7974.T",
                "date": "2026-06-05",
                "title": "開示候補",
                "fact": "事実",
                "items": [{"text": "出典", "url": None}],
            }
        ]
    )
    monkeypatch.setattr(main, "detect_news_topics", news)
    _collector(db, report_data)._resolve_topics(report_data, 2026, 6)
    topics = report_data.get("topics", "")
    assert ("任天堂の買い増し" in topics) == expect_db
    assert ("開示候補" in topics) == expect_news
    assert news.called == news_on
    if expect_db and expect_news:
        assert topics.index("任天堂の買い増し") < topics.index("開示候補")
        assert news.call_args.kwargs["edgar_user_agent"] == "ua"
    if not (db_on or news_on):
        assert "topics" not in report_data


def test_resolve_topics_news_failure_keeps_db_candidates(
    report_data, db, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(main, "TOPICS_ENABLED", True)
    monkeypatch.setattr(main, "TOPICS_NEWS_ENABLED", True)
    monkeypatch.setattr(
        main, "detect_news_topics", Mock(side_effect=RuntimeError("開示エラー"))
    )
    _collector(db, report_data)._resolve_topics(report_data, 2026, 6)
    topics = report_data["topics"]
    assert "### 任天堂の買い増し" in topics
    assert "取得できなかったソース" in topics
    assert "RuntimeError" in topics
    assert "開示エラー" in capsys.readouterr().out


def test_resolve_topics_db_failure_keeps_news_candidates(
    report_data, db, monkeypatch
) -> None:
    monkeypatch.setattr(main, "TOPICS_ENABLED", True)
    monkeypatch.setattr(main, "TOPICS_NEWS_ENABLED", True)
    monkeypatch.setattr(
        main, "detect_db_topics", Mock(side_effect=RuntimeError("DBエラー"))
    )
    monkeypatch.setattr(
        main,
        "detect_news_topics",
        Mock(
            return_value=[{"kind": "disclosure", "title": "開示候補", "fact": "事実"}]
        ),
    )
    _collector(db, report_data)._resolve_topics(report_data, 2026, 6)
    assert "### 開示候補" in report_data["topics"]
