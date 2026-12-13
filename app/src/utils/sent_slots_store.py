import json
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path


class SentSlotsStore:
    """通知済みの空き枠IDと通知時刻（unix_timestamp）をJSONファイルで管理するクラス。

    保存時は「今回も空いている通知済み枠」だけを残す。
    一度埋まった枠が再び空いた場合は、新しい空き枠として再通知される。
    通知から renotify_after 以上経った枠は、まだ空いていれば再通知される。
    """

    def __init__(
        self,
        store_path: str | Path,
        renotify_after: timedelta,
        now: Callable[[], float] = time.time,
    ):
        self._path = Path(store_path)
        self._renotify_after = renotify_after
        self._now = now
        self._sent: dict[str, int] = self._load()

    def _load(self) -> dict[str, int]:
        if self._path.exists():
            with self._path.open(encoding="utf-8") as f:
                return {slot_id: int(ts) for slot_id, ts in json.load(f).items()}
        return {}

    def save(self, current_slot_ids: set[str]) -> None:
        """通知済みIDのうち、今回も空いている枠のIDだけを保存する。"""
        self._sent = {
            slot_id: ts for slot_id, ts in self._sent.items() if slot_id in current_slot_ids
        }
        with self._path.open("w", encoding="utf-8") as f:
            json.dump(dict(sorted(self._sent.items())), f, ensure_ascii=False, indent=2)
            f.write("\n")

    def is_recently_sent(self, slot_id: str) -> bool:
        """renotify_after 以内に通知済みの枠であれば True を返す。"""
        sent_at = self._sent.get(slot_id)
        return (
            sent_at is not None
            and self._now() - sent_at < self._renotify_after.total_seconds()
        )

    def mark_as_sent(self, slot_id: str) -> None:
        self._sent[slot_id] = int(self._now())
