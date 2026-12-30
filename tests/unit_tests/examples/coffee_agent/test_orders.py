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

"""Offline store responses with the real tasklist, dashboard and VLA protocol."""

from __future__ import annotations

import base64
import io
import json
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image

ROOT = Path(__file__).resolve().parents[4] / "examples/coffee_agent"
SKU = "2329388901088"


@pytest.fixture
def shop(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integration"))
    monkeypatch.syspath_prepend(str(ROOT / "demo/coffee-eight-stage-replay"))
    import live_agent as agent
    import orders

    class StoreClock(datetime):
        instant = datetime(2026, 12, 29, 16, 0, 0, tzinfo=orders.ZONE)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(orders, "datetime", StoreClock)
    config = tmp_path / "config.json"
    config.write_text('{"shopIdenty":"42","appKey":"test","token":"private"}')
    config.chmod(0o600)
    source = agent.Keruyun(config)
    records = {"10": SKU, "2": SKU}
    opened = {}
    dates = []
    pages = []

    def opened_at(n):
        return opened.get(n, "2026-12-29 15:00:00")

    def post(http, route, body):
        if route == "queryList":
            page = int(body["pageBean"]["pageNum"])
            assert body["startDate"] <= body["endDate"]
            assert body["startDate"][:10] == body["endDate"][:10]
            current = [
                n
                for n in records
                if body["startDate"] <= opened_at(n) <= body["endDate"]
                or opened_at(n) == "unknown"
            ]
            pages.append(page)
            dates.append(body["startDate"])
            return {
                "totalCount": str(len(current)),
                "list": [
                    {
                        "shopId": 42,
                        "orderId": n,
                        "openTime": opened_at(n),
                        "orderStatus": "SETTLED",
                    }
                    for n in current[(page - 1) * 10 : page * 10]
                ],
            }
        assert route == "detail/query"
        n = body["orderId"]
        sku = records[n]
        item = {"itemSkuId": sku, "quantity": "1.0", "saleStatusTypeCode": "NORMAL"}
        return {
            "orderBaseVO": {
                "orderId": n,
                "shopId": "42",
                "orderStatus": "SUCCESS",
                "orderSource": "ISV_OWN",
                "orderType": "ORDERING_FOOD",
                "logisticStatus": "RECEIPTED",
                "openTime": opened_at(n),
            },
            "orderItemVoList": [item] * (2 if sku == "mixed" else 1),
            "orderRefundVoList": [{"refundAmt": 10}] if sku == "refund" else [],
            "openPaymentDetailVoList": [
                {"payDetailStatus": "PAY_SUCCESS", "payAmt": "100"}
            ],
        }

    monkeypatch.setattr(source, "_post", post)

    def queue(
        mode="mock",
        tasklist=agent.DEMO / "tasklist.json",
        mapping=agent.HERE / "sku_map.json",
        **options,
    ):
        return agent.OrderQueue(
            source, tmp_path / "db", mode, tasklist, mapping, **options
        )

    return Namespace(
        agent=agent,
        source=source,
        records=records,
        pages=pages,
        queue=queue,
        opened=opened,
        clock=StoreClock,
        dates=dates,
    )


def test_full_day_sorted_and_deduplicated_after_restart(shop):
    shop.records.update({str(i): SKU for i in range(11, 23)})
    shop.records.update({"1": "other", "3": "refund", "4": "mixed"})
    queue = shop.queue()
    rows = queue.today()
    assert shop.pages == [1, 2]
    assert shop.dates == ["2026-12-29 00:00:00"] * 2
    assert [r.order_id for r in rows[:5]] == ["1", "2", "3", "4", "10"]
    assert [r.status for r in rows[:5]] == [
        "unmapped",
        "pending",
        "blocked",
        "blocked",
        "pending",
    ]
    assert rows[2].reason and rows[3].reason
    assert rows[3].public()["itemSkuIds"] == ["mixed", "mixed"]
    order = queue.claim()
    assert order.order_id == "2"
    assert len(queue.task(order).subtasks) == 8
    with pytest.raises(ValueError, match="未结束"):
        shop.queue().claim()
    queue.finish(order, success=True)
    second = shop.queue().claim()
    assert second.order_id == "10"
    queue.finish(second, success=False)
    assert shop.queue().claim().order_id == "11"
    assert shop.pages == [1, 2] * 5
    assert shop.queue("observe").claim().order_id == "2"
    assert shop.queue("live").claim().order_id == "2"


def test_earliest_eligible_order_across_pages_and_restart(shop, monkeypatch):
    import orders

    class StoreClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 29, 13, 0, 0, tzinfo=tz)

    monkeypatch.setattr(orders, "datetime", StoreClock)
    shop.records.update({str(i): SKU for i in range(11, 21)})
    shop.records["1"] = "refund"
    shop.opened.update(dict.fromkeys(shop.records, "2026-12-29 10:00:00"))
    shop.opened["1"] = "2026-12-29 08:00:00"
    shop.opened["20"] = "2026-12-29 09:30:00"
    shop.opened["10"] = "2026-12-29 09:30:01"
    queue = shop.queue()
    snapshot = orders.summary(queue.today())
    assert shop.pages == [1, 2]
    assert [row["orderId"] for row in snapshot["orders"][:4]] == ["1", "20", "10", "2"]
    assert snapshot["next"]["openTime"] == "2026-12-29 09:30:00"
    assert snapshot["next"]["orderId"] == "20"
    with pytest.raises(ValueError, match="变化"):
        queue.claim(("2", SKU))
    first = queue.claim()
    assert first.order_id == "20"
    queue.finish(first, success=True)
    restored = shop.queue()
    assert restored.today()[1].public()["openTime"] == shop.opened["20"]
    assert restored.claim().order_id == "10"


