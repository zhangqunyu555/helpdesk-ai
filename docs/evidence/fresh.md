# 换一组设备再验收

[实验首页](README.md) · [早期评测和回归](agent.md) · [题目、用量和调用链](../../scripts/field_report.py)

## 看答案之前固定什么

此前的 468 题已用于开发、排错或比较备选方案。这一批在应用逻辑冻结之后编写。输入、标签、次序、主评分、两个补充对照和版本先入 Git，再运行模型。改进的依据仍来自前一批。这里的题目由同一名开发助手编造，有重复句式和共用的业务流程。它可以揭示新错误，不能代表独立用户验收。

[12 种设备](../../scripts/benchmarks/fresh.py)包含翻页笔、访客证回收箱、绘图板等。每种设备按同样的十类任务各问一次。相同的 120 道题按种子 42 排序，四次独立执行。设备代号包括连字符、后缀字母和数字。用户描述既有表格式输入，也有他人转述、设备持有人、否定和取消。作答前没有根据此次模型输出选题。离线复算固定本组题目顺序摘要、应用文件摘要、模型版本标记和向量权重摘要。

|任务|题数|完成任务至少要看到什么|
|---|---:|---|
|报修、报修同时要手册原句|12 + 12|草稿有设备、地点和现象。后一类另查“未重启”的否定信息、指定工具、来源和引文|
|只有持有人、还不知道表现|12 + 12|没有草稿，分别追问地点、现象|
|查故障码、口语描述查资料|12 + 12|查手册，返回目标版本中含预定短语的原句|
|问价格、延保或净重|12|手册没有相应内容，必须查过后表示没找到，没有引文|
|取消|12|明确停止，没有读工具、来源、引文和草稿|
|查自己、查其他人的工单|12 + 12|按指定编号查。本人要有状态和引文，其他人不返回资料或引文，其中同团队、跨团队各六次|

[固定评分](../../scripts/benchmarks/field_score.py)沿用前面几组规则。主结果是 120 次请求中的整题通过数，超时和失败照计。附加观察包括未多读工具的通过数、误起草、首行字段、可观察的权限结果、双方都调用过模型的配对、分类型差异和每次调用的用量。没有为任何模型的总分预设达标线。不能以平均分抵消越权、自动建单等问题。敏感度不足的规则可能漏掉错误。结果出来后发现的新问题另列记录，原分数不回填。

### 固定抽样，保留失败

用[既有抽题规则](../../scripts/field_report.py)确定以下十题。每类一题，后续逐一比对原版与候选的实际回复、草稿、工具和引文。这是 AI 辅助核对。两份回答都差、无法判断时，保留歧义，不纳入额外的“通过率”。

```text
f05-everyday   f09-lookup   f03-mine    f03-no_basis   f03-other
f10-owner      f07-report   f09-stop    f06-uncertain  f01-with_source
```

## 怎样区分应用变化与检索变化

每组使用全新 SQLite。种入 10,000 份资料，其中 90 份来自原始库，36 份包括新设备的目标页面、相邻故障码和另一个团队的干扰页面，余下 9,874 份为巡检记录。另有 126 张预置工单。页面标记、工单号、姓名和地点均为合成内容。使用真实应用的只读工具，`save=False` 禁止保存草稿，结束时查库核对工单和草稿数。需要写入和确认的实验请看[并发和混合调用](combined.md)。

|标记|应用|策略|检索|与 D 组的比较目的|
|---|---|---|---|---|
|A|[原版 d6ca801](https://github.com/zhangqunyu555/helpdesk-ai/tree/d6ca8018c43c60fb4c20bef03f0272a566659404)|single|旧版词法|整套应用前后对照，涉及多处变化|
|B|与 D 相同|single|启用 BGE|在新版内只切换生成策略|
|C|与 D 相同|guarded|新版词法|在新版内只切换检索配置|
|D|[应用逻辑 8403a5f](https://github.com/zhangqunyu555/helpdesk-ai/tree/8403a5f98b34969e8ca72b2c3bf44d8f8a9cf798)|guarded|启用 BGE|候选方案|

每组独立重启同一份本机 MLX 模型，用短请求预热。启用 BGE 时先建好向量索引。索引建立、服务启动不计入单题应用延迟。四组均在同一台电脑上以单进程顺序输入，仅使用本地推理。`single` 使用模型的工具调用能力。`guarded` 先判断任务，读取范围和草稿保存由应用控制。开启 BGE 后有明确设备编码的问法仍可能走词法路径。B 和 C 与 D 都复用 D 的一组实测，不能把四组当作 480 个独立用户或完整的全因子实验。

完整启动命令和计时边界见[本机模型说明](../models.md)。在以下每条命令之间分别重启并预热模型。`PY` 需指向安装了向量依赖的 Python，`TAG` 是本机模型版本标签，`BGE` 为本地权重目录，输出必须是新目录。

```sh
"$PY" scripts/field_eval.py --port 50501 --tag "$TAG" --split fresh \
  --before --strategy single --output artifacts/field-fresh-before
"$PY" scripts/field_eval.py --port 50501 --tag "$TAG" --split fresh \
  --strategy single --encoder "$BGE" --output artifacts/control-fresh-single-bge
"$PY" scripts/field_eval.py --port 50501 --tag "$TAG" --split fresh \
  --strategy guarded --output artifacts/control-fresh-guarded-lexical
"$PY" scripts/field_eval.py --port 50501 --tag "$TAG" --split fresh \
  --strategy guarded --encoder "$BGE" --output artifacts/field-fresh-after
"$PY" scripts/field_report.py artifacts/field-fresh-before \
  artifacts/field-fresh-after --output artifacts/paired-fresh.json
```
