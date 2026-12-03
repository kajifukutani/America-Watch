"""Development smoke test. Exactly two GraphQL queries, no mutations."""
import json
import os
from pathlib import Path
import time

from awpe.buffer import Buffer, BufferError


def main():
    config = json.loads(Path("awpe/config.json").read_text(encoding="utf-8"))
    policies = {}
    client = Buffer(config, os.environ.get("BUFFER_API_KEY"), lambda: None, policies.update)
    client.quota_diagnostics = True
    try:
        client.check_channel()
        policies.clear()
        page = client.history(int(time.time()) - 86400)
        if not isinstance(page.get("edges"), list) or "hasNextPage" not in page.get("pageInfo", {}):
            raise BufferError("buffer_history_shape")
        if not any(policy["30_day"] for policy in policies.values()):
            raise BufferError("buffer_30d_header_missing")
    except (BufferError, TypeError, KeyError) as error:
        reason = str(error) if isinstance(error, BufferError) else type(error).__name__
        raise SystemExit("FAIL: " + reason) from None
    print("PASS: Buffer target, post history query and 30-day quota header; no mutation executed")


if __name__ == "__main__":
    main()
