import json
import logging
import re
from dataclasses import dataclass
from datetime import date, time

import requests
from bs4 import BeautifulSoup
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from src.config import SEARCH_CONDITION, SearchCondition

logger = logging.getLogger(__name__)

BASE_URL = "https://www3.11489.jp/fukuoka/user/"

# 取得方式（画面のラジオボタンの value）。解析処理が前提とするため固定する
# 検索条件は config.py で管理する
_DISPLAY_TERM_ONE_MONTH = "4"
_DISPLAY_CALENDAR = "1"

# カレンダーで「空き」「一部空き」の日だけ時間帯別空き状況を確認する
_VACANT_STATUSES = {"vacant", "some"}
# 施設別空き状況で一度に選択できるセル数の上限（E-203-000018）
_MAX_SELECTION = 10
# 予約受付期間内であることを示す表示ステータス（これが無い期間に達したら探索を終了する）
_RESERVABLE_STATUSES = {"vacant", "some", "full"}


class ScraperError(Exception):
    """予約システムが想定外の応答を返した場合の例外。"""


FormData = list[tuple[str, str]]
# カレンダー内のセル位置（施設, 室場, 月, 週, 日 の各インデックス）
CellPosition = tuple[int, int, int, int, int]


@dataclass(frozen=True)
class Slot:
    facility: str  # 施設名（例: 南体育館）
    room: str  # 面の名前（例: 競技場 １／５Ｄ面）
    use_date: date
    time_from: time
    time_to: time


