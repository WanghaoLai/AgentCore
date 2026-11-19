// Called by test_platform_mysql.py with a disposable database and controlled provider.
import { chromium } from '@playwright/test';
import assert from 'node:assert/strict';
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
const page = await context.newPage();
const errors = [];
page.on('pageerror', error => errors.push(error.message));
const root = process.argv[2];
const email = process.argv[3];
const password = process.env.AGENTCORE_BROWSER_PASSWORD;
try {
  await page.goto(`${root}/app/login`);
  await page.getByPlaceholder('your@email.com').fill(email);
  await page.getByPlaceholder('请输入你的密码').fill(password);
  await page.getByRole('button', { name: '登录工作空间' }).click();
  await page.waitForURL('**/app/workbench');
  await page.locator('.chat-message.assistant').first().waitFor();
  assert.equal(await page.locator('.chat-message.assistant').count(), 2);
  await page.getByPlaceholder('输入你的任务或问题，让我们一起开始…').fill('浏览器端联调');
  const completed = page.waitForResponse(response => response.url().endsWith('/api/v1/chat/stream') && response.status() === 200);
  await page.getByRole('button', { name: '发送消息' }).click();
  await completed;
  await page.waitForFunction(() => document.querySelectorAll('.chat-message.assistant').length === 3 && document.querySelectorAll('.chat-message.assistant')[2].textContent.includes('你好 [REDACTED]') && !document.querySelector('button[aria-label="停止生成"]'));
  await page.reload();
  await page.locator('.chat-message.assistant').nth(2).waitFor();
  assert.match(await page.locator('.chat-message.assistant').nth(2).innerText(), /你好 \[REDACTED\]/);
  assert.doesNotMatch(await page.locator('.conversation').innerText(), /credential-known/);
  // Real model configuration UI: saved secrets never arrive in the form.
  await page.goto(`${root}/app/models`);
  await page.getByRole('button', {name:'编辑 测试模型'}).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByPlaceholder('已配置，留空保持原密钥；输入新值可更换').waitFor();
  assert.equal(await dialog.getByPlaceholder('已配置，留空保持原密钥；输入新值可更换').inputValue(), '');
  await dialog.getByRole('button', {name:'获取模型'}).click();
  await dialog.getByText('已获取 1 个模型', {exact:false}).waitFor();
  await dialog.getByRole('button', {name:'测试连接', exact:true}).click();
  await dialog.getByText('连接成功：所选模型已完成一次生成请求。').waitFor();
  assert.doesNotMatch(await dialog.innerText(), /credential-known|must-not-escape/);
  await dialog.getByRole('button', {name:'保存配置'}).click();
  await dialog.waitFor({state:'hidden'});
  await page.reload();
  await page.getByRole('button', {name:'编辑 测试模型'}).waitFor();
  assert.match(await page.locator('.management-table').innerText(), /••••nown/);
  const cookies = await context.cookies();
  assert.equal(cookies.find(cookie => cookie.name === 'agentcore_access')?.httpOnly, true);
  assert.equal(await page.evaluate(() => localStorage.getItem('access_token')), null);
  assert.deepEqual(errors, []);
  if (process.env.AGENTCORE_BROWSER_SCREENSHOT) await page.screenshot({ path: process.env.AGENTCORE_BROWSER_SCREENSHOT, fullPage: true });
  console.log('Browser login -> persisted history -> real SDK SSE -> reload passed');
} finally {
  await context.close();
  await browser.close();
}
