// Real React → loopback HTTP → FastAPI → temporary SQLite. No API providers.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const path = require("node:path");
const assert = require("node:assert/strict");
const root = path.resolve(__dirname, "../..");
const server = spawn(
  path.join(root, ".venv/bin/python"),
  ["-B", "scripts/local_demo.py"],
  { cwd: root, stdio: ["ignore", "pipe", "inherit"] },
);
const lines = createInterface({ input: server.stdout });
const firstLine = new Promise((resolve, reject) => {
  lines.on("line", (s) => {
    if (s.startsWith("http://127.0.0.1:")) resolve(s);
  });
  server.on("exit", () => reject(new Error("demo exited before listening")));
});
const button = (p, name) => p.getByRole("button", { name, exact: true });
const waitText = (p, text) =>
  p.getByText(text, { exact: false }).first().waitFor();
const shot = async (p, file) => {
  if (process.env.DESK_SHOTS)
    await p.screenshot({
      path: path.join(process.env.DESK_SHOTS, file + ".png"),
      fullPage: true,
    });
};
async function login(p, name = "alpha-user") {
  await p.locator(".login-card input").first().fill(name);
  await p.locator("input[type=password]").fill("DemoPass123!");
  await button(p, "进入工作台 →").click();
  await p.getByLabel("工单标题").waitFor();
}
async function open(p, title) {
  await button(p, "我的草稿").click();
  await p.locator(".draft-browser").getByText(title, { exact: true }).click();
  await p.waitForFunction(
    (title) => document.querySelector(".draft-card input").value === title,
    title,
  );
}
async function main() {
  let browser;
  try {
    browser = await chromium.launch(
      process.env.DESK_CHROME
        ? { channel: process.env.DESK_CHROME, headless: true }
        : { headless: true },
    );
    const url = await firstLine;
    const p = await browser.newPage({ viewport: { width: 1280, height: 880 } });
    const q = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [];
    for (const page of [p, q]) {
      page.setDefaultTimeout(6500);
      page.on("pageerror", (error) => errors.push(error.message));
      await page.goto(url);
      await login(page);
    }
    const calls = [];
    q.on("request", (request) => {
      if (request.method() === "POST")
        calls.push(new URL(request.url()).pathname);
    });
    await q.getByLabel("故障描述").fill("A100 无法联网");
    await q.getByLabel("故障详情").fill("尚未保存的现场记录");
    assert(await button(q, "生成草稿 ↗").isDisabled());
    await button(q, "只查手册").click();
    await waitText(q, "找到 1 份候选手册");
    assert.equal(
      await q.getByLabel("故障详情").inputValue(),
      "尚未保存的现场记录",
    );
    assert(await button(q, "确认创建工单").isDisabled());
    await button(q, "查看匹配原文 ↓").click();
    assert(
      await q
        .locator(".evidence details")
        .first()
        .evaluate((e) => e.open),
    );
    assert(
      await q
        .locator(".evidence details summary")
        .first()
        .evaluate((e) => document.activeElement === e),
    );
    await waitText(q, "片段第");
    await shot(q, "desk-lookup");
    assert(
      await q.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    );
    await q.getByLabel("故障描述").fill("ZXQV9008");
    assert.equal(await q.locator(".evidence").count(), 0);
    await button(q, "只查手册").click();
    await waitText(q, "未找到匹配的可见手册");
    assert.deepEqual(calls, ["/api/manuals/search", "/api/manuals/search"]);
    assert.equal(await q.locator(".evidence blockquote").count(), 0);
    await q.getByLabel("故障详情").fill("");
    await button(q, "新建草稿").click();
    const first = "演示工位 A100 断网";
    await p.getByLabel("工单标题").fill(first);
    await p.getByLabel("故障详情").fill("报错 E121，重启后仍失败。");
    await button(p, "保存草稿").click();
    await waitText(p, "草稿已保存");
    await open(q, first);
    await q.getByLabel("故障详情").fill("在 B 区重新接线后仍断网。");
    await button(q, "保存修改").click();
    await waitText(q, "版本 2");
    await shot(q, "desk-mobile");
    assert(
      await q.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    );
    await p.getByLabel("故障详情").fill("我在另一个页面改了这段");
    await button(p, "保存修改").click();
    await waitText(p, "服务器版本");
    assert.equal(
      await p.getByLabel("故障详情").inputValue(),
      "我在另一个页面改了这段",
    );
    await shot(p, "desk-conflict");
    await button(p, "使用服务器版本").click();
    assert.match(await p.getByLabel("故障详情").inputValue(), /B 区/);
    const keys = [];
    let lost = false;
    await p.route("**/drafts/*/confirm", async (route) => {
      keys.push(route.request().headers()["idempotency-key"]);
      const response = await route.fetch();
      if (!lost) {
        lost = true;
        assert.equal(response.status(), 201);
        await route.abort("failed");
      } else {
        assert.equal(response.status(), 200);
        await route.fulfill({ response });
      }
    });
    await button(p, "确认创建工单").click();
    await waitText(p, "确认结果待核对");
    await shot(p, "desk-loss");
    const saved = await p.evaluate(() => JSON.stringify(sessionStorage));
    assert(
      !saved.includes("B 区") &&
        !saved.includes("Bearer") &&
        !saved.includes("access_token") &&
        !saved.includes(first),
    );
    await p.reload();
    await login(p, "alpha-peer");
    assert.equal(await button(p, "原请求重试").count(), 0);
    await button(p, "我的草稿").click();
    await waitText(p, "暂无草稿");
    assert.equal(await p.getByText(first, { exact: true }).count(), 0);
    await button(p, "退出").click();
    await login(p);
    await waitText(p, "确认结果待核对");
    await button(p, "原请求重试").click();
    await waitText(p, "已创建工单");
    assert.equal(keys.length, 2);
    assert(keys[0] && keys[0] === keys[1]);
    await p.reload();
    await login(p);
    await open(p, first);
    await waitText(p, "已确认");
    assert.equal(await button(p, "原请求重试").count(), 0);
    await button(p, "新建草稿").click();
    await p.getByLabel("故障描述").fill("A100 设备在一楼无法联网，错误 E121。");
    await button(p, "生成草稿 ↗").click();
    await waitText(p, "已保存");
    await shot(p, "desk-ai");
    await p.getByLabel("故障描述").fill("请引用手册中关于恢复出厂设置的原句。");
    await button(p, "继续完善草稿").click();
    await waitText(p, "回答引用了");
    await p.locator(".evidence details summary").first().click();
    await waitText(p, "片段第");
    await waitText(p, "请核对其是否支持你的问题");
    await waitText(p, "本次只查资料");
    assert.equal(
      await p.getByLabel("故障详情").inputValue(),
      "A100 设备在一楼无法联网，错误 E121。",
    );
    assert.equal(
      await p.locator(".draft-meta span").first().innerText(),
      "版本 1",
    );
    await shot(p, "desk-citation");
    await p.unroute("**/drafts/*/confirm");
    await p.route("**/drafts/*/confirm", async (route) => {
      const response = await route.fetch();
      assert.equal(response.status(), 201);
      await route.abort("failed");
    });
    await button(p, "确认创建工单").click();
    await button(p, "核对服务端状态").click();
    await waitText(p, "本次只核对了状态");
    await p.unroute("**/drafts/*/confirm");
    await button(p, "新建草稿").click();
    await p.getByLabel("故障描述").fill("设备坏了，我不知道是哪台。");
    await button(p, "生成草稿 ↗").click();
    await waitText(p, "请补充设备名称或编号");
    assert(await button(p, "确认创建工单").isDisabled());
    assert.deepEqual(errors, []);
    console.log(
      "PASS manual-only search (no AI call or draft), owner history, edit collision, loss after 201, reload, scoped retry 200, mobile, fake AI",
    );
  } finally {
    if (browser) await browser.close();
    lines.close();
    if (server.exitCode === null) server.kill("SIGINT");
  }
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
