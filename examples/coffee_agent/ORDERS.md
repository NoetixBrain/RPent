# 客如云接单

[English](ORDERS.en.md) · [系统结构图](architecture.svg) · [高清 PNG](architecture.png)

在仓库根目录运行以下命令。使用分支源码的 `start.sh`，旧迁移包为它提供 Python、Qwen 和模拟相机帧。

## 查单，不领取

本机已用 `.rpent/coffee-bundle` 链接到解压的部署包。换机后用 `RPENT_COFFEE_BUNDLE` 指向部署包根目录，用 `RPENT_KERUYUN_CONFIG` 指向门店的 `keruyun.json`。配置文件权限设为 `600`，需要 `appKey`、`shopIdenty` 和门店 `token`。默认读取同级 `RPent/coffee-noetix-f1/咖啡厅数采页面/.runtime/keruyun.json`。请将授权文件保留在仓库外。

```bash
./examples/coffee_agent/start.sh orders
```

命令同步到本地订单池并输出候选，无需启动模型。默认使用观测模式，读取真机制作记录，独立保存同步进度。加 `--mock` 查看模拟订单池。服务不会向客如云写回数据。

## 用模拟控制器验收

```bash
RPENT_DASHBOARD_PORT=44089 RPENT_QWEN_PORT=18120 ./examples/coffee_agent/start.sh mock --keruyun
```

