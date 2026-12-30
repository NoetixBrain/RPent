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

"""Contention, restarts, changing menus and ambiguous order receipts."""

import sqlite3
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier, Thread

from lab import SKU, SUBMIT, TODAY, emit, laboratory, metrics

MSG = {"text": f"/rpent-task 1 {SKU}"}


def races():
    """Exercise dashboard and cross-connection SQLite admission."""
    with laboratory() as lab:
        lab.store.reset(1, 25)
        with ThreadPoolExecutor(64) as pool:
            results = list(pool.map(lambda _: lab.timed(SUBMIT, MSG), range(64)))
        assert Counter(r[0] for r in results) == {202: 1, 422: 63}
        emit(
            "same_submission",
            codes=dict(Counter(x[0] for x in results)),
            saved=lab.ledger(),
            upstream=dict(lab.store.calls),
            **metrics([x[1] for x in results]),
        )
    with laboratory() as lab:
        n = 16
        contenders = [lab.queue() for _ in range(n)]
        barrier = Barrier(n, timeout=20)

        def compete(queue):
            barrier.wait()
            try:
                result = queue.claim(("1", SKU))
                return "won", result
            except ValueError:
                return "prevented", None
            except sqlite3.Error:
                return "sqlite_error", None

        with ThreadPoolExecutor(n) as pool:
            attempts = list(pool.map(compete, contenders))
        winners = [record for code, record in attempts if code == "won"]
        if len(winners) == 1:
            lab.q.finish(winners[0], success=True)
        with ThreadPoolExecutor(n) as pool:
            replays = list(pool.map(compete, contenders))
        assert len(winners) == 1 and all(code == "prevented" for code, _ in replays)
        emit(
            "independent_queues",
            claims=dict(Counter(x[0] for x in attempts)),
            replays=dict(Counter(x[0] for x in replays)),
            saved=lab.ledger(),
        )
    with laboratory() as lab:
        lab.store.reset(40)
        start = time.monotonic()
        seen = []
        recovered = True
        for i in range(40):
            q = lab.queue() if i % 5 == 0 else lab.q
            record = q.claim()
            if record is None:
                break
            seen.append(record.order_id)
            q.finish(record, success=(i % 8 != 0))
            if i % 5 == 0:
                recovered &= lab.queue().today()[i].status in ("done", "review")
        emit(
            "drain",
            observed=len(seen),
            unique=len(set(seen)),
            fifo=seen == list(map(str, range(40, 0, -1))),
            recovered=recovered,
            statuses=dict(Counter(x[1] for x in lab.ledger())),
            remaining=lab.queue().claim() is not None,
            elapsed_ms=round(1000 * (time.monotonic() - start), 2),
            upstream=dict(lab.store.calls),
        )


def windows():
    """Test order changes, lost client responses and pending requests."""
    with laboratory() as lab:
        lab.store.reset(1, 180)
        status, duration, _ = lab.timed(SUBMIT, MSG, timeout=0.05)
        deadline = time.monotonic() + 3
        while not lab.ledger() and time.monotonic() < deadline:
            time.sleep(0.02)
        local = lab.client.get("/api/orders/local?order_id=1").json()
        assert local["active"] == "1" and local["status"] == "running"
        retry = lab.timed(SUBMIT, MSG)[0]
        emit(
            "caller_timeout",
            active=local["active"],
            status=status,
            client_ms=round(duration * 1000, 2),
            retry=retry,
            state=lab.state.session_state,
            saved=lab.ledger(),
        )
    with laboratory() as lab:
        initial = lab.client.get(TODAY).json()["next"]
        lab.store.reset(2)
        status = lab.timed(SUBMIT, MSG)[0]
        emit(
            "earlier_order_appears",
            initial=initial["orderId"],
            next=lab.client.get(TODAY).json()["next"]["orderId"],
            http=status,
            saved=lab.ledger(),
        )
    with laboratory() as lab:

        def replace(route, count, payload):
            if route == "detail/query":
                payload["result"]["data"]["orderItemVoList"][0]["itemSkuId"] = "other"

        def refund(route, count, payload):
            if route == "detail/query":
                payload["result"]["data"]["orderRefundVoList"] = [{"refundAmt": "10"}]

        for scenario, change in [("refund", refund), ("sku", replace)]:
            lab.store.reset(1)
            assert lab.client.get(TODAY).json()["next"]
            lab.store.reset(1, fault=change)
            status = lab.timed(SUBMIT, MSG)[0]
            try:
                lab.q.recheck("1", SKU)
                blocked = False
            except ValueError:
                blocked = True
            emit(
                "changed_" + scenario,
                http=status,
                live_recheck_blocked=blocked,
                saved=lab.ledger(),
            )
    with laboratory() as lab:
        lab.store.reset(11)

        def duplicate(route, count, payload):
            if route == "queryList" and count == 2:
                payload["result"]["data"]["list"] = [lab.store.row(1)]

        lab.store.fault = duplicate
        try:
            lab.q.claim()
        except ValueError as exc:
            assert "分页" in str(exc) and not lab.ledger()
        else:
            raise AssertionError("A duplicate page must block admission")
        lab.store.reset(11)
        selected = lab.q.claim()
        assert selected.order_id == "11"
        emit(
            "pagination_admission",
            earliest="11",
            rejected=True,
            saved_on_error=[],
            after_refresh=selected.order_id,
        )

    with laboratory() as lab:

        def tail_down(route, count, payload):
            if (
                route == "detail/query"
                and payload["result"]["data"]["orderBaseVO"]["orderId"] == "1"
            ):
                return 503, {}

        lab.store.reset(50, fault=tail_down)
        preview = lab.client.get(TODAY + "?allow_partial=true").json()
        assert preview["partial"] and preview["next"]["orderId"] == "50"
        assert preview["orders"][-1]["status"] == "unknown"
        lab.store.reset(50, fault=tail_down)
        selected = lab.q.claim()
        assert selected.order_id == "50" and lab.store.calls["detail/query"] == 1
        emit(
            "tail_down",
            selected=selected.order_id,
            partial=True,
            upstream=dict(lab.store.calls),
        )
    with laboratory() as lab:
        lab.store.reset(100, delay_ms=100)
        start = time.monotonic()
        selected = lab.q.claim()
        duration = (time.monotonic() - start) * 1000
        assert selected.order_id == "100" and lab.store.calls == {
            "queryList": 10,
            "detail/query": 1,
        }
        emit(
            "first_claim",
            orders=100,
            delay_ms=100,
            selected=selected.order_id,
            ms=round(duration, 2),
            upstream=dict(lab.store.calls),
        )


