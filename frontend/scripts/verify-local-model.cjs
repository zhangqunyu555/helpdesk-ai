// Opt in explicitly. Real browser + loopback app + a user-started local model.
// The demo seeds a disposable database and never loads a developer's API key.
const assert = require("node:assert/strict");
const modelPort = Number(process.argv[2]);
assert(
  Number.isInteger(modelPort) && modelPort >= 1024 && modelPort <= 65535,
  "Pass the local OpenAI-compatible model port as the first argument",
);

const extra = process.argv.slice(3);
assert(
  [0, 2].includes(extra.length),
  "Optional: search venv Python and BGE directory",
);
const encoder = extra.length ? { python: extra[0], directory: extra[1] } : null;

const { button, waitText, shot, run } = require("./harness.cjs");

run(
  async (browser, url) => {
    const steps = [];
    const frontendErrors = [];
    let confirms = 0;
    async function login(width, name) {
      const p = await browser.newPage({ viewport: { width, height: 900 } });
      p.setDefaultTimeout(70000);
      p.on("request", (r) => {
        if (/\/confirm$/.test(r.url()) && r.method() === "POST") confirms += 1;
      });
      p.on("pageerror", (e) => frontendErrors.push(e.name));
      await p.goto(url);
      await button(p, name).click();
      await p.getByRole("navigation").waitFor();
      return p;
    }
    async function generate(page, message) {
      await page.getByLabel("故障描述").fill(message);
      const start = performance.now();
      const [response] = await Promise.all([
        page.waitForResponse((r) => r.url() === url + "ai/draft"),
        button(page, "生成草稿 ↗").click(),
      ]);
      const result = await response.json();
      assert.equal(
        response.status(),
        200,
        result.detail || "Generation failed",
      );
      assert.equal(result.mode, "langchain");
      assert.equal(result.strategy, "guarded");
      assert(result.usage?.total_tokens > 0);
      assert(result.metrics.model_calls > 0 && result.metrics.model_calls <= 4);
      steps.push({
        browser_ms: Math.round(performance.now() - start),
        api_ms: result.metrics.elapsed_ms,
        tokens: result.usage.total_tokens,
        model_calls: result.metrics.model_calls,
        tool_calls: result.metrics.tool_calls,
        blockers: result.blocking_issues.length,
        citations: result.citations.length,
        saved: Boolean(result.draft),
      });
      assert.equal(confirms, 0);
      return result;
    }
    const pc = await login(1440, "报修人");
    const searches = [];
    let reference, spot;
    if (encoder) {
      for (const [query, method, label] of [
        [
          "设备突然上不了网，先看哪个网络指示灯？",
          "hybrid",
          "语义与关键词检索",
        ],
        ["A100 无法联网", "lexical", "关键词检索"],
      ]) {
        await pc.getByLabel("故障描述").fill(query);
        const [response] = await Promise.all([
          pc.waitForResponse((r) => r.url() === url + "api/manuals/search"),
          button(pc, "只查手册").click(),
        ]);
        assert.equal(response.status(), 200);
        const answer = await response.json();
        assert.equal(answer.metrics.model_calls, 0);
        assert.equal(answer.draft, null);
        assert.equal(
          answer.trace.find((t) => t.name === "search_manuals")?.retrieval,
          method,
        );
        assert.equal(answer.sources[0]?.id, "alpha-network");
        assert(!answer.sources.some((s) => s.id === "beta-printer"));
        await pc
          .locator(".evidence")
          .getByText(label, { exact: true })
          .waitFor();
        if (method === "hybrid") {
          assert.equal(answer.sources[0].retrieval, "semantic");
          await button(pc, "查看匹配原文 ↓").click();
          await waitText(pc, "语义匹配");
          await shot(pc, "model-hybrid");
        }
        searches.push({
          method,
          model_calls: answer.metrics.model_calls,
          first: answer.sources[0].id,
        });
      }
      const advice = await generate(
        pc,
        "设备突然上不了网，应该检查哪个指示灯？只要手册原句，不要起草。",
      );
      assert.equal(advice.draft, null);
      assert.equal(
        advice.trace.find((t) => t.name === "search_manuals")?.retrieval,
        "hybrid",
      );
      assert.equal(advice.citations[0]?.source_id, "alpha-network");
      assert(advice.citations[0].quote.includes("网络指示灯"));
      await pc.locator(".evidence blockquote").last().waitFor();
      const warning = "以下为相近手册的候选原文，请先核对设备型号和故障现象。";
      assert(advice.answer.includes(warning));
      await pc
        .locator(".ai-answer [role=status]")
        .filter({ hasText: warning })
        .waitFor();
      reference = steps.pop();
      await shot(pc, "model-candidate");

      // Independent synthetic reports. Exercise the actual editors at a narrow
      // viewport, outside the opt-in memory flow below. Neither is confirmed.
      const narrow = await login(390, "报修人");
      const missing = await generate(
        narrow,
        "群里还有谁知道后期机房那台 C604 样片拷贝器 怎么了？只收到编号和地点，没听到具体现象。我要报修。",
      );
      const issue = "请说明实际观察到的故障现象。";
      assert.equal(missing.draft, null);
      assert.deepEqual(missing.blocking_issues, [issue]);
      await waitText(narrow, issue);
      assert.equal(await narrow.getByLabel("工单标题").inputValue(), "");
      const clarify = { ...steps.pop(), issue };

      await button(narrow, "新建草稿").click();
      const original =
        "帮我报修，库区 B206，R801 盘点手持机。同步后清单变空，刚才又发生了一次，把它写进草稿。";
      const labelled = await generate(narrow, original);
      const expectedHeader = "设备 R801 盘点手持机 · 地点 库区 B206";
      assert.equal(labelled.draft?.description.split("\n")[0], expectedHeader);
      assert.match(labelled.draft.title, /^R801 盘点手持机 · .*清单变空/);
      const title = narrow.getByLabel("工单标题"),
        details = narrow.getByLabel("故障详情");
      await narrow.waitForFunction(
        (value) => document.querySelector(".draft-card input")?.value === value,
        labelled.draft.title,
      );
      assert.equal(await title.inputValue(), labelled.draft.title);
      assert.equal(await details.inputValue(), labelled.draft.description);
      assert.equal(await details.isEditable(), true);
      assert((await details.inputValue()).endsWith(original));
      assert(
        await narrow.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );
      await shot(narrow, "model-distinct-label");
      spot = {
        warning,
        clarify,
        label: {
          ...steps.pop(),
          title: await title.inputValue(),
          header: expectedHeader,
          original_in_editor: true,
        },
      };
      await narrow.close();
    }
    await pc.locator(".memory-panel summary").click();
    await pc.getByLabel("暂存需要追问的描述").check();
    const first = await generate(
      pc,
      "A100 无法联网，网络灯一直闪烁。帮我报修，地点还没确定。",
    );
    assert.equal(first.draft, null);
    assert(first.memory.context_revision && first.blocking_issues.length);
    await waitText(pc, "已暂存本次描述");
    await shot(pc, "model-clarify");

    const phone = await login(390, "报修人");
    await phone.locator(".memory-panel summary").click();
    await phone.getByLabel("继续上次报修").check();
    const second = await generate(
      phone,
      "地点已经确认，是二楼会议室。请补齐草稿，再引用手册关于网络指示灯的原句。",
    );
    assert(second.memory.resumed && !second.memory.context_revision);
    for (const word of ["A100", "无法联网", "二楼会议室"])
      assert(second.draft?.description.includes(word));
    const header = second.draft.description.split("\n", 1)[0];
    assert.equal(header, "设备 A100 · 地点 二楼会议室");
    assert.equal(second.citations[0]?.source_id, "alpha-network");
    assert(second.citations[0].quote.includes("网络指示灯"));
    await waitText(phone, "已接续上次报修");
    await phone.locator(".evidence blockquote").last().waitFor();
    assert(
      await phone.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    await shot(phone, "model-citation");

    const [confirmation] = await Promise.all([
      phone.waitForResponse(
        (r) => r.url() === url + "drafts/" + second.draft.id + "/confirm",
      ),
      button(phone, "确认创建工单").click(),
    ]);
    assert.equal(confirmation.status(), 201);
    const submitted = await confirmation.json();
    assert.equal(submitted.source_draft_id, second.draft.id);
    assert.equal(submitted.description, second.draft.description);
    await waitText(phone, "已创建工单");
    assert.equal(confirms, 1);
    const staff = await login(1360, "处理人 A");
    await button(staff, "接手工单").click();
    const note = "现场复查，已更换网线并确认恢复。";
    await staff.getByLabel("处理说明").fill(note);
    await button(staff, "标为已解决").click();
    await staff.locator(".timeline li").filter({ hasText: note }).waitFor();
    assert.equal(await staff.locator(".timeline li").count(), 3);

    await button(pc, "刷新记忆").click();
    await pc.getByLabel("暂存需要追问的描述").waitFor();
    await pc.getByLabel("设备代号").fill("A100");
    await button(pc, "查同设备维修记录").click();
    await pc
      .locator(".memory-panel article")
      .filter({ hasText: note })
      .waitFor();
    const [timeline] = await Promise.all([
      pc.waitForResponse(
        (r) => r.url() === url + "tickets/" + submitted.id + "/timeline",
      ),
      button(pc, "打开历史工单").click(),
    ]);
    assert.equal(timeline.status(), 200);
    const { ticket, events } = await timeline.json();
    assert.equal(ticket.id, submitted.id);
    assert.equal(ticket.source_draft_id, second.draft.id);
    assert.equal(ticket.description, second.draft.description);
    assert.equal(ticket.status, "resolved");
    assert.equal(events.length, 3);
    assert.equal(events.at(-1).note, note);
    await button(pc, "重新打开工单").waitFor();
    assert.deepEqual(frontendErrors, []);
    console.log(
      JSON.stringify({
        steps,
        ...(encoder ? { searches, reference, spot } : {}),
        confirms,
        dispatch: {
          header,
          events: events.length,
          unchanged: ticket.description === second.draft.description,
        },
        resolved: true,
        history: true,
        frontendErrors,
      }),
    );
  },
  { modelPort, encoder },
);