class Scraper:
    """福岡市の公共施設予約システムから検索条件に合致する空き枠を取得するクラス。

    予約システムは画面遷移の状態をサーバ側セッションで保持するため、
    Home → 施設選択 → 施設別空き状況 → 時間帯別空き状況 の順に API を呼び出す。
    通信は指数バックオフでリトライする。
    """

    def __init__(
        self,
        condition: SearchCondition = SEARCH_CONDITION,
        max_retries: int = 5,
        wait_min: float = 2.0,
        wait_max: float = 60.0,
    ):
        """
        Args:
            condition: 検索条件
            max_retries: 最大試行回数（初回含む）
            wait_min: リトライ待機時間の最小値（秒）
            wait_max: リトライ待機時間の最大値（秒）
        """
        self.condition = condition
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
        c = self.condition
        logger.info(
            "検索条件: 分類=%s 施設=%s 室場=%s 時間帯=%s 希望時刻=%s-%s 曜日=%s 最大期間数=%d",
            c.facility_category.name,
            sorted(c.target_facilities),
            c.target_room,
            c.time_zone.name,
            f"{c.time_from:%H:%M}",
            f"{c.time_to:%H:%M}",
            [w.name for w in sorted(c.weekdays)],
            c.max_periods,
        )
        self._select_facility_category()
        self._select_facilities()
        form_data, calendar = self._search_calendar()

        slots: list[Slot] = []
        max_periods = self.condition.max_periods
        for period in range(max_periods + 1):
            if not self._has_reservable_cell(calendar):
                logger.info("期間 %d: 予約受付期間外のため探索を終了", period + 1)
                break
            candidates = self._candidate_cells(calendar)
            found_before = len(slots)
            for i in range(0, len(candidates), _MAX_SELECTION):
                selection = self._build_selection(
                    calendar, set(candidates[i : i + _MAX_SELECTION])
                )
                time_slots, time_page_form = self._fetch_time_slots(form_data + selection)
                slots.extend(time_slots)
                form_data = self._back_to_calendar(time_page_form)
            logger.info(
                "期間 %d: 候補日 %d 件（対象曜日の空き/一部空き）、条件に合う枠 %d 件",
                period + 1,
                len(candidates),
                len(slots) - found_before,
            )
            calendar = self._next_period(form_data)
        else:
            logger.warning("探索期間の上限（%d 回）に達しました", max_periods)
        return slots

    # ------------------------------------------------------------------
    # 画面遷移
    # ------------------------------------------------------------------

    def _select_facility_category(self) -> None:
        """Home 画面で検索条件の施設分類を選ぶ。"""
        form_data = self._get_form_data("Home")
        form_data.append(
            ("facilityCategoryCode", str(self.condition.facility_category.value))
        )
        self._post("Home/SearchByFacilityCategory", form_data)

    def _select_facilities(self) -> None:
        """施設選択画面で検索条件の施設をチェックして次へ進む。"""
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

        targets = self.condition.target_facilities
        missing = targets - set(names.values())
        if missing:
            raise ScraperError(f"施設選択画面に対象施設がありません: {sorted(missing)}")

        form_data = []
        for key, value in self._parse_form(html):
            if re.fullmatch(r"SelectFacilities\.Facilities\[\d+\]\.IsChecked", key):
                name = names.get(self._index_of(key))
                if name in targets:
                    value = "true"
            form_data.append((key, value))
        form_data.append(("token", "null"))

        result = self._post("AvailabilityCheckApplySelectFacility/Next", form_data)
        if result.get("Result") != "Ok":
            raise ScraperError(f"施設選択に失敗しました: {result}")

    def _search_calendar(self) -> tuple[FormData, list[dict]]:
        """施設別空き状況画面で 1か月・カレンダー・検索条件の時間帯 で検索する。

        Returns:
            (「次の期間」の呼び出しに使うフォームデータ, 最初の1か月分のカレンダー)
        """
        form_data = self._calendar_form_data()

        result = self._post("AvailabilityCheckApplySelectDays/SearchCondition", form_data)
        if result[0].get("Result") != "Ok":
            raise ScraperError(f"空き状況の検索に失敗しました: {result[0]}")
        return form_data, result[1]["Calendar"]

    def _calendar_form_data(self) -> FormData:
        """施設別空き状況画面のフォームに検索条件を設定して返す。"""
        overrides = {
            "SearchCondition.DisplayTerm": _DISPLAY_TERM_ONE_MONTH,
            "SearchCondition.DisplayCalendar": _DISPLAY_CALENDAR,
            "SearchCondition.TimeZone": str(self.condition.time_zone.value),
        }
        form_data = [
            (key, overrides.get(key, value))
            for key, value in self._get_form_data("AvailabilityCheckApplySelectDays")
        ]
        return form_data + [
            ("SearchCondition.StartDate", date.today().isoformat()),
            ("token", "null"),
        ]

    def _fetch_time_slots(self, form_data: FormData) -> tuple[list[Slot], FormData]:
        """カレンダーで選択した日の時間帯別空き状況を開き、条件に合う枠を返す。

        Returns:
            (条件に合う枠, 「前に戻る」に使う時間帯別空き状況画面のフォームデータ)
        """
        result = self._post("AvailabilityCheckApplySelectDays/Next", form_data)
        if isinstance(result, str):
            result = json.loads(result)
        if result.get("Result") != "Ok":
            raise ScraperError(f"時間帯別空き状況への遷移に失敗しました: {result}")

        html = self._get_html("AvailabilityCheckApplySelectTime")
        return self._extract_time_slots(self._parse_time_model(html)), self._parse_form(html)

    def _back_to_calendar(self, time_page_form: FormData) -> FormData:
        """時間帯別空き状況から「前に戻る」で施設別空き状況に戻る。

        検索条件と表示中の期間はサーバ側セッションに残る。

        Returns:
            「次の期間」の呼び出しに使うフォームデータ
        """
        result = self._post("AvailabilityCheckApplySelectTime/Previous", time_page_form)
        if result.get("Result") != "Ok":
            raise ScraperError(f"施設別空き状況への復帰に失敗しました: {result}")
        form_data = self._calendar_form_data()
        # ブラウザと同様に、画面表示時の空き状況取得を呼び出してから操作する
        self._post("AvailabilityCheckApplySelectDays/GetAvailability", form_data)
        return form_data

    def _next_period(self, form_data: FormData) -> list[dict]:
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

    def _is_target_row(self, row: dict) -> bool:
        return row["Name"].strip() == self.condition.target_room

    def _has_reservable_cell(self, calendar: list[dict]) -> bool:
        return any(
            cell["DisplayStatusForUser"] in _RESERVABLE_STATUSES
            for facility in calendar
            for row in facility["Rows"]
            if self._is_target_row(row)
            for month in row["Months"]
            for week in month["Weeks"]
            for cell in week["Cells"]
        )

    def _candidate_cells(self, calendar: list[dict]) -> list[CellPosition]:
        """時間帯別空き状況を確認するセル（対象室場・対象曜日の空き/一部空き）の位置を返す。"""
        return [
            (fi, ri, mi, wi, ci)
            for fi, facility in enumerate(calendar)
            for ri, row in enumerate(facility["Rows"])
            if self._is_target_row(row)
            for mi, month in enumerate(row["Months"])
            for wi, week in enumerate(month["Weeks"])
            for ci, cell in enumerate(week["Cells"])
            if cell["WeekdayCode"] in self.condition.weekdays
            and cell["DisplayStatusForUser"] in _VACANT_STATUSES
        ]

    @staticmethod
    def _build_selection(calendar: list[dict], checked: set[CellPosition]) -> FormData:
        """カレンダーのセル選択状態をフォーム項目にする。

        Args:
            calendar: 施設別空き状況のカレンダー
            checked: 選択するセルの位置
        """
        form_data: FormData = []
        for fi, facility in enumerate(calendar):
            form_data.append((f"Calendar[{fi}].FacilityCode", str(facility["FacilityCode"])))
            for ri, row in enumerate(facility["Rows"]):
                row_key = f"Calendar[{fi}].Rows[{ri}]"
                form_data += [
                    (f"{row_key}.Code", str(row["Code"])),
                    (f"{row_key}.IsDisplayGroup", str(row["IsDisplayGroup"]).lower()),
                ]
                for mi, month in enumerate(row["Months"]):
                    for wi, week in enumerate(month["Weeks"]):
                        for ci, cell in enumerate(week["Cells"]):
                            is_checked = (fi, ri, mi, wi, ci) in checked
                            cell_key = f"{row_key}.Months[{mi}].Weeks[{wi}].Cells[{ci}]"
                            form_data += [
                                (f"{cell_key}.IsChecked", str(is_checked).lower()),
                                (f"{cell_key}.UseDate", cell["UseDate"]),
                            ]
        return form_data

    # ------------------------------------------------------------------
    # 時間帯別空き状況の解析
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_time_model(html: str) -> dict:
        """時間帯別空き状況画面に埋め込まれた画面データを取り出す。"""
        for encoded in re.findall(r'JSON\.parse\("((?:[^"\\]|\\.)*)"\)', html):
            try:
                model = json.loads(json.loads(f'"{encoded}"'))
            except json.JSONDecodeError:
                continue
            if isinstance(model, dict) and "AvailabilityTime" in model:
                return model["AvailabilityTime"]
        raise ScraperError("時間帯別空き状況の画面データが見つかりません")

    def _extract_time_slots(self, model: dict) -> list[Slot]:
        """希望時間帯を含み、予約可能な枠を抽出する。"""
        wanted_from = _to_hhmm(self.condition.time_from)
        wanted_to = _to_hhmm(self.condition.time_to)
        slots = []
        for facility in model["FacilityList"]:
            for day in facility["Days"]:
                for row in day["DisplayRows"]:
                    if not row["ObjectName"].startswith(self.condition.target_room):
                        continue
                    for cell in row["DisplayCells"]:
                        if (
                            cell["IsEnabledForUser"]
                            and not cell["IsClosed"]
                            and cell["TimeFrom"] <= wanted_from
                            and cell["TimeTo"] >= wanted_to
                        ):
                            slots.append(
                                Slot(
                                    facility=facility["Common"]["Name"].strip(),
                                    room=row["ObjectName"].strip(),
                                    use_date=date.fromisoformat(day["UseDate"][:10]),
                                    time_from=_from_hhmm(cell["TimeFrom"]),
                                    time_to=_from_hhmm(cell["TimeTo"]),
                                )
                            )
        return slots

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

    def _post(self, path: str, form_data: FormData):
        response = self._request("POST", path, data=form_data)
        try:
            return response.json()
        except ValueError as e:
            raise ScraperError(f"{path} の応答が JSON ではありません") from e

    def _get_form_data(self, path: str) -> FormData:
        return self._parse_form(self._get_html(path))

    @staticmethod
    def _parse_form(html: str) -> FormData:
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


def _to_hhmm(t: time) -> float:
    """time を予約システムの時刻表現（例: 20:00 → 2000.0）に変換する。"""
    return float(t.hour * 100 + t.minute)


def _from_hhmm(value: float) -> time:
    """予約システムの時刻表現（例: 2000.0）を time に変換する。"""
    hhmm = int(value)
    if hhmm >= 2400:  # 24:00 終了の枠は time で表せないため 23:59 とする
        return time(23, 59)
    return time(hhmm // 100, hhmm % 100)
