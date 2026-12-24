const assert = require("node:assert/strict");
const { button, waitText, shot, run } = require("./harness.cjs");

run(async (browser, url) => {
  const errors = [];
  async function client(width, name) {
    const page = await browser.newPage({
      viewport: { width, height: width < 600 ? 844 : 920 },
    });
    page.setDefaultTimeout(15000);
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("console", (msg) => {
      if (
        msg.type() === "error" &&
        /Content Security Policy|React error|Each child/.test(msg.text())
      )
        errors.push(msg.text());
    });
    await page.goto(url);
    await button(page, "报修人").waitFor();
    if (name === "alpha-user") await shot(page, "sign-in");
    await page.locator(".login-card input").first().fill(name);
    await page.locator("input[type=password]").fill("DemoPass123!");
    await button(page, "进入工作台 →").click();
    await page.getByRole("navigation").waitFor();
    return page;
  }
  async function fit(p) {
    assert(
      await p.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
      "horizontal overflow",
    );
  }
  const customer = await client(1440, "alpha-user");
  const issue = "A100 无法接入办公网络";
  const problem =
    "二楼会议室的 A100 终端从早上开始无法联网。面板网络灯闪烁，重启过一次，仍然无法连接。";
  await customer.getByLabel("工单标题").fill(issue);
  await customer.getByLabel("故障详情").fill(problem);
  await button(customer, "知识库").click();
  await waitText(customer, "Alpha 团队网络排查");
  await button(customer, "新建报修").click();
  assert.equal(await customer.getByLabel("故障详情").inputValue(), problem);
  await button(customer, "保存草稿").click();
  await waitText(customer, "草稿已保存");
  await shot(customer, "review");
  await button(customer, "确认创建工单").click();
  await waitText(customer, "已创建工单");
  const staff = await client(1440, "alpha-agent");
  const backup = await client(1200, "alpha-backup");
  const other = await client(390, "beta-agent");
  await waitText(other, "暂无工单");
  assert.equal(await other.getByText(issue).count(), 0);
  await fit(other);
  await button(staff, "接手工单").waitFor();
  await button(backup, "接手工单").waitFor();
  await button(staff, "接手工单").click();
  await button(staff, "标为已解决").waitFor();
  await button(backup, "接手工单").click();
  await waitText(backup, "工单已更新");
  assert.equal(await button(backup, "标为已解决").count(), 0);
  await waitText(backup, "alpha-agent");
  await staff
    .getByLabel("处理说明")
    .fill("已更换接入点端口，现场联网测试通过。");
  await button(staff, "标为已解决").click();
  await waitText(staff, "已更换接入点端口");
  const mobile = await client(390, "alpha-user");
  await button(mobile, "工单中心").click();
  await mobile.locator(".ticket-row").filter({ hasText: issue }).click();
  await button(mobile, "重新打开工单").waitFor();
  await fit(mobile);
  await shot(mobile, "mobile-detail");
  await mobile
    .getByLabel("补充说明")
    .fill("午后网络再次中断，补充错误码 E17。");
  await button(mobile, "重新打开工单").click();
  await waitText(mobile, "午后网络再次中断");
  await fit(mobile);
  await button(staff, "刷新工单").click();
  await button(staff, "接手工单").waitFor();
  await button(staff, "接手工单").click();
  await button(staff, "标为已解决").waitFor();
  assert.equal(await staff.locator(".timeline li").count(), 5);
  // Populate the screenshot through authenticated API calls against the same disposable server.
  const auth = await customer.request.post(url + "auth/login", {
    data: { username: "alpha-peer", password: "DemoPass123!" },
  });
  const bearer = (await auth.json()).access_token;
  for (const [title, description] of [
    ["B 区条码扫描器无法识别工牌", "扫描头有亮光，但没有读取提示。"],
    ["会议室投影仪未检测到信号", "更换连接线后，画面依旧未显示。"],
    ["前台打印机频繁卡纸", "进纸到一半时显示 E03，已停止使用。"],
    ["工位扩展坞无法连接显示器", "连接后显示器会反复黑屏，指示灯常亮。"],
  ]) {
    const created = await customer.request.post(url + "tickets", {
      data: { title, description },
      headers: {
        Authorization: "Bearer " + bearer,
        "Idempotency-Key": require("node:crypto").randomUUID(),
      },
    });
    assert.equal(created.status(), 201);
  }
  await button(staff, "刷新工单").click();
  await waitText(staff, "前台打印机频繁卡纸");
  await staff.locator(".ticket-row").filter({ hasText: issue }).click();
  await button(staff, "标为已解决").waitFor();
  await fit(staff);
  await shot(staff, "operations");
  await staff.getByLabel("搜索工单").fill("扫描器");
  await waitText(staff, "扫描头有亮光");
  assert.equal(await staff.locator(".ticket-row").count(), 1);
  await staff.getByLabel("搜索工单").fill("");
  await staff.locator(".ticket-row").filter({ hasText: issue }).click();
  await staff.getByLabel("处理说明").fill("转交值班同事现场复测。");
  await button(staff, "退回队列").click();
  await waitText(staff, "转交值班同事");
  await button(staff, "知识库").click();
  await button(staff, "新增手册").click();
  await staff.getByLabel("手册标题").fill("会议终端联网指南");
  await staff
    .getByLabel("手册正文")
    .fill("故障 E17 需要记录设备编号和时间，联系网络组确认。");
  // Lose the first status read, then simulate this job falling outside the
  // recent list. A read by ID must recover the real result without a new POST.
  let probes = 0,
    imports = 0,
    lookup = false;
  staff.on("request", (req) => {
    if (req.url().endsWith("/documents/imports") && req.method() === "POST")
      imports++;
    if (new URL(req.url()).pathname.startsWith("/jobs/")) lookup = true;
  });
  await staff.route("**/jobs", (route) =>
    ++probes === 1
      ? route.abort("connectionreset")
      : route.fulfill({ json: [] }),
  );
  await button(staff, "提交发布").click();
  await waitText(staff, "发布完成");
  assert.equal(imports, 1);
  assert(probes >= 2 && lookup);
  await staff.unroute("**/jobs");
  await button(staff, "刷新手册").click();
  await staff.locator(".job").filter({ hasText: "会议终端联网指南" }).waitFor();
  await shot(staff, "manuals");
  await button(mobile, "新建报修").click();
  await mobile
    .getByLabel("故障描述")
    .fill("A100 在二楼无法上网，需要报修。引用手册关于 E17 的原文。");
  await button(mobile, "生成草稿 ↗").click();
  await waitText(mobile, "故障 E17 需要记录");
  await fit(mobile);
  await button(staff, "编辑会议终端联网指南").click();
  await staff.getByLabel("手册正文").fill("更新后的 E17 说明。");
  let unavailable = 0;
  await staff.route("**/jobs", (route) => {
    unavailable++;
    return route.fulfill({
      status: 503,
      json: { detail: "STORE_UNAVAILABLE" },
    });
  });
  await button(staff, "提交发布").click();
  await waitText(staff, "避免重复提交");
  assert.equal(unavailable, 4);
  await staff.unroute("**/jobs");
  await button(staff, "刷新手册").click();
  await waitText(staff, "v2 发布完成");
  assert.equal(imports, 2);
  assert.equal(await staff.getByText(/避免重复提交/).count(), 0);
  await button(mobile, "确认创建工单").click();
  await waitText(mobile, "引用内容已更新");
  await fit(mobile);
  await button(staff, "退出登录").click();
  await button(staff, "进入工作台 →").waitFor();
  assert.equal(await staff.getByText(issue).count(), 0);
  assert.deepEqual(errors, []);
  console.log(
    "PASS  Desktop and mobile: scoped queues, competing claims, resolution, reopen, release, search, job status recovery, stale citation and logout",
  );
}).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
