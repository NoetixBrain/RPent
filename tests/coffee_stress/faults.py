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

"""Inject response, network, day-boundary and eligibility faults at the upstream."""

from __future__ import annotations

import random
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path

from lab import SKU, T0, Clock, emit, item, laboratory, metrics

# Expected behavior of the receiving boundary, independent of HTTP error wording.
REJECT = "reject"
SKIP = "skip"
ACCEPT = "accept"


def _status(response):
    if response is None:
        return "client_error"
    if response.status_code in (429, 502):
        return REJECT
    if response.status_code != 200:
        return f"http_{response.status_code}"
    return ACCEPT if response.json()["next"] else SKIP


def _cases():
    for code in [400, 401, 403, 408, 429, 500, 502, 503, 504, 302]:
        yield f"HTTP_{code}", REJECT, "list", lambda p, c=code: (c, {})
    for name, payload in [
        ("bad_json", b"{"),
        ("empty", b""),
        ("bad_encoding", b"\xff"),
        ("non_json", b"<html>maintenance</html>"),
        ("null", None),
        ("list_body", []),
        ("envelope_missing", {}),
        ("auth_expired", {"code": 1001}),
        ("business_error", {"code": 0, "result": {"success": False, "data": {}}}),
        ("missing_data", {"code": 0, "result": {"success": True}}),
    ]:
        yield name, REJECT, "list", lambda p, b=payload: (200, b)
    for scope in ("list", "detail"):
        for name, code in [("mid_body_eof", "short"), ("connection_closed", "drop")]:
            yield f"{name}_{scope}", REJECT, scope, lambda p, c=code: (c, p)
    for name, action in [
        ("missing_total", lambda d: d.pop("totalCount")),
        ("bad_total", lambda d: d.update(totalCount="invalid")),
        ("missing_rows", lambda d: d.update(list=[])),
        ("wrong_shop", lambda d: d["list"][0].update(shopId=99)),
        ("bad_id", lambda d: d["list"][0].update(orderId="")),
        ("bad_time", lambda d: d["list"][0].update(openTime="invalid")),
        ("future", lambda d: d["list"][0].update(openTime="2026-01-10 23:59:59")),
        ("previous_day", lambda d: d["list"][0].update(openTime="2026-01-09 23:59:59")),
        ("missing_status", lambda d: d["list"][0].pop("orderStatus")),
        ("row_null", lambda d: d.update(list=[None])),
    ]:
        yield name, REJECT, "data", action
    for name, action in [
        ("wrong_detail_order", lambda d: d["orderBaseVO"].update(orderId="9000")),
        ("wrong_detail_shop", lambda d: d["orderBaseVO"].update(shopId="9000")),
        ("missing_detail_base", lambda d: d.pop("orderBaseVO")),
        (
            "detail_time_mismatch",
            lambda d: d["orderBaseVO"].update(openTime="2026-01-10 08:00:00"),
        ),
        ("bad_item_type", lambda d: d.update(orderItemVoList=[None])),
        ("detail_explicit_http_429", lambda d: None),
    ]:
        if name == "detail_explicit_http_429":
            yield name, REJECT, "detail", lambda p: (429, {})
        else:
            yield name, REJECT, "detail_data", action
    for name, changes in [
        ("refund", {"orderRefundVoList": [{"refundAmt": "1"}]}),
        ("mixed", {"orderItemVoList": [item(), item("unknown")]}),
        ("missing_items", {"orderItemVoList": []}),
        ("missing_payments", {"openPaymentDetailVoList": []}),
        (
            "payment_pending",
            {
                "openPaymentDetailVoList": [
                    {"payDetailStatus": "PAYING", "payAmt": "1600"}
                ]
            },
        ),
        (
            "zero_amount",
            {
                "openPaymentDetailVoList": [
                    {"payDetailStatus": "PAY_SUCCESS", "payAmt": "0"}
                ]
            },
        ),
        (
            "nonfinite_amount",
            {
                "openPaymentDetailVoList": [
                    {"payDetailStatus": "PAY_SUCCESS", "payAmt": "Infinity"}
                ]
            },
        ),
        (
            "paid_and_reversed",
            {
                "openPaymentDetailVoList": [
                    {"payDetailStatus": "PAY_SUCCESS", "payAmt": "1600"},
                    {"payDetailStatus": "REFUND", "payAmt": "1600"},
                ]
            },
        ),
    ]:
        yield name, SKIP, "detail_data", lambda d, x=changes: d.update(x)
    for name, changes in [
        ("paid_pending_receipt", {"logisticStatus": "WAIT_RECEIPT"}),
        ("packed", {"logisticStatus": "PACKED"}),
        ("shipped", {"logisticStatus": "SHIPPED"}),
        ("cancelled", {"orderStatus": "CANCELLED"}),
        ("unpaid", {"orderStatus": "WAIT_PAY"}),
        ("note", {"subject": "custom"}),
        ("partial_refund", {"refundAmt": "50"}),
        ("unknown_channel", {"orderSource": "unknown"}),
    ]:
        yield name, SKIP, "base", lambda d, x=changes: d.update(x)
    for name, changes in [
        ("no_sku", {"itemSkuId": None}),
        ("unmapped", {"itemSkuId": "99"}),
        ("multi_cup", {"quantity": "2"}),
        ("negative", {"quantity": "-1"}),
        ("fraction", {"quantity": "0.5"}),
        ("nan", {"quantity": "NaN"}),
        ("custom", {"practiceVoList": [{"name": "x"}]}),
        ("item_refund", {"itemRefundTime": "12:00"}),
        ("gift", {"giftFlag": True}),
        ("sku_as_number", {"itemSkuId": int(SKU)}),
    ]:
        yield (
            name,
            ACCEPT if name == "sku_as_number" else SKIP,
            "item",
            lambda d, x=changes: d.update(x),
        )
    for name, action in [
        ("count_drift", lambda d: d.update(totalCount=12)),
        (
            "duplicate_page_entry",
            lambda d: d.update(
                list=[
                    {
                        "shopId": 42,
                        "orderId": "1",
                        "openTime": "2026-01-10 16:39:59",
                        "orderStatus": "SETTLED",
                    }
                ]
            ),
        ),
        ("duplicate_conflict", lambda d: d["list"][0].update(orderId="1")),
        ("lost_last_page", lambda d: d.update(list=[])),
    ]:
        yield name, REJECT, "page2", action
    yield (
        "cross_midnight",
        REJECT,
        "base",
        lambda d: setattr(Clock, "instant", T0 + timedelta(days=1)),
    )
    yield "stalled_read", REJECT, "list", lambda p: time.sleep(10.6)
    yield "slow_stream", REJECT, "list", lambda p: ("trickle", p)
    yield "delayed_success", ACCEPT, "detail", lambda p: time.sleep(1.5)
    yield "last_detail_down", REJECT, "tail", lambda p: (503, {})
    yield (
        "success_marker_false_as_int",
        REJECT,
        "list",
        lambda p: p["result"].update(success=0),
    )
    yield (
        "success_marker_false_as_string",
        REJECT,
        "detail",
        lambda p: p["result"].update(success="false"),
    )