def test_invalid_open_time_cannot_fall_back_to_order_id(shop):
    shop.opened["10"] = "unknown"
    with pytest.raises(ValueError, match="开单时间"):
        shop.queue().claim()


def test_incomplete_page_fails_before_claim(shop, monkeypatch):
    old = shop.source._post

    def partial(http, route, body):
        return {**old(http, route, body), "totalCount": 12}

    monkeypatch.setattr(shop.source, "_post", partial)
    with pytest.raises(ValueError, match="分页"):
        shop.queue().claim()
    monkeypatch.setattr(shop.source, "_post", old)
    assert shop.queue().claim().order_id == "2"


def test_new_template_and_post_analysis_refund(shop, tmp_path):
    task = json.loads((shop.agent.DEMO / "tasklist.json").read_text())[0]
    path = tmp_path / "recipes.json"
    path.write_text(
        json.dumps([task, {**task, "id": "new", "subtasks": task["subtasks"][:1]}])
    )
    mapping = tmp_path / "map.json"
    mapping.write_text(json.dumps({SKU: "latte", "second": "new"}))
    shop.records["2"] = "second"
    queue = shop.queue("live", path, mapping)
    with pytest.raises(ValueError, match="变化"):
        queue.claim(("2", SKU))
    order = queue.claim(("2", "second"))
    assert len(queue.task(order).subtasks) == 1
    shop.records["2"] = "refund"
    with pytest.raises(ValueError, match="复核"):
        queue.recheck(order.order_id, order.sku)


