from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 providers/mock_success.py <payload.json>")

    payload = json.loads(Path(sys.argv[1]).read_text())
    platform = payload["delivery"]["platform"]
    post_id = payload["post"]["id"]
    print(
        json.dumps(
            {
                "status": "posted",
                "external_ref": f"{platform}-{post_id}",
                "note": "Mock provider marked this delivery as posted.",
            }
        )
    )


if __name__ == "__main__":
    main()
