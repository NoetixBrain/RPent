# Copyright 2026 The RPent Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Large listing, sustained load and recovery with realistic wire shapes."""

import sqlite3
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from lab import SKU, SUBMIT, emit, laboratory, metrics


def extended():
    """Run a fixed-duration mixed load, validating every returned snapshot."""
    with laboratory() as lab:

        def padded(route, count, payload):
            if route == "detail/query":
                payload["result"]["data"]["extra"] = "x" * 4096

        lab.store.reset(10000, fault=padded)
        code, t, r = lab.timed()
        assert code == 200
        rows = r.json()["orders"]
        assert [int(row["orderId"]) for row in rows] == list(range(10000, 0, -1))
        emit(
            "large",
            orders=len(rows),
            ms=round(1000 * t, 2),
            upstream=dict(lab.store.calls),
            sorted=True,
            detail_padding=4096,
        )
        del r, rows
    with laboratory() as lab:
        lab.store.retry_after = 0

        def mixed(route, count, payload):
            if route == "queryList":
                if count % 17 == 0:
                    return 429, {}
                if count % 29 == 0:
                    return "drop", {}
            elif count % 257 == 0:
                return 503, {}
            if route == "detail/query":
                payload["result"]["data"]["extra"] = "x" * 4096
            return None

        lab.store.reset(10, delay_ms=4, fault=mixed)

        def client(deadline):
            records = []
            while time.monotonic() < deadline:
                code, t, response = lab.timed()
                ok = code in (429, 502) or (
                    code == 200
                    and [int(x["orderId"]) for x in response.json()["orders"]]
                    == list(range(10, 0, -1))
                    and response.json()["next"]["orderId"] == "10"
                )
                records.append((code, t, ok))
            return records

        def resources():
            return {
                "fds": len(list(Path("/proc/self/fd").iterdir())),
                "rss_kib": int(
                    Path("/proc/self/status").read_text().split("VmRSS:")[1].split()[0]
                ),
            }

        with ThreadPoolExecutor(max_workers=8) as pool:
            for phase in range(1, 5):
                start = time.monotonic()
                records = [
                    row for group in pool.map(client, [start + 15] * 8) for row in group
                ]
                duration = time.monotonic() - start
                emit(
                    "window",
                    phase=phase,
                    elapsed=round(duration, 2),
                    n=len(records),
                    codes=dict(Counter(r[0] for r in records)),
                    wrong=sum(not r[2] for r in records),
                    rps=round(len(records) / duration, 2),
                    **resources(),
                    **metrics([r[1] for r in records]),
                )
        calls = dict(lab.store.calls)
        lab.store.reset(10)
        code, t, r = lab.timed()
        emit(
            "post_load",
            upstream=calls,
            http=code,
            ms=round(1000 * t, 2),
            saved=lab.ledger(),
            next=r.json()["next"]["orderId"],
        )
    with laboratory() as lab:
        with closing(sqlite3.connect(lab.db)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            msg = {"text": f"/rpent-task 1 {SKU}"}
            code, t, _ = lab.timed(SUBMIT, msg)
            lock.rollback()
        time.sleep(0.5)
        retry = lab.timed(SUBMIT, msg)[0]
        emit(
            "lock_recovery",
            locked_http=code,
            ms=round(t * 1000, 2),
            after_500ms=retry,
            saved=lab.ledger(),
        )


if __name__ == "__main__":
    extended()
