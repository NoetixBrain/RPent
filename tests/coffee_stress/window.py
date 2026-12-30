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

"""Exercise rolling sync on synthetic store time with real HTTP and SQLite."""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from threading import Event, Thread

import orders
from lab import T0, TODAY, Clock, emit, laboratory


def put(lab, number, opened, status="SETTLED"):
    """Publish one synthetic header with an independently controlled opening time."""
    lab.store.custom[str(number)] = {
        "orderId": str(number),
        "shopId": 42,
        "openTime": opened.strftime(orders.FMT),
        "orderStatus": status,
    }


def rejected(operation, reason):
    """Require fail-closed handling and the expected rejection path."""
    try:
        operation()
    except ValueError as exc:
        assert reason in str(exc), str(exc)
    else:
        raise AssertionError(f"Expected rejection: {reason}")


def throughput():
    """Compare equivalent API waits with an existing backlog outside the window."""
    with laboratory() as lab:
        lab.store.custom = {}
        for n in range(200):
            put(lab, 200 - n, T0 + timedelta(hours=7, minutes=n * 3))
        lab.store.reset(200, delay_ms=25)
        runs = []
        for kind in ("startup", "rolling", "reconcile"):
            if kind == "reconcile":
                Clock.instant += timedelta(minutes=30)
            lab.store.calls.clear()
            start = time.monotonic()
            lab.q.sync()
            runs.append(
                {
                    "kind": kind,
                    "ms": round((time.monotonic() - start) * 1000, 2),
                    "pages": lab.store.calls["queryList"],
                    "range": lab.store.windows[-1],
                }
            )
        assert [r["pages"] for r in runs] == [20, 4, 20]
        assert lab.q.ledger.sync_status()["pool"] == {"unchecked": 200}
        lab.store.calls.clear()
        start = time.monotonic()
        first = lab.q.claim(synced=True)
        elapsed = (time.monotonic() - start) * 1000
        assert first.order_id == "200" and lab.store.calls == {"detail/query": 1}
        emit(
            "window_cost",
            runs=runs,
            retained=200,
            first=first.order_id,
            claim_ms=round(elapsed, 2),
            claim_calls=dict(lab.store.calls),
        )


def midnight():
    """Verify both endpoints at the boundary, including a late payment."""
    with laboratory() as lab:
        lab.store.custom = {}
        Clock.instant = T0 + timedelta(days=1, minutes=15)
        put(lab, 91, Clock.instant - timedelta(hours=2), "WAIT_PAY")
        put(lab, 22, Clock.instant - timedelta(hours=2, seconds=1))
        put(lab, 12, Clock.instant - timedelta(minutes=15, seconds=1))
        put(lab, 9, Clock.instant - timedelta(minutes=15))
        put(lab, 1, Clock.instant)
        put(lab, 2, Clock.instant + timedelta(seconds=1))
        data = lab.client.get(TODAY).json()
        assert [r["orderId"] for r in data["orders"]] == ["91", "12", "9", "1"]
        assert lab.store.windows == [
            ("2026-01-10 22:15:00", "2026-01-10 23:59:59"),
            ("2026-01-11 00:00:00", "2026-01-11 00:15:00"),
        ]
        first = lab.q.claim()
        assert first.order_id == "12"
        lab.q.recheck(first.order_id, first.sku, first.open_time)
        lab.q.finish(first, success=True)
        assert lab.q.ledger.local("91")["status"] == "waiting_payment"
        Clock.instant += timedelta(hours=4)
        lab.store.custom["91"]["orderStatus"] = "PAID"
        late = lab.q.claim()
        assert late.order_id == "91"
        lab.q.finish(late, success=True)
        assert lab.queue().claim().order_id == "9"
        emit(
            "midnight",
            intervals=lab.store.windows[:2],
            initial=[r["orderId"] for r in data["orders"]],
            late_hours=4,
            ledger=lab.ledger(),
        )


def outage():
    """Simulate a multi-day disconnect, failure on the final page, and restart."""
    with laboratory() as lab:
        lab.store.custom = {}
        lab.q.sync()
        previous = lab.q.ledger.checkpoint()
        for n in range(1, 74):
            put(lab, n, Clock.instant + timedelta(hours=n))
        Clock.instant += timedelta(hours=73, minutes=1)

        def fail(route, count, payload):
            if (
                route == "queryList"
                and payload["result"]["data"]["list"][-1]["orderId"] == "73"
            ):
                return 503, {}

        lab.store.reset(73, fault=fail)
        rejected(lab.q.sync, "503")
        assert (
            lab.q.ledger.checkpoint() == previous
            and not lab.q.ledger.sync_status()["pool"]
        )
        rejected(lambda: lab.q.claim(synced=True), "同步")
        lab.store.reset(73)
        restored = lab.queue()
        restored.sync()
        assert restored.ledger.sync_status()["pool"] == {"unchecked": 73}
        found = []
        for _ in range(73):
            order = restored.claim(synced=True)
            found.append(order.order_id)
            restored.finish(order, success=True)
        assert found == list(map(str, range(1, 74))) and lab.queue().claim() is None
        emit(
            "offline_restart",
            gap_hours=73,
            recovered=len(found),
            unique=len(set(found)),
            fifo=True,
            partial_writes=0,
        )


