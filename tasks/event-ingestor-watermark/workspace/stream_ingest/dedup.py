import asyncio


class AsyncDeduplicator:
    """Async event_id deduplicator simulating an async state checkpoint."""

    def __init__(self, io_delay_sec: float = 0.0005) -> None:
        self._seen: set[str] = set()
        self._io_delay_sec = io_delay_sec

    async def check_and_mark(self, event_id: str) -> bool:
        """Return True if event_id is seen for the FIRST time, False if duplicate."""
        if event_id in self._seen:
            return False
        await asyncio.sleep(self._io_delay_sec)
        self._seen.add(event_id)
        return True
