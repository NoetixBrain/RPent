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

"""Keep one active order per station and recover acknowledged completions."""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterator

LOCK_WAIT = 0.4


@contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path, timeout=LOCK_WAIT)) as db, db:
        yield db


def _busy(exc: sqlite3.OperationalError) -> bool:
    return getattr(exc, "sqlite_errorcode", 0) & 255 in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    )


class OrderLedger:
    """Persist claims and independently journal terminal controller receipts."""

    def __init__(self, database: Path, shop: str, mode: str) -> None:
        self.path = database
        self.key = (shop, "mock" if mode == "mock" else "live")
        self.pool_key = (shop, mode)
        self.read_only = mode == "observe"
        self.receipts = database.with_name(database.name + ".receipts")
        database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _connect(database) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS orders (
                    shop TEXT, mode TEXT, number TEXT, sku TEXT, template TEXT,
                    status TEXT CHECK(status IN ('running','done','review')),
                    updated TEXT DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(shop,mode,number));
                CREATE UNIQUE INDEX IF NOT EXISTS active_order ON orders(shop,mode) WHERE status='running';
                CREATE TABLE IF NOT EXISTS order_pool (
                    shop TEXT, mode TEXT, number TEXT, opened TEXT NOT NULL,
                    upstream TEXT NOT NULL, state TEXT NOT NULL,
                    sku TEXT DEFAULT '', reason TEXT DEFAULT '',
                    PRIMARY KEY(shop,mode,number));
                CREATE INDEX IF NOT EXISTS pool_time ON order_pool(shop,mode,opened);
                CREATE TABLE IF NOT EXISTS order_sync (
                    shop TEXT, mode TEXT, cutoff TEXT NOT NULL, reconciled TEXT NOT NULL,
                    revision INTEGER NOT NULL, PRIMARY KEY(shop,mode));
            """)
        if not self.read_only:
            with _connect(self.receipts) as db:
                db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                    shop TEXT, mode TEXT, number TEXT, sku TEXT, template TEXT,
                    result TEXT CHECK(result IN ('done','review')),
                    PRIMARY KEY(shop,mode,number))""")
            self.reconcile()

    def saved(self) -> dict[str, tuple[str, str, str]]:
        """Read the ledger after applying any deferred receipts."""
        if not self.read_only:
            self.reconcile()
        with _connect(self.path) as db:
            return {
                n: (s, status, t)
                for n, s, status, t in db.execute(
                    "SELECT number,sku,status,template FROM orders WHERE shop=? AND mode=?",
                    self.key,
                )
            }

    def checkpoint(self) -> tuple[str, str, int] | None:
        """Return the last committed cutoff, reconciliation time and revision."""
        with _connect(self.path) as db:
            return db.execute(
                "SELECT cutoff,reconciled,revision FROM order_sync WHERE shop=? AND mode=?",
                self.pool_key,
            ).fetchone()

    def waiting_days(self, before: str) -> list[str]:
        """Include historical days with outstanding payment or missing headers."""
        with _connect(self.path) as db:
            return [
                day
                for (day,) in db.execute(
                    """SELECT DISTINCT substr(p.opened,1,10) FROM order_pool p
                   LEFT JOIN orders o ON o.shop=p.shop AND o.mode=? AND o.number=p.number
                   WHERE p.shop=? AND p.mode=? AND p.opened<? AND o.number IS NULL
                    AND p.state IN ('waiting_payment','missing') ORDER BY 1""",
                    (self.key[1], *self.pool_key, before),
                )
            ]

    def publish(
        self,
        intervals: list[tuple[str, str]],
        cutoff: str,
        rows: list[tuple[str, str, str, str]],
        previous: tuple[str, str, int] | None,
        *,
        full: bool,
        covered_from: str,
    ) -> int:
        """Publish all pages and advance the cursor in the same transaction."""
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT cutoff,reconciled,revision FROM order_sync WHERE shop=? AND mode=?",
                self.pool_key,
            ).fetchone()
            if current != previous:
                raise ValueError("其他接单进程已更新订单池，请重新读取")
            old = {}
            for start, end in intervals:
                old.update(
                    {
                        n: (opened, status, state)
                        for n, opened, status, state in db.execute(
                            """SELECT number,opened,upstream,state FROM order_pool
                           WHERE shop=? AND mode=? AND opened BETWEEN ? AND ?""",
                            (*self.pool_key, start, end),
                        )
                    }
                )
            new_ids = {n for n, _, _, _ in rows}
            missing = [n for n in old.keys() - new_ids if old[n][2] != "missing"]
            changes = []
            for n, opened, status, state in rows:
                # Extra historical pages verify known orders only. They may also
                # contain unrelated sales made before this station was installed.
                if opened < covered_from and n not in old:
                    continue
                if n in old and old[n][0] != opened:
                    raise ValueError("同一订单的开单时间发生变化，请人工复核")
                if (
                    full
                    or n not in old
                    or old[n][1] != status
                    or old[n][2] == "missing"
                ):
                    changes.append((*self.pool_key, n, opened, status, state))
            # Stable listings must not invalidate another reader's in-flight claim.
            revision = (current[2] if current else 0) + int(
                bool(full or missing or changes)
            )
            db.executemany(
                """UPDATE order_pool SET state='missing',reason='门店列表不再包含此单'
                   WHERE shop=? AND mode=? AND number=?""",
                ((*self.pool_key, n) for n in missing),
            )
            changed = db.executemany(
                """INSERT INTO order_pool(shop,mode,number,opened,upstream,state) VALUES(?,?,?,?,?,?)
                   ON CONFLICT(shop,mode,number) DO UPDATE SET
                       upstream=excluded.upstream,state=excluded.state,sku='',reason=''
                   WHERE order_pool.opened=excluded.opened""",
                changes,
            )
            if changed.rowcount != len(changes):
                raise ValueError("订单号与本地开单时间冲突，暂停同步")
            db.execute(
                "INSERT OR REPLACE INTO order_sync VALUES(?,?,?,?,?)",
                (
                    *self.pool_key,
                    cutoff,
                    cutoff if full or not current else current[1],
                    revision,
                ),
            )
            return revision

    def pool(self, midnight: str) -> tuple[int, list[tuple[str, str, str, str]]]:
        """Return a consistent revision, current orders and unresolved backlog."""
        with _connect(self.path) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT revision FROM order_sync WHERE shop=? AND mode=?",
                self.pool_key,
            ).fetchone()
            if not row:
                raise ValueError("尚未完成订单同步")
            rows = db.execute(
                """SELECT p.number,p.opened,p.upstream,p.state FROM order_pool p
                   LEFT JOIN orders o ON o.shop=p.shop AND o.mode=? AND o.number=p.number
                   WHERE p.shop=? AND p.mode=? AND p.state<>'missing'
                     AND (p.opened>=? OR (o.status IS NULL AND p.state<>'cancelled'))""",
                (self.key[1], *self.pool_key, midnight),
            ).fetchall()
        return row[0], rows

    def classify(self, revision: int, checks: list[tuple[str, str, str, str]]) -> None:
        """Persist detail checks only while the listing still matches."""
        if not checks:
            return
        with _connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT revision FROM order_sync WHERE shop=? AND mode=?", self.pool_key
            ).fetchone() != (revision,):
                return
            db.executemany(
                """UPDATE order_pool SET state=?,sku=?,reason=? WHERE shop=? AND mode=? AND number=?""",
                (
                    (state, sku, reason, *self.pool_key, n)
                    for n, state, sku, reason in checks
                ),
            )

    def sync_status(self) -> dict:
        """Summarize unclaimed headers and the last successful sync."""
        with _connect(self.path) as db:
            counts = dict(
                db.execute(
                    """SELECT p.state,COUNT(*) FROM order_pool p
                   LEFT JOIN orders o ON o.shop=p.shop AND o.mode=? AND o.number=p.number
                   WHERE p.shop=? AND p.mode=? AND o.status IS NULL GROUP BY p.state""",
                    (self.key[1], *self.pool_key),
                )
            )
        checkpoint = self.checkpoint()
        return {
            "lastSync": checkpoint[0] if checkpoint else None,
            "lastReconciliation": checkpoint[1] if checkpoint else None,
            "pool": counts,
        }

    def local(self, number: str | None) -> dict:
        """Report active and requested order status without contacting the store."""
        with _connect(self.path) as db:
            rows = dict(
                db.execute(
                    """SELECT number,status FROM orders WHERE shop=? AND mode=?
                   AND (status='running' OR number=?)""",
                    (*self.key, number),
                )
            )
            info = db.execute(
                "SELECT state FROM order_pool WHERE shop=? AND mode=? AND number=?",
                (*self.pool_key, number),
            ).fetchone()
        active = next((n for n, status in rows.items() if status == "running"), None)
        return {
            "active": active,
            "status": rows.get(number) or (info[0] if info else None),
        }

    def claim(self, number: str, sku: str, template: str, revision: int) -> None:
        """Rely on both unique constraints even across competing processes."""
        try:
            with _connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute(
                    "SELECT revision FROM order_sync WHERE shop=? AND mode=?",
                    self.pool_key,
                ).fetchone() != (revision,):
                    raise ValueError("订单池已更新，请重新核对")
                db.execute(
                    "INSERT INTO orders(shop,mode,number,sku,template,status) VALUES(?,?,?,?,?,'running')",
                    (*self.key, number, sku, template),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("订单已领取或存在未结束的制作，请核实现场状态") from exc

    def finish(self, number: str, sku: str, template: str, success: bool) -> bool:
        """Commit the outcome before trying the main ledger. False means deferred."""
        key = (*self.key, number, sku, template)
        result = "done" if success else "review"
        with _connect(self.receipts) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                with _connect(self.path) as main:
                    row = main.execute(
                        """SELECT status FROM orders WHERE shop=? AND mode=? AND number=?
                           AND sku=? AND template=?""",
                        key,
                    ).fetchone()
                if row != ("running",):
                    raise ValueError("未找到匹配的制作中订单")
            except sqlite3.OperationalError as exc:
                # An exclusive lock also prevents reads. Validate on replay.
                if not _busy(exc):
                    raise
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?,?)", (*key, result))
        try:
            self.reconcile()
        except sqlite3.OperationalError as exc:
            if not _busy(exc):
                raise
            return False
        return True

    def reconcile(self) -> None:
        """Replay committed receipts idempotently while the station remains locked."""
        with _connect(self.receipts) as journal:
            pending = journal.execute(
                "SELECT number,sku,template,result FROM receipts WHERE shop=? AND mode=?",
                self.key,
            ).fetchall()
            for number, sku, template, result in pending:
                key = (*self.key, number, sku, template)
                with _connect(self.path) as db:
                    db.execute(
                        """UPDATE orders SET status=?,updated=CURRENT_TIMESTAMP
                           WHERE shop=? AND mode=? AND number=? AND sku=? AND template=?
                           AND status='running'""",
                        (result, *key),
                    )
                    row = db.execute(
                        """SELECT status FROM orders WHERE shop=? AND mode=? AND number=?
                           AND sku=? AND template=?""",
                        key,
                    ).fetchone()
                    if row != (result,):
                        raise ValueError("完成回执与本地账本不符，请人工复核")
                # A crash between these commits leaves a replayable receipt.
                journal.execute(
                    """DELETE FROM receipts WHERE shop=? AND mode=? AND number=?
                       AND sku=? AND template=? AND result=?""",
                    (*key, result),
                )
