import json
from pathlib import Path


class SentSlotsStore:
    """通知済みの空き枠IDをJSONファイルで管理するクラス。

    保存時は「今回も空いている通知済み枠」だけを残す。
    一度埋まった枠が再び空いた場合は、新しい空き枠として再通知される。
    """

    def __init__(self, store_path: str | Path = "sent_slots.json"):
        self._path = Path(store_path)
        self._sent: set[str] = self._load()

    def _load(self) -> set[str]:
        if self._path.exists():
            with self._path.open(encoding="utf-8") as f:
                return set(json.load(f))
        return set()

    def save(self, current_slot_ids: set[str]) -> None:
        """通知済みIDのうち、今回も空いている枠のIDだけを保存する。"""
        self._sent &= current_slot_ids
        with self._path.open("w", encoding="utf-8") as f:
            json.dump(sorted(self._sent), f, ensure_ascii=False, indent=2)
            f.write("\n")

    def is_sent(self, slot_id: str) -> bool:
        return slot_id in self._sent

    def mark_as_sent(self, slot_id: str) -> None:
        self._sent.add(slot_id)
