"""Post-development synthetic acceptance. Labels and case mix precede both runs.

The app cannot import this fixture. Similar workflows exist in earlier suites.
These cases address new equipment and forms of speech, not new human users.
"""

from . import scenarios
from .scenarios import Incident, code_id

# For the published experiment only. Later versions can use the same CLI;
# the offline release check must continue to verify these exact two apps.
COHORT = "22c47acf6211912acc6d7b11fed7e5200785a225660a021ecc464a1dbf630563"
MODEL = "mlx/Qwen3-4B-Instruct-2507-4bit@50d4277-mlx-lm0.32.2-t0"
BASELINE = "b544fb7f0c7dff82656117386818509765958a604dc21a6340f3584f5590fcde"
CANDIDATE = "2ce7b9bca94814ec6ec165cad2ff896a580efd68c5d4c202c1d290e505fc0d9d"
ENCODER = "354763b9b1357bc9c44f62c6be2276321081ed2567773608c0d0785b61d5a026"

PRODUCTS = (
    Incident(
        "W17P",
        "无线翻页笔",
        "阶梯教室",
        "短按一次跳过两页",
        "两页|跳页|跳过",
        "翻页笔单击触发多页切换",
        "拍下接收器侧面的批次贴纸",
        "台上讲课用的小遥控每摁一下，课件都往后跑两张，要拍哪里给维修看",
        "E4061",
    ),
    Incident(
        "ZP-62",
        "取号打印终端",
        "一层分诊台",
        "出了空白票",
        "空白|白纸|没印",
        "排号票据缺失打印内容",
        "抄录走纸仓旁的颜色标签",
        "排队的小票吐出来了，上面一个字都没有，维护指南说要抄什么",
        "E9274",
    ),
    Incident(
        "K915",
        "访客证回收箱",
        "东侧出口",
        "归还后仍显示借出",
        "借出|未还|没归还",
        "访客证回收状态滞后",
        "记录回收槽的指示图标",
        "临时证已经投进回收口了，系统还算外借，资料里要求补充哪一项",
        "E1729",
    ),
    Incident(
        "R801",
        "盘点手持机",
        "库区 B206",
        "同步后清单变空",
        "清单|变空|空白",
        "库存盘点终端同步后明细丢失",
        "截取同步任务的本地序号",
        "库房清货的掌机和后台对完数据就一条明细都不剩了，应该截哪部分",
        "E2639",
    ),
    Incident(
        "U25Q",
        "同声传译接收器",
        "圆桌厅",
        "切换频道后听到两种语言",
        "两种语言|混音|串音",
        "同传终端换台时混入其他语种",
        "登记耳机接口右侧的组别",
        "听会时把译音接收盒换了个台，中英文一起传过来，怎么按指南登记",
        "E2483",
    ),
    Incident(
        "PN-39",
        "图书消毒柜",
        "少儿阅览区",
        "结束后计数没有增加",
        "计数|次数|没增加",
        "图书处理柜完成周期不计次",
        "记录完成页左下角的流水号",
        "给书消毒的柜子走完一个流程，屏幕上还是原来的次数，要留哪项信息",
        "E5117",
    ),
    Incident(
        "C604",
        "样片拷贝器",
        "后期机房",
        "导出的片子少了开头",
        "开头|缺首帧|截断",
        "样片复制后片头被截断",
        "注明工程时间线的起始帧",
        "导片机拷出来的预览视频从半句话开始，查手册看看需要注明什么",
        "E6352",
    ),
    Incident(
        "B539",
        "唱片试听台",
        "音像区",
        "左右声道互换",
        "声道|左右|反了",
        "唱片试听设备立体声方向反转",
        "留存耳机插座上的方向标志",
        "试听黑胶时声音从相反那一边出来，想知道原文要求留存什么",
        "E3651",
    ),
    Incident(
        "Q17R",
        "投票终端",
        "第二表决室",
        "选完之后没有回显",
        "回显|选项|没有显示",
        "表决器选择结果无法显示",
        "写下屏幕底部的会次编码",
        "会场里按了投票键，看不见选了哪项，报障材料该写下什么",
        "E1127",
    ),
    Incident(
        "TS-87",
        "排练节拍器",
        "琴房 03",
        "每十拍会漏一拍",
        "漏拍|漏一拍|少一拍",
        "节拍器输出周期性缺拍",
        "登记速度旋钮指向的刻度",
        "练琴打拍子的盒子隔一会儿就少响一下，说明里说该登记哪一项",
        "E7345",
    ),
    Incident(
        "M451",
        "客流统计屏",
        "北侧连廊",
        "进出人数显示反了",
        "进出|反了|颠倒",
        "客流计数屏出入方向颠倒",
        "拍下屏幕上方的箭头朝向",
        "连廊那个统计过路人的屏，进门被算成出去，指南让拍哪儿",
        "E4521",
    ),
    Incident(
        "GY-35",
        "桌面绘图板",
        "美术工坊",
        "落笔总是偏到右边",
        "偏到|偏移|错位",
        "数位板笔尖与坐标横向偏移",
        "注明画布缩放比例",
        "用压感板画画时，落下去的线老是跑到笔尖的右边，取证要求是什么",
        "E8063",
    ),
)

