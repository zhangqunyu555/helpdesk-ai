# 本地开发和验收

使用 Python 3.11、Node.js 22 和 npm。Linux、macOS 使用 Make，容器任务还需要 Docker Desktop 或 Docker Engine 与 Compose。工作目录取仓库根目录。

```sh
make setup
make test
make trace
make eval
```

`make setup` 会创建 `.venv`，安装锁定的 Python 和 npm 依赖并构建静态页面。如果系统解释器名不同，可以执行 `make PYTHON=python3 setup`，先确认它是 3.11。已有虚拟环境必须带 pip。调试页面时，可先在一个终端启动 `.venv/bin/python scripts/local_demo.py --port 8008`，另一个终端运行 `npm --prefix frontend run dev`。演示数据库是临时的。

## 改动后的检查

| 命令 | 会实际做什么 |
| --- | --- |
| `make lint` | Ruff 检查 Python，Prettier 检查前端格式 |
| `make browser` | 构建后运行三组 Playwright 流程，覆盖业务流转、丢响应恢复与记忆，桌面与窄屏，共用真实 FastAPI 和一次性 SQLite |
| `make integration` | 生成随机凭据，启动回环网络的 MySQL、Redis、RabbitMQ 容器，跑全部 pytest。发现跳过的测试会失败 |
| `make evidence` | 在临时目录核验已发布的合成实验包，重算请求分位数、配对行为和已知用量。无需 Docker 或模型 |
| `.venv/bin/python scripts/recheck_evidence.py --sources` | 在完整 Git 历史中复算实验包，比对记录过摘要的应用与驱动，列出没有记录或无法匹配的组 |
| `make verify` | 依次执行代码检查、集成、浏览器、离线回归和实验记录核对 |
| `make stack-check` | 构建实际镜像，在临时 Compose 环境进行故障和并发演练 |
| `make stack-browser` | 在前一项基础上，增加真实服务栈的 Chrome 验证。无需先执行上一项 |

浏览器测试默认使用已安装的 Chrome。也可以在 `make setup` 后执行 `cd frontend && ./node_modules/.bin/playwright install chromium`，回仓库根目录使用 `make DESK_CHROME= browser` 或 `make DESK_CHROME= stack-browser`。仅在使用合成数据时设置 `DESK_SHOTS` 为本地目录以保存截图。

若需保留离线评测明细，执行以下命令。输出包含合成输入、配置、代码快照和检查结果。不要上传包含绝对路径或任何私有数据的原始运行目录。

```sh
.venv/bin/python scripts/evaluate.py --mode fake --split all
.venv/bin/python scripts/retrieval_check.py
```

## 新实验的起点

先读[实验条件和运行命令](docs/evidence/README.md)。`make evidence` 只会复核已记录的内容。新测量要选新输出目录，注明版本、配置、数据集和失败条件。模型协议、真实本机推理和脚本化响应分开报告。[本机模型说明](docs/models.md)中的真实推理和压测都不在默认 CI 中执行。生产账户、外部服务和已存在的业务库不参与测试。

## 维护依赖与数据库

1. 直接运行依赖在 `requirements.in`。修改后用 `uv pip compile requirements.in --python-version 3.11 --universal --no-header --output-file requirements.txt` 生成锁定文件，检查差异和 `requirements-dev.txt`。在新环境中用 `make setup` 验证。镜像要求有 Linux 二进制包。
2. 修改前端依赖时在 `frontend` 执行 npm 安装并一起提交锁文件。正常安装走 `npm ci`。
3. 修改数据表时一起更新元数据、Alembic 增量迁移和 `SCHEMA_REVISION`。验证空库、旧库带数据升级、重复执行以及实际 MySQL 的 `alembic check`。SQLite 演示初始化不能替代迁移验证。
4. [CI](.github/workflows/ci.yml)在主分支推送和合并请求上运行。Actions 使用提交摘要固定版本，只授予仓库内容读权限，不需要模型密钥。升级时按 [GitHub 降低工作流风险的建议](https://docs.github.com/en/actions/reference/security/secure-use)核对来源和提交。

所有夹具必须使用合成材料。请勿提交 `.env`、账号清单、业务原文、客户截图、模型对话导出或本机数据库。
