# Helpdesk AI

[![CI](https://github.com/zhangqunyu555/helpdesk-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/zhangqunyu555/helpdesk-ai/actions/workflows/ci.yml)

面向设备团队的报修服务台。报修人描述现场现象，助手检索授权手册、补问缺失事实、整理草稿。用户核对后提交，处理人在队列中接手、填写处理结果。故障复发时，报修人可沿用同一张工单重新打开。

**FastAPI · React / TypeScript · SQLAlchemy / MySQL · Redis · RabbitMQ · LangChain**

[快速体验](#快速体验) · [架构与取舍](docs/architecture.md) · [运行与排障](docs/operations.md) · [验证记录](docs/verification.md) · [开发指南](CONTRIBUTING.md)

![处理人工作台。左侧是团队队列，右侧展示选中工单的处理记录和版本。](docs/images/queue.png)

## 快速体验

使用 Python 3.11、Node.js 22、npm 和 Make。首次运行需要联网安装依赖。演示服务只监听本机，自动选择空闲端口。

```sh
git clone https://github.com/zhangqunyu555/helpdesk-ai.git
cd helpdesk-ai
make demo
```

打开终端输出的地址。临时 SQLite 数据在退出时清空，合成账号和规则模拟器可离线运行，无需模型密钥。

1. 选 **报修人**，点击示例「A100 无法联网」，生成草稿。核对引用原句后点「确认创建工单」。
2. 在另外两个窗口选择 **处理人 A** 和 **处理人 B**，同时打开这张工单。先用 A 接手，再用 B 接手。B 会收到冲突提示，并看到最新处理人。
3. A 填写处理说明并标为已解决。回到报修人窗口，打开「工单中心」，补充故障复现信息后重新打开。查看同一工单的处理记录。
4. 试试 **只查手册**。它调用检索接口，跳过模型和草稿写入。手册换版后再确认带旧引用的草稿，可以观察系统如何处理过期依据。

[登录页](docs/images/login.png) · [手机端处理记录](docs/images/mobile.png)

## 关键设计

| 现场问题 | 服务怎样处理 | 代码与复现 |
| --- | --- | --- |
| 提交成功，浏览器没收到响应 | 回查本人草稿，或复用确认请求号。业务工单、版本、回执、初始事件同事务提交 | [确认逻辑](helpdesk/store.py) · [响应丢失测试](frontend/scripts/verify-recovery.cjs) |
| 两人同时接单 | 客户端提交所见版本。数据库执行带版本条件的更新，只有当前处理人能解决或退回 | [工单流程](tests/test_ticket_workflow.py) · [MySQL 竞争测试](tests/integration/test_workflow_mysql.py) |
| 模型拿到的手册已经过期 | 检索按身份过滤，保存及确认时再检查版本、权限和引文。人工改写产生独立版本 | [证据检查](tests/test_draft_evidence.py) |
| 发布手册时消息队列离线 | 同事务记录任务与待发消息。恢复后重投，消费者按任务和代次去重，旧任务不能覆盖新版 | [发布与消费](helpdesk/jobs.py) · [故障演练](scripts/stack_check.py) |
| 模型接口返回错误 | 保留手动报修和只读检索。应用设置并发、等待、调用次数及超时上限 | [HTTP 适配测试](tests/test_provider_http.py) · [并发控制](helpdesk/resources.py) |

## 两种运行方式

| | 演示 | 容器环境 |
| --- | --- | --- |
| 启动 | `make demo` | `make init` 后执行 `make up` |
| 持久化 | 临时 SQLite | MySQL 8.4，Alembic 单独迁移 |
| 资料发布 | 独立进程轮询 SQL | 事务发件箱、RabbitMQ、独立消费者 |
| 身份与模型 | 样例账号，确定性模拟 | 空账号库，默认关闭生成，可显式配置兼容端点 |
| 适用范围 | 体验、复现交互 | 本机验证部署配置、故障恢复与并发行为 |

容器环境需 Docker 和 Compose。首次启动请按[账号与启动说明](docs/operations.md)创建报修人和处理人。仓库没有公网部署、生产用户数据或商用推理效果声明。

## 用命令复查

```sh
make trace         # 看一次报修各步骤的 HTTP 返回和数据库行数
make test          # 不需要 Docker 的测试
make eval          # 离线行为和检索回归
make verify        # 代码检查、真实依赖集成、桌面和手机浏览器、离线回归
make stack-check   # 独立 Compose 环境。重启、断连、恢复和 8 路并发重试
```

本机一次容器演练中，16 份草稿各收到 8 个并发确认请求。128 次响应里有 16 次创建和 112 次重放，最终 16 张工单，各有一条创建记录。详见[测量条件与限制](docs/verification.md)。
