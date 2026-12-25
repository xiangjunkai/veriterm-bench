from dataclasses import dataclass, field


@dataclass
class WindowBucket:
    window_start_ms: int
    window_end_ms: int
    service: str
    latencies: list[float] = field(default_factory=list)
    error_count: int = 0


class TumblingWindowAggregator:
    def __init__(self, window_size_ms: int = 60000) -> None:
        self.window_size_ms = window_size_ms
        self._open_windows: dict[tuple[int, str], WindowBucket] = {}
        self._emitted: list[dict] = []
        self.peak_open_windows: int = 0

    @property
    def open_window_count(self) -> int:
        return len(self._open_windows)

    def add_event(self, service: str, event_ts_ms: int, latency_ms: float, status_code: int) -> None:
        w_start = (event_ts_ms // self.window_size_ms) * self.window_size_ms
        w_end = w_start + self.window_size_ms
        key = (w_start, service)
        bucket = self._open_windows.get(key)
        if bucket is None:
            bucket = WindowBucket(window_start_ms=w_start, window_end_ms=w_end, service=service)
            self._open_windows[key] = bucket
            if len(self._open_windows) > self.peak_open_windows:
                self.peak_open_windows = len(self._open_windows)

        bucket.latencies.append(float(latency_ms))
        if status_code >= 500:
            bucket.error_count += 1

    def advance_watermark(self, watermark_ms: float) -> None:
        for (w_start, service), bucket in list(self._open_windows.items()):
            if bucket.window_end_ms <= watermark_ms:
                vals = bucket.latencies
                n = len(vals)
                p50 = vals[min(int(0.50 * n), n - 1)]
                p95 = vals[min(int(0.95 * n), n - 1)]
                p99 = vals[min(int(0.99 * n), n - 1)]
                self._emitted.append(
                    {
                        "window_start_ms": w_start,
                        "window_end_ms": bucket.window_end_ms,
                        "service": service,
                        "count": n,
                        "error_count": bucket.error_count,
                        "p50_ms": round(p50, 4),
                        "p95_ms": round(p95, 4),
                        "p99_ms": round(p99, 4),
                    }
                )

    def finalized_windows(self) -> list[dict]:
        return sorted(self._emitted, key=lambda x: (x["window_start_ms"], x["service"]))
