# Helpdesk 实验记录

[项目首页](../../README.md) · [一万份手册](retrieval.md) · [实现边界](../architecture.md) · [启动与排障](../operations.md) · [实验清单](index.json) · [原始记录 ZIP](measurements.zip)

实验在一台 Apple M4、16 GB 统一内存的 Mac 上完成。数据库、缓存和队列实验使用 Docker Desktop 的 Linux ARM64 容器，客户端使用 Python 3.11 和 HTTPX。真实模型实验在本机进程里执行推理。业务资料、账号、报修与到达时间均为合成数据，未接入公网用户。机器上的开发和测试活动、磁盘缓存、温度与调度都会影响实测耗时。

[压缩包](measurements.zip)约 23.7 MiB，解压后的 410 个记录文件合计约 182.4 MiB。共 86 组运行，其中 9 对模型实验把前后两侧放在同一份报告内，因此有 [77 份报告](runs/)。另有 11 份字段和多轮诊断、4 份浏览器记录由复算程序单独校验。例如[最后一次真实浏览器流程](browser-final.json)。同一批题目反复运行的结果应当按题号对照，不要把运行次数当成独立样本数。

## 先选一个问题

|要核对的结论|看哪组记录|最容易误解的地方|
|---|---|---|
|为什么手册多了，队列也慢|[百万工单读写](load.md) · [逐项 SQL 诊断](recovery.md#迁移与独立恢复的验收方法)|排队中断、超时和根本没有发出的步骤分别统计。不同阶段的 P95 不能直接相加|
|模型拿到原文以后真的照做了吗|[真实推理、检索和工具](agent.md) · [逐条复核](review.md) · [引文适用性](quotes.md)|整题通过、选中原文、没有多读工具和人工满意度是不同指标|
|换设备、换问法还能处理吗|[在应用冻结后新增 120 题](fresh.md) · [逐题回归检查](agent.md#用全部旧题复查派单字段)|新题、开发题、同题复测分开计数。四套配置只对应一组新题|
|补充描述时能否接上，断网后能否找回|[记忆对照](agent.md#记忆对照) · [跨进程重复起草](combined.md#五起草重发会多保存几份草稿)|有草稿和确认建单分开。保护一次保存，不能保证供应商只计费一次|
|普通业务和生成同时进行时是否还能写入|[会话、持续运行、峰值、名额与混合调用](combined.md)|历史库大小、登录人数、在途请求数、每秒 HTTP 请求和每秒推理调用分别报告|
|数据库真的停下来会怎样|[依赖故障、恢复、升级与还原](recovery.md)|快速返回失败只缩短无效等待。恢复服务后还要核对原写入和在途任务|
|怎样在浏览器亲自走一遍|[本机模型](../models.md) · [页面与容器验证](../verification.md)|`make demo` 采用规则模拟器。真实模型、容器部署与离线评分分别运行|

## 不启动服务也能核对

仓库根目录执行。首次安装 Python 依赖需要联网。已准备好项目环境后，复算不调用模型、不连接数据库、不需要 Docker 或浏览器。

```sh
make evidence
.venv/bin/python scripts/recheck_evidence.py --extract artifacts/review
```

`--extract` 只接受一个未创建的新目录。原始记录较大，留足解压空间。首次读可以按下表定位。

|解压后的路径|核对方法|
|---|---|
|`counts-large-after/rows.json`|每轮跳过两次预热汇总。从第 17 张单的草稿请求发出，量到第 24 张单办完后汇总返回，再看[连续 49 次请求的实测代价](load.md#把计数的读写代价单独测出来)|
|`pair-before/mixed-40-1.json`|看 `planned`、`not_sent` 与 `rows` 的长度是否对得上。单个窗口不能直接与三轮合计比较|
|`field-dev-after/rows.jsonl`|查 `02-ready`。模型端两次返回 200，应用最终没有得到合法的计划。可对照[读取命令](review.md#自己复查任一条)|
|`memory-after/rows.json`|逐个设备比较“只补充第二句话”和“重新说完整”，看清成功需要保留哪些事实|
|`manual-replay-after/rows.json`|将 `pairs` 的每个模拟请求号与 SQL 的 `receipts` 对照，两个端口返回的草稿编号需要对应同一条记录。另查同团队其他人的读取结果|
|`combined-after/rows.json`|先读第七次起草 `ai[6]` 的首行，再到[混合实验](combined.md#保留原评分再核对实际派单字段)检查原文事实与派单字段为何有两种成绩|
|`visits-after/rows.json`|找一条 `plan.routes` 含 `retry` 的会话。复用请求号的第二次确认应为 200，原确认应为 201|
|`soak-40-before/mixed-40-1.json`|查 `RemoteProtocolError`，这次手填保存的下游五个步骤没发出去。区分无法确定保存结果和业务回滚|
|`soak-40-after/mixed-40-1.json`|分别看 `rows` 和 `resources`。一个是请求，一个是容器的离散采样，不能把两者合成每请求的资源消耗|
|`gateway-stress-after/summary.json`|`saves` 是本轮后补的手填草稿对账。按 `save_key` 核对哪些写入属于哪个尝试，旧版没有草稿回执表，关联信息单独标成缺失|
|`upgrade-large/sequential.json`|先按原始顺序比较两侧每一题的摘要，再各自排序取第 19 个耗时，核对[同库读请求](recovery.md#把数据库变化与入口排队分开)|
|`field-fresh-after/rows.jsonl`|按题号和[固定的四组](fresh.md)对照，A 到 D 同时改变了多项配置，B 到 D 只切换生成策略，C 到 D 只切换是否加载本机向量检索|
|`recovery-guard/db.json`|把 `outage` 中的详情与确认分开，核对停机期间和恢复后的响应|

[复算程序](../../scripts/recheck_evidence.py)先检查整包摘要、文件名和大小，再按每项实验重算已保存的观测值和关键约束。压测按实际请求重算样本、分位数、流程和分桶，模型按固定题目与返回内容重新打分，前后配对时核对条件。数据库行数、执行计划节点计数、上游用量及停机时刻是现场脚本的观测，离线程序只能检查这些记录能否彼此对应。复算成功不等于重新跑过服务，也不能补出当时没有记录的指标。

## 怎样读版本与测量条件

- **版本**　基线 [d6ca801](https://github.com/zhangqunyu555/helpdesk-ai/tree/d6ca8018c43c60fb4c20bef03f0272a566659404) 存在于 Git 历史中。各实验围绕不同改动选择基线，例如分布式名额与起草回执分别有更接近的对照版本。报告按实际运行的提交标注。重跑当前分支会包含后续改动，数值可以不同。
- **口径**　延迟统计按样本升序，P95 使用 `ceil(0.95 × n)` 位置的数。请求分位数只对已发请求有意义，拒绝和超时仍在其中，另列只算成功的分位数。没有发送的流程步骤进入计划分母。冷启动、预热、迁移、建索引、测试本身有不同计时边界。
- **资料**　包里只保留核算需要的合成记录。没有权重、密码、会话凭证、数据库转储、模型密钥或服务原始日志。草稿、工单编号与工具参数可回到合成输入查证。同一个用户多次发出的请求会共享部分缓存。
- **适用范围**　没有实际租户访问分布、跨地域网络、机房断电、长周期生产监控、真人满意度或商用模型账单。本机实验适合发现瓶颈、对比策略、核对写入与准备下一轮验证。各组窗口时长和失败明细应与数字一起引用。

## 代码是否对应当时的测量

完整克隆并解压后，可以用[源码对照工具](../../scripts/source_check.py)核对实际记录过的文件摘要。应用代码取对应一侧实验记录中的 `revision`。驱动脚本负责建库、调度和观察，可能来自另一个提交。`--driver` 指定驱动版本。程序只从 Git 读取文件内容做比较，不执行过去的代码。需要 Git 和 Python 3.11，不访问推理服务。浅克隆如果缺提交，对应检查会失败。

```sh
PY=.venv/bin/python
RAW=artifacts/review
"$PY" scripts/source_check.py --driver 4be0f76 "$RAW/pair-before" "$RAW/pair-after"
"$PY" scripts/source_check.py --driver 8403a5f "$RAW/visits-before" "$RAW/visits-after"
"$PY" scripts/source_check.py --driver 6659cb9 "$RAW/field-fresh-before" "$RAW/field-fresh-after"
```

|解压后的实验名|可核对驱动的提交|
|---|---|
|`pair-` 开头的单、双实例直接访问和标准库对照|`4be0f76`|
|`visits-`、`soak-`、`gateway-peak-`、`combined-fixed`、`combined-final`、`field-release-`|`8403a5f`|
|`gateway-stress-`、`manual-replay-`|`738b044`|
|`gateway-client-`|`f3157b2`|
|`counts-` 每侧两次独立建库的读写代价|`6e1801c`|
|`quote-review` 的单独适用性检查|`538258e`|
|`field-dev-`、`field-holdout-`、`field-challenge-`|前侧 `6ca52fb`，后侧 `b0a243a`。两个开发对照也用后者|
|`field-transfer-`|使用各自应用提交|
|`field-rerun-`|前侧 `80476c8`，后侧 `dc47bc4`|
|`field-fresh-` 和 `control-fresh-`|`6659cb9`|
|`field-symptom-`，缺失现象的后续回归|应用 `8e49fe7`。新设备题沿用 `6659cb9` 驱动，前四组 `8403a5f`|
|`field-label-`，派单首行和候选提示的后续回归|应用 `6963891`。新设备题沿用 `6659cb9` 驱动，前四组 `8403a5f`|
|`combined-before`、`combined-after`|`39c2564`|
|`cluster-`、`draft-replay-`|`2962394`，应用另取各组所列提交|
|`continuation`、`continuation-tuned`、`continuation-final`|使用各自应用提交|
|探索记录 `before-large`，`after-large` 与 `after-standard`|`bfc05b4`，`942edf7` 与 `942edf7`|

[源码对照清单](sources.json)里有 76 组匹配，其中 61 组记录了应用文件摘要。逐组加总核对了 1,458 条应用文件摘要与 721 条驱动文件摘要，同一文件会在多组中出现。

**覆盖边界。** 一个实验只核对当时记录的文件，跑通不代表所有依赖和环境均已还原。`memory-`、`semantic-`、`recovery-` 和 `upgrade-` 共九组没有这类逐文件清单。服务并发、接续和混合请求等部分实验只记录了测试脚本摘要，应用侧另列提交。结果复算与 Git 文件匹配分别进行。

最早一次小库探索 `before-std2` 记录了 `scripts/benchmarks/fixtures.py` 摘要 `fe489bec5f04…`，早于首个基准脚本提交。没有在 Git 历史中找到相同内容。使用上面的工具核对这一整组会明确报错。保留实测原始数据供复盘，正式规模对照使用另行执行的 `pair-standard-` 两组。

### 一次复查有完整匹配记录的组

[对照清单](sources.json)给出每组驱动的完整提交号及两类文件数量。只有驱动摘要的实验，应用文件数为 0。清单把已知不匹配与没有摘要的实验分开列出。下面的命令检查覆盖范围及所有已匹配文件，不会替这两类实验补写版本。

在完整的 Git 克隆中运行。检查先从归档复算所有报告，再比对源文件。不需要先手动解压。持续集成中的 `verify` 也会执行这条命令。只下载了源码压缩包时，使用 `make evidence` 仍可复算数值。

```sh
.venv/bin/python scripts/recheck_evidence.py --sources
```

要亲眼确认探索组的不匹配，单独执行以下命令。检查会以非零状态退出，指出 `scripts/benchmarks/fixtures.py` 无法匹配。

```sh
.venv/bin/python scripts/source_check.py --driver bfc05b4 artifacts/review/before-std2
```
