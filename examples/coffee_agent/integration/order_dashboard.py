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

"""Order admission for the coffee dashboard."""

from __future__ import annotations

import asyncio
import sqlite3
from threading import Event, Lock
from time import monotonic

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from orders import Order, OrderQueue, RateLimited

from rpent.dashboard.state import DashboardState, TaskRequest
from rpent.utils.logging import get_logger

logger = get_logger("coffee_orders")
ORDERS_URL = "/api/orders/today"


def _http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, RateLimited):
        return HTTPException(429, str(exc), headers={"Retry-After": str(exc.seconds)})
    if isinstance(exc, sqlite3.Error):
        return HTTPException(
            503, "本地账本暂不可用，请先核对订单状态", headers={"Retry-After": "1"}
        )
    return HTTPException(502, str(exc))


class OrderDashboard(DashboardState):
    """Admit a verified order through the same channel as other live tasks."""

    def __init__(self, queue: OrderQueue, automatic: bool, **kwargs) -> None:
        super().__init__(**kwargs)
        self.queue = queue
        self.automatic = automatic
        self.admission = Lock()
        self.stopped = Event()
        self.poll_status = "等待首次查询"
        self.sync_error = ""
        self.dashboard_spec["live"].update(
            orders_url=ORDERS_URL,
            automatic=automatic,
            start_command="/rpent-task {orderId} {itemSkuId}",
        )
        self.dashboard_spec["task"].update(
            fields=({"name": "task_id"}, {"name": "sku"}),
            usage="/rpent-task <orderId> <itemSkuId>",
            display="订单 {task_id}",
        )

    def router(self) -> APIRouter:
        """Serve read-only snapshots without reserving any order."""
        router = APIRouter()

        inflight: asyncio.Task[tuple[JSONResponse, bool]] | None = None

        def load() -> tuple[JSONResponse, bool]:
            try:
                data = self.queue.snapshot(allow_partial=True)
                response = JSONResponse(data, headers={"Cache-Control": "no-store"})
                return response, data["partial"]
            except (ValueError, OSError, sqlite3.Error) as exc:
                error = _http_error(exc)
                return JSONResponse(
                    {"detail": error.detail},
                    status_code=error.status_code,
                    headers=error.headers,
                ), False

        @router.get(ORDERS_URL)
        async def today(allow_partial: bool = False) -> JSONResponse:
            # Coalesce only overlapping reads. Never queue readers on the control pool.
            nonlocal inflight
            if inflight is None or inflight.done():
                inflight = asyncio.create_task(asyncio.to_thread(load))
            response, partial = await asyncio.shield(inflight)
            if partial and not allow_partial:
                raise HTTPException(502, "订单详情不完整，请稍后重试")
            return response

        @router.get("/api/orders/status")
        async def status() -> dict:
            try:
                info = await asyncio.to_thread(self.queue.ledger.sync_status)
            except sqlite3.Error as exc:
                raise _http_error(exc) from exc
            return {
                **info,
                "message": self.poll_status,
                "checking": self.admission.locked(),
                "syncError": self.sync_error,
            }

        @router.get("/api/orders/local")
        async def local(order_id: str | None = None) -> dict:
            try:
                record = await asyncio.to_thread(self.queue.ledger.local, order_id)
            except sqlite3.Error as exc:
                raise _http_error(exc) from exc
            return {
                **record,
                "checking": self.admission.locked(),
                "message": self.poll_status,
            }

        return router

    def request_task(self, request: TaskRequest, **kwargs) -> None:
        """Manual admission pins both identifiers that the operator previewed."""
        if self.automatic:
            raise ValueError("自动接单已开启")
        try:
            self.dispatch((request["task_id"], request["sku"]))
        except (RateLimited, OSError, sqlite3.Error) as exc:
            raise _http_error(exc) from exc

    def dispatch(
        self, expected: tuple[str, str] | None = None, *, synced: bool = False
    ) -> bool:
        """Claim one eligible order when the controller is ready."""
        if not self.admission.acquire(blocking=False):
            raise ValueError("正在核对上一笔请求，请勿重复提交")
        try:
            if self.session_state != "ready" or self.stopped.is_set():
                raise ValueError("当前无法接单，请检查控制器或上一单状态")
            order = self.queue.claim(expected, synced=synced)
            if not order:
                self.poll_status = "暂无可制作订单"
                return False
            try:
                if self.stopped.is_set():
                    raise ValueError("已停止接单")
                task = self.queue.task(order)
                self.poll_status = (
                    f"正在处理订单 {order.order_id} · {order.open_time[11:]} 下单"
                )
                super().request_task(
                    {
                        "task_id": order.order_id,
                        "sku": order.sku,
                        "template": order.template,
                        "open_time": order.open_time,
                    },
                    live_plan=(task.dashboard_plan(), task.order),
                )
                return True
            except Exception:
                self.finish_order(order, success=False)
                raise
        finally:
            self.admission.release()

    def poll(self) -> None:
        """Refresh the inbox even during execution. Only dispatch to an idle station."""
        due = 0.0
        retry = 0
        pending = False
        while not self.stopped.is_set():
            try:
                if monotonic() >= due:
                    self.queue.sync()
                    self.sync_error = ""
                    pending = True
                    due = monotonic() + self.queue.policy.interval_seconds
                if self.automatic and pending and self.session_state == "ready":
                    pending = self.dispatch(synced=True)
                retry = 0
                delay = max(0.0, due - monotonic())
                if self.automatic and pending:
                    delay = min(delay, 0.25)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self.sync_error = str(exc)
                logger.warning("订单同步或接单暂停 · %s", self.sync_error)
                retry = min(300, max(15, retry * 2))
                delay = (
                    max(retry, exc.seconds) if isinstance(exc, RateLimited) else retry
                )
                due = 0
                pending = False
            self.stopped.wait(delay)

    def finish_order(self, order: Order, success: bool) -> None:
        """Retain an uncertain order for inspection and stop automatic intake."""
        if not success and self.automatic:
            self.stopped.set()
            self.poll_status = f"订单 {order.order_id} 需复核，已暂停接单"
        try:
            saved = self.queue.finish(order, success=success)
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.stopped.set()
            self.poll_status = (
                f"订单 {order.order_id} 回执写入失败，已停止接单，请人工复核"
            )
            logger.error("%s (%s)", self.poll_status, type(exc).__name__)
            raise
        if not saved:
            self.poll_status = f"订单 {order.order_id} 回执已保存，等待账本解锁"
            logger.warning("%s", self.poll_status)
        elif success:
            self.poll_status = f"订单 {order.order_id} 已结束"
