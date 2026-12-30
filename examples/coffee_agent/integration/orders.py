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

"""Synchronize Keruyun orders and reserve one mapped task at a time."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

import httpx
from order_ledger import OrderLedger
from tasklist import ReplayTask, load_task

ZONE = ZoneInfo("Asia/Shanghai")
FMT = "%Y-%m-%d %H:%M:%S"
ENDPOINT = "https://openapi.keruyun.com/open/standard/order/"
PAID = {"PAID", "SETTLED", "SUCCESS"}
PAGE_SIZE = 10
DETAIL_WORKERS = 4
PARALLEL_THRESHOLD = 0.002
IO_TIMEOUT = 5
REQUEST_BUDGET = 10
SCAN_BUDGET = 30
HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = Path(
    os.environ.get("RPENT_KERUYUN_CONFIG")
    or HERE.parents[3] / "RPent/coffee-noetix-f1/咖啡厅数采页面/.runtime/keruyun.json"
)
DEFAULT_DB = Path.home() / ".local/state/rpent/coffee-orders.sqlite3"


@dataclass(frozen=True)
class SyncPolicy:
    """Configure the rolling query, background cadence and reconciliation."""

    window_hours: float = 2
    interval_seconds: float = 5
    reconcile_minutes: float = 30

    def __post_init__(self) -> None:
        for value, upper in (
            (self.window_hours, 24 * 31),
            (self.interval_seconds, 86400),
            (self.reconcile_minutes, 1440),
        ):
            if not math.isfinite(value) or not 0 < value <= upper:
                raise ValueError(
                    "订单窗口需在 0 到 744 小时内，同步和对账间隔需大于 0 且不超过一天"
                )


@dataclass(frozen=True)
class OrderHeader:
    """The listing supplies the store clock for both pending and recorded orders."""

    opened_at: datetime
    status: str


@dataclass(frozen=True)
class Order:
    """Queue data without customer or payment details."""

    order_id: str
    sku: str
    status: str
    template: str = ""
    items: tuple[str, ...] = ()
    reason: str = ""
    open_time: str = ""

    def public(self) -> dict:
        """Return queue fields without customer or payment details."""
        return {
            "orderId": self.order_id,
            "openTime": self.open_time,
            "itemSkuId": self.sku or None,
            "itemSkuIds": list(self.items or ((self.sku,) if self.sku else ())),
            "reason": self.reason,
            "status": self.status,
            "tasklistId": self.template,
        }


def _block_reason(data: dict) -> str:
    base = data["orderBaseVO"]
    items = data.get("orderItemVoList") or []
    payments = data.get("openPaymentDetailVoList") or []
    if len(items) != 1:
        return "仅支持单个商品行"
    if not payments or base.get("orderStatus") not in PAID:
        return "未确认支付"
    if base.get("logisticStatus") in {"WAIT_RECEIPT", "WAIT_RECEIVE"}:
        return "等待门店接单"
    if base.get("logisticStatus") not in (None, "", "RECEIPTED"):
        return "履约状态不允许制作"

    standard = (
        base.get("orderType") in {"FOR_HERE", "TAKE_OUT", "SELF_TAKE"}
        and base.get("orderSource")
        in {"POS", "WECHAT_MINI_PROGRAM", "ALIPAY_MINI_PROGRAM", "PAD"}
        and base.get("logisticStatus") in (None, "", "RECEIPTED")
    )
    store = (
        base.get("orderType") == "ORDERING_FOOD"
        and base.get("orderSource") == "ISV_OWN"
        and base.get("logisticStatus") == "RECEIPTED"
    )
    if not (standard or store):
        return "订单渠道、类型或接单状态不符"
    if (
        data.get("orderRefundVoList")
        or (data.get("takeoutOrderExtVO") or {}).get("refundType")
        or any(
            base.get(k)
            for k in (
                "refundAction",
                "relatedOrderId",
                "orderReasons",
                "bookOrderNo",
                "subject",
            )
        )
    ):
        return "退款、关联、预约或备注单需复核"
    item = items[0]
    if item.get("saleStatusTypeCode") != "NORMAL" or any(
        item.get(k)
        for k in (
            "children",
            "practiceVoList",
            "itemSubject",
            "orderReasons",
            "giftFlag",
            "tempFlag",
            "weighFlag",
            "itemRefundTime",
        )
    ):
        return "商品规格、定制或退菜需复核"
    try:
        if Decimal(str(base.get("refundAmt") or 0)) != 0:
            return "存在退款金额"
        if Decimal(str(item.get("quantity"))) != 1:
            return "仅支持一杯"
        for payment in payments:
            amount = Decimal(str(payment.get("payAmt")))
            if (
                payment.get("payDetailStatus") != "PAY_SUCCESS"
                or not amount.is_finite()
                or amount <= 0
            ):
                return "支付明细未核实"
    except InvalidOperation:
        return "数量或金额格式异常"
    return ""


class RateLimited(ValueError):
    """Communicate the upstream cooldown to every local caller."""

    def __init__(self, seconds: int) -> None:
        self.seconds = seconds
        super().__init__(f"客如云限流，请在 {seconds} 秒后重试")


class StoreUnavailable(ValueError):
    """The upstream failed to deliver an order response."""


def _retry_seconds(raw: str) -> int:
    if re.fullmatch(r"[0-9]{1,10}", raw):
        return int(raw)
    try:
        return max(0, math.ceil(parsedate_to_datetime(raw).timestamp() - time.time()))
    except (TypeError, ValueError, OverflowError, OSError):
        return 15


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise StoreUnavailable("客如云查询超时，请稍后刷新")


class Keruyun:
    """Query the signed read-only endpoints using the existing store config."""

    def __init__(self, config: Path) -> None:
        if config.stat().st_mode & 0o077:
            raise ValueError("请将 keruyun.json 权限设为 600")
        c = json.loads(config.read_text(encoding="utf-8"))
        if not isinstance(c, dict) or not all(
            isinstance(c.get(key), str) and c[key].strip()
            for key in ("appKey", "shopIdenty", "token")
        ):
            raise ValueError("缺少客如云门店授权")
        self.shop = c["shopIdenty"]
        self._key = c["appKey"]
        self._token = c["token"]
        self._limit_lock = Lock()
        self._resume_at = 0.0

    def _check_limit(self) -> None:
        with self._limit_lock:
            seconds = math.ceil(self._resume_at - time.monotonic())
        if seconds > 0:
            raise RateLimited(seconds)

    def _post(self, http: httpx.Client, route: str, body: dict) -> dict:
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        params = {
            "appKey": self._key,
            "shopIdenty": self.shop,
            "timestamp": str(int(time.time())),
            "version": "2.0",
        }
        prefix = "".join(key + params[key] for key in sorted(params))
        params["sign"] = hashlib.sha256(
            (prefix + "body" + raw + self._token).encode()
        ).hexdigest()
        self._check_limit()
        deadline = time.monotonic() + REQUEST_BUDGET
        try:
            with http.stream(
                "POST",
                ENDPOINT + route,
                params=params,
                content=raw.encode(),
                headers={"Content-Type": "application/json"},
            ) as response:
                if response.status_code == 429:
                    delay = _retry_seconds(
                        response.headers.get("Retry-After", "").strip()
                    )
                    with self._limit_lock:
                        self._resume_at = max(self._resume_at, time.monotonic() + delay)
                    raise RateLimited(delay)
                if response.status_code != 200:
                    error = (
                        StoreUnavailable if response.status_code >= 500 else ValueError
                    )
                    raise error(f"客如云 {route} HTTP {response.status_code}")
                content = bytearray()
                for chunk in response.iter_bytes():
                    _check_deadline(deadline)
                    content.extend(chunk)
                    if len(content) > 4 * 1024 * 1024:
                        raise ValueError("客如云响应超过 4 MiB")
        except httpx.HTTPError as exc:
            raise StoreUnavailable(
                f"客如云 {route} 连接失败 ({type(exc).__name__})"
            ) from None
        try:
            payload = json.loads(content)
        except (ValueError, RecursionError):
            raise ValueError("客如云响应格式异常") from None
        result = payload.get("result") if isinstance(payload, dict) else None
        if (
            not isinstance(result, dict)
            or type(payload.get("code")) is not int
            or payload["code"] != 0
            # Native detail responses omit success and carry subCode/subMsg.
            or result.get("success", route == "detail/query" and "subCode" in result)
            is not True
            or (
                route == "detail/query"
                and "subCode" in result
                and str(result["subCode"])
                not in {"0", "00000", "000000", "200", "SUCCESS"}
            )
            or not isinstance(result.get("data"), dict)
        ):
            raise ValueError(f"客如云 {route} 拒绝查询，请检查授权与 IP 白名单")
        return result["data"]

    def listing(
        self, http: httpx.Client, now: datetime, *, start: datetime | None = None
    ) -> dict[str, OrderHeader]:
        """Read an inclusive interval within one Shanghai calendar day."""
        if start is None:
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        deadline = time.monotonic() + SCAN_BUDGET
        rows = {}
        page = 1
        expected = None
        while True:
            data = self._post(
                http,
                "queryList",
                {
                    "dateType": "OPEN_TIME",
                    "startDate": start.strftime(FMT),
                    "endDate": now.strftime(FMT),
                    "pageBean": {"pageNum": str(page), "pageSize": str(PAGE_SIZE)},
                },
            )
            _check_deadline(deadline)
            raw_count = data["totalCount"]
            if not re.fullmatch(r"[0-9]{1,10}", str(raw_count)):
                raise ValueError("订单分页总数无效")
            total = int(raw_count)
            batch = data.get("list")
            if batch is None and total == 0:
                batch = []
            if not isinstance(batch, list):
                raise ValueError("订单列表格式异常")
            if expected is None:
                expected = total
            if total != expected or len(batch) != min(
                PAGE_SIZE, total - (page - 1) * PAGE_SIZE
            ):
                raise ValueError("订单分页不完整，请刷新后重试")
            for row in batch:
                number = str(row.get("orderId") or "")
                try:
                    opened = datetime.strptime(row["openTime"], FMT).replace(
                        tzinfo=ZONE
                    )
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError(
                        "客如云开单时间缺失或无效，无法确定制作顺序"
                    ) from exc
                if (
                    str(row.get("shopId")) != self.shop
                    or type(row.get("orderId")) not in (str, int)
                    or not isinstance(row.get("orderStatus"), str)
                    or not row["orderStatus"].strip()
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", number)
                    or not start <= opened <= now
                ):
                    raise ValueError("订单门店、日期或编号异常")
                header = OrderHeader(opened, row["orderStatus"])
                if number in rows:
                    raise ValueError("订单分页含重复编号，请刷新后重试")
                rows[number] = header
            if page * PAGE_SIZE >= total:
                if len(rows) != total:
                    raise ValueError("订单唯一数量与分页总数不符")
                return rows
            page += 1

    def detail(
        self, http: httpx.Client, number: str, now: datetime, *, open_time: str = ""
    ) -> tuple[tuple[str, ...], str]:
        """Verify identity, day, payment and one standard item."""
        data = self._post(http, "detail/query", {"orderId": number})
        base = data["orderBaseVO"]
        opened = datetime.strptime(base["openTime"], FMT).replace(tzinfo=ZONE)
        if (
            str(base.get("shopId")) != self.shop
            or str(base.get("orderId")) != number
            or (
                base["openTime"] != open_time
                if open_time
                else opened.date() != now.date()
            )
            or opened > now
        ):
            raise ValueError("订单详情与门店、订单号或开单时间不符")
        items = data.get("orderItemVoList") or []
        skus = tuple(str(item.get("itemSkuId") or "") for item in items)
        return skus, _block_reason(data)


def _sort_key(entry: tuple[str, OrderHeader]) -> tuple:
    number, header = entry
    # The API exposes seconds. Only break ties with a stable order ID.
    tie = (0, int(number), number) if number.isdecimal() else (1, number)
    return header.opened_at, tie


class OrderQueue:
    """Serialize selection and persist claims across restarts and processes."""

    def __init__(
        self,
        source: Keruyun,
        database: Path,
        mode: str,
        tasklist: Path,
        mapping: Path,
        *,
        policy: SyncPolicy = SyncPolicy(),
    ) -> None:
        self.policy = policy
        self.sync_lock = Lock()
        self._started = False
        self._ready = False
        self._synced_at = 0.0
        self._parallel = True
        self.source = source
        self.mode = mode
        sku_map = json.loads(mapping.read_text(encoding="utf-8"))
        if (
            not isinstance(sku_map, dict)
            or not sku_map
            or not all(
                sku.strip()
                and sku not in {"0", "UNSET"}
                and isinstance(key, str)
                and key.strip()
                for sku, key in sku_map.items()
            )
        ):
            raise ValueError("SKU 映射应为非空的 {商品ID: tasklist ID}")
        self.templates = {sku: load_task(tasklist, key) for sku, key in sku_map.items()}
        if any(
            not step.instruction
            for task in self.templates.values()
            for step in task.subtasks
        ):
            raise ValueError("每个映射任务都需要 VLA 指令")
        self.ledger = OrderLedger(database, source.shop, mode)

    def _window(
        self, now: datetime, previous: tuple[str, str, int] | None
    ) -> tuple[datetime, bool]:
        midnight = now.replace(hour=0, minute=0, second=0)
        start = now - timedelta(
            seconds=max(1, math.ceil(self.policy.window_hours * 3600))
        )
        if not previous:
            return min(start, midnight), True
        last, reconciled = (
            datetime.strptime(raw, FMT).replace(tzinfo=ZONE) for raw in previous[:2]
        )
        if last > now:
            raise ValueError("本机时间早于上次同步，请校时后重试")
        # Always overlap the last committed second, including after an outage.
        start = min(start, last)
        full = not self._started or now - reconciled >= timedelta(
            minutes=self.policy.reconcile_minutes
        )
        if full:
            start = min(start, midnight, reconciled.replace(hour=0, minute=0, second=0))
        return start, full

    def sync(self) -> int:
        """Commit only complete listing windows. A failed sync disables cached claims."""
        with self.sync_lock:
            self._ready = False
            now = datetime.now(ZONE).replace(microsecond=0)
            previous = self.ledger.checkpoint()
            start, full = self._window(now, previous)
            intervals = []
            if full:
                # Late payments can arrive after the next business day starts.
                for day in self.ledger.waiting_days(
                    start.replace(hour=0, minute=0, second=0).strftime(FMT)
                ):
                    first = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=ZONE)
                    intervals.append(
                        (
                            first,
                            first.replace(hour=23, minute=59, second=59),
                        )
                    )
            cursor = start
            while cursor <= now:
                end = min(now, cursor.replace(hour=23, minute=59, second=59))
                intervals.append((cursor, end))
                cursor = end + timedelta(seconds=1)
            rows = []
            seen = set()
            pages = 0
            try:
                with httpx.Client(timeout=IO_TIMEOUT, trust_env=False) as http:
                    started = time.monotonic()
                    for cursor, end in intervals:
                        listing = self.source.listing(http, end, start=cursor)
                        pages += max(1, math.ceil(len(listing) / PAGE_SIZE))
                        for n, h in listing.items():
                            if n in seen:
                                raise ValueError("跨日期订单编号重复，暂停同步")
                            seen.add(n)
                            state = (
                                "unchecked" if h.status in PAID else "waiting_payment"
                            )
                            if h.status in {
                                "CANCELLED",
                                "CANCELED",
                                "CLOSED",
                                "REFUNDED",
                            }:
                                state = "cancelled"
                            rows.append((n, h.opened_at.strftime(FMT), h.status, state))
            except (TypeError, KeyError, AttributeError, IndexError) as exc:
                raise ValueError("客如云订单格式异常") from exc
            self._parallel = (time.monotonic() - started) / pages >= PARALLEL_THRESHOLD
            if datetime.now(ZONE).date() != now.date():
                raise ValueError("已跨日，请重新查询")
            rev = self.ledger.publish(
                [(lo.strftime(FMT), hi.strftime(FMT)) for lo, hi in intervals],
                now.strftime(FMT),
                rows,
                previous,
                full=full,
                covered_from=start.strftime(FMT),
            )
            self._synced_at = time.monotonic()
            self._started = self._ready = True
            return rev

    def _inspect(
        self, http: httpx.Client, now: datetime, number: str, header: OrderHeader
    ) -> Order:
        open_time = header.opened_at.strftime(FMT)
        items, reason = self.source.detail(http, number, now, open_time=open_time)
        sku = items[0] if len(items) == 1 else ""
        task = self.templates.get(sku)
        if header.status not in PAID:
            reason = "订单列表未确认支付"
        if reason in {"等待门店接单", "未确认支付", "支付明细未核实"}:
            status = "waiting_confirmation"
        elif reason:
            status = "blocked"
        elif not task:
            status = "unmapped"
            reason = "商品未配置工序"
        else:
            status = "pending"
        return Order(
            number, sku, status, task.id if task else "", items, reason, open_time
        )

    @staticmethod
    def _preview(
        entries: list[tuple[str, OrderHeader]],
        read: Callable[[tuple[str, OrderHeader]], Order],
        saved: dict[str, tuple[str, str, str]],
        parallel: bool,
        allow_partial: bool,
    ) -> list[Order]:
        # Keep only one batch outstanding and consume results in opening order.
        orders = []
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
            for offset in range(0, len(entries), DETAIL_WORKERS):
                batch = entries[offset : offset + DETAIL_WORKERS]
                serial = (
                    not parallel or len(batch) == 1 or all(n in saved for n, _ in batch)
                )
                rows = map(read, batch) if serial else pool.map(read, batch)
                try:
                    orders.extend(rows)
                except StoreUnavailable:
                    if not allow_partial or not any(
                        o.status == "pending" for o in orders
                    ):
                        raise
                    orders.extend(
                        Order(
                            n,
                            "",
                            "unknown",
                            reason="详情暂不可用",
                            open_time=h.opened_at.strftime(FMT),
                        )
                        for n, h in entries[len(orders) :]
                    )
                    break
                # A fast list can still have slow details. Use the average to ignore jitter.
                if (time.monotonic() - started) / len(orders) >= PARALLEL_THRESHOLD:
                    parallel = True
        return orders

    def _scan(
        self, *, first_only: bool, allow_partial: bool = False, synced: bool = False
    ) -> tuple[list[Order], int]:
        if not synced or (
            self._ready
            and time.monotonic() - self._synced_at >= self.policy.interval_seconds
        ):
            self.sync()
        with self.sync_lock:
            if not self._ready:
                raise ValueError("订单同步尚未成功，暂停派单")
            now = datetime.now(ZONE)
            midnight = now.replace(hour=0, minute=0, second=0).strftime(FMT)
            revision, records = self.ledger.pool(midnight)
        saved = self.ledger.saved()
        if first_only and any(row[1] == "running" for row in saved.values()):
            raise ValueError("存在未结束的制作，请核实现场状态")
        listing = {
            n: OrderHeader(datetime.strptime(opened, FMT).replace(tzinfo=ZONE), status)
            for n, opened, status, state in records
            if not first_only
            or (
                n not in saved
                and status in PAID
                and (not synced or state not in {"blocked", "unmapped"})
            )
        }
        entries = sorted(listing.items(), key=_sort_key)
        deadline = time.monotonic() + SCAN_BUDGET
        with httpx.Client(timeout=IO_TIMEOUT, trust_env=False) as http:

            def read(entry: tuple[str, OrderHeader]) -> Order:
                number, header = entry
                _check_deadline(deadline)
                if number in saved:
                    return Order(
                        number, *saved[number], open_time=header.opened_at.strftime(FMT)
                    )
                return self._inspect(http, now, number, header)

            orders = []
            try:
                if first_only:
                    for entry in entries:
                        order = read(entry)
                        orders.append(order)
                        if order.status == "pending":
                            break
                        # Give a long run of excluded SKUs a bounded amount of work per poll.
                        if (
                            synced
                            and order.status in {"blocked", "unmapped"}
                            and time.monotonic() - self._synced_at
                            >= self.policy.interval_seconds
                        ):
                            break
                else:
                    orders = self._preview(
                        entries, read, saved, self._parallel, allow_partial
                    )
                _check_deadline(deadline)
                if now.date() != datetime.now(ZONE).date():
                    raise ValueError("已跨日，请重新查询")
            except (TypeError, KeyError, AttributeError, IndexError) as exc:
                raise ValueError("客如云订单格式异常") from exc
        self.ledger.classify(
            revision,
            [
                (o.order_id, o.status, o.sku, o.reason)
                for o in orders
                if o.order_id not in saved
                and o.status != "unknown"
                and listing[o.order_id].status in PAID
            ],
        )
        return orders, revision

    def today(self) -> list[Order]:
        """Return the current day and unresolved backlog in chronological order."""
        return self._scan(first_only=False)[0]

    def snapshot(self, *, allow_partial: bool = False) -> dict:
        """Hide the next order if any station claim is still active."""
        rows, _ = self._scan(first_only=False, allow_partial=allow_partial)
        # A concurrent claim may have finished while details were in flight.
        saved = self.ledger.saved()
        active = next((n for n, row in saved.items() if row[1] == "running"), None)
        for i, row in enumerate(rows):
            if row.order_id in saved:
                rows[i] = Order(
                    row.order_id, *saved[row.order_id], open_time=row.open_time
                )
        return {**summary(rows, active), **self.ledger.sync_status()}

    def claim(
        self, expected: tuple[str, str] | None = None, *, synced: bool = False
    ) -> Order | None:
        """Order by opening time and require fresh details on every claim."""
        rows, revision = self._scan(first_only=True, synced=synced)
        order = next((o for o in rows if o.status == "pending"), None)
        if expected and (not order or (order.order_id, order.sku) != expected):
            raise ValueError("待做订单已变化，请重新核对")
        if order and self.mode != "observe":
            with self.sync_lock:
                if not self._ready:
                    raise ValueError("同步异常，暂停派单")
                self.ledger.claim(order.order_id, order.sku, order.template, revision)
        return order

    def recheck(self, number: str, sku: str, open_time: str = "") -> None:
        """Catch a cancellation or product change during planning before motion."""
        now = datetime.now(ZONE)
        try:
            with httpx.Client(timeout=IO_TIMEOUT, trust_env=False) as http:
                skus, reason = self.source.detail(
                    http, number, now, open_time=open_time
                )
        except (TypeError, KeyError, AttributeError, IndexError) as exc:
            raise ValueError("客如云订单格式异常") from exc
        if now.date() != datetime.now(ZONE).date():
            raise ValueError("已跨日，请重新查询")
        if reason or skus != (sku,):
            raise ValueError("分析期间订单状态或商品已变更，请复核")

    def task(self, order: Order) -> ReplayTask:
        """Bind the store identifier while retaining the approved recipe."""
        task = self.templates[order.sku]
        return task.model_copy(
            update={
                "id": order.order_id,
                "order": f"{task.order} · 订单 {order.order_id}",
            }
        )

    def finish(self, order: Order, *, success: bool) -> bool:
        """Return False if the durable receipt still awaits ledger reconciliation."""
        if self.mode == "observe":
            return True
        return self.ledger.finish(order.order_id, order.sku, order.template, success)


def summary(orders: list[Order], active: str | None = None) -> dict:
    """Expose the sorted queue without offering work behind an active claim."""
    active = active or next(
        (row.order_id for row in orders if row.status == "running"), None
    )
    partial = any(row.status == "unknown" for row in orders)
    candidate = next((row for row in orders if row.status == "pending"), None)
    return {
        "orders": [row.public() for row in orders],
        "next": candidate.public() if candidate and not active else None,
        "active": active,
        "partial": partial,
    }
