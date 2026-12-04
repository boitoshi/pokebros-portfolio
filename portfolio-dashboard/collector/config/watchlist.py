"""月次トピックス候補で適時開示を見るウォッチリスト。

範囲は親記事「ポケモン関連銘柄」の Tier 1〜3 と NVDA。ここに無い銘柄は足さない。
親記事側と二重管理になる点は当面許容する。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class WatchEntry:
    """ウォッチ対象 1 社。

    code: TDNet は 4 桁の証券コード（英字を含むので文字列）、EDGAR はティッカー。
    cik: EDGAR のみ。
    """

    code: str
    name: str
    source: str  # "tdnet" / "edgar"
    cik: int | None = None

    @property
    def symbol(self) -> str:
        """holdings.symbol と突き合わせる表記（7974 → 7974.T、NVDA → NVDA）。"""
        return f"{self.code}.T" if self.source == "tdnet" else self.code


WATCHLIST: tuple[WatchEntry, ...] = (
    WatchEntry("7974", "任天堂", "tdnet"),
    WatchEntry("2432", "DeNA", "tdnet"),
    WatchEntry("6804", "ホシデン", "tdnet"),
    WatchEntry("6875", "メガチップス", "tdnet"),
    WatchEntry("6479", "ミネベアミツミ", "tdnet"),
    WatchEntry("7915", "NISSHA", "tdnet"),
    WatchEntry("7867", "タカラトミー", "tdnet"),
    WatchEntry("7832", "バンダイナムコHD", "tdnet"),
    WatchEntry("3635", "コーエーテクモHD", "tdnet"),
    WatchEntry("4382", "HEROZ", "tdnet"),
    WatchEntry("9602", "東宝", "tdnet"),
    WatchEntry("9413", "テレビ東京HD", "tdnet"),
    WatchEntry("6879", "IMAGICA GROUP", "tdnet"),
    WatchEntry("414A", "オーバーラップHD", "tdnet"),
    WatchEntry("NVDA", "エヌビディア", "edgar", cik=1045810),
)
