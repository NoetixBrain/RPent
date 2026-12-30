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

"""Check a complete loopback stress run without contacting the store."""

import json
import sys
from pathlib import Path


def check(folder: Path) -> None:
    """Fail on missing observations, inconsistent admission or control loss."""

    def rows(suite):
        return [
            json.loads(line)
            for line in (folder / f"{suite}.jsonl").read_text().splitlines()
        ]

    rolling = {r["name"]: r for r in rows("window")}
    assert len(rolling) == 12
    assert [r["pages"] for r in rolling["window_cost"]["runs"]] == [20, 4, 20]
    assert rolling["window_cost"]["claim_calls"] == {"detail/query": 1}
    assert rolling["midnight"]["ledger"] == [
        ["12", "done"],
        ["91", "done"],
        ["9", "running"],
    ]
    assert (
        rolling["offline_restart"]["unique"] == 73
        and rolling["offline_restart"]["partial_writes"] == 0
    )
    assert (
        rolling["stale_detail"]["blocked"]
        and rolling["rollback_missing"]["conflict_rejected"]
    )
    assert rolling["delayed_listing"]["selected"] == "1"
    assert rolling["sync_during_task"]["counts"] == {"unchecked": 256}
    assert rolling["overlap"]["unique"] == 1000 and rolling["overlap"]["fifo"]
    assert rolling["sync_failure_recovery"]["recovered"] == 21
    assert rolling["late_receipt"]["selected"] == "1"
    assert rolling["unmapped_prefix"]["details"] == 121
    assert rolling["old_refund"]["selected"] == "4"
    load = rows("load")
    assert len(load) == 26
    for run in load:
        if run["name"] == "burst":
            assert run["codes"] == {"200": run["concurrency"]}, run
            assert all(p["status"] == 200 for p in run["probes"].values()), run
            if run["concurrency"] == 64:
                assert run["upstream"]["queryList"] < 64, run
    faults = rows("faults")
    cases = [r for r in faults if r["name"] == "fault"]
    assert len({r["case"] for r in cases}) == len(cases) == 77
    for case in cases:
        assert case["passed"] and case["recovery"], case
    assert (
        faults[-1]["n"] == 500 and faults[-1]["unexpected"] == faults[-1]["saved"] == 0
    )
    records = {r["name"]: r for r in rows("consistency")}
    assert records["same_submission"]["codes"] == {"202": 1, "422": 63}
    assert records["independent_queues"]["claims"] == {"prevented": 15, "won": 1}
    assert records["independent_queues"]["replays"] == {"prevented": 16}
    drain = records["drain"]
    assert drain["fifo"] and drain["recovered"] and not drain["remaining"]
    assert drain["observed"] == drain["unique"] == 40
    assert (
        records["caller_timeout"]["active"] == "1"
        and records["caller_timeout"]["retry"] == 422
    )
    for name in ("changed_refund", "changed_sku", "earlier_order_appears"):
        assert records[name]["http"] == 422 and not records[name]["saved"]
    assert all(
        records[name]["live_recheck_blocked"]
        for name in ("changed_refund", "changed_sku")
    )
    assert (
        records["pagination_admission"]["rejected"]
        and records["pagination_admission"]["after_refresh"] == "11"
    )
    assert records["tail_down"]["selected"] == "50" and records["tail_down"]["partial"]
    assert records["first_claim"]["upstream"] == {"queryList": 10, "detail/query": 1}
    assert records["concurrent_finish"]["next"] == "9"
    assert (
        records["interrupted_running"]["preview"] is None
        and records["interrupted_running"]["prevented"]
    )
    assert (
        records["sqlite_writer"]["http"] == 503
        and records["sqlite_writer"]["retry"] == 202
    )
    assert records["locked_finish"]["saved"] == [["1", "done"]]
    assert (
        records["auto_retry_429"]["observed_s"] >= 30
        and records["auto_retry_429"]["recovered"]
    )
    isolation = rows("isolation")
    assert len(isolation) == 9 and isolation[-1]["readers"] == 64
    for run in isolation:
        assert not run["executions"] and not run["pending_after_drain"], run
        assert run["driver_reason"] == "操作者请求停止当前任务", run
    endurance = rows("endurance")
    assert endurance[0]["orders"] == 10000 and endurance[0]["sorted"]
    windows = [r for r in endurance if r["name"] == "window"]
    assert len(windows) == 4 and all(w["wrong"] == 0 for w in windows)
    assert endurance[-2]["http"] == 200 and not endurance[-2]["saved"]
    assert endurance[-1]["locked_http"] == 503 and endurance[-1]["after_500ms"] == 202
    sys.stdout.write(
        f"PASS: {len(rolling)} rolling scenarios, {len(cases)} boundary cases, 500 mixed reads, {sum(w['n'] for w in windows)} sustained requests, {len(isolation)} stop checks.\n"
    )


if __name__ == "__main__":
    check(Path(sys.argv[1]))
