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

"""Sweep volume, per-request latency and concurrent readers on loopback."""

import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from lab import TODAY, emit, laboratory, metrics


def sweep():
    """Measure full scans and probe the independent controller routes."""
    with laboratory() as lab:
        assert lab.client.get(TODAY).is_success
        for n, ms, reps in [
            (0, 0, 15),
            (1, 0, 15),
            (10, 0, 15),
            (11, 0, 10),
            (50, 0, 10),
            (100, 0, 10),
            (500, 0, 4),
            (1000, 0, 3),
            (2000, 0, 2),
            (10, 20, 6),
            (10, 100, 4),
            (10, 300, 2),
            (50, 50, 3),
            (100, 100, 2),
        ]:
            lab.store.reset(n, ms)
            times = []
            for _ in range(reps):
                code, elapsed, r = lab.timed()
                assert code == 200
                data = r.json()
                assert len(data["orders"]) == n
                assert (data["next"]["orderId"] if n else None) == (
                    str(n) if n else None
                )
                times.append(elapsed)
            emit(
                "volume",
                orders=n,
                delay_ms=ms,
                n=reps,
                upstream=dict(lab.store.calls),
                **metrics(times),
            )
        for concurrency, ms in [
            (1, 10),
            (4, 10),
            (8, 10),
            (16, 10),
            (32, 10),
            (40, 10),
            (64, 10),
            (64, 20),
        ]:
            lab.store.reset(10, ms)
            lab.bridge.open_run(1)
            with ThreadPoolExecutor(max_workers=concurrency + 4) as pool:
                start = time.monotonic()
                work = [pool.submit(lab.timed) for _ in range(concurrency)]
                assert lab.store.begin.wait(2)
                time.sleep(0.05)
                probes = {
                    route: pool.submit(lab.timed, route, body)
                    for route, body in [
                        ("/healthz", None),
                        ("/api/vla/v1/status", None),
                        ("/api/vla/v1/stop", {"generation": 1}),
                        ("/api/orders/status", None),
                    ]
                }
                results = [f.result() for f in work]
                duration = time.monotonic() - start
                info = {
                    route: {
                        "status": f.result()[0],
                        "ms": round(f.result()[1] * 1000, 2),
                    }
                    for route, f in probes.items()
                }
            lab.bridge.close()
            emit(
                "burst",
                concurrency=concurrency,
                orders=10,
                delay_ms=ms,
                probes=info,
                codes=dict(Counter(r[0] for r in results)),
                upstream=dict(lab.store.calls),
                throughput_rps=round(concurrency / duration, 2),
                **metrics([r[1] for r in results]),
            )
        lab.seed(5000)
        for n in [100, 1000, 5000, 5010]:
            lab.store.reset(n)
            times = []
            for _ in range(3):
                code, elapsed, r = lab.timed()
                assert code == 200 and len(r.json()["orders"]) == n
                assert bool(r.json()["next"]) == (n > 5000)
                times.append(elapsed)
            emit(
                "recorded",
                orders=n,
                completed=min(n, 5000),
                n=3,
                upstream=dict(lab.store.calls),
                **metrics(times),
            )


if __name__ == "__main__":
    sweep()