@pytest.mark.parametrize("automatic", [False, True])
def test_dashboard_run_to_receipts_then_planning_failure(
    shop, tmp_path, monkeypatch, automatic
):
    from bridge import Observation, WorkerEvent
    from qwen_review import Review

    a = shop.agent
    queue = shop.queue()
    default = queue.templates[SKU]
    state = a.OrderDashboard(
        queue,
        automatic,
        output_dir=tmp_path,
        task_plan=default.dashboard_plan(),
        dashboard_spec={
            "task": {
                "command": "/rpent-task",
                "fields": (),
                "display": "test",
                "output_slug": "{task_id}",
                "usage": "",
            },
            "runtime_components": (
                {"name": "vla", "label": "VLA", "scope": "unique"},
                {"name": "review", "label": "Qwen", "scope": "unique"},
            ),
            "primitives": (),
            "live": {"mode": "mock", "order_title": "test", "start_command": ""},
        },
    )
    state.shared_services_ready()
    bridge = a.Bridge(timeout=4, execute=True)
    server = a.LiveServer(bridge, state=state, language="zh-cn")
    args = Namespace(
        mock=True,
        base_url="local",
        review_timeout=1,
        stage_timeout=4,
        connect_timeout=2,
    )
    analysis = []

    async def plan(url, context, timeout):
        analysis.append(context)
        if len(analysis) > 1:
            raise ValueError("no plan")
        return "先研磨再压粉"

    async def review(*args):
        return Review(True, "工位正常")

    monkeypatch.setattr(a, "analyze_order", plan)
    monkeypatch.setattr(a, "review_inference", review)
    image = io.BytesIO()
    Image.new("RGB", (8, 8)).save(image, "PNG")
    frame = "data:image/png;base64," + base64.b64encode(image.getvalue()).decode()
    stopped = Event()
    commands = []

    def simulate():
        while not stopped.wait(0.025):
            bridge.observe(Observation(adapter_id="mock", ready=True, image=frame))
            status = bridge.poll("mock")
            command = status["command"]
            if not command:
                continue
            phases = []
            if status["phase"] == "offered":
                commands.append(command)
                phases = ["inferencing"]
            elif status["permit"]:
                phases = ["executing", "succeeded"]
            for phase in phases:
                bridge.event(
                    WorkerEvent(
                        adapter_id="mock",
                        event_id=uuid4().hex,
                        run_id=command["run_id"],
                        command_id=command["command_id"],
                        phase=phase,
                        detail="ok",
                    )
                )

    thread = Thread(target=simulate, daemon=True)
    thread.start()
    try:
        with TestClient(server._app) as client:
            assert "brand-mark" not in client.get("/").text
            assert client.get("/api/orders/today").json()["next"]["orderId"] == "2"
            if automatic:
                poller = Thread(target=state.poll, daemon=True)
                poller.start()
            for n, success in [("2", True), ("10", False)]:
                msg = {"text": f"/rpent-task {n} {SKU}"}
                if not automatic:
                    assert (
                        client.post("/api/session/messages", json=msg).status_code
                        == 202
                    )
                assert client.post("/api/session/messages", json=msg).status_code == 422
                run = state.wait_for_task(3)
                assert run.request["task_id"] == n
                error = a.run_selected(state, bridge, run, default, args)
                assert (error is None) == success
                state.complete_task(
                    state="succeeded" if success else "failed", error=error
                )
                report = client.get("/api/session/report").json()
                assert n in report["live"]["order_title"]
                if success:
                    assert report["overall_progress"]["completed"] == 8
                    assert report["planning"][1]["summary"] == "先研磨再压粉"
            assert client.get("/api/orders/today").json()["next"] is None
            if automatic:
                assert state.stopped.is_set()
                poller.join(1)
                assert not poller.is_alive()
    finally:
        state.stopped.set()
        stopped.set()
        thread.join(2)
    assert [r.status for r in shop.queue().today()] == ["done", "review"]
    assert [ctx["orderId"] for ctx in analysis] == ["2", "10"]
    assert len(analysis[0]["工序"]) == 8
    assert [c["order_id"] for c in commands] == ["2"] * 8


@pytest.mark.parametrize("amount", ["Infinity", "NaN", "-Infinity", "0", "-1"])
def test_nonpositive_or_nonfinite_payment_never_admitted(shop, monkeypatch, amount):
    post = shop.source._post

    def altered(http, route, body):
        data = post(http, route, body)
        if route == "detail/query":
            data["openPaymentDetailVoList"][0]["payAmt"] = amount
        return data

    monkeypatch.setattr(shop.source, "_post", altered)
    queue = shop.queue()
    assert queue.claim() is None
    assert queue.ledger.saved() == {}


def test_earlier_unknown_blocks_later_order_and_tail_does_not_block_first(
    shop, monkeypatch
):
    import orders

    queue = shop.queue()
    post = shop.source._post
    fail = "2"
    details = []

    def unavailable(http, route, body):
        if route == "detail/query":
            details.append(body["orderId"])
            if body["orderId"] == fail:
                raise orders.StoreUnavailable("interrupted")
        return post(http, route, body)

    monkeypatch.setattr(shop.source, "_post", unavailable)
    with pytest.raises(ValueError, match="interrupted"):
        queue.claim()
    with pytest.raises(ValueError, match="interrupted"):
        queue.snapshot(allow_partial=True)
    assert queue.ledger.saved() == {}
    fail = "10"
    with pytest.raises(ValueError, match="interrupted"):
        queue.today()
    preview = queue.snapshot(allow_partial=True)
    assert preview["partial"] and preview["next"]["orderId"] == "2"
    assert preview["orders"][1]["status"] == "unknown"
    details.clear()
    assert queue.claim().order_id == "2"
    assert details == ["2"]


