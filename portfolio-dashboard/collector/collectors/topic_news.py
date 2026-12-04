"""適時開示（TDNet・SEC EDGAR）から月次トピックス候補を作る。

- 候補は topic_candidates と同じ形（kind/code/date/title/fact/question）に、
  出典の箇条書き `items`（text/url）と注記 `note` を足したもの
- 書き手の感想は作らない。確認できた開示の見出しと一次資料の URL だけを出す
- フェイルオープン。ソース単位の失敗を集め、「取得できなかったソース」候補で知らせる
- HTTP 取得は `fetch_json` を差し替えられる（テストは完全オフライン）
"""

from __future__ import annotations

import json
import re
import threading
import time
from calendar import monthrange
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any

import requests

from config.watchlist import WATCHLIST, WatchEntry

from .topic_candidates import safe_url

TDNET_LIST_URL = "https://webapi.yanoshin.jp/webapi/tdnet/list/{code}.json?limit=300"
TDNET_LIMIT = 300
EDGAR_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
EDGAR_DOCUMENT_URL = (
    "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"
)

_ACCESSION = re.compile(r"^\d{10}-\d{2}-\d{6}$")
_DOCUMENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

REQUEST_TIMEOUT_SECONDS = 10
TOTAL_TIMEOUT_SECONDS = 90
REQUEST_INTERVAL_SECONDS = 1.0

TDNET_NOTE = (
    "TDnet の PDF は公開期間が約1か月です。"
    "公開前に、IR ページなど恒久的な URL へ差し替えてください。"
)

FetchJson = Callable[..., dict]

# 判定は除外語が先。ここに当たる開示は候補にしない
_EXCLUDE_WORDS = (
    "訂正",
    "補足",
    "説明会資料",
    "説明資料",
    "自己株式",  # 取得状況・消却・処分。件数が多く、記事の材料としては弱い
    "ストック・オプション",
    "譲渡制限付株式",
    "転換価額",
    "定款",
    "役員",
    "取締役の異動",  # 「代表取締役の異動」も含む。「取締役会決議」は落とさない
    "人事",
    "子会社からの配当金受領",  # オーバーラップが毎月出す開示。配当カテゴリに誤爆する
)
# (カテゴリ, 表示名, 語)。先に当たったカテゴリを採用する
_CATEGORIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("earnings", "決算短信", ("決算短信",)),
    ("dividend", "配当", ("配当",)),
    ("forecast", "業績予想", ("業績予想", "予想値と実績値", "予想数値")),
    (
        "important",
        "重要事項",
        (
            "子会社化",
            "株式取得",
            "株式の取得",
            "公開買付",
            "合併",
            "事業譲渡",
            "異動",
            "上場",
            "売出",
            "資本業務提携",
            "出資",
            "ファンド",
        ),
    ),
)
# EDGAR の 8-K Item 2.02（業績と財政状態の開示）。四半期決算以外にも使われるので
# 「決算短信」とは呼ばない。タイトル分類では使わない
_RESULTS_CATEGORY = ("results", "業績開示")
_CATEGORY_LABELS = {key: label for key, label, _ in _CATEGORIES}
_CATEGORY_LABELS[_RESULTS_CATEGORY[0]] = _RESULTS_CATEGORY[1]
_CATEGORY_RANK = {key: index for index, (key, _, _) in enumerate(_CATEGORIES)}
_CATEGORY_RANK[_RESULTS_CATEGORY[0]] = len(_CATEGORY_RANK)


def classify_title(title: str) -> str | None:
    """開示タイトルをカテゴリ名に分類する。対象外は None。"""
    if any(word in title for word in _EXCLUDE_WORDS):
        return None
    for key, _label, words in _CATEGORIES:
        if any(word in title for word in words):
            return key
    return None


