"""Create a frozen version and run a controlled workflow over actual HTTP."""

import argparse
import json
from pathlib import Path
import time
from urllib.request import Request, urlopen
from uuid import uuid4


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8321")
    args = parser.parse_args(argv)

    def api(method, path, payload=None, *, key=None):
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["Idempotency-Key"] = key
        data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
        with urlopen(Request(args.base_url + "/api/v1" + path, data=data, headers=headers, method=method), timeout=10) as response:
            return json.load(response)

    source = Path(__file__).resolve().parents[1] / "docs/studio/examples/tool-node.workflow.json"
    application = json.loads(source.read_text(encoding="utf-8"))["application"]
    app = api("POST", "/applications", application)
    revision = api("POST", f"/applications/{app['id']}/revisions", {"edit_version": 1, "notes": "HTTP 离线示例"})
    accepted = api("POST", "/runs", {"application_id": app["id"], "source": {"kind": "revision", "revision_id": revision["id"]},
        "mode": "simulate", "fixture_id": "tools_learning_v1", "inputs": {"topic": "分数加减法", "level": "基础", "duration": 15}}, key=str(uuid4()))
    deadline = time.monotonic() + 10
    while True:
        run = api("GET", "/runs/" + accepted["run_id"])
        if run["status"] not in {"accepted", "running"}:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("HTTP example did not reach terminal state")
        time.sleep(0.05)
    print(json.dumps({"application_id": app["id"], "revision_id": revision["id"], "run": run,
                      "tools": api("GET", f"/runs/{run['run_id']}/tool-executions"),
                      "events": api("GET", f"/runs/{run['run_id']}/events")}, ensure_ascii=False, indent=2))
    if run["status"] != "completed":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
