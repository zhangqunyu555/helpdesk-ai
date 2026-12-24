// Real React → loopback HTTP → FastAPI → temporary SQLite. Local model only when explicitly selected.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");

const { createInterface } = require("node:readline");
const path = require("node:path");

const root = path.resolve(__dirname, "../..");
const button = (p, name) => p.getByRole("button", { name, exact: true });
const waitText = (p, text) =>
  p.getByText(text, { exact: false }).first().waitFor();
const shot = async (p, file) => {
  if (!process.env.DESK_SHOTS) return;
  // A sticky sidebar follows the last click into the middle of full-page captures.
  const position = await p.evaluate(() => {
    const previous = { top: window.scrollY, left: window.scrollX };
    window.scrollTo({ top: 0, left: 0, behavior: "instant" });
    return previous;
  });
  try {
    await p.screenshot({
      path: path.join(process.env.DESK_SHOTS, file + ".png"),
      fullPage: true,
      animations: "disabled",
    });
  } finally {
    await p.evaluate(
      (offset) => window.scrollTo({ ...offset, behavior: "instant" }),
      position,
    );
  }
};
async function run(test, { modelPort, encoder } = {}) {
  const server = spawn(
    encoder?.python || path.join(root, ".venv/bin/python"),
    [
      "-B",
      "scripts/local_demo.py",
      ...(encoder ? ["--encoder", encoder.directory] : []),
      ...(modelPort === undefined ? [] : ["--model-port", String(modelPort)]),
    ],
    { cwd: root, stdio: ["ignore", "pipe", "inherit"] },
  );
  const lines = createInterface({ input: server.stdout });
  const firstLine = new Promise((resolve, reject) => {
    lines.on("line", (s) => {
      if (s.startsWith("http://127.0.0.1:")) resolve(s);
    });
    server.on("error", reject);
    server.on("exit", () => reject(new Error("demo exited before listening")));
  });

  let browser;
  try {
    const url = await firstLine;
    browser = await chromium.launch(
      process.env.DESK_CHROME
        ? { channel: process.env.DESK_CHROME, headless: true }
        : { headless: true },
    );
    await test(browser, url);
  } finally {
    if (browser) await browser.close();
    lines.close();
    if (server.exitCode === null) server.kill("SIGINT");
  }
}
module.exports = { button, waitText, shot, run };