def simultaneous():
    """Hold a later detail open while a fresh admission and finish run."""
    from threading import Event

    with laboratory() as lab:
        entered = Event()
        release = Event()

        def hold_last(route, count, payload):
            if (
                route == "detail/query"
                and payload["result"]["data"]["orderBaseVO"]["orderId"] == "1"
            ):
                entered.set()
                assert release.wait(4)

        lab.store.reset(10, delay_ms=5, fault=hold_last)
        with ThreadPoolExecutor(2) as pool:
            read = pool.submit(lab.timed)
            assert entered.wait(2)
            start = time.monotonic()
            try:
                order = pool.submit(lab.q.claim).result(timeout=2)
                assert order.order_id == "10" and not read.done()
                assert lab.q.finish(order, success=True)
            finally:
                release.set()
            elapsed = round(1000 * (time.monotonic() - start), 2)
            snapshot = read.result()[2].json()
        assert (
            snapshot["orders"][0]["status"] == "done"
            and snapshot["next"]["orderId"] == "9"
        )
        emit(
            "concurrent_finish",
            elapsed_ms=elapsed,
            first=order.order_id,
            next=snapshot["next"]["orderId"],
        )


def storage():
    """Reopen a durable running claim and exercise a real lock timeout."""
    with laboratory() as lab:
        lab.store.reset(2)
        first = lab.q.claim()
        reopened = lab.queue()
        preview = lab.client.get(TODAY).json()["next"]
        try:
            reopened.claim()
            blocked = False
        except ValueError:
            blocked = True
        assert preview is None and blocked
        emit(
            "interrupted_running",
            claimed=first.order_id,
            preview=preview,
            prevented=blocked,
            saved=lab.ledger(),
        )
        reopened.finish(first, success=False)
        emit("after_review", next=lab.queue().claim().order_id, saved=lab.ledger())
    with laboratory() as lab:
        with closing(sqlite3.connect(lab.db)) as other:
            other.execute("BEGIN IMMEDIATE")
            code, t, _ = lab.timed(SUBMIT, MSG)
            rows = lab.ledger()
            other.rollback()
        retry = lab.timed(SUBMIT, MSG)[0]
        assert code == 503 and not rows and retry == 202
        emit(
            "sqlite_writer",
            http=code,
            ms=round(t * 1000, 2),
            saved_while_locked=rows,
            retry=retry,
            saved_after_retry=lab.ledger(),
        )
    with laboratory() as lab:
        first = lab.q.claim()
        with closing(sqlite3.connect(lab.db)) as other:
            other.execute("BEGIN IMMEDIATE")
            start = time.monotonic()
            try:
                saved = lab.q.finish(first, success=True)
                outcome = "ok" if saved else "deferred"
            except sqlite3.Error as exc:
                outcome = type(exc).__name__
            other.rollback()
        duration = (time.monotonic() - start) * 1000
        before = lab.ledger()
        assert outcome == "deferred" and before == [("1", "running")]
        assert lab.queue().claim() is None
        assert lab.ledger() == [("1", "done")]
        emit(
            "locked_finish",
            outcome=outcome,
            before=before,
            ms=round(duration, 2),
            saved=lab.ledger(),
        )


def poll_recovery():
    """Recover through the actual automatic poll loop, without consuming the task."""
    with laboratory(automatic=True) as lab:
        stamps = []

        def limit(route, count, payload):
            if route == "queryList":
                stamps.append(time.monotonic())
                if count == 1:
                    return 429, {}

        lab.store.reset(1, fault=limit)
        poller = Thread(target=lab.state.poll, daemon=True)
        poller.start()
        run = lab.state.wait_for_task(timeout=45)
        lab.state.stopped.set()
        poller.join(1)
        assert run is not None and stamps[1] - stamps[0] >= 30
        emit(
            "auto_retry_429",
            retry_after_s=30,
            observed_s=round(stamps[1] - stamps[0], 2) if len(stamps) > 1 else None,
            recovered=run is not None,
            saved=lab.ledger(),
        )


if __name__ == "__main__":
    races()
    windows()
    simultaneous()
    storage()
    poll_recovery()
