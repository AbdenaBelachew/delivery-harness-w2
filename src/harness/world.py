"""Sim Hours world tools as an interface. ASSUMPTION: shapes below are invented; the real world_brief / world_ask /
report_change_live wire formats are not in this repo, so NO HTTP client is provided (we do not invent endpoints)."""
from typing import Protocol


class World(Protocol):
    def brief(self, order_id: str) -> dict:
        """-> {"client": str, "summary": str, "people": [{"id": str, "name": str, "role": str}]}"""

    def ask(self, order_id: str, person_id: str, question: str) -> str: ...

    def report_change_live(self, order_id: str, product_id: str, version: str, commit: str) -> None: ...
