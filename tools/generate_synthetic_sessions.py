"""Generate deterministic, content-free Codex-shaped sessions for local UI testing."""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

MODELS = ("gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna")
PROJECTS = ("Project Alpha", "Project Beta", "Research Lab", "Ops Tools")
EFFORTS = ("medium", "high", "xhigh", "max")


def generate(target: Path, count: int) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise SystemExit(f"Refusing to write into non-empty directory: {target}")
    now = datetime.now(UTC).replace(microsecond=0)
    for index in range(count):
        thread_id = f"019f5598-bc16-7841-85b3-{index:012d}"
        project = PROJECTS[index % len(PROJECTS)]
        observed = now - timedelta(days=index % 90, hours=index % 12)
        usage = {
            "input_tokens": 20_000 + index * 731,
            "cached_input_tokens": 8_000 + index * 311,
            "cache_creation_input_tokens": 1_000 + index * 17,
            "output_tokens": 2_500 + index * 83,
            "reasoning_output_tokens": 900 + index * 29,
        }
        records = (
            {"timestamp": observed.isoformat(), "type": "session_meta", "payload": {"id": thread_id, "cwd": f"/synthetic/{project}"}},
            {"timestamp": observed.isoformat(), "type": "turn_context", "payload": {"model": MODELS[index % len(MODELS)], "effort": EFFORTS[index % len(EFFORTS)], "cwd": f"/synthetic/{project}"}},
            {"timestamp": observed.isoformat(), "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": usage}}},
        )
        (target / f"synthetic-{index:03d}.jsonl").write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=Path)
    parser.add_argument("--count", type=int, default=120)
    args = parser.parse_args()
    if not 1 <= args.count <= 1_000:
        raise SystemExit("--count must be between 1 and 1000")
    generate(args.target, args.count)


if __name__ == "__main__":
    main()
