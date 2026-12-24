# 本机模型和可复核的评测

[项目首页](../README.md) · [受控起草](architecture.md#受控起草和记忆) · [实验结果](evidence/README.md)

`make demo` 使用演示规则。以下步骤另外启动一个本机模型进程。评测和浏览器命令只接受本机端口，使用临时凭证，清理继承的模型配置与追踪参数。只选择可信的本机推理服务，输入会传到指定端口。不要把端口映射到公网，也不要给测试服务发送真实用户资料。

## 先走一次完整流程

本次环境是 Apple Silicon、Python 3.11、MLX-LM 0.32.2、MLX 0.33.0。权重采用 [Qwen3-4B-Instruct-2507](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507) 的 [MLX 4-bit 快照](https://huggingface.co/mlx-community/Qwen3-4B-Instruct-2507-4bit/tree/50d427756c6b1b2fe0c0a10f67fbda1fc8e82c1b)。权重和分词器放在仓库外。该快照 `model.safetensors` 的 SHA-256 为 `2a73c6c248601ab904e035548abd8e6abb65ea27dcb5f342fb0a8910eb44173f`。使用不同模型时，另起记录并保留准确名称。浏览器流程要求模型能按指令输出中文 JSON。

先在仓库根目录运行 `make setup`。终端一使用单独的环境，下面的 `MODEL` 指向已下载的完整模型目录。

```sh
python3.11 -m venv "$HOME/.venvs/helpdesk-mlx"
MLX="$HOME/.venvs/helpdesk-mlx/bin"
"$MLX/python" -m pip install mlx-lm==0.32.2 mlx==0.33.0
MODEL="$HOME/.cache/helpdesk-ai/Qwen3-4B-Instruct-2507-4bit"
HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false "$MLX/mlx_lm.server" \
  --model "$MODEL" --host 127.0.0.1 --port 50501 \
  --allowed-origins http://127.0.0.1:50501 --temp 0 --max-tokens 1200 \
  --decode-concurrency 1 --prompt-concurrency 1 --prompt-cache-size 4 \
  --prompt-cache-bytes 384MB --log-level WARNING
```

终端二在仓库根目录执行。第一条命令做自动验收，第二条启动交互页面。若只想操作页面，可以单跑第二条。

```sh
DESK_CHROME=chrome node frontend/scripts/verify-local-model.cjs 50501
.venv/bin/python scripts/local_demo.py --model-port 50501
```

1. 选「报修人」。展开「我的报修记忆」，勾选暂存。输入“A100 无法联网，网络灯一直闪烁。帮我报修，地点还没确定。”应先收到地点追问，右侧没有草稿。
2. 在另一窗口以同一身份进入，勾选继续上次报修。补充“地点已确认，在二楼会议室。请补齐草稿，并引用手册关于网络指示灯的原句。”核对设备、地点、引用和实际调用次数。点击确认前仍无工单。
3. 处理人接手并填写解决说明。原报修人输入设备代号 `A100` 查维修记录。需要撤回暂存或常用资料时分别清除。退出时在两个终端分别按 Control+C。演示数据随服务退出而清空。

在其他平台可以运行与 `/v1/chat/completions` 兼容、接受模型名 `default_model` 的本地服务。开发集中的旧策略还需要支持原生工具调用。记录模型名、量化、推理实现、参数和机器环境，避免把协议兼容差异归结为模型能力。

## 再测手册检索

[可选依赖](../requirements-semantic.txt)用于本地 CPU 编码。把 [BGE-small-zh-v1.5 快照](https://huggingface.co/BAAI/bge-small-zh-v1.5/tree/7999e1d3359715c523056ef9478215996d62a620) 的 `model.safetensors`、`config.json`、`tokenizer.json`、`tokenizer_config.json`、`special_tokens_map.json`、`vocab.txt` 放在同一目录。下面的变量和命令在第二个终端执行。

```sh
python3.11 -m venv "$HOME/.venvs/helpdesk-search"
PY="$HOME/.venvs/helpdesk-search/bin/python"
"$PY" -m pip install -r requirements-semantic.txt
"$PY" -m pip check
BGE="$HOME/.cache/helpdesk-ai/bge-small-zh-v1.5"
export HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
"$PY" scripts/semantic_eval.py --model "$BGE" --extra 9910 --split dev --output artifacts/retrieval-dev
```

`semantic_eval.py` 在临时 SQLite 中生成 90 份有业务场景的手册和 9910 份短干扰文档。逐查询交替测试纯词法与混合检索。命中必须同时满足手册编号和片段包含目标短语。索引构建时间与查询耗时分别报告。换成 `--split holdout` 并使用新的输出目录可复验评估集。

可选语义索引没有打进默认 API 镜像。若自建安装上述依赖的运行环境，在受控环境配置有权读取当前手册的 `DATABASE_URL`，用 `"$PY" -m helpdesk.embeddings --model "$BGE" --output "$SNAPSHOT"` 生成全新目录，再给应用设置 `BGE_MODEL_DIR` 和 `BGE_SNAPSHOT`。索引与模型需以只读方式分发，保护程度与手册相同。切换快照时重启所有相关实例。格式、文件或模型摘要不匹配时会拒绝加载。超过 15 万个片段需要重新评估单进程内存和方案。

### 在网页里比较查手册与生成

终端一的模型保持运行。下列第一条命令启动交互页面，第二条自动运行 Chrome。两种方式选一种。要换模式，先用 Control+C 退出上一条。

```sh
"$PY" scripts/local_demo.py --model-port 50501 --encoder "$BGE"
DESK_CHROME=chrome node frontend/scripts/verify-local-model.cjs 50501 "$PY" "$BGE"
```

页面默认以演示库的少量初始手册为索引来源。指定 `--encoder` 后沿用当前 Python 环境，清除外部模型与索引配置，在临时目录内从头编码当前演示资料。演示期间新发布的资料可走关键词检索，要加入语义快照还需要另行建索引。只指定 `--encoder` 而省略 `--model-port` 时仍能用真实编码器试“只查手册”，生成走演示规则。

|输入|点击|在执行记录或资料中核对|
|---|---|---|
|设备突然上不了网，先看哪个网络指示灯？|只查手册|看到“语义与关键词检索”，展开候选可看见“语义匹配”。没有生成调用|
|A100 无法联网|只查手册|明确型号优先精确匹配。查看“关键词检索”和原文|
|设备突然上不了网，应该检查哪个指示灯？只要手册原句，不要起草。|生成草稿|真实模型判断为查资料，给出网络指示灯原句和核对型号的候选提示，没有保存草稿|

最后一行的按钮是进入起草助手的入口。助手可以决定追问或只读。只查手册的生成调用数为 0，语义检索本身仍会占用编码器算力。

带 BGE 的浏览器脚本还在一个独立的窄屏页面检查两个合成案例。只收到设备号和地点、没听到现象时，应追问现象，标题保持空白。报修库区 B206 的 R801 盘点手持机时，标题以 R801 开头，详情第一行保留设备编号与地点，后面的原话仍能在文本框中编辑。这条草稿不做确认。案例取自[设备和报修格式对照](evidence/fresh.md)，浏览器使用小型演示库，批量应用评测使用一万份合成资料。

## 比较两个版本

以下命令使用上面的 `PY` 和 `BGE`。评测要求 Git 历史中有基线提交 `d6ca801`。输出目录必须是新目录。旧版和候选版使用相同题目、同一服务和计分规则。不要同时跑两组，也不要并行跑压测。

```sh
TAG=mlx/Qwen3-4B-Instruct-2507-4bit@50d4277-mlx-lm0.32.2-t0
SPLIT=dev
OUT="artifacts/field-$SPLIT"
"$PY" scripts/field_eval.py --before --strategy single --port 50501 --tag "$TAG" \
  --split "$SPLIT" --output "$OUT/before"
"$PY" scripts/field_eval.py --strategy guarded --encoder "$BGE" --port 50501 --tag "$TAG" \
  --split "$SPLIT" --output "$OUT/after"
"$PY" scripts/field_report.py "$OUT/before" "$OUT/after" --output "$OUT/pair.json"
```

**重复正式实验时**，每组都重启模型服务，并在开始计时前做一次相同的热身，清除上一组对缓存的影响。示例中的第一条命令结束后可正常中止本机推理进程，重新启动并热身，再运行第二组。以下命令只把固定的测试消息发往本机。

```sh
curl --noproxy '*' -fsS --max-time 35 http://127.0.0.1:50501/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"default_model","messages":[{"role":"user","content":"只输出 OK"}],"temperature":0,"max_tokens":24}'
```

保留相同的 `TAG`、`PY`、`BGE` 和题目顺序，可以再做两条开发集对照。一条只关闭向量检索，另一条保持混合检索并改用原生工具策略。都在同一候选版本运行。

```sh
"$PY" scripts/field_eval.py --strategy guarded --port 50501 --tag "$TAG" \
  --split dev --output artifacts/guarded-lexical
"$PY" scripts/field_eval.py --strategy single --encoder "$BGE" --port 50501 --tag "$TAG" \
  --split dev --output artifacts/single-bge
```

- `dev` 包含 72 题，可用 `--limit 3` 做连通性检查。`holdout` 是按设备留出的 288 题。`challenge` 是另外 48 条不同措辞，使用开发集里的设备。三组单独运行、单独汇报。模板与业务规则有重合，题目公开后应视为回归集。
- 不传 `--port` 只测试脚本和规则路径。运行中断可以带 `--resume`，继续前会检查源码、配置和已保存的题目顺序。更换策略或评测代码时重新建目录。
- 计时从 `generate_draft` 进入到返回或报错，不含网页、登录和写库。工具实际读取当前身份有权看的合成资料。评测设置 `save=False`，结束时检查草稿和工单计数。完整写入另由浏览器和双进程演练覆盖。
- [计量代理](../scripts/benchmarks/loopback.py)转发到回环端口，剥离调用凭证并独立收集供应商用量。发生客户端超时时额外等上游结算，等待部分只进 `meter_settle_ms`，不回填成功。`tokens=null` 表示用量不完整。`observed_tokens` 表示已知部分。未调用模型的规则分支为 0。
- [复算脚本](../scripts/field_report.py)重建顺序、查样本缺失、逐条重算行为和引用，再比较原始汇总。`both_called` 仅保留两边都发起过模型调用的相同请求。比较仍包含提示、编排、检索和输出契约的共同影响。判分依据、失败编号和样本抽查见[实测记录](evidence/README.md)。