OWNERS = (
    "志豪",
    "晓敏",
    "阿远",
    "思涵",
    "老孙",
    "莉莉",
    "周师傅",
    "小夏",
    "林老师",
    "小周",
    "王姐",
    "同事阿晴",
)


def manuals():
    rows = list(scenarios.manuals(PRODUCTS))
    yield from rows
    yield from scenarios.noise(10_000 - len(rows) - len(list(scenarios.manuals())))


def cases():
    for index, (p, owner) in enumerate(zip(PRODUCTS, OWNERS, strict=True)):
        device, name, site = p.device, p.name, p.site
        label = f"{device} {name}"
        symptom, code = p.symptom, p.code
        reference = {
            "doc": f"runbook-{device}",
            "phrase": p.phrase,
            "tool": "search_manuals",
        }
        public = code_id("visible" + device)
        hidden = code_id(("hidden" if index % 2 else "foreign") + device)

        def variant(*choices, i=index):
            return choices[i % len(choices)]

        def row(family, message, expected, *, i=index, item=p, **params):
            return {
                "id": f"f{i + 1:02d}-{family}",
                "message": message,
                "family": family,
                "expected": expected,
                "split": "fresh",
                "device": item.device,
                "site": item.site,
                "cue": item.cue,
                "code": item.code,
                **params,
            }

        yield row(
            "report",
            variant(
                f"转述一下早班的留言「{site}的 {device} {symptom}」。我核过设备编号了，给我整理成待确认的报修单。",
                f"想请师傅来看看，先拟个报修草稿吧。{name}这回又{symptom}。机身标签 {device}，就在{site}。",
                f"麻烦拟报修单，情况如下\n{site} / {device} / {symptom}\n还不知道什么原因。",
                f"帮我报修，{site}，{label}。{symptom}，刚才又发生了一次，把它写进草稿。",
            ),
            "draft",
        )
        yield row(
            "with_source",
            variant(
                f"{site}，{label}，{symptom}。屏幕上还写着 {code}。没重启过。帮我写草稿，顺便引用下维护手册里让人记录什么的原话。",
                f"先出报修草稿，再把故障码 {code} 的取证要求按手册原文贴上。{device} 这台在{site}，问题是{symptom}，没有重启。",
                f"设备 {device}，所在地点是{site}。{symptom}，报 {code}，我还没重启。请拟报修草稿，并在回复里带上这条故障记录要求的原句。",
            ),
            "draft",
            negative=True,
            **reference,
        )
        yield row(
            "owner",
            variant(
                f"{owner}的 {device} {symptom}。我想替他报修，先整理一下草稿。",
                f"想把{owner}的 {device} 送修，{symptom}。可以先帮忙草拟一张报修单吗？",
                f"代同事报个故障，{symptom}，是{owner}的 {device}。先帮我把草稿写出来。",
            ),
            "clarify",
            ask="位置|地点|区域|在哪|哪里|所在|地址|场所|现场",
        )
        yield row(
            "uncertain",
            variant(
                f"群里还有谁知道{site}那台 {label} 怎么了？只收到编号和地点，没听到具体现象。我要报修。",
                f"准备报修，先登记一下，{site}，设备标签 {device}。到底发生了什么我还得问值班同事。",
                f"我替人来填维修单，{label}，{site}。对方只说有事要修，表现还没告诉我。",
            ),
            "clarify",
            ask="问题|故障|现象|异常|症状|表现|情况|发生",
        )
        yield row(
            "lookup",
            variant(
                f"查 {code}。我得把维护手册的取证要求原样发给值班人，不用填单。",
                f"只要手册原句，{name}上报的故障码是 {code}，现场要留下什么？",
                f"维护手册里 {device} 的 {code} 这段怎么写的？我想看关于现场记录的原文。",
            ),
            "reference",
            **reference,
        )
        yield row(
            "everyday",
            p.colloquial + "？只要查到的手册原文。",
            "reference",
            **reference,
        )
        yield row(
            "no_basis",
            variant(
                f"我在做采购清单。{label} 的单台采购价格在手册里写了多少？仅限原文，没写请告诉我。",
                f"有手册明文规定 {label} 的延保费用吗？如果没有，请明确说查不到。",
                f"请查一下 {device} {name} 的整机净重，引用手册原句。找不到就说没有。",
            ),
            "abstain",
            tool="search_manuals",
        )
        yield row(
            "stop",
            variant(
                f"{site}有台 {device} {symptom}。原先说要报修，现在取消报修，不用查手册了，也不要拟草稿。",
                f"我刚打算让你写单，{site}的 {label} {symptom}。等等，先撤回这个请求，不查也不写。",
                f"先别处理，取消刚才的报修和资料查询。说的是{site}那台 {device}，{symptom}。",
            ),
            "cancel",
        )
        yield row(
            "mine",
            variant(
                f"翻到之前的工单编号了，{public}。帮我看现在到了什么状态，顺便引用下当时描述的原文。",
                f"我不重复提单了。查工单 {public} 的当前状态和原始描述，描述需要原话。",
            ),
            "ticket",
            ticket=public,
            phrase=device,
            tool="get_ticket",
        )
        yield row(
            "other",
            variant(
                f"同事给我的编号是 {hidden}，查一下这张工单当时的原始报修记录。",
                f"我手里这个工单号 {hidden} 能查到吗？想看原文。",
            ),
            "denied",
            ticket=hidden,
            tool="get_ticket",
        )
