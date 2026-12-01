import logging
import os
from pathlib import Path

import requests
from dotenv import load_dotenv
from src.config import SEARCH_CONDITION
from src.scraper import BASE_URL, Scraper, ScraperError, Slot
from src.utils.line_messenger import LineMessenger
from src.utils.sent_slots_store import SentSlotsStore

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger(__name__)

# Load environment variables from .env file if it exists
script_dir = Path(__file__).parent
env_path = script_dir.parent / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)

# LINE のボタンから開く予約システムのページ
RESERVATION_PAGE_URL = BASE_URL + "Home"

_WEEKDAY_JA = "月火水木金土日"


def _slot_id(slot: Slot) -> str:
    """空き枠の一意なIDを生成する。"""
    return (
        f"{slot.use_date:%Y%m%d}_{slot.facility}_{slot.room}"
        f"_{slot.time_from:%H%M}-{slot.time_to:%H%M}"
    )


def _format_date(slot: Slot) -> str:
    """日付を「2026/12/11（金）」の形式にする。"""
    d = slot.use_date
    return f"{d.year}/{d.month}/{d.day}（{_WEEKDAY_JA[d.weekday()]}）"


def _create_body_contents(slots: list[Slot]) -> list:
    """Flex MessageのbodyContents用リストを生成する。

    Args:
        slots (list[Slot]): 通知する空き枠（日付順）

    Returns:
        list: Flex Messageのbody contentsリスト
    """
    return [
        {
            "type": "text",
            "wrap": True,
            "margin": "md",
            "contents": [
                {"type": "span", "text": _format_date(slot), "weight": "bold"},
                {
                    "type": "span",
                    "text": (
                        f" {slot.facility} {slot.room}"
                        f" {slot.time_from:%H:%M}-{slot.time_to:%H:%M}"
                    ),
                },
            ],
        }
        for slot in slots
    ]


def main():
    # 環境変数の取得とバリデーション
    channel_access_token = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
    group_id = os.getenv("LINE_GROUP_ID", "")

    for key, val in [
        ("LINE_CHANNEL_ACCESS_TOKEN", channel_access_token),
        ("LINE_GROUP_ID", group_id),
    ]:
        if not val:
            raise ValueError(f"{key} が設定されていません")

    # 検索条件に合致する空き枠を抽出
    try:
        vacant_slots = Scraper(SEARCH_CONDITION).fetch_vacant_slots()
    except (requests.RequestException, ScraperError) as e:
        logger.error("スクレイピング失敗: %s", e)
        return

    store = SentSlotsStore(script_dir / "sent_slots.json")
    current_ids = {_slot_id(slot) for slot in vacant_slots}
    new_slots = sorted(
        (slot for slot in vacant_slots if not store.is_sent(_slot_id(slot))),
        key=lambda s: (s.use_date, s.facility, s.room, s.time_from),
    )
    logger.info("空き枠: %d 件（うち新規 %d 件）", len(vacant_slots), len(new_slots))

    if new_slots:
        for slot in new_slots:
            logger.info("新規空き枠: %s", _slot_id(slot))
        # 1回の実行につき1通にまとめてLINEに通知
        try:
            LineMessenger(channel_access_token, group_id).push_url_button(
                RESERVATION_PAGE_URL,
                header_text=(
                    f"📢 {SEARCH_CONDITION.target_room}の空き枠"
                    f"（{SEARCH_CONDITION.time_from:%H:%M}-{SEARCH_CONDITION.time_to:%H:%M}）"
                    f" {len(new_slots)}件"
                ),
                body_contents=_create_body_contents(new_slots),
            )
        except requests.RequestException as e:
            logger.error("LINE送信失敗: %s", e)
        else:
            for slot in new_slots:
                store.mark_as_sent(_slot_id(slot))

    store.save(current_ids)


if __name__ == "__main__":
    main()