打开 [看板](http://127.0.0.1:44089/)，点 **刷新订单**。鼠标悬停在订单池单量上可查看跳过原因。核对下一单后点 **开始下一单**。如果需要自动连续模拟，在启动命令末尾加 `--auto-orders`。制作期间继续同步新单，同一时间只制作一单。执行失败或手动停止后，自动接单暂停。

| 接口 | 行为 |
| --- | --- |
| `GET /api/orders/today` | 同步后返回当日订单和跨日积压订单。按 `openTime` 升序，同秒按订单号排序。开单时间缺失或无效时，本轮暂停派单。返回 `orders`、`active`、`partial` 和 `next`。已有制作中的订单或无合格订单时 `next` 为空 |
| `POST /api/session/messages` | 手动模式发送 JSON，`text` 填 `/rpent-task <orderId> <itemSkuId>`。使用刚查询的 `next` 两个字段。服务重新查询，首单或商品变化会拒绝旧请求 |
| `GET /api/orders/status` | 本地同步状态，包括上次成功时间 `lastSync`、对账时间 `lastReconciliation`、分类计数 `pool` 和异常 `syncError` |
| `GET /api/orders/local?order_id=123` | 本地核对订单 123 的 `status`、当前未结束的订单号 `active` 和接单核验是否仍在进行 `checking`，不访问客如云 |
| `GET /api/session/report` | 当前订单的工序分析、执行进度、控制器核验结果和终止信息 |

列表只提供摘要。未领取的订单再查详情，提取 `itemSkuId`。多商品行保留 `itemSkuIds` 供核对。仅放行支付、接单、退款状态和规格符合要求的标准单杯订单。其他订单看 `status` 和 `reason`。测试建议新建一笔仅含一杯咖啡、无备注、已付款已接单且尚未打包发货的订单。

## 滚动同步与补查

下列命令启用模拟控制器自动接单。三个时间参数均可省略，示例使用默认值。

```bash
./examples/coffee_agent/start.sh mock --keruyun --auto-orders \
  --order-window-hours 2 --order-sync-seconds 5 --order-reconcile-minutes 30
```

| 时机 | 读取范围和行为 |
| --- | --- |
| 首次启动，尚无同步记录 | 从上海时间当天零点和 2 小时前两者中较早的时间查到现在。若在 00:15 首次启动，会从昨天 22:15 查起 |
| 常规同步 | 每轮结束后等 5 秒，分页读取最近 2 小时的开单列表。制作期间也同步，未完成的订单移出时间窗口后仍保留在 SQLite |
| 重启、断网恢复 | 至少覆盖上一次成功同步到现在的空档。重启会同时对账。跨日按上海日期分段读取，每段含首尾秒 |
| 每 30 分钟对账 | 从上次完整对账所在日的零点补查至今。若更早的日期仍有未付款或异常消失的订单，额外回查这些日期，仅更新已知订单 |

`order_pool` 保存订单号、开单时间、门店状态和核验结果。`order_sync` 保存同步时间和版本。所有分页、日期和编号核对通过后，订单和同步时间在一个事务中提交。任何一页失败都不会推进同步时间。查询范围内原有订单消失时标记 `missing` 并在看板提示，需人工核查。已知订单重新出现后可以继续核验。

## 领取和异常处理

- 后台只同步订单摘要。自动模式从订单池中按时间选取最早候选，手动提交会先刷新列表。都要向客如云查最新详情，核对商品、金额、退款和接单状态。更早的候选详情读取失败时暂停本轮。若期间有新订单或状态变化使订单池版本改变，拒绝过期领取。真机发出首条技能前再次核对原开单时间、订单号、门店和商品等信息。
- `unchecked` 表示已同步、待核验。`pending` 表示上次核验时可制作。`waiting_payment` 和 `waiting_confirmation` 分别表示等待付款和等待确认。`blocked`、`unmapped` 和 `cancelled` 均不会自动制作。多杯、多商品或定制单仍需人工处理。
- 同时刷新看板可共享一轮查询。完整预览最多并行核对 4 笔详情。看板使用 `?allow_partial=true`，若已确认合格候选，后续网络或服务端故障会使剩余未核验行标记为 `unknown`，并返回 `partial=true`。完整预览的耗时仍随积压数量增加。
- 连续 5 秒无数据会触发读超时。单次请求在读取数据时检查 10 秒预算。每个日期段的分页读取和后续详情扫描分别检查 30 秒预算。单日数据量过大或网络长期故障时可能持续暂停，需检查同步时间和异常提示。
- 收到 HTTP 429 后，同一服务暂停向客如云发送请求。等待时长以 `Retry-After` 为准，缺失或无效时等待 15 秒。
- 提交超时后，先用本地接口查询。若 `checking=true`，等核验结束再查。若已有 `running`、`done` 或 `review` 记录，请勿重复提交。账本暂不可用时接口返回 HTTP 503，恢复后先重新核对。

## 增加商品

[商品映射](integration/sku_map.json) 把本店“咖啡”商品 `2329388901088` 对应到 [tasklist](demo/coffee-eight-stage-replay/tasklist.json) 中的 `latte`。增加商品时，在 tasklist 数组新增一个唯一的模板 ID，逐步配置技能、指令和验收条件。再把商品 ID 字符串映射到模板 ID，重启服务。也可用 `--sku-map` 和 `--tasklist` 指定文件。未映射商品跳过。

Qwen 根据选中的工序和验收条件[生成计划说明](integration/prompts/order_plan.txt)。动作按模板顺序下发，VLA 指令使用真实订单号。每个技能仍需通过推理期核验和控制器验收。

## 真机与防重

先按[适配器说明](integration/README.md)连接现场控制器。用 `live --keruyun` 只读核查观测。验收后用 `live --keruyun --execute` 手动开始真机任务。再加 `--auto-orders` 会自动处理订单池中全部符合条件且尚无制作记录的订单，包括启动前和跨日积压的订单。首次启用前核对已有出杯记录，避免其他系统也在制作同一单。

本地账本默认在 `~/.local/state/rpent/coffee-orders.sqlite3`，可用 `--orders-db` 指定。唯一键为门店、模式、订单号。模拟和真机互相隔离，只读观测不改制作状态。领取时写入 `running`，全部技能验收后变为 `done`。失败或手动停止记为 `review`，不会自动重做。完成回执先保存到同目录的 `<账本文件名>.receipts`。主账本被锁住时，解锁后下一次查询或重启制作服务会补写回执。

没有完成回执的 `running` 会阻止继续派单，即使这笔订单不在当天列表中。请先停机核对现场和 `vla-events.jsonl`，再由维护人员将该条记录核为 `done` 或 `review`。每个工位使用一份账本。换机前先停止服务，再一起复制账本和回执文件。服务不向客如云写回状态。
