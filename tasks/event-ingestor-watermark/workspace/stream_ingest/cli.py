import argparse
import asyncio
from pathlib import Path

from stream_ingest.engine import run_ingestion


def main() -> None:
    parser = argparse.ArgumentParser(description="Run multi-partition event-time ingestion.")
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--window-ms", default=60000, type=int)
    parser.add_argument("--max-lateness-ms", default=15000, type=int)
    args = parser.parse_args()

    asyncio.run(
        run_ingestion(
            input_dir=args.input_dir,
            output_dir=args.output_dir,
            window_size_ms=args.window_ms,
            max_lateness_ms=args.max_lateness_ms,
        )
    )


if __name__ == "__main__":
    main()
