"""空き枠の検索条件。

通知したい施設・室場・時間帯・曜日を変更する場合は、このファイルの
SEARCH_CONDITION だけを編集する。
各コード値は福岡市の公共施設予約システムの画面で使われている値に対応する。
"""

from dataclasses import dataclass
from datetime import time, timedelta
from enum import IntEnum


class FacilityCategory(IntEnum):
    """Home 画面の施設分類。"""

    GYM = 1  # スポーツ施設（体育館）
    PARK = 2  # 公園・スポーツ広場
    CULTURE = 3  # 文化施設
    COMPLEX = 6  # 複合施設


class TimeZone(IntEnum):
    """施設別空き状況画面の「表示時間帯」。"""

    ALL_DAY = 0
    MORNING = 1
    AFTERNOON = 2
    NIGHT = 3

    @property
    def label(self) -> str:
        return {0: "全日", 1: "午前", 2: "午後", 3: "夜間"}[self.value]


class Weekday(IntEnum):
    """予約システムの曜日コード（WeekdayCode）。"""

    MONDAY = 1
    TUESDAY = 2
    WEDNESDAY = 3
    THURSDAY = 4
    FRIDAY = 5
    SATURDAY = 6
    SUNDAY = 7


@dataclass(frozen=True)
class SearchCondition:
    facility_category: FacilityCategory
    """Home 画面で選ぶ施設分類"""
    target_facilities: frozenset[str]
    """施設選択画面で選ぶ施設名（完全一致）。例: 南体育館"""
    target_room: str
    """通知対象の室場名（施設内の部屋）。「競技場 １／５Ｄ面」などの各面が対象になる"""
    time_zone: TimeZone
    """表示時間帯"""
    time_from: time
    """利用したい開始時刻。この時刻以前に始まる枠が対象"""
    time_to: time
    """利用したい終了時刻。この時刻以降に終わる枠が対象"""
    weekdays: frozenset[Weekday]
    """通知対象の曜日"""
    max_periods: int = 24
    """「次の期間」を押下する最大回数（無限ループ防止）"""
    renotify_after: timedelta = timedelta(hours=24)
    """通知済みの枠がまだ空いている場合に、再通知するまでの経過時間"""

    def __post_init__(self) -> None:
        if self.renotify_after <= timedelta(0):
            raise ValueError("renotify_after は0より大きい時間を指定してください")
        if not self.target_facilities:
            raise ValueError("target_facilities は1つ以上指定してください")
        if not self.weekdays:
            raise ValueError("weekdays は1つ以上指定してください")
        if self.time_from >= self.time_to:
            raise ValueError("time_from は time_to より前の時刻を指定してください")
        if self.max_periods < 0:
            raise ValueError("max_periods は0以上を指定してください")


SEARCH_CONDITION = SearchCondition(
    facility_category=FacilityCategory.GYM,
    target_facilities=frozenset({"南体育館"}),
    target_room="競技場",
    time_zone=TimeZone.NIGHT,
    time_from=time(20, 0),
    time_to=time(22, 0),
    weekdays=frozenset(
        {Weekday.TUESDAY, Weekday.WEDNESDAY, Weekday.THURSDAY, Weekday.FRIDAY}
    ),
)
