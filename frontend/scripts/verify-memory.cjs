const assert = require("node:assert/strict");
const { button, waitText, shot, run } = require("./harness.cjs");

run(async (browser, url) => {
  async function login(width) {
    const p = await browser.newPage({ viewport: { width, height: 860 } });
    p.setDefaultTimeout(9000);
    await p.goto(url);
    await button(p, "报修人").click();
    await p.getByText("我的报修记忆", { exact: false }).first().click();
    await button(p, "刷新记忆").waitFor();
    return p;
  }
  const desk = await login(1380);
  await desk.getByLabel("设备代号").fill("AP-34");
  await desk.getByLabel("区域代号").fill("A203");
  await desk.getByLabel("同意保存").check();
  await button(desk, "保存常用设备").click();
  await waitText(desk, "已保存常用设备");
  await desk.getByLabel("暂存需要追问的描述").check();
  await desk.getByLabel("故障描述").fill("坏了");
  await button(desk, "生成草稿 ↗").click();
  await waitText(desk, "已暂存本次描述");
  assert.equal(await desk.getByLabel("故障详情").inputValue(), "");
  const mobile = await login(390);
  await mobile.getByLabel("本次使用常用设备").check();
  await mobile.getByLabel("继续上次报修").check();
  await mobile.getByLabel("故障描述").fill("指示灯变红，无法打印");
  await shot(mobile, "memory-mobile");
  assert(
    await mobile.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  await button(mobile, "生成草稿 ↗").click();
  await waitText(mobile, "已接续上次报修");
  const text = await mobile.getByLabel("故障详情").inputValue();
  assert(
    text.includes("指示灯变红") &&
      text.includes("坏了") &&
      text.includes("AP-34") &&
      text.includes("A203"),
  );
  await desk.getByLabel("继续上次报修").check();
  await desk.getByLabel("故障描述").fill("这次不能重复生成");
  await button(desk, "生成草稿 ↗").click();
  await waitText(desk, "记忆已更新或过期");
  assert.equal(await desk.getByLabel("故障详情").inputValue(), "");
  await button(desk, "刷新记忆").click();
  await desk.getByLabel("暂存需要追问的描述").waitFor();
  await button(desk, "忘记常用设备").click();
  await waitText(desk, "已清除常用设备");
  await shot(desk, "memory-desktop");
  for (const page of [mobile, desk]) {
    const stored = await page.evaluate(() =>
      JSON.stringify([sessionStorage, localStorage]),
    );
    for (const value of ["AP-34", "A203", "指示灯", "坏了"])
      assert(!stored.includes(value));
    await page.close();
  }
  console.log(
    "Memory UI verified across desktop, mobile, stale tab and withdrawal.",
  );
});
