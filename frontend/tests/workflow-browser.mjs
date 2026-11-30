import assert from "node:assert/strict";
import { chromium } from "@playwright/test";

const [root, owner, agentId] = process.argv.slice(2);
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
page.setDefaultTimeout(8000);
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));

try {
  await page.goto(root + "/app/tasks");
  await page.getByPlaceholder("your@email.com").fill(owner);
  await page
    .getByPlaceholder("请输入你的密码")
    .fill(process.env.AGENTCORE_BROWSER_PASSWORD);
  await page.getByRole("button", { name: "登录工作空间" }).click();
  await page.waitForURL("**/app/tasks");
  await page.getByRole("button", { name: "新建任务", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Agent", { exact: true }).selectOption(agentId);
  await dialog
    .getByLabel("执行方式")
    .selectOption("prepare-analyze-validate:2");
  await dialog.getByLabel("分析主题").fill("浏览器工作流主题");
  await dialog.getByRole("button", { name: "提交任务" }).click();
  await page.waitForURL("**/app/tasks/*");
  console.log("SUBMITTED " + page.url().split("/").at(-1));

  const workflow = page.getByRole("region", { name: "工作流步骤" });
  await workflow.getByText("1 / 40", { exact: true }).waitFor();
  assert.match(
    await workflow.getByText("analyze 执行中").innerText(),
    /执行中/,
  );
  await page.reload();
  await workflow.getByText("1 / 40", { exact: true }).waitFor();
  console.log("REPLAYED");

  await workflow.getByText("2 / 40", { exact: true }).waitFor();
  await page
    .getByRole("region", { name: "任务状态" })
    .getByText("已完成", { exact: true })
    .waitFor();
  assert.equal(await workflow.getByText("已提交", { exact: true }).count(), 5);
  await page.getByText("result [REDACTED]", { exact: true }).waitFor();
  assert.deepEqual(errors, []);
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
    true,
  );
} finally {
  await browser.close();
}
