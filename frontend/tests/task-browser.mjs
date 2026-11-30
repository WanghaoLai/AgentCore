import assert from "node:assert/strict";
import { chromium } from "@playwright/test";

const [root, owner, viewer, recoveryId, agentId, reviewId] =
  process.argv.slice(2);
const password = process.env.AGENTCORE_BROWSER_PASSWORD;
const expired = process.env.AGENTCORE_EXPIRED_TOKEN;
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
});
const page = await context.newPage();
page.setDefaultTimeout(8000);
page.setDefaultNavigationTimeout(8000);
const errors = [];
page.on("pageerror", (error) => errors.push(error.message));

async function signIn(target, email, destination) {
  await target.getByPlaceholder("your@email.com").fill(email);
  await target.getByPlaceholder("请输入你的密码").fill(password);
  await target.getByRole("button", { name: "登录工作空间" }).click();
  await target.waitForURL(destination);
}

try {
  await page.goto(`${root}/app/tasks`);
  await page.waitForURL(
    (url) =>
      url.pathname === "/app/login" &&
      url.searchParams.get("redirect") === "/tasks",
  );
  await signIn(page, owner, "**/app/tasks");
  await page.getByLabel("状态", { exact: true }).selectOption("queued");
  await page.getByRole("link", { name: /取消目标/ }).click();
  await page.getByRole("button", { name: "取消任务", exact: true }).click();
  await page.getByRole("button", { name: "确认取消", exact: true }).click();
  await page
    .getByRole("region", { name: "任务状态" })
    .getByText("已取消", { exact: true })
    .waitFor();

  await page
    .getByRole("navigation")
    .getByRole("link", { name: "任务中心" })
    .click();
  await page.getByRole("button", { name: "新建任务", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Agent", { exact: true }).selectOption(agentId);
  await dialog.getByLabel("任务内容").fill("浏览器后台任务");
  await dialog.getByRole("button", { name: "提交任务" }).click();
  await page.waitForURL("**/app/tasks/*");
  const id = page.url().split("/").at(-1);
  console.log(`SUBMITTED ${JSON.stringify(id)}`);

  await page.getByText("可重放的执行输出", { exact: true }).waitFor();
  await page.reload();
  await page.getByText("可重放的执行输出", { exact: true }).waitFor();
  assert.equal(
    await page.getByText("可重放的执行输出", { exact: true }).count(),
    1,
  );
  console.log("REPLAYED");

  await page.getByText("MySQL 已提交的最终回答", { exact: true }).waitFor();
  assert.equal(
    await page.getByText("可重放的执行输出", { exact: true }).count(),
    0,
  );
  await page
    .getByRole("region", { name: "执行记录" })
    .getByText("a".repeat(32), { exact: true })
    .waitFor();
  await page.getByText("fixture:browser_read", { exact: true }).waitFor();
  assert.match(
    await page.locator(".tool-receipt").innerText(),
    /凭据 ID [0-9a-f-]{36}/,
  );
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
    true,
  );
  await page.setViewportSize({ width: 1440, height: 900 });

  const streamUrl = `**/api/v1/tasks/${id}/events`;
  await page.route(
    streamUrl,
    async (route) => {
      await route.continue({
        headers: {
          ...route.request().headers(),
          authorization: `Bearer ${expired}`,
        },
      });
    },
    { times: 1 },
  );
  await page.reload();
  await page.waitForURL(
    (url) =>
      url.pathname === "/app/login" &&
      url.searchParams.get("redirect") === `/tasks/${id}`,
  );
  await signIn(page, owner, `**/app/tasks/${id}`);
  await page.getByText("MySQL 已提交的最终回答", { exact: true }).waitFor();

  await page.goto(`${root}/app/tasks/${recoveryId}`);
  await page
    .getByRole("region", { name: "任务状态" })
    .getByText("待核对", { exact: true })
    .waitFor();
  await page.getByRole("button", { name: "安全重试", exact: true }).click();
  await page.getByText("第 2 次 / 最多 2 次", { exact: true }).waitFor();
  await page.getByLabel("执行次数").selectOption("1");
  await page
    .getByRole("region", { name: "执行记录" })
    .getByText("已中断", { exact: true })
    .waitFor();
  await page.getByRole("region", { name: "人工核对记录" }).waitFor();

  await page.goto(`${root}/app/tasks/${reviewId}`);
  const closeReview = page.getByRole("button", {
    name: "结束人工核对",
    exact: true,
  });
  const reviewHistory = page.getByRole("region", { name: "人工核对记录" });
  await closeReview.click();
  await page.getByText(/外部影响仍可能未知/).waitFor();
  await page.getByRole("button", { name: "返回", exact: true }).click();
  assert.equal(await reviewHistory.count(), 0);
  await closeReview.click();
  await page.getByRole("button", { name: "确认结束", exact: true }).click();
  await reviewHistory.getByText(/结束核对/).waitFor();
  await closeReview.waitFor({ state: "hidden" });
  await page
    .getByRole("region", { name: "最近动态" })
    .getByText(/核对已结束 第 1 次/)
    .waitFor();
  await page.reload();
  await reviewHistory.getByText(/结束核对/).waitFor();

  const viewerContext = await browser.newContext();
  const viewerPage = await viewerContext.newPage();
  await viewerPage.goto(`${root}/app/tasks`);
  await signIn(viewerPage, viewer, "**/app/tasks");
  await viewerPage.getByText("还没有后台任务", { exact: true }).waitFor();
  assert.equal(
    await viewerPage.getByRole("button", { name: "新建任务" }).count(),
    0,
  );
  await viewerPage.goto(`${root}/app/tasks/${id}`);
  await viewerPage
    .getByText("任务不存在或当前账号不可访问。", { exact: true })
    .waitFor();
  await viewerContext.close();
  assert.deepEqual(errors, []);
} catch (error) {
  console.error("Task browser state", page.url(), errors);
  throw error;
} finally {
  await context.close();
  await browser.close();
}
