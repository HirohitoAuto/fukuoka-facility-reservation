import logging
import re
from dataclasses import dataclass
from datetime import date

import requests
from bs4 import BeautifulSoup
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://www3.11489.jp/fukuoka/user/"

# Home 画面の施設分類「スポーツ施設（体育館）」
_FACILITY_CATEGORY_GYM = "1"
# 検索条件（画面のラジオボタンの value）
_DISPLAY_TERM_ONE_MONTH = "4"
_DISPLAY_CALENDAR = "1"
_TIME_ZONE_NIGHT = "3"

# 空き枠とみなす表示ステータス（vacant: 空き / some: 一部空き）
VACANT_STATUSES = {"vacant": "空き", "some": "一部空き"}
# 予約受付期間内であることを示す表示ステータス（これが無い期間に達したら探索を終了する）
_RESERVABLE_STATUSES = {"vacant", "some", "full"}


class ScraperError(Exception):
    """予約システムが想定外の応答を返した場合の例外。"""


@dataclass(frozen=True)
class Slot:
    facility: str  # 施設名（例: 南体育館）
    room: str  # 室場名（例: 競技場）
    use_date: date
    status: str  # vacant / some


class Scraper:
    """福岡市の公共施設予約システムから体育館の夜間空き枠を取得するクラス。

    予約システムは画面遷移の状態をサーバ側セッションで保持するため、
    Home → 施設選択 → 施設別空き状況 の順に API を呼び出す。
    通信は指数バックオフでリトライする。
    """

    def __init__(
        self,
        target_room: str = "競技場",
        target_weekdays: set[int] | None = None,
        max_periods: int = 24,
        max_retries: int = 5,
        wait_min: float = 2.0,
        wait_max: float = 60.0,
    ):
        """
        Args:
            target_room: 検索対象の室場名
            target_weekdays: 検索対象の曜日（予約システムの WeekdayCode。1=月 ... 7=日）
            max_periods: 「次の期間」を押下する最大回数（無限ループ防止）
            max_retries: 最大試行回数（初回含む）
            wait_min: リトライ待機時間の最小値（秒）
            wait_max: リトライ待機時間の最大値（秒）
        """
        self.target_room = target_room
        self.target_weekdays = target_weekdays or {2, 3, 4, 5}  # 火〜金
        self.max_periods = max_periods
        self._session = requests.Session()
        self._session.headers["User-Agent"] = "Mozilla/5.0"
        # リトライ設定をインスタンスごとに動的に適用
        self._request = retry(
            stop=stop_after_attempt(max_retries),
            wait=wait_exponential(multiplier=1, min=wait_min, max=wait_max),
            retry=retry_if_exception_type(requests.RequestException),
            reraise=True,
            before_sleep=before_sleep_log(logger, logging.INFO),
        )(self._request)

    def fetch_vacant_slots(self) -> list[Slot]:
        """検索条件に合致する空き枠を、予約受付期間の終わりまで探索して返す。"""
        self._select_gym_category()
        self._select_all_gyms()
        form_data, calendar = self._search_night_calendar()

        slots: list[Slot] = []
        for _ in range(self.max_periods + 1):
            if not self._has_reservable_cell(calendar):
                break
            slots.extend(self._extract_slots(calendar))
            calendar = self._next_period(form_data)
        else:
            logger.warning("探索期間の上限（%d 回）に達しました", self.max_periods)
        return slots

    # ------------------------------------------------------------------
    # 画面遷移
    # ------------------------------------------------------------------

    def _select_gym_category(self) -> None:
        """Home 画面で施設分類「スポーツ施設（体育館）」を選ぶ。"""
        form_data = self._get_form_data("Home")
        form_data.append(("facilityCategoryCode", _FACILITY_CATEGORY_GYM))
        self._post("Home/SearchByFacilityCategory", form_data)

    def _select_all_gyms(self) -> None:
        """施設選択画面で「個人利用」以外の体育館をすべてチェックして次へ進む。"""
        html = self._get_html("AvailabilityCheckApplySelectFacility")
        soup = BeautifulSoup(html, "html.parser")
        names = {
            self._index_of(inp["name"]): inp.get("value", "")
            for inp in soup.find_all(
                "input", attrs={"name": re.compile(r"\.SelectedFacility\.Text$")}
            )
        }
        if not names:
            raise ScraperError("施設選択画面に施設が表示されていません")

        form_data = []
        for key, value in self._parse_form(html):
            if re.fullmatch(r"SelectFacilities\.Facilities\[\d+\]\.IsChecked", key):
                if "個人利用" not in names.get(self._index_of(key), "個人利用"):
                    value = "true"
            form_data.append((key, value))
        form_data.append(("token", "null"))

        result = self._post("AvailabilityCheckApplySelectFacility/Next", form_data)
        if result.get("Result") != "Ok":
            raise ScraperError(f"施設選択に失敗しました: {result}")

    def _search_night_calendar(self) -> tuple[list[tuple[str, str]], list[dict]]:
        """施設別空き状況画面で 1か月・カレンダー・夜間 の条件で検索する。

        Returns:
            (「次の期間」の呼び出しに使うフォームデータ, 最初の1か月分のカレンダー)
        """
        overrides = {
            "SearchCondition.DisplayTerm": _DISPLAY_TERM_ONE_MONTH,
            "SearchCondition.DisplayCalendar": _DISPLAY_CALENDAR,
            "SearchCondition.TimeZone": _TIME_ZONE_NIGHT,
        }
        form_data = [
            (key, overrides.get(key, value))
            for key, value in self._get_form_data("AvailabilityCheckApplySelectDays")
        ]
        form_data += [
            ("SearchCondition.StartDate", date.today().isoformat()),
            ("token", "null"),
        ]

        result = self._post("AvailabilityCheckApplySelectDays/SearchCondition", form_data)
        if result[0].get("Result") != "Ok":
            raise ScraperError(f"空き状況の検索に失敗しました: {result[0]}")
        return form_data, result[1]["Calendar"]

    def _next_period(self, form_data: list[tuple[str, str]]) -> list[dict]:
        """「次の期間」を押下し、次の1か月分のカレンダーを返す。"""
        result = self._post(
            "AvailabilityCheckApplySelectDays/ChangePeriod",
            form_data + [("isBefore", "false")],
        )
        if not isinstance(result[0], dict):
            raise ScraperError(f"次の期間の取得に失敗しました: {result[0]}")
        return result[0]["Calendar"]

    # ------------------------------------------------------------------
    # カレンダーの解析
    # ------------------------------------------------------------------

    def _iter_cells(self, calendar: list[dict]):
        """対象室場のセルを (施設名, 室場名, セル) で列挙する。"""
        for facility in calendar:
            for row in facility["Rows"]:
                room = row["Name"].strip()
                if room != self.target_room:
                    continue
                for month in row["Months"]:
                    for week in month["Weeks"]:
                        for cell in week["Cells"]:
                            yield facility["FacilityName"].strip(), room, cell

    def _has_reservable_cell(self, calendar: list[dict]) -> bool:
        return any(
            cell["DisplayStatusForUser"] in _RESERVABLE_STATUSES
            for _, _, cell in self._iter_cells(calendar)
        )

    def _extract_slots(self, calendar: list[dict]) -> list[Slot]:
        return [
            Slot(
                facility=facility,
                room=room,
                use_date=date.fromisoformat(cell["UseDate"][:10]),
                status=cell["DisplayStatusForUser"],
            )
            for facility, room, cell in self._iter_cells(calendar)
            if cell["WeekdayCode"] in self.target_weekdays
            and cell["DisplayStatusForUser"] in VACANT_STATUSES
        ]

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        """予約システムにリクエストを送り、レスポンスを返す（リトライ対象のメソッド）。"""
        response = self._session.request(
            method, BASE_URL + path, timeout=(15, 60), **kwargs
        )
        response.raise_for_status()
        return response

    def _get_html(self, path: str) -> str:
        return self._request("GET", path).text

    def _post(self, path: str, form_data: list[tuple[str, str]]):
        response = self._request("POST", path, data=form_data)
        try:
            return response.json()
        except ValueError as e:
            raise ScraperError(f"{path} の応答が JSON ではありません") from e

    def _get_form_data(self, path: str) -> list[tuple[str, str]]:
        return self._parse_form(self._get_html(path))

    @staticmethod
    def _parse_form(html: str) -> list[tuple[str, str]]:
        """画面の myform に含まれる hidden 項目（CSRF トークン含む）を取得する。"""
        form = BeautifulSoup(html, "html.parser").find("form", attrs={"name": "myform"})
        if form is None:
            raise ScraperError("フォームが見つかりません（画面構成が変わった可能性があります）")
        return [
            (inp["name"], inp.get("value", ""))
            for inp in form.find_all("input")
            if inp.get("name") and inp.get("type", "hidden") == "hidden"
        ]

    @staticmethod
    def _index_of(name: str) -> str:
        match = re.search(r"\[(\d+)\]", name)
        return match.group(1) if match else ""