def invalidation():
    """Race a stale successful detail against a refund and an earlier order."""
    with laboratory() as lab:
        lab.store.custom = {}
        put(lab, 1, Clock.instant - timedelta(minutes=15))
        lab.q.sync()
        entered, release = Event(), Event()

        def hold(route, count, payload):
            if route == "detail/query" and count == 1:
                entered.set()
                assert release.wait(4)

        lab.store.fault = hold
        with ThreadPoolExecutor(1) as pool:
            work = pool.submit(lab.q.claim, synced=True)
            assert entered.wait(2)
            try:
                lab.store.custom["1"]["orderStatus"] = "REFUNDED"
                put(lab, 8, Clock.instant - timedelta(minutes=20))
                lab.q.sync()
            finally:
                release.set()
            rejected(work.result, "更新")
        assert not lab.ledger()
        assert lab.q.ledger.local("1")["status"] == "cancelled"
        assert lab.q.claim(synced=True).order_id == "8"
        emit("stale_detail", blocked=True, selected="8", ledger=lab.ledger())


def hazards():
    """Check rollback, clock drift, a vanished row, recovery and ID reuse."""
    with laboratory() as lab:
        lab.store.custom = {}
        put(lab, 9, Clock.instant - timedelta(minutes=15))
        lab.q.sync()
        original = lab.q.ledger.checkpoint()
        Clock.instant -= timedelta(minutes=1)
        rejected(lab.q.sync, "校时")
        assert lab.q.ledger.checkpoint() == original
        Clock.instant += timedelta(minutes=2)
        with closing(sqlite3.connect(lab.db)) as db:
            db.execute("BEGIN EXCLUSIVE")
            assert lab.timed()[0] == 503
            db.rollback()
        assert lab.q.ledger.checkpoint() == original
        row = lab.store.custom.pop("9")
        assert lab.q.claim() is None
        assert lab.q.ledger.sync_status()["pool"] == {"missing": 1}
        put(lab, 9, Clock.instant)
        rejected(lab.q.sync, "开单时间")
        assert lab.q.ledger.sync_status()["pool"] == {"missing": 1}
        lab.store.custom["9"] = row
        assert lab.q.claim().order_id == "9"
        emit(
            "rollback_missing",
            clock_rejected=True,
            lock_http=503,
            conflict_rejected=True,
            recovered="9",
        )


def delayed_visibility():
    """Late listings outside the rolling query must reappear on a full sync."""
    with laboratory() as lab:
        lab.store.custom = {}
        lab.q.sync()
        put(lab, 1, Clock.instant - timedelta(hours=4))
        Clock.instant += timedelta(minutes=29, seconds=59)
        assert lab.q.claim() is None
        Clock.instant += timedelta(seconds=1)
        assert lab.q.claim().order_id == "1"
        emit(
            "delayed_listing",
            wait_seconds=1800,
            selected="1",
            windows=lab.store.windows,
        )


def while_running():
    """Exercise the real poller without a worker, a model or permission to actuate."""
    with laboratory(automatic=True) as lab:
        lab.store.custom = {}
        lab.q.policy = orders.SyncPolicy(interval_seconds=0.12)
        put(lab, 50, Clock.instant)
        thread = Thread(target=lab.state.poll, daemon=True)
        thread.start()
        try:
            run = lab.state.wait_for_task(timeout=3)
            assert run and run.request["task_id"] == "50"
            Clock.instant += timedelta(seconds=1)
            # Replace the map in one operation to model a simultaneous burst.
            lab.store.custom = {
                **lab.store.custom,
                **{
                    str(n): {
                        "shopId": 42,
                        "orderId": str(n),
                        "orderStatus": "SETTLED",
                        "openTime": Clock.instant.strftime(orders.FMT),
                    }
                    for n in range(100, 356)
                },
            }
            end = time.monotonic() + 4
            while time.monotonic() < end:
                status = lab.client.get("/api/orders/status").json()
                if status["pool"].get("unchecked") == 256:
                    break
                time.sleep(0.02)
            assert status["pool"] == {"unchecked": 256}
            assert (
                lab.ledger() == [("50", "running")]
                and lab.store.calls["detail/query"] == 1
            )
            emit(
                "sync_during_task",
                added=256,
                active=lab.ledger(),
                calls=dict(lab.store.calls),
                counts=status["pool"],
            )
        finally:
            lab.state.stopped.set()
            thread.join(3)
            assert not thread.is_alive()