def test_repeated_page_blocks_admission_and_recovery(shop, monkeypatch):
    shop.records.update({str(i): SKU for i in range(11, 20)})
    post = shop.source._post

    def duplicate(http, route, body):
        data = post(http, route, body)
        if route == "queryList" and body["pageBean"]["pageNum"] == "2":
            data["list"][0]["orderId"] = "10"
        return data

    monkeypatch.setattr(shop.source, "_post", duplicate)
    queue = shop.queue()
    with pytest.raises(ValueError, match="重复"):
        queue.claim()
    assert queue.ledger.saved() == {}
    monkeypatch.setattr(shop.source, "_post", post)
    assert queue.claim().order_id == "2"


def test_open_time_is_pinned_through_the_live_recheck(shop, monkeypatch):
    queue = shop.queue("live")
    order = queue.claim()
    post = shop.source._post

    def shifted(http, route, body):
        data = post(http, route, body)
        if route == "detail/query":
            data["orderBaseVO"]["openTime"] = order.open_time[:-2] + "01"
        return data

    monkeypatch.setattr(shop.source, "_post", shifted)
    with pytest.raises(ValueError, match="开单时间"):
        queue.recheck(order.order_id, order.sku, order.open_time)
    with pytest.raises(ValueError, match="开单时间"):
        queue.today()


def test_absent_running_claim_blocks_preview_and_new_admission(shop):
    queue = shop.queue()
    first = queue.claim()
    del shop.records[first.order_id]
    restored = shop.queue()
    preview = restored.snapshot()
    assert preview["active"] == "2"
    assert preview["next"] is None
    with pytest.raises(ValueError, match="未结束"):
        restored.claim()
    restored.finish(first, success=False)
    assert restored.snapshot()["next"]["orderId"] == "10"


@pytest.mark.parametrize(
    ("lock", "success"), [("IMMEDIATE", True), ("EXCLUSIVE", False)]
)
def test_late_receipt_recovery_is_idempotent(shop, monkeypatch, lock, success):
    import sqlite3
    from contextlib import closing

    import order_ledger

    monkeypatch.setattr(order_ledger, "LOCK_WAIT", 0.01)
    queue = shop.queue()
    first = queue.claim()
    with closing(sqlite3.connect(queue.ledger.path)) as db:
        db.execute("BEGIN " + lock)
        assert not queue.finish(first, success=success)
        db.rollback()
    status = "done" if success else "review"
    restored = shop.queue()
    assert restored.ledger.local(first.order_id) == {"active": None, "status": status}
    with pytest.raises(ValueError, match="匹配"):
        restored.finish(first, success=not success)
    assert restored.ledger.local(first.order_id)["status"] == status
    assert shop.queue().claim().order_id == "10"


@pytest.mark.parametrize(
    ("route", "result", "ok"),
    [
        ("queryList", {"success": True}, True),
        ("queryList", {"success": 0}, False),
        ("queryList", {"success": 1}, False),
        ("queryList", {}, False),
        ("detail/query", {"subCode": "0", "subMsg": ""}, True),
        ("detail/query", {"subCode": "invalid"}, False),
        ("detail/query", {"success": "false", "subCode": "0"}, False),
        ("detail/query", {"success": None}, False),
        ("detail/query", {}, False),
    ],
)
def test_real_list_and_detail_envelopes(shop, route, result, ok):
    import httpx
    import orders

    def reply(request):
        return httpx.Response(200, json={"code": 0, "result": {**result, "data": {}}})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        if ok:
            assert orders.Keruyun._post(shop.source, client, route, {}) == {}
        else:
            with pytest.raises(ValueError, match="拒绝查询"):
                orders.Keruyun._post(shop.source, client, route, {})


