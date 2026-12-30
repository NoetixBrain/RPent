# Receive Keruyun orders

[中文](ORDERS.md) · [Architecture diagram in Chinese](architecture.svg) · [PNG](architecture.png)

Run the branch launcher from the repository root. Set `RPENT_COFFEE_BUNDLE` to the extracted deployment bundle for Python, Qwen and the mock camera frames. A local link at `.rpent/coffee-bundle` also works. Set `RPENT_KERUYUN_CONFIG` to the store's private `keruyun.json` file with mode `600` and keys `appKey`, `shopIdenty` and `token`. The default path under the parent of this checkout is `RPent/coffee-noetix-f1/咖啡厅数采页面/.runtime/keruyun.json`. Keep credentials outside the repository.

## Inspect the queue and test the controller

```bash
./examples/coffee_agent/start.sh orders
RPENT_DASHBOARD_PORT=44089 RPENT_QWEN_PORT=18120 ./examples/coffee_agent/start.sh mock --keruyun
```

The first command syncs the inbox and lists candidates without starting Qwen or claiming an order. Observation reads the live production ledger and keeps its own sync checkpoint. Add `--mock` for the simulation inbox. Open the [dashboard](http://127.0.0.1:44089/), refresh the queue and check the next order before starting it. Hover over the counts to see why orders were skipped. To run orders in sequence, append `--auto-orders` to the mock command. The service continues to sync while making a cup. A failed or stopped run pauses automatic intake.

| API | Behavior |
| --- | --- |
| `GET /api/orders/today` | Sync and return today's orders plus unfinished work from earlier days. Select the earliest eligible order by Keruyun opening time (`openTime`). Order IDs break ties within the same second, when the actual sequence is unknown. Missing or invalid timestamps stop dispatch for that scan. Returns `orders`, `active`, `partial` and `next`. An active claim or no eligible order leaves `next` null. |
| `POST /api/session/messages` | In manual mode, send JSON with `text` set to `/rpent-task <orderId> <itemSkuId>` from the latest `next`. The service refreshes the list and rejects stale selections. |
| `GET /api/orders/status` | Read the last successful sync (`lastSync`), last reconciliation (`lastReconciliation`), counts by state (`pool`) and any `syncError`. |
| `GET /api/orders/local?order_id=123` | Check the local `status` of order 123, the active order ID (`active`) and whether a claim is in progress (`checking`). |
| `GET /api/session/report` | Read the current plan, progress, reviews and outcome. |

The service looks up details for unclaimed orders to find the SKU. Multiple lines appear in `itemSkuIds`. Check `status` and `reason` for exclusions. Test with a paid, accepted, single standard coffee with no comments, customizations, refund, packing or shipment.

## Window and recovery

This example enables automatic intake with the mock controller. All three timing options use their defaults.

```bash
./examples/coffee_agent/start.sh mock --keruyun --auto-orders \
  --order-window-hours 2 --order-sync-seconds 5 --order-reconcile-minutes 30
```

| When | Coverage |
| --- | --- |
| First startup | Start at the earlier of Shanghai midnight and two hours ago. Starting at 00:15 includes orders from 22:15 the previous day. |
| Background sync | Wait five seconds between scans and fetch the last two hours of opening times, even during execution. Outstanding orders stay in SQLite when they leave the window. |
| Restart or network recovery | Cover at least the gap from the last committed sync. Restart also triggers reconciliation. Split the query at Shanghai midnight and include both endpoints. |
| Reconciliation every 30 minutes | Read from midnight on the last reconciliation date. On older days with unpaid or missing orders, check only previously discovered orders. |

The service stores headers and verification results in `order_pool` and checkpoints in `order_sync`. It validates all pages before committing them together. A failed page leaves the checkpoint unchanged. If an order disappears from a covered interval, the dashboard flags it as `missing` for manual review. A reappearing order can be verified again.

## Claims and errors

- Background sync reads headers. Automatic claims start with the oldest local candidate. Manual claims refresh the list first. Both require fresh details, including the SKU, payment, refund and fulfillment state. An unreadable earlier candidate or a changed queue revision stops the claim. The first live skill requires another check of the original opening time, store, order and product.
- `unchecked` means only the header is known. A `pending` order passed its last check. `waiting_payment` and `waiting_confirmation` indicate outstanding payment or confirmation. The service skips `blocked`, `unmapped` and `cancelled` orders. Multiple cups, multiple lines and customizations still require manual handling.
- Concurrent dashboard reads share one scan. The preview checks up to four details at a time. With `?allow_partial=true`, a later network or server failure after a verified candidate marks unverified rows `unknown` and sets `partial=true`. Full previews still take longer as the backlog grows.
- I/O times out after five seconds of inactivity. A response has a ten-second budget checked during reads. Listing each date segment and checking details have separate thirty-second budgets. Check the last sync time and error message if large volumes or a prolonged outage keep blocking intake.
- After HTTP 429, the service pauses requests to Keruyun for the duration specified by `Retry-After`. If the header is missing or invalid, it waits fifteen seconds.
- After a submission timeout, check the local endpoint. Wait until `checking` is false. An order marked `running`, `done` or `review` must not be resubmitted. If the ledger is unavailable, the service returns HTTP 503. Check again after recovery.

## Add a product

The [SKU map](integration/sku_map.json) selects the [latte recipe](demo/coffee-eight-stage-replay/tasklist.json) for `2329388901088`. Add a unique recipe ID with skills, instructions and acceptance criteria, map the new SKU string to that ID and restart. Override the files with `--sku-map` and `--tasklist`. Unknown products are skipped. Qwen [summarizes the selected steps](integration/prompts/order_plan.txt). The template controls the sequence and the VLA receives the store order ID. Each skill requires review and a controller receipt.

## Production and recovery

Connect the [adapter](integration/README.md) and check observations with `live --keruyun`. Use `live --keruyun --execute` for manual production after onsite verification. With `--auto-orders`, the service processes every eligible order in the local queue with no production record, including orders placed before startup today and on previous days. Check prior production and exclude competing dispatchers before enabling it.

The ledger defaults to `~/.local/state/rpent/coffee-orders.sqlite3` and accepts `--orders-db`. Store, mode and order ID form the unique key. Mock and live records are separate. Observation never marks a cup done. A claim sets `running`. All skills must succeed for `done`. Failure or stop sets `review` and prevents automatic retries. The service journals a terminal receipt in `<ledger filename>.receipts` before updating the ledger. If a lock delays the update, the next scan or service restart reconciles it once the lock clears.

A `running` record without a receipt blocks dispatch even across business days. Stop the service, check the station and `vla-events.jsonl`, then have the maintainer classify the record as `done` or `review`. Use one ledger per station. Stop the service before copying both files to another host. The service never writes to Keruyun.