def repeated_boundary():
    """Move a two-hour window across midnight while accumulating paid work."""
    with laboratory() as lab:
        lab.store.custom = {}
        Clock.instant = T0 + timedelta(hours=22)
        for i in range(100):
            for j in range(10):
                put(lab, 1000 - i * 10 - j, Clock.instant)
            lab.q.sync()
            Clock.instant += timedelta(minutes=3)
        assert lab.q.ledger.sync_status()["pool"] == {"unchecked": 1000}
        info = lab.q.snapshot()["orders"]
        expected = [
            str(n) for i in range(100) for n in range(991 - i * 10, 1001 - i * 10)
        ]
        assert [r["orderId"] for r in info] == expected
        assert lab.queue().claim().order_id == "991"
        emit(
            "overlap",
            rounds=100,
            unique=len(set(expected)),
            duration_hours=5,
            first="991",
            fifo=True,
        )


def timeout_and_page_recovery():
    """Fail a slow scan mid-page and refuse to advance during a cooldown."""
    from unittest.mock import patch

    with laboratory() as lab:
        lab.store.reset(1)
        lab.q.sync()
        old = lab.q.ledger.checkpoint()
        Clock.instant += timedelta(seconds=10)
        lab.store.reset(21, delay_ms=35)
        with patch.object(orders, "SCAN_BUDGET", 0.06):
            rejected(lab.q.sync, "超时")
        assert lab.q.ledger.checkpoint() == old
        assert lab.q.ledger.sync_status()["pool"] == {"unchecked": 1}
        lab.store.retry_after = 1
        lab.store.reset(
            21, fault=lambda route, count, payload: (429, {}) if count == 2 else None
        )
        rejected(lab.q.sync, "限流")
        assert lab.q.ledger.checkpoint() == old
        calls = dict(lab.store.calls)
        rejected(lab.q.sync, "限流")
        assert calls == dict(lab.store.calls)
        time.sleep(1.05)
        lab.store.reset(21)
        lab.q.sync()
        assert lab.q.ledger.sync_status()["pool"] == {"unchecked": 21}
        emit(
            "sync_failure_recovery",
            timeout_advanced=False,
            early_retry_calls=0,
            recovered=21,
        )


def dynamic_eligibility():
    """Recheck changing receipt details even if the listing did not change."""
    with laboratory() as lab:

        def waiting(route, count, payload):
            if route == "detail/query":
                payload["result"]["data"]["orderBaseVO"]["logisticStatus"] = (
                    "WAIT_RECEIPT"
                )

        lab.store.reset(1, fault=waiting)
        lab.q.sync()
        assert lab.q.claim(synced=True) is None
        assert lab.q.ledger.local("1")["status"] == "waiting_confirmation"
        lab.store.reset(1)
        lab.q.sync()
        assert lab.q.claim(synced=True).order_id == "1"
        emit("late_receipt", unchanged_header=True, selected="1")


def excluded_prefix():
    """Keep progressing across many unmapped products with a tight polling interval."""
    with laboratory() as lab:

        def other_sku(route, count, payload):
            data = payload["result"]["data"]
            if route == "detail/query" and data["orderBaseVO"]["orderId"] != "1":
                data["orderItemVoList"][0]["itemSkuId"] = "other"

        lab.store.reset(121, delay_ms=1, fault=other_sku)
        q = lab.queue(policy=orders.SyncPolicy(interval_seconds=0.05))
        selected = None
        for attempt in range(1, 122):
            q.sync()
            selected = q.claim(synced=True)
            if selected:
                break
        assert selected.order_id == "1"
        assert lab.store.calls["detail/query"] == 121
        assert q.ledger.sync_status()["pool"] == {"unmapped": 120}
        emit(
            "unmapped_prefix",
            skipped=120,
            details=lab.store.calls["detail/query"],
            rounds=attempt,
            selected="1",
        )


def out_of_window_refund():
    """An old paid header must never permit a refund hidden from the short window."""
    with laboratory() as lab:
        lab.store.custom = {}
        put(lab, 70, Clock.instant - timedelta(hours=6))
        put(lab, 4, Clock.instant)
        lab.q.sync()

        def refund(route, count, payload):
            data = payload["result"]["data"]
            if route == "detail/query" and data["orderBaseVO"]["orderId"] == "70":
                data["orderRefundVoList"] = [{"refundAmt": "1600"}]

        lab.store.fault = refund
        Clock.instant += timedelta(seconds=10)
        lab.q.sync()
        assert lab.q.claim(synced=True).order_id == "4"
        assert lab.q.ledger.local("70")["status"] == "blocked"
        assert lab.ledger() == [("4", "running")]
        emit("old_refund", blocked="70", selected="4")


if __name__ == "__main__":
    throughput()
    midnight()
    outage()
    invalidation()
    hazards()
    delayed_visibility()
    while_running()
    repeated_boundary()
    timeout_and_page_recovery()
    dynamic_eligibility()
    excluded_prefix()
    out_of_window_refund()