def test_retry_after_http_date_blocks_cross_route_requests(shop, monkeypatch):
    from email.utils import formatdate

    import httpx
    import orders

    calls = []
    clock = Namespace(monotonic=lambda: 10.0, time=lambda: 1000.0)
    monkeypatch.setattr(orders, "time", clock)

    def reply(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(
                429, headers={"Retry-After": formatdate(1030, usegmt=True)}
            )
        return httpx.Response(
            200, json={"code": 0, "result": {"success": True, "data": {}}}
        )

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        for route in ("queryList", "detail/query"):
            with pytest.raises(orders.RateLimited) as exc:
                orders.Keruyun._post(shop.source, client, route, {})
            assert exc.value.seconds == 30
        assert len(calls) == 1
        clock.monotonic = lambda: 40.0
        assert orders.Keruyun._post(shop.source, client, "queryList", {}) == {}
        assert len(calls) == 2


def test_configurable_window_and_persisted_backlog(shop):
    from datetime import timedelta

    import orders

    policy = orders.SyncPolicy(
        window_hours=0.5, interval_seconds=2, reconcile_minutes=10
    )
    q = shop.queue(policy=policy)
    q.sync()
    assert shop.dates[-1] == "2026-12-29 00:00:00"
    shop.clock.instant += timedelta(seconds=5)
    q.sync()
    assert shop.dates[-1] == "2026-12-29 15:30:05"
    calls = len(shop.dates)
    first = q.claim(synced=True)
    assert first.order_id == "2" and len(shop.dates) == calls
    q.finish(first, success=True)
    shop.clock.instant += timedelta(minutes=10)
    q.sync()
    assert shop.dates[-1] == "2026-12-29 00:00:00"
    assert shop.queue().claim().order_id == "10"


@pytest.mark.parametrize(
    "values",
    [
        {"window_hours": 0},
        {"interval_seconds": -1},
        {"interval_seconds": float("inf")},
        {"reconcile_minutes": float("nan")},
        {"window_hours": 10000},
    ],
)
def test_invalid_window_parameters(shop, values):
    import orders

    with pytest.raises(ValueError, match="窗口"):
        orders.SyncPolicy(**values)


def test_day_boundaries_and_failure_leave_pool_unchanged(shop, monkeypatch):
    from datetime import timedelta

    q = shop.queue()
    q.sync()
    checkpoint = q.ledger.checkpoint()
    shop.clock.instant += timedelta(hours=10)
    shop.records["3"] = SKU
    shop.records["4"] = SKU
    shop.opened["3"] = "2026-12-29 23:59:59"
    shop.opened["4"] = "2026-12-30 00:00:00"
    post = shop.source._post

    def broken(http, route, body):
        if route == "queryList" and body["startDate"].startswith("2026-12-30"):
            raise ValueError("disconnected")
        return post(http, route, body)

    monkeypatch.setattr(shop.source, "_post", broken)
    with pytest.raises(ValueError, match="disconnected"):
        q.sync()
    assert q.ledger.checkpoint() == checkpoint
    assert q.ledger.local("3")["status"] is None
    with pytest.raises(ValueError, match="同步"):
        q.claim(synced=True)
    assert not q.ledger.saved()
    monkeypatch.setattr(shop.source, "_post", post)
    restored = shop.queue()
    rows = restored.today()
    assert [r.order_id for r in rows] == ["2", "10", "3", "4"]
    restored.recheck("3", SKU, shop.opened["3"])
    with pytest.raises(ValueError, match="开单时间"):
        restored.recheck("3", SKU, shop.opened["4"])


def test_mock_observe_and_live_checkpoints_are_separate(shop):
    from datetime import timedelta

    mock = shop.queue("mock")
    mock.sync()
    saved = mock.ledger.checkpoint()
    shop.clock.instant += timedelta(minutes=15)
    observe = shop.queue("observe")
    observe.sync()
    live = shop.queue("live")
    assert live.ledger.checkpoint() is None
    assert mock.ledger.checkpoint() == saved
    assert observe.ledger.checkpoint() != saved
    assert not live.ledger.saved()


def test_two_sync_writers_cannot_replace_a_newer_listing(shop):
    from datetime import timedelta

    first = shop.queue()
    second = shop.queue()
    first.sync()
    old = first.ledger.checkpoint()
    shop.clock.instant += timedelta(minutes=2)
    shop.records["6"] = SKU
    second.sync()
    latest = second.ledger.checkpoint()
    assert latest != old
    with pytest.raises(ValueError, match="其他接单进程"):
        first.ledger.publish(
            [("2026-12-29 00:00:00", "2026-12-29 16:01:00")],
            "2026-12-29 16:01:00",
            [],
            old,
            full=False,
            covered_from="2026-12-29 00:00:00",
        )
    assert first.ledger.checkpoint() == latest
    assert first.ledger.local("6")["status"] == "unchecked"


def test_clock_rollback_and_id_reuse_stop_admission(shop):
    from datetime import timedelta

    q = shop.queue()
    q.sync()
    initial = q.ledger.checkpoint()
    shop.clock.instant -= timedelta(seconds=1)
    with pytest.raises(ValueError, match="校时"):
        q.claim()
    shop.clock.instant += timedelta(minutes=3)
    shop.opened["10"] = "2026-12-29 15:05:20"
    with pytest.raises(ValueError, match="开单时间"):
        q.claim()
    assert initial == q.ledger.checkpoint()
    assert not q.ledger.saved()
