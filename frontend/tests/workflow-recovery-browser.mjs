import assert from "node:assert/strict";
import { chromium } from "@playwright/test";

const [root, owner, taskId] = process.argv.slice(2);
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage();
page.setDefaultTimeout(8000);
try {
  const address = root + "/app/tasks/" + taskId;
  await page.goto(address);
  await page.getByPlaceholder("your@email.com").fill(owner);
  await page
    .getByPlaceholder("请输入你的密码")
    .fill(process.env.AGENTCORE_BROWSER_PASSWORD);
  await page.getByRole("button", { name: "登录工作空间" }).click();
  await page.waitForURL(address);
  await page.getByRole("button", { name: "安全恢复", exact: true }).click();
  const steps = page.getByRole("region", { name: "工作流步骤" });
  await steps.getByText("analyze 已复用", { exact: true }).waitFor();
  await steps
    .getByRole("button", { name: /来源 第 1 次/ })
    .nth(1)
    .click();
  await steps.getByText("analyze 已提交", { exact: true }).waitFor();
  await page.getByLabel("执行次数").selectOption("2");
  await page.reload();
  await steps.getByText("analyze 已复用", { exact: true }).waitFor();
  console.log("RECOVERY_REPLAYED");

  await steps.getByText("validate 已提交", { exact: true }).waitFor();
  await page.getByText("result [REDACTED]", { exact: true }).waitFor();
  assert.equal(await steps.getByText("已复用", { exact: true }).count(), 2);
  assert.equal(await steps.getByText("1 / 40", { exact: true }).count(), 1);
} finally {
  await browser.close();
}
