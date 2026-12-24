# 启动与排障

[首页](../README.md) · [部署图与状态流转](architecture.md) · [故障演练结果](verification.md)

## 本机容器环境

需要 Docker、Compose v2 或更新版本、Python 3 和 Make。使用空目录克隆后，在仓库根目录执行。

```sh
make init
make up
docker compose ps --all
curl --fail http://127.0.0.1:8080/readyz
```

[初始化脚本](../scripts/init_env.py)以独占创建和 0600 权限生成 `.env`。重复执行会拒绝覆盖。先保护好这份文件，尤其是数据库密码。已有持久卷的服务不会因修改环境变量而自动换密码。新环境如果占用 8080，在首次启动前修改 `DESK_PORT`。不要公开粘贴 `docker compose config` 的展开结果或完整容器环境。

[Compose](../compose.yaml)只把 API 映射到回环地址。MySQL 初次使用空卷时创建迁移账户和运行账户，后者只有 SELECT、INSERT、UPDATE。`migrate` 正常退出码为 0。API 与 worker 都等迁移完成，API 单独等 Redis，worker 单独等 RabbitMQ。参见 [Docker 对启动顺序的说明](https://docs.docker.com/compose/how-tos/startup-order/)。

### 创建两个角色

```sh
docker compose exec api python -m helpdesk.accounts create reporter --team field --role requester
docker compose exec api python -m helpdesk.accounts create engineer --team field --role agent
```

交互输入各自不同的密码，15 至 256 个字符。账号和团队只用小写英文字母、数字、点、短横线或下划线，首位用小写字母或数字。打开 [http://127.0.0.1:8080](http://127.0.0.1:8080)。先用处理人账号导入团队手册，看到发布完成后再用报修人检索。

```sh
docker compose exec api python -m helpdesk.accounts reset reporter
docker compose logs --tail 60 api worker
make down
```

重置密码将递增会话版本。旧 JWT（签名登录令牌）下次鉴权时失效，已经进入服务执行的操作不会被追溯取消。`make down` 保留数据卷，下一次运行使用 `make up`。不要用带 `--volumes` 的命令清理有用环境。`make stack-check` 自己创建随机命名的测试项目，只回收该项目。

### 开启模型前的决定

默认 `APP_ENV=production`、`AI_MODE=off`。空账号库、手工草稿、资料检索、确认建单和流转都能独立工作。要对接模型，须有可用且允许处理这些数据的兼容 API。模型会收到现场描述、相关历史和调用工具返回的授权片段。请求可能计费。不要将敏感数据交给未经批准的端点。

在本地 `.env` 中配置 `DESK_AI_MODE=langchain`、`DESK_OPENAI_MODEL`、`DESK_OPENAI_API_KEY`，如有自定义端点则填写 HTTPS 的 `DESK_OPENAI_BASE_URL`。受控起草要求兼容 Chat Completions 并能按指定格式输出 JSON。配置自定义端点时，先用测试账号验证授权范围、引用和拒答。执行 `docker compose up -d --no-deps --force-recreate api`，重新登录后用合成数据验证。恢复到 `off` 并移除密钥可关闭生成。`make demo` 会主动禁用外部模型，真实本机推理需[单独指定回环端口](models.md)。

## 升级和回填

已有数据的环境要先准备可恢复的备份。在隔离环境验证旧数据能打开、最新工单可按原键重放，再升级持久环境。下面的做法有停写窗口。不要同时运行仍按旧结构写入的实例。

1. 停止所有 API 和 worker。记录镜像与 `alembic current`，备份 MySQL，核对还原到独立实例后的表、业务行和版本。队列和会话状态需要另行处理。
2. `007_queue_counts` 从工单回填处理人统计，`008_manual_index` 遍历当前手册建立倒排记录，`009_memory` 增加空记忆表。`010_draft_receipts` 为保存成功的起草操作建立独立回执，无法补出旧版本没有记录的请求号。MySQL 的建表和数据回填有不同的提交边界。中断时检查现存表、迁移记录和错误原因，修复后重跑。
3. 在仓库根目录使用与现有卷相同的 Compose 项目名和配置。以下命令假设数据库已启动，且已经完成上面的停写与备份。

```sh
docker compose build api
docker compose run --rm --no-deps migrate alembic upgrade head
docker compose run --rm --no-deps migrate alembic check
docker compose run --rm --no-deps migrate python -m helpdesk.queue_counts
docker compose up -d --no-build --wait --wait-timeout 180
```

只有离线批量导入、索引损坏或汇总对账失败时才需额外重建。停写并备份后使用迁移身份，正常接口账号没有 DELETE 权限。

```sh
docker compose run --rm --no-deps migrate python -m helpdesk.queue_counts --rebuild-offline
docker compose run --rm --no-deps migrate python -m helpdesk.manual_index --rebuild-offline
```

上线前逐项核对数据库版本、已知历史工单、重复确认、团队计数和手册可见范围。若需退回，先冻结新写入，保留失败库和期间变更，再用独立还原库配套旧镜像验收。直接删表会丢掉新记忆和版本信息。恢复旧快照可能丢失快照后的写入。

可用 `.venv/bin/python scripts/restore_drill.py --scale standard --output artifacts/restore` 验证一次合成库升级与异卷还原。脚本自行创建测试栈，临时导出文件用完即关，不会为业务环境留一份备份。

## 双实例入口

[Compose 覆盖文件](../compose.ha.yaml)通过 [!reset](https://docs.docker.com/reference/compose-file/merge/#reset-value) 移除 API 的宿主机映射。先用 `config --quiet` 检查本机 Compose 能否解析。以下用于独立的本机验证环境。已运行单实例时先按同一个项目的原配置停机，保留数据卷。

```sh
docker compose -f compose.yaml -f compose.ha.yaml config --quiet
docker compose -f compose.yaml -f compose.ha.yaml build api
docker compose -f compose.yaml -f compose.ha.yaml up -d --no-build --wait --wait-timeout 180
docker compose -f compose.yaml -f compose.ha.yaml ps
# 用完后保留卷
docker compose -f compose.yaml -f compose.ha.yaml down
```

[HAProxy 配置](../deploy/haproxy.cfg)对两个后端轮转并探测 `/health`。只在连接未建立时允许重新选路，不自动重发已交付的业务请求。探针探测进程存活，这样 Redis 不可用时仍能使用已有会话访问依赖 MySQL 的读写。`/readyz` 单独报告依赖状态。两个容器共用一台主机、一个入口和一套数据服务，无法抵御宿主机或数据库本身丢失。

只把入口暴露到本机。API 忽略代理转发头，将直接对端地址用于登录限流。经入口访问的用户会共享代理的每分钟 60 次地址预算。对真实用户开放前需在受信任的边界处理客户端地址和登录限流。不要直接信任用户可写的转发头。

生成总名额由 `DESK_AI_CLUSTER_CONCURRENCY` 设置，默认 4，与上游合同和实例数一起校准。部署时所有实例要连接相同 Redis，并使用一致的名额配置。`AI_CLUSTER_BUSY` 表示在本地返回 429，遵循 `Retry-After`。上游超时或响应丢失时先查草稿，避免重复生成。
## 定位一次故障

| 观察 | 排查步骤 |
| --- | --- |
| API 启动后反复重启，还没有 HTTP 响应 | 先用 `docker compose ps -a` 和 `docker compose logs --tail 40 api` 看启动阶段。若导入时报 `PermissionError`，通过 `docker compose run --no-deps --rm api sh -c 'id && ls -l /app/helpdesk/guarded.py'` 核对镜像里的属组和读权限。当前镜像使用 `10001:10001`，代码归 root 所有，运行组可以读。更新构建文件后重新构建，保留非 root 身份 |
| `/health` 返回 200，`/readyz` 返回 503 | 进程仍在。看 `docker compose ps --all` 和 `docker compose logs migrate`，检查 MySQL、Alembic 版本、是否混入演示账号和 Redis 连通性 |
| 登录 401、429 或 503 | 分别检查账号或会话、1 分钟频率限制、Redis 和 MySQL。按账号和对端地址双重限流，账号每分钟 8 次，对端每分钟 60 次，含成功请求 |
| 手册提交后一直排队 | 看 `docker compose logs worker` 和 `docker compose exec rabbit rabbitmq-diagnostics -q check_running`。待发数增加时先查生产端和 broker。已发但排队数持续增加时查消费者、数据库和等待锁 |
| 生成返回 503 或 504 | 检查是否启用生成、额度存储、排队、供应商与超时。先用只查手册或人工草稿，避免盲目重试导致重复计费 |
| 确认时断网 | 先在「我的草稿」查看当前状态。原请求号和原版本一起重试。遇到 409 先检查冲突原因，不能用新的版本静默覆盖 |
| `AI_SOURCE_CHANGED` | 来源换版、不可见或无法原样匹配。重新查询并生成，或人工核实后修改保存。拒绝确认不会消耗这次建单的请求号 |
| 请求编号已知 | 在应用日志用请求编号精确检索。时间线保留成功写入的请求编号，重试会产生新的 HTTP 编号 |

### 已点击生成或首次手填保存，浏览器没有拿到结果

- 点「找回起草结果」。页面按团队和登录用户从当前标签页会话里取出请求号，用同一身份读 `GET /api/drafts/receipt`，也兼容原先的 `GET /api/ai/receipt`。这个操作不调模型。拿到结果后比较最初的保存版本和当前版本，确认现场描述，再检查原文引用。
- `404 DRAFT_RECEIPT_NOT_FOUND` 表示暂时没有找到这次操作已保存草稿的记录。请求可能还在处理，也可能只做了追问。先看「我的草稿」和「我的报修记忆」。`409 GENERATION_IN_PROGRESS` 表示相同操作仍持有名额，按 `Retry-After` 稍后查回执。`409 IDEMPOTENCY_KEY_REUSED` 要求检查请求号和原请求内容。
- 选择「返回编辑」会移除临时核对提示。若页面未重载且内容和记忆选择完全相同，再点同一个保存或起草按钮可以沿用这次请求号。浏览器只把随机请求号记入会话存储，不保存原问题。重载、关闭标签页或禁用存储可能使原文或请求号丢失。先从服务器草稿列表核对结果。
- 手填首次保存带键时，201 表示新草稿，200 表示同一操作已成功过，服务会返回最新内容。旧客户端没有提供请求号时，只能先查本人列表。修改已有草稿仍依赖版本校验。
- 起草回执和提交回执是两张表。看到起草回执只能说明草稿产生过，不能证明报修人已确认提交。详细并发限制见[架构说明](architecture.md#起草响应丢失后怎样避免再生成一份)。

### 接口已经就绪，为什么手册还在排队？

`/readyz` 检查 API 到 MySQL 和 Redis 的路径。消息队列断开时，接口仍能把任务写入 MySQL 并返回 202。后台进程有单独的连接和重试计时，连续失败时依次等待 2、4、8、16 和 30 秒，之后每次最多等待 30 秒，另加连接尝试本身的耗时。

1. 在浏览器「发布记录」核对任务和版本。网络中断或服务端出错时，页面最多自动重查 3 次。最近 100 条里找不到刚提交的任务时，页面会按任务 ID 核对。状态仍然未知时点「刷新手册」，不要再次发布。
2. 对照 `docker compose logs --tail=30 worker` 中的 `retry_in_seconds`、`published`、`consumed` 和下方积压指标。收到 202 只代表任务已保存。确认对应任务进入 `completed`，再用同一团队的报修人账号搜索该版本。
3. 在独立环境运行 `make stack-browser`。脚本会在数据库恢复后提交一份新手册，逐项检查任务完成、旧版资料保留和搜索结果，最后让另一团队通过浏览器跑一遍正常流程。此命令需要 Docker、Node.js 和 Chrome。

应用层对请求体设置 1 MiB 上限，手册正文限制 5 万字符。HTTP 日志保留方法、路由模板、请求编号、状态和耗时，并分别记录开始鉴权、完成鉴权相对入口的时间、已完成 SQL 调用次数、累计和单次最长毫秒数，不写请求体、查询值和 Authorization。参数错误统一返回 `INVALID_INPUT`。详见 [FastAPI 异常处理文档](https://fastapi.tiangolo.com/tutorial/handling-errors/) 和 [OWASP 日志建议](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)。若接入代理、客户端追踪或额外日志服务，应独立检查这些组件如何记录数据。

## 看指标

部署模式访问 `/metrics` 需要独立的 Bearer 凭证 `DESK_METRICS_TOKEN`，留空则关闭。以下命令在 API 容器内查询，避免在命令行展开凭据。

```sh
docker compose exec -T api python - <<'PY'
import os
from urllib.request import Request, urlopen
url = "http://127.0.0.1:8000/metrics"
req = Request(url, headers={"Authorization": "Bearer " + os.environ["METRICS_TOKEN"]})
with urlopen(req, timeout=6) as r:
    for line in r.read().decode().splitlines():
        if line.startswith("helpdesk_import_"):
            print(line)
PY
```

* `helpdesk_import_snapshot_up` 等于 0 时，其他积压指标为 NaN。采集失败不能按没有积压处理。
* `helpdesk_import_unpublished`、`helpdesk_import_jobs{status="queued"}`、`helpdesk_import_oldest_queued_seconds` 一起反映消息积压。已失败任务数是累计保存在表中的存量。
* `helpdesk_http_duration_seconds`、`helpdesk_ai_queue_seconds`、`helpdesk_ai_generation_seconds` 分别衡量应用响应头准备时间、准入等待和生成阶段。它们不含浏览器渲染。令牌计数只累加供应商报告值。
* 可在 API 服务增加 `OTEL_EXPORTER_OTLP_ENDPOINT`，指向已授权的 OpenTelemetry HTTP 接收端根路径。默认未启用。多进程部署须逐实例采集指标，不能用负载均衡后的单个样本代表全部进程。
* `helpdesk_db_circuit_open` 为 1 表示本进程发现 SQL 连接中断。此时新的登录和需查身份的请求会快速返回 503，`helpdesk_db_refused_total` 递增。每个进程只有一个后台探测，间隔 1 秒，成功后恢复。首次失联和已经在途的请求仍可能等待连接超时。业务冲突、唯一约束和普通预检连接失效不会直接断开整台 API。
* `sql_ms` 统计已完成的驱动执行，不含连接池排队以及后续的对象转换。`auth_end_ms` 从请求入口起计。两者可能重叠，不能直接相加。

## 部署边界

当前为单机容器参考环境。面向公网前，应补齐 TLS 入口、可信代理地址配置、分布式密钥管理、登录保护和账号停用流程、跨故障域的数据备份与还原演练、业务流量下的容量与告警基线。参考 [OWASP 身份认证建议](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html)。数据库变更前做可恢复备份。先在隔离库验证迁移链和回滚条件。不要给遗留数据库直接盖当前版本号，缩短正文列还可能导致数据损失。
