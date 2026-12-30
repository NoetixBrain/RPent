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

"""Two loopback servers, a temporary ledger and synthetic Keruyun responses."""

from __future__ import annotations

import hashlib
import json
import math
import socket
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import httpx
import orders
from live_agent import DEMO, HERE, Bridge, LiveServer, OrderDashboard

SKU = "2329388901088"
TODAY = "/api/orders/today"
SUBMIT = "/api/session/messages"
SHOP = "42"
KEY = "lab-only"
TOKEN = "synthetic"
T0 = datetime(2026, 1, 10, 0, 0, tzinfo=orders.ZONE)


class Clock(datetime):
    """Freeze the Shanghai business day, not timers or socket deadlines."""

    instant = T0 + timedelta(hours=17)

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz)


def emit(name: str, **fields) -> None:
    """Stream evidence as JSON Lines, one row per experiment."""
    sys.stdout.write(json.dumps({"name": name, **fields}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def metrics(times: list[float]) -> dict:
    """Return nearest-rank percentiles in milliseconds."""
    values = sorted(times)
    return {
        f"p{p}_ms": round(1000 * values[math.ceil(len(values) * p / 100) - 1], 2)
        for p in (50, 95, 99, 100)
    }


def item(sku=SKU) -> dict:
    """Return a normal single item."""
    return {"itemSkuId": sku, "quantity": "1.0", "saleStatusTypeCode": "NORMAL"}


class Store:
    """Synthetic fixture. Lower order numbers are newer."""

    def __init__(self):
        self.lock = Lock()
        self.retry_after = 30
        self.windows = []
        self.custom = None
        self.begin = Event()
        self.reset(1)

    def reset(self, n: int, delay_ms=0, fault=None):
        self.count = n
        self.delay_ms = delay_ms
        self.fault = fault
        self.calls = Counter()
        self.begin.clear()

    def row(self, number: int) -> dict:
        if self.custom is not None:
            return dict(self.custom[str(number)])
        opened = (T0 + timedelta(seconds=60000 - number)).strftime(orders.FMT)
        return {
            "shopId": 42,
            "orderId": str(number),
            "openTime": opened,
            "orderStatus": "SETTLED",
        }

    def reply(self, route: str, body: dict):
        with self.lock:
            self.calls[route] += 1
            count = self.calls[route]
            self.begin.set()
        if self.delay_ms:
            time.sleep(self.delay_ms / 1000)
        if route == "queryList":
            page = body["pageBean"]
            assert page["pageSize"] == "10" and body["dateType"] == "OPEN_TIME"
            low, high = body["startDate"], body["endDate"]
            assert low <= high and low[:10] == high[:10]
            start = (int(page["pageNum"]) - 1) * 10
            if not start:
                self.windows.append((low, high))
            if self.custom is not None:
                visible = [
                    dict(r)
                    for r in self.custom.values()
                    if low <= r["openTime"] <= high
                ]
                data = {"totalCount": len(visible), "list": visible[start : start + 10]}
            else:
                # Synthetic dates descend by one second as the number increases.
                epoch = T0.replace(tzinfo=None) + timedelta(seconds=60000)
                first = max(
                    1,
                    int((epoch - datetime.strptime(high, orders.FMT)).total_seconds()),
                )
                last = min(
                    self.count,
                    int((epoch - datetime.strptime(low, orders.FMT)).total_seconds()),
                )
                data = {
                    "totalCount": max(0, last - first + 1),
                    "list": [
                        self.row(i)
                        for i in range(first + start, min(first + start + 10, last + 1))
                    ],
                }
        else:
            assert route == "detail/query"
            row = self.row(int(body["orderId"]))
            data = {
                "orderBaseVO": {
                    **row,
                    "orderType": "ORDERING_FOOD",
                    "orderSource": "ISV_OWN",
                    "logisticStatus": "RECEIPTED",
                    "orderStatus": "SUCCESS",
                },
                "orderItemVoList": [item()],
                "openPaymentDetailVoList": [
                    {"payDetailStatus": "PAY_SUCCESS", "payAmt": "1600"}
                ],
            }
        payload = {"code": 0, "result": {"success": True, "data": data}}
        if self.fault:
            changed = self.fault(route, count, payload)
            if changed is not None:
                return changed
        return 200, payload


class Handler(BaseHTTPRequestHandler):
    """Read the wire payload, including the production client's signature."""

    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def do_POST(self):
        url = urlsplit(self.path)
        raw = self.rfile.read(int(self.headers["content-length"]))
        params = dict(parse_qsl(url.query))
        signature = params.pop("sign")
        prefix = "".join(k + params[k] for k in sorted(params)).encode()
        assert (
            signature
            == hashlib.sha256(prefix + b"body" + raw + TOKEN.encode()).hexdigest()
        )
        assert params["shopIdenty"] == SHOP and params["appKey"] == KEY
        code, data = self.server.store.reply(url.path.lstrip("/"), json.loads(raw))
        if code == "drop":
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        raw = (
            data
            if isinstance(data, bytes)
            else json.dumps(data, separators=(",", ":")).encode()
        )
        try:
            self.send_response(code if isinstance(code, int) else 200)
            self.send_header("Content-Type", "application/json")
            if isinstance(code, int) and code != 200:
                # The client may reject a fault from headers alone.
                self.send_header("Connection", "close")
            if code == 429:
                self.send_header("Retry-After", str(self.server.store.retry_after))
            self.send_header(
                "Content-Length", str(len(raw) + (8 if code == "short" else 0))
            )
            self.end_headers()
            if code == "trickle":
                self.wfile.write(raw[:1])
                time.sleep(5.3)
                self.wfile.write(raw[1:2])
                time.sleep(5.3)
                raw = raw[2:]
            self.wfile.write(raw)
            if code == "short":
                self.close_connection = True
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True


class LocalStore(ThreadingHTTPServer):
    """Accept a bounded burst of independent dispatchers."""

    request_queue_size = 96


class Lab:
    """Run the unmodified dashboard HTTP routes with no controller worker."""

    def queue(self, **options):
        return orders.OrderQueue(
            orders.Keruyun(self.cfg),
            self.db,
            "mock",
            DEMO / "tasklist.json",
            HERE / "sku_map.json",
            **options,
        )

    def ledger(self):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(
                "SELECT number,status FROM orders ORDER BY rowid"
            ).fetchall()

    def seed(self, count):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executemany(
                "INSERT INTO orders(shop,mode,number,sku,template,status) VALUES(?,?,?,?,?,?)",
                (
                    (SHOP, "mock", str(i), SKU, "latte", "done")
                    for i in range(1, count + 1)
                ),
            )

    def timed(self, route=TODAY, body=None, timeout=60):
        start = time.monotonic()
        try:
            response = self.client.request(
                "GET" if body is None else "POST", route, json=body, timeout=timeout
            )
            return response.status_code, time.monotonic() - start, response
        except httpx.HTTPError as e:
            return type(e).__name__, time.monotonic() - start, None


@contextmanager
def laboratory(automatic=False, *, simulated_worker=False):
    """Use only random loopback ports and a fresh directory for every run."""
    lab = Lab()
    Clock.instant = T0 + timedelta(hours=17)
    with (
        TemporaryDirectory(prefix="rpent-load-") as folder,
        LocalStore(("127.0.0.1", 0), Handler) as mock,
    ):
        lab.store = mock.store = Store()
        lab.root = Path(folder)
        lab.cfg = lab.root / "shop.json"
        lab.cfg.write_text(
            json.dumps({"appKey": KEY, "shopIdenty": SHOP, "token": TOKEN})
        )
        lab.cfg.chmod(0o600)
        lab.db = lab.root / "lab.sqlite"
        endpoint = f"http://127.0.0.1:{mock.server_port}/"
        worker = Thread(target=mock.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        with (
            patch.object(orders, "ENDPOINT", endpoint),
            patch.object(orders, "datetime", Clock),
        ):
            lab.q = lab.queue()
            lab.state = OrderDashboard(
                lab.q,
                automatic,
                output_dir=lab.root,
                task_plan=lab.q.templates[SKU].dashboard_plan(),
                dashboard_spec={
                    "task": {
                        "command": "/rpent-task",
                        "fields": (),
                        "display": "lab",
                        "usage": "",
                        "output_slug": "{task_id}",
                    },
                    "runtime_components": (),
                    "primitives": (),
                    "live": {"mode": "mock", "order_title": "lab", "start_command": ""},
                },
            )
            lab.state.shared_services_ready()
            lab.bridge = Bridge(timeout=5, execute=simulated_worker)
            server = LiveServer(lab.bridge, state=lab.state, host="127.0.0.1", port=0)
            url = server.start()
            try:
                with httpx.Client(
                    base_url=url,
                    trust_env=False,
                    timeout=60,
                    limits=httpx.Limits(
                        max_connections=110, max_keepalive_connections=80
                    ),
                ) as client:
                    lab.client = client
                    assert client.get("/healthz").is_success
                    yield lab
            finally:
                lab.state.stopped.set()
                server._server.should_exit = True
                mock.shutdown()
                worker.join(2)