def _inject(scope, action):
    def fault(route, count, payload):
        listing = route == "queryList"
        if listing != (scope in ("list", "data", "page2")):
            return None
        data = payload["result"]["data"]
        if scope == "tail" and count != 50 or scope == "page2" and count != 2:
            return None
        if scope in ("list", "detail", "tail"):
            return action(payload)
        if scope == "base":
            action(data["orderBaseVO"])
        elif scope == "item":
            action(data["orderItemVoList"][0])
        else:
            action(data)
        return None

    return fault


def scenarios():
    """Verify each isolated fault, then verify a clean read and an empty ledger."""
    with laboratory() as lab:
        lab.store.retry_after = 1
        for name, expected, scope, action in _cases():
            lab.store.reset(
                {"page2": 11, "tail": 50}.get(scope, 1), fault=_inject(scope, action)
            )
            status, seconds, res = lab.timed()
            observed = _status(res)
            calls = dict(lab.store.calls)
            if name in ("HTTP_429", "detail_explicit_http_429"):
                assert status == 429 and res.headers["Retry-After"] == "1"
                assert lab.timed()[0] == 429 and dict(lab.store.calls) == calls
                time.sleep(1.03)
            if name in ("slow_stream", "stalled_read"):
                assert status == 502 and seconds < 8
            Clock.instant = T0 + timedelta(hours=17)
            lab.store.reset(1)
            _, recovery, clean = lab.timed()
            restored = (
                _status(clean) == ACCEPT and clean.json()["next"]["orderId"] == "1"
            )
            emit(
                "fault",
                case=name,
                expected=expected,
                actual=observed,
                http=status,
                passed=expected == observed and restored and not lab.ledger(),
                recovery=restored,
                recovery_ms=round(recovery * 1000, 2),
                ms=round(seconds * 1000, 2),
                upstream=calls,
                returned=len(res.json()["orders"]) if status == 200 else None,
            )


def soak():
    """Mix bounded jitter, occasional disconnects and legitimate skips."""
    rng = random.Random(20261229)
    cases = {
        name: (expected, _inject(scope, action))
        for name, expected, scope, action in _cases()
        if name
        in (
            "HTTP_429",
            "HTTP_503",
            "mid_body_eof_detail",
            "connection_closed_list",
            "cancelled",
            "wrong_detail_order",
            "refund",
            "bad_json",
        )
    }
    counts = Counter()
    wrong = 0
    times = []
    with laboratory() as lab:
        lab.store.retry_after = 0

        def resources():
            return {
                "fds": len(list(Path("/proc/self/fd").iterdir())),
                "rss_kib": int(
                    Path("/proc/self/status").read_text().split("VmRSS:")[1].split()[0]
                ),
            }

        for i in range(500):
            case = rng.choice(list(cases)) if rng.random() < 0.27 else "clean"
            expected, action = cases.get(case, (ACCEPT, None))
            lab.store.reset(
                1, delay_ms=rng.choice([0, 1, 1, 2, 5, 10, 30]), fault=action
            )
            code, t, response = lab.timed()
            wrong += _status(response) != expected
            times.append(t)
            counts[code] += 1
            if i + 1 in (50, 250, 500):
                time.sleep(0.1)
                emit(
                    "soak",
                    n=i + 1,
                    codes=dict(counts),
                    unexpected=wrong,
                    saved=len(lab.ledger()),
                    **resources(),
                    **metrics(times),
                )


if __name__ == "__main__":
    scenarios()
    soak()
