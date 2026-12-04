import assert from "node:assert/strict";
import { chromium } from "@playwright/test";

const [root, owner, agentId, taskId] = process.argv.slice(2);
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1330, height: 850 } });
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));
page.setDefaultTimeout(20000);

try {
  const base = root + "/app/tasks";
  await page.goto(taskId ? `${base}/${taskId}` : base);
  await page.getByPlaceholder("your@email.com").fill(owner);
  await page
    .getByPlaceholder("请输入你的密码")
    .fill(process.env.AGENTCORE_BROWSER_PASSWORD);
  await page.getByRole("button", { name: "登录工作空间" }).click();
  if (taskId) {
    await page.waitForURL(`${base}/${taskId}`);
    await page.getByRole("button", { name: "安全恢复", exact: true }).click();
    await page.getByText("核验引用证据 已复用", { exact: true }).waitFor();
  } else {
    await page.waitForURL(base);
    await page.getByRole("button", { name: "新建任务", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Agent", { exact: true }).selectOption(agentId);
    await dialog
      .getByLabel("执行方式")
      .selectOption({ label: "企业知识研究 · v1" });
    await dialog
      .getByLabel("研究主题")
      .fill(
        "比较 Atlas v1.4 正式批量导入规范和旧培训记录的每批行数上限，并列出原文依据。可分别搜索「正式接口限制」和「培训讲义」。",
      );
    await dialog.getByRole("button", { name: "提交任务" }).click();
    await page.waitForURL("**/app/tasks/*");
  }
  console.log("READY " + page.url().split("/").at(-1));

  await page
    .getByRole("heading", { name: "企业知识研究", exact: true })
    .waitFor();
  await page.getByText("生成研究报告 已提交", { exact: true }).waitFor();
  await page
    .getByRole("region", { name: "研究结论摘要" })
    .getByText(/资料存在待研判的冲突/)
    .waitFor();
  const artifacts = page.getByRole("region", { name: "交付产物" });
  await artifacts
    .getByText(/核验引用证据 · 第 1 次执行/)
    .first()
    .waitFor();
  await artifacts
    .getByText(new RegExp(`生成研究报告 · 第 ${taskId ? 2 : 1} 次执行`))
    .waitFor();
  assert.equal(await artifacts.getByRole("listitem").count(), 3);
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    artifacts
      .getByRole("button", { name: "下载 report.md", exact: true })
      .click(),
  ]);
  assert.equal(download.suggestedFilename(), "report.md");
  const stream = await download.createReadStream();
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  const text = Buffer.concat(chunks).toString("utf8");
  assert.match(text, /企业知识研究报告/);
  assert.match(text, /2,000/);
  assert.match(text, /5,000/);
  assert.match(text, /语义充分性需要人工判断/);
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
