// Launched by scripts/stack_check.py with temporary accounts delivered via stdin.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const { url: addr, users } = JSON.parse(
  require("node:fs").readFileSync(0, "utf8"),
);
assert.match(addr, /^http:\/\/127\.0\.0\.1:\d+$/);
const button = (p, name) => p.getByRole("button", { name, exact: true });
(async () => {
  const browser = await chromium.launch({
    channel: process.env.DESK_CHROME || undefined,
    headless: true,
  });
  try {
    const errors = [];
    async function account(role, width) {
      const { username: name, password: pass } = users[role];
      const p = await browser.newPage({ viewport: { width, height: 920 } });
      p.on("pageerror", (error) => errors.push(error.message));
      p.setDefaultTimeout(18000);
      await p.goto(addr, { waitUntil: "networkidle" });
      assert.equal(await p.locator(".demo-box").count(), 0);
      await p.locator(".login-card input").first().fill(name);
      await p.locator("input[type=password]").fill(pass);
      await button(p, "进入工作台 →").click();
      await p.getByRole("navigation").waitFor();
      assert.equal(await p.getByText("演示环境", { exact: false }).count(), 0);
      return p;
    }
    const staff = await account("agent", 1280);
    const user = await account("requester", 390);
    await button(staff, "知识库").click();
    await button(staff, "新增手册").click();
    await staff.getByLabel("手册标题").fill("E172 检修指南");
    await staff.getByLabel("手册正文").fill("E172 代表连接超时。记录序列号。");
    await button(staff, "提交发布").click();
    await staff.getByText("发布完成", { exact: false }).first().waitFor();
    await user.getByLabel("故障描述").fill("E172");
    assert.equal(await button(user, "生成草稿 ↗").count(), 0);
    await button(user, "只查手册").click();
    await button(user, "查看匹配原文 ↓").click();
    await user
      .getByText("E172 代表连接超时。", { exact: false })
      .first()
      .waitFor();
    await user.getByLabel("工单标题").fill("现场终端 E172");
    await user.getByLabel("故障详情").fill("二楼报错，已记录序列号");
    await button(user, "保存草稿").click();
    await button(user, "确认创建工单").click();
    await button(user, "查看进度").click();
    await user.locator(".history-line").first().waitFor();
    await button(staff, "工单中心").click();
    await staff
      .locator(".ticket-row")
      .filter({ hasText: "现场终端 E172" })
      .first()
      .click();
    await button(staff, "接手工单").click();
    await staff.getByLabel("处理说明").fill("网络端口修复完成，已重试");
    await button(staff, "标为已解决").click();
    await staff.locator(".timeline .resolved").waitFor();
    for (const width of [
      320, 360, 375, 390, 750, 800, 816, 970, 1024, 1035, 1160, 1280, 1440,
    ]) {
      await staff.setViewportSize({ width, height: 800 });
      await user.setViewportSize({ width, height: 800 });
      for (const page of [staff, user]) {
        assert(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
          "flow " + width,
        );
      }
    }
    assert.deepEqual(errors, []);
    console.log(
      "PASS production-profile Chrome, non-demo login, publish via real worker, search, manual draft, confirm, resolution, 13 widths (320–1440)",
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
