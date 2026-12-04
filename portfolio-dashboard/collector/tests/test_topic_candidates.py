"""DB 由来の月次トピックス候補と下書き経路のテスト。"""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest

import main
from collectors.db_writer import DbWriter
from collectors.template_engine import MarkdownTemplateEngine
from collectors.topic_candidates import detect_db_topics, render_topics_markdown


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