def _default_fetch_json(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> dict:
    """JSON を取得する。timeout は接続から本文の読み終わりまでの合計の上限（秒）。

    requests の timeout は無通信の時間にしか効かず、少しずつ届く応答では
    合計時間が延び続ける（本文の読み取り中は期限を確かめる機会も来ない）。
    そこで取得を daemon スレッドで動かし、呼び出し側は期限までしか待たない。
    期限を過ぎたら中止の印を立てて接続を閉じ、裏で受信が続かないようにする
    （e2-micro で打ち切った取得が並行して残り、後続のブログ生成と競合しないため）。
    接続の後始末は待たずに、期限ちょうどで呼び出し側へ戻る。
    """
    limit = min(REQUEST_TIMEOUT_SECONDS, timeout)
    result: dict[str, Any] = {}
    holder: dict[str, requests.Response] = {}
    cancelled = threading.Event()

    def work() -> None:
        try:
            response = requests.get(
                url, headers=dict(headers or {}), timeout=limit, stream=True
            )
            holder["response"] = response
            with response:
                if cancelled.is_set():
                    return
                response.raise_for_status()
                chunks: list[bytes] = []
                for chunk in response.iter_content(chunk_size=8192):
                    if cancelled.is_set():
                        return
                    chunks.append(chunk)
            result["data"] = json.loads(b"".join(chunks))
        except BaseException as error:  # スレッド外で投げ直す
            if not cancelled.is_set():
                result["error"] = error

    worker = threading.Thread(target=work, name="topic-news-fetch", daemon=True)
    worker.start()
    worker.join(limit)
    if worker.is_alive():
        cancelled.set()
        response = holder.get("response")
        if response is not None:
            # 受信中の読み取りを接続ごと止める。close は受信スレッドが持つロックを
            # 待つことがあるので、別の daemon スレッドに任せて呼び出し側は待たない
            threading.Thread(
                target=response.close, name="topic-news-close", daemon=True
            ).start()
        raise TimeoutError(f"{limit:g}秒以内に応答を読み終えられませんでした")
    if "error" in result:
        raise result["error"]
    data = result.get("data")
    if not isinstance(data, dict):
        raise ValueError("JSON の最上位がオブジェクトではありません")
    return data


def tdnet_document_url(raw: object) -> str | None:
    """`rd.php?` の後ろにある release.tdnet.info の URL を取り出す。許可外は None。"""
    if not isinstance(raw, str):
        return None
    target = raw.split("rd.php?", 1)[1] if "rd.php?" in raw else raw
    return safe_url(target)


def edgar_document_url(cik: int, accession: object, document: object) -> str | None:
    """EDGAR の恒久 URL。書類番号（0001045810-26-000088 形式）とファイル名が
    不正なら None（null が "None" という文字列のまま URL に入るのを防ぐ）。"""
    if not isinstance(accession, str) or not _ACCESSION.match(accession):
        return None
    if not isinstance(document, str) or not _DOCUMENT_NAME.match(document):
        return None
    url = EDGAR_DOCUMENT_URL.format(
        cik=cik, accession=accession.replace("-", ""), document=document
    )
    return safe_url(url)


class _Collection:
    """取得中に集める開示と、取得できなかったことのメモ。"""

    def __init__(self) -> None:
        self.disclosures: list[dict] = []
        self.notes: list[str] = []


def _tdnet_disclosures(
    entry: WatchEntry, data: dict, year: int, month: int, out: _Collection
) -> None:
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError("items がありません")
    month_start = datetime(year, month, 1)
    oldest: datetime | None = None
    dropped = 0
    mismatched = 0
    unreadable = 0
    for item in items:
        row = item.get("Tdnet") if isinstance(item, dict) else None
        if not isinstance(row, dict):
            unreadable += 1
            continue
        try:
            published = datetime.strptime(str(row["pubdate"]), "%Y-%m-%d %H:%M:%S")
        except (KeyError, ValueError):
            unreadable += 1
            continue
        if oldest is None or published < oldest:
            oldest = published
        if (published.year, published.month) != (year, month):
            continue
        # 発表主体の確認。TDNet の company_code は5桁で、先頭4文字が証券コード
        if str(row.get("company_code") or "")[:4] != entry.code:
            mismatched += 1
            continue
        title = str(row.get("title") or "")
        category = classify_title(title)
        if category is None:
            continue
        url = tdnet_document_url(row.get("document_url"))
        if url is None:
            dropped += 1
            continue
        out.disclosures.append(
            {
                "source": "tdnet",
                "entry": entry,
                "date": published.date().isoformat(),
                "title": title,
                "url": url,
                "category": category,
            }
        )
    if dropped:
        out.notes.append(
            f"TDnet {entry.code}（{entry.name}）: 一次資料の URL が許可外のため"
            f"除外した開示が{dropped}件あります。"
        )
    if unreadable:
        out.notes.append(
            f"TDnet {entry.code}（{entry.name}）: 形式を読めない行が"
            f"{unreadable}件あり、"
            "対象月の開示を取りこぼしている可能性があります。"
        )
    if mismatched:
        out.notes.append(
            f"TDnet {entry.code}（{entry.name}）: 発表主体の証券コードが一致しない"
            f"開示が{mismatched}件あり、除外しました。"
        )
    if len(items) >= TDNET_LIMIT and oldest is not None and oldest >= month_start:
        out.notes.append(
            f"TDnet {entry.code}（{entry.name}）: 取得上限（{TDNET_LIMIT}件）に達し、"
            f"最も古い開示（{oldest.date().isoformat()}）が対象月以降のため、"
            "対象月の開示を取りこぼしている可能性があります。"
        )


def _edgar_disclosures(
    entry: WatchEntry, data: dict, year: int, month: int, out: _Collection
) -> None:
    recent = data["filings"]["recent"]
    forms, dates = recent["form"], recent["filingDate"]
    item_lists, accessions = recent["items"], recent["accessionNumber"]
    documents = recent["primaryDocument"]
    prefix = f"{year:04d}-{month:02d}-"
    for form, filed, items, accession, document in zip(
        forms, dates, item_lists, accessions, documents, strict=True
    ):
        if form != "8-K" or not str(filed).startswith(prefix):
            continue
        if "2.02" not in [part.strip() for part in str(items).split(",")]:
            continue
        try:
            filed_day = date.fromisoformat(str(filed))
        except ValueError:
            filed_day = None
        if filed_day is None or filed_day.isoformat() != str(filed):
            out.notes.append(
                f"EDGAR {entry.code}: 提出日（{filed}）が読めないため、"
                "8-K を除外しました。"
            )
            continue
        assert entry.cik is not None
        url = edgar_document_url(entry.cik, accession, document)
        if url is None:
            out.notes.append(
                f"EDGAR {entry.code}: 一次資料の URL が不正のため、{filed} の 8-K を"
                "除外しました。"
            )
            continue
        out.disclosures.append(
            {
                "source": "edgar",
                "entry": entry,
                "date": filed_day.isoformat(),
                "title": "Form 8-K Item 2.02（業績に関する開示）",
                "url": url,
                "category": _RESULTS_CATEGORY[0],
            }
        )
    if dates and min(dates) >= prefix + "01":
        out.notes.append(
            f"EDGAR {entry.code}: 直近の提出一覧の最古（{min(dates)}）が対象月以降で、"
            "対象月の提出書類を取りこぼしている可能性があります。"
        )


def collect_disclosures(
    year: int,
    month: int,
    *,
    watchlist: tuple[WatchEntry, ...] = WATCHLIST,
    edgar_user_agent: str = "",
    fetch_json: FetchJson | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    total_timeout: float = TOTAL_TIMEOUT_SECONDS,
    request_interval: float = REQUEST_INTERVAL_SECONDS,
) -> _Collection:
    """ウォッチリスト全社の対象月の開示を集める。失敗はメモに残して続ける。"""
    fetch = fetch_json or _default_fetch_json
    out = _Collection()
    started = clock()
    requested = False
    skipped: list[str] = []
    for entry in watchlist:
        if entry.source == "edgar" and not edgar_user_agent:
            out.notes.append(
                "EDGAR: EDGAR_USER_AGENT が未設定のため取得していません。"
                f"{entry.name}（{entry.code}）の米国開示は確認されていません。"
            )
            continue
        wait = request_interval if requested else 0.0
        if clock() - started + wait >= total_timeout:
            # 待機を終えた時点で上限に達するなら、待たずに未取得とする
            skipped.append(f"{entry.name}（{entry.code}）")
            continue
        if wait:
            sleep(wait)
        # 待機のあとにも残り時間を確かめ、各リクエストには残り時間を上限として渡す
        remaining = total_timeout - (clock() - started)
        if remaining <= 0:
            skipped.append(f"{entry.name}（{entry.code}）")
            continue
        requested = True
        try:
            if entry.source == "tdnet":
                data = fetch(TDNET_LIST_URL.format(code=entry.code), timeout=remaining)
                _tdnet_disclosures(entry, data, year, month, out)
            else:
                assert entry.cik is not None
                data = fetch(
                    EDGAR_SUBMISSIONS_URL.format(cik=entry.cik),
                    headers={"User-Agent": edgar_user_agent},
                    timeout=remaining,
                )
                _edgar_disclosures(entry, data, year, month, out)
        except Exception as error:
            label = "TDnet" if entry.source == "tdnet" else "EDGAR"
            out.notes.append(
                f"{label} {entry.code}（{entry.name}）: 取得に失敗しました"
                f"（{type(error).__name__}）。"
            )
    if skipped:
        out.notes.append(
            f"全体の時間上限（{total_timeout:g}秒）を超えたため未取得: "
            + "、".join(skipped)
        )
    return out


def _labels(categories: set[str]) -> str:
    ordered = sorted(categories, key=_CATEGORY_RANK.__getitem__)
    return "・".join(_CATEGORY_LABELS[key] for key in ordered)


def _question(categories: set[str]) -> str:
    if "earnings" in categories:
        return "今回の決算で気になった点は何でしたか？"
    if _RESULTS_CATEGORY[0] in categories:
        return "今回の業績開示で気になった点は何でしたか？"
    if "important" in categories:
        return "この発表をどう受け止めましたか？"
    return ""


def _fact(source: str, day: str) -> str:
    if source == "edgar":
        return f"{day}（米国での提出日）に、次の SEC 提出書類がありました。"
    return f"{day}に、次の適時開示がありました。"


def _short_date(day: str) -> str:
    parsed = date.fromisoformat(day)
    return f"{parsed.month}/{parsed.day}"


def build_candidates(
    report_data: dict, year: int, month: int, collected: _Collection
) -> list[dict]:
    """集めた開示を、保有銘柄（会社×日）・ウォッチリストまとめ・注意の候補にする。"""
    held = {holding["symbol"]: holding for holding in report_data.get("holdings", [])}
    held_groups: dict[tuple[str, str], list[dict]] = {}
    others: list[dict] = []
    for disclosure in collected.disclosures:
        entry: WatchEntry = disclosure["entry"]
        if entry.symbol in held:
            held_groups.setdefault((disclosure["date"], entry.symbol), []).append(
                disclosure
            )
        else:
            others.append(disclosure)

    candidates: list[dict] = []
    for (day, symbol), group in sorted(held_groups.items()):
        entry = group[0]["entry"]
        name = held[symbol].get("name") or entry.name
        categories = {d["category"] for d in group}
        candidate = {
            "kind": "disclosure",
            "code": symbol,
            "date": day,
            "title": f"{name}の開示（{_labels(categories)}）",
            "fact": _fact(group[0]["source"], day),
            "question": _question(categories),
            "items": [{"text": d["title"], "url": d["url"]} for d in group],
        }
        if any(d["source"] == "tdnet" for d in group):
            candidate["note"] = TDNET_NOTE
        candidates.append(candidate)

    if others:
        others.sort(key=lambda d: (d["date"], d["entry"].code))
        candidate = {
            "kind": "watchlist_disclosures",
            "code": None,
            "date": date(year, month, monthrange(year, month)[1]).isoformat(),
            "title": "ポケモン関連銘柄の今月の開示",
            "fact": "保有外のウォッチリスト銘柄で、今月あった主な開示です。",
            "question": "",
            "items": [
                {
                    "text": f"{d['entry'].name} {_short_date(d['date'])} {d['title']}",
                    "url": d["url"],
                }
                for d in others
            ],
        }
        if any(d["source"] == "tdnet" for d in others):
            candidate["note"] = TDNET_NOTE
        candidates.append(candidate)

    if collected.notes:
        candidates.append(notice_candidate(year, month, collected.notes))
    return candidates


def notice_candidate(year: int, month: int, notes: list[str]) -> dict:
    """取得失敗・取りこぼしの可能性を書き手に伝えるメモ候補（公開前に削除する）。"""
    return {
        "kind": "source_notice",
        "code": None,
        "date": date(year, month, monthrange(year, month)[1]).isoformat(),
        "title": "取得できなかったソースと取りこぼしの注意（公開前に削除）",
        "fact": (
            "適時開示の取得で次の問題がありました。"
            "この候補は書き手向けのメモなので、公開前に削除してください。"
        ),
        "question": "",
        "items": [{"text": note, "url": None} for note in notes],
    }


def detect_news_topics(
    report_data: dict,
    year: int,
    month: int,
    *,
    edgar_user_agent: str = "",
    fetch_json: FetchJson | None = None,
    **options: Any,
) -> list[dict]:
    """対象月の適時開示由来の候補を返す。options は collect_disclosures に渡す。"""
    collected = collect_disclosures(
        year,
        month,
        edgar_user_agent=edgar_user_agent,
        fetch_json=fetch_json,
        **options,
    )
    return build_candidates(report_data, year, month, collected)
