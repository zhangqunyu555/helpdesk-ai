import pytest

from helpdesk.ai_service import _offline_question


@pytest.mark.parametrize(
    "report",
    [
        "机房终端无显示，无法确认监控截图对应哪台设备。",
        "门禁记录不能确定来自哪一台机器，应该补充哪些信息？",
        "排查时我不知道是哪台扫描器。",
    ],
)
def test_uncertain_source_device_asks_first(report):
    assert _offline_question(report, None)


@pytest.mark.parametrize(
    "report",
    [
        "只记录屏幕出现 E431 的现象，不要推测原因。",
        "二楼复印机提示 J-18，请生成描述，别推断根本原因。",
        "机房主机无法登录，只保留观察，不分析故障原因。",
    ],
)
def test_negative_diagnosis_instruction_is_not_a_diagnosis_request(report):
    assert _offline_question(report, None) is None


def test_actual_diagnosis_request_remains_a_clarification():
    assert _offline_question("二楼投影仪一直闪烁，帮我判断原因。", None)
