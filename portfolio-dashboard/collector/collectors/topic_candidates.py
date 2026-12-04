"""月次ブログ用に SQLite の記録からトピックス候補を作る。"""

import re
from calendar import monthrange
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit

from .db_writer import DbWriter
from .template_engine import escape_markdown

# 候補のリンクに使ってよいホスト（https のみ）。適時開示と SEC の一次資料に限る
ALLOWED_LINK_HOSTS = frozenset({"www.release.tdnet.info", "www.sec.gov"})
_SAFE_URL_CHARS = re.compile(r"^[A-Za-z0-9._~:/?#@!$&+,;=%-]+$")

# 候補の並び順（小さいほど先）。同じ順位の中では元の並びを保つ
_KIND_ORDER = {
    "first_purchase": 0,
    "purchase": 0,
    "anniversary": 1,
    "dividend": 2,
    "dividend_check": 3,
    "disclosure": 4,
    "watchlist_disclosures": 5,
    "source_notice": 6,
    "year_end": 7,
}


def safe_url(value: object) -> str | None:
    """許可したホストの https URL だけを返す。それ以外は None。"""
    if not isinstance(value, str) or not _SAFE_URL_CHARS.match(value):
        return None
    try:
        parts = urlsplit(value)
        # port は範囲外の値で ValueError を投げるので、例外処理の中で読む
        has_port = parts.port is not None
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname not in ALLOWED_LINK_HOSTS:
        return None
    if parts.username or parts.password or has_port:
        return None
    return value


def order_topics(candidates: list[dict]) -> list[dict]:
    """買付・周年・配当・配当漏れ→保有銘柄の開示→ウォッチリスト→注意→年末の順に並べる。"""
    return sorted(candidates, key=lambda c: _KIND_ORDER.get(c.get("kind"), 99))


def _purchase_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _number(value: float | int) -> str:
    text = f"{Decimal(str(value)):,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _purchase_fact(day: date, row: dict, currency: str) -> str:
    if currency == "JPY":
        price = f"{_number(row['price'])}円"
    else:
        foreign_price = row.get("price_foreign")
        rate = row.get("exchange_rate")
        price = (
            f"{_number(foreign_price)} {currency}"
            if foreign_price is not None
            else "外貨単価の記録なし"
        )
        if rate is not None:
            price += f"、為替は1 {currency} = {_number(rate)}円"
    return f"{day.isoformat()}に{_number(row['shares'])}株（単価: {price}）"


def _dividend_checks(
    report_data: dict, db: DbWriter, year: int, month: int
) -> list[dict]:
    """前年の同じ月に配当の記録があり、対象月に記録がない保有銘柄を返す。"""
    previous = {}
    for row in db.get_dividends_for_month(year - 1, month):
        previous.setdefault(row["code"], row["date"])
    if not previous:
        return []
    current = {row["code"] for row in db.get_dividends_for_month(year, month)}
    checks = []
    for holding in report_data.get("holdings", []):
        code = holding["symbol"]
        if code not in previous or code in current:
            continue
        name = holding.get("name") or code
        checks.append(
            {
                "kind": "dividend_check",
                "code": code,
                "date": date(year, month, monthrange(year, month)[1]).isoformat(),
                "title": f"{name}の配当の記録を確認（公開前に削除）",
                "fact": (
                    f"{name}は前年に{previous[code]}の受取配当の記録があります。"
                    "今月の記録はありません。"
                ),
                "question": "入力漏れではないか、受取通知で確認してください。",
            }
        )
    return checks


def detect_db_topics(
    report_data: dict, db: DbWriter, year: int, month: int
) -> list[dict]:
    """対象月の買付・保有周年・受取配当・年末の候補をこの順で返す。"""
    month_start = date(year, month, 1)
    month_end = date(year, month, monthrange(year, month)[1])
    purchases: list[dict] = []
    anniversaries: list[dict] = []
    for holding in report_data.get("holdings", []):
        code = holding["symbol"]
        name = holding.get("name") or code
        currency = holding.get("currency") or "JPY"
        dated: list[tuple[date, dict]] = []
        unknown_date = False
        for row in holding.get("purchase_history", []):
            day = _purchase_date(row.get("purchased_at"))
            if day is None:
                unknown_date = True
            elif day <= month_end:
                dated.append((day, row))
        if not dated:
            continue
        dated.sort(key=lambda entry: entry[0])
        first_day = dated[0][0]
        first_label = "記録上の初回" if unknown_date else "初回"
        month_purchases = [(day, row) for day, row in dated if day >= month_start]
        if month_purchases:
            first_purchase = first_day >= month_start
            details = "、".join(
                _purchase_fact(day, row, currency) for day, row in month_purchases
            )
            if first_purchase:
                title = f"{name}の{first_label}買付"
                question = f"{first_label}買付を決めたきっかけは何でしたか？"
            else:
                title = f"{name}の買い増し"
                question = f"{name}をこの月に買い増した理由は何でしたか？"
            purchases.append(
                {
                    "kind": "first_purchase" if first_purchase else "purchase",
                    "code": code,
                    "date": month_purchases[0][0].isoformat(),
                    "title": title,
                    "fact": f"{details}を買い付けました。",
                    "question": question,
                }
            )

        years = year - first_day.year
        if first_day.month == month and years >= 1:
            anniversary = date(year, month, min(first_day.day, month_end.day))
            anniversaries.append(
                {
                    "kind": "anniversary",
                    "code": code,
                    "date": anniversary.isoformat(),
                    "title": f"{name}の保有が{years}年になりました",
                    "fact": f"{first_label}買付日は{first_day.isoformat()}です。",
                    "question": "買付時から、この銘柄の見方はどう変わりましたか？",
                }
            )

    dividends = [
        {
            "kind": "dividend",
            "code": row["code"],
            "date": row["date"],
            "title": f"{row.get('name') or row['code']}の配当を受け取りました",
            "fact": (
                f"{row['date']}の受取配当は"
                f"{_number(row['total_jpy'])}円（円換算）です。"
            ),
            "question": "",
        }
        for row in db.get_dividends_for_month(year, month)
    ]
    checks = _dividend_checks(report_data, db, year, month)
    candidates = purchases + anniversaries + dividends + checks
    if month == 12:
        candidates.append(
            {
                "kind": "year_end",
                "code": None,
                "date": month_end.isoformat(),
                "title": f"{year}年の年間振り返り",
                "fact": "今年の振り返りを書くための候補です。",
                "question": "今年の保有や買付で特に印象に残ったことは何ですか？",
            }
        )
    return candidates


def _render_item(item: dict) -> str:
    """箇条書き1行。URL が許可外ならリンクにせず文言だけを出す。"""
    text = escape_markdown(item["text"])
    url = safe_url(item.get("url"))
    return f"- [{text}]({url})" if url else f"- {text}"


def render_topics_markdown(candidates: list[dict]) -> str:
    """候補ごとに見出し・事実・出典の箇条書き・注記・任意の問いを Markdown にする。"""
    sections = []
    for candidate in candidates:
        paragraphs = [
            f"### {escape_markdown(candidate['title'])}",
            escape_markdown(candidate["fact"]),
        ]
        if items := candidate.get("items"):
            paragraphs.append("\n".join(_render_item(item) for item in items))
        if note := candidate.get("note"):
            paragraphs.append(escape_markdown(note))
        if question := candidate.get("question"):
            paragraphs.append(escape_markdown(question))
        sections.append("\n\n".join(paragraphs))
    return "\n\n".join(sections)
