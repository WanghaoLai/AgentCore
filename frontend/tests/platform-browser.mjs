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
  // Task 2.10: actual management APIs, MCP/Skill selection and governed SDK SSE.
  await page.goto(`${root}/app/capabilities`);
  await page.getByText('安全准入生效，执行优化已启用', {exact:true}).waitFor();
  await page.getByRole('tab', {name:'工作空间管理'}).click();
  await page.getByRole('button', {name:'登记知识服务', exact:true}).click();
  await page.getByRole('dialog', {name:'登记 MCP 服务'}).getByRole('button', {name:'登记服务', exact:true}).click();
  await page.getByRole('dialog', {name:'登记 MCP 服务'}).waitFor({state:'hidden'});
  await page.getByRole('button', {name:'发布技能 business-research', exact:true}).click();
  await page.getByText('已发布', {exact:true}).waitFor();
  await page.getByRole('button', {name:'新建技能', exact:true}).click();
  const newSkill = page.getByRole('dialog', {name:'新建自定义技能'});
  await newSkill.getByPlaceholder('meeting-summary').fill('meeting-summary');
  await newSkill.getByLabel('简介').fill('生成会议纪要。');
  await newSkill.getByLabel('技能正文').fill('## 行动项\n\n仅输出已确认的会议行动项');
  await newSkill.getByRole('button', {name:'预览', exact:true}).click();
  await newSkill.getByRole('heading', {name:'行动项', exact:true}).waitFor();
  if (process.env.AGENTCORE_BROWSER_SCREENSHOT) {
    await page.screenshot({path:process.env.AGENTCORE_BROWSER_SCREENSHOT.replace('.png','-custom-skill.png'),fullPage:true,animations:'disabled'});
  }
  await newSkill.getByRole('button', {name:'保存草稿', exact:true}).click();
  await newSkill.waitFor({state:'hidden'});
  const customRow = page.getByRole('listitem').filter({has:page.getByRole('button',{name:'编辑技能 meeting-summary',exact:true})});
  await customRow.getByText('草稿', {exact:true}).waitFor();
  await customRow.getByRole('button', {name:'编辑技能 meeting-summary', exact:true}).click();
  const editSkill = page.getByRole('dialog', {name:'编辑自定义技能'});
  await editSkill.getByRole('button', {name:'保存并发布', exact:true}).click();
  await editSkill.waitFor({state:'hidden'});
  await customRow.getByText('已发布', {exact:true}).waitFor();
  await page.getByRole('button', {name:'登记知识服务', exact:true}).click();
  const registration = page.getByRole('dialog', {name:'登记 MCP 服务'});
  await registration.getByLabel('服务名称').fill('待删除的知识服务');
  await registration.getByRole('button', {name:'登记服务', exact:true}).click();
  await registration.waitFor({state:'hidden'});
  await page.getByRole('tab', {name:'Agent 配置'}).click();
  const skill = page.getByRole('checkbox', {name:'选择技能 business-research', exact:true});
  await skill.waitFor();
  await page.getByRole('checkbox', {name:'选择服务 业务知识服务', exact:true}).check();
  const removable = page.getByRole('checkbox', {name:'选择服务 待删除的知识服务', exact:true});
  await removable.check();
  await skill.check();
  await page.getByRole('checkbox', {name:'选择技能 meeting-summary', exact:true}).check();
  await page.getByRole('button', {name:'保存 Agent 能力', exact:true}).click();
  await page.waitForFunction(() => document.querySelector('.capability-grid')?.textContent.includes('可用 · $business-research'));
  await page.getByRole('tab', {name:'工作空间管理'}).click();
  const remove = page.getByRole('button', {name:'删除服务 待删除的知识服务', exact:true});
  await remove.click();
  const confirmation = page.getByRole('dialog', {name:'删除 MCP 服务'});
  await confirmation.getByRole('button', {name:'删除服务', exact:true}).click();
  await remove.waitFor({state:'detached'});
  if (process.env.AGENTCORE_BROWSER_SCREENSHOT) {
    await confirmation.waitFor({state:'hidden'});
    await page.waitForFunction(() => !document.querySelector('.el-message'));
    await page.screenshot({path:process.env.AGENTCORE_BROWSER_SCREENSHOT.replace('.png','-capability-management.png'),fullPage:true});
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await page.screenshot({path:process.env.AGENTCORE_BROWSER_SCREENSHOT.replace('.png','-capability-management-mobile.png'),fullPage:true});
    await page.setViewportSize({width:1440,height:1000});
  }
  await page.getByRole('tab', {name:'Agent 配置'}).click();
  await removable.waitFor({state:'detached'});
  assert.equal(await skill.isChecked(), true);
  if (process.env.AGENTCORE_BROWSER_SCREENSHOT) {
    await page.screenshot({path:process.env.AGENTCORE_BROWSER_SCREENSHOT.replace('.png','-capabilities.png'),fullPage:true});
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await page.screenshot({path:process.env.AGENTCORE_BROWSER_SCREENSHOT.replace('.png','-mobile.png'),fullPage:true});
    await page.setViewportSize({width:1440,height:1000});
  }
  await page.goto(`${root}/app/workbench`);
  async function sendTask(message, expected) {
    await page.getByPlaceholder('输入你的任务或问题，让我们一起开始…').fill(message);
    await page.getByRole('button', {name:'发送消息',exact:true}).click();
    await page.waitForFunction(text => {
      const last = [...document.querySelectorAll('.chat-message.assistant')].at(-1);
      return last?.textContent.includes(text) && !document.querySelector('button[aria-label="停止生成"]');
    }, expected);
  }
  await sendTask('$meeting-summary 自定义纪要验收', '自定义技能已执行');
  await sendTask('$business-research 浏览器研究任务', '研究引用：knowledge://');
  let last = page.locator('.chat-message.assistant').last();
  assert.match(await last.locator('.harness-panel').innerText(), /工具调用 1 \/ 100/);
  assert.match(await last.locator('.tool-timeline').innerText(), /已完成/);
  await sendTask('浏览器权限拒绝', '已拦截');
  last = page.locator('.chat-message.assistant').last();
  assert.match(await last.locator('.harness-panel').innerText(), /工具调用 0 \/ 100/);
  assert.equal(await last.locator('.message-error').count(), 0);
  await sendTask('浏览器循环任务', '检测到重复调用且无新进展');
  await page.reload();
  await page.locator('.chat-message.assistant').last().getByText('检测到重复调用且无新进展，已停止。',{exact:true}).waitFor();
  await page.getByPlaceholder('输入你的任务或问题，让我们一起开始…').fill('浏览器慢任务');
  await page.getByRole('button', {name:'发送消息',exact:true}).click();
  await page.waitForFunction(() => [...document.querySelectorAll('.chat-message.assistant')].at(-1)?.querySelector('.harness-panel')?.textContent.includes('模型尝试 1 / 40'));
  await page.getByRole('button', {name:'停止生成',exact:true}).click();
  await page.locator('.chat-message.assistant').last().getByText('生成已停止，以上内容可能不完整。',{exact:true}).waitFor();
  // A real viewer identity can inspect a shared Agent, but cannot publish/select.
  const viewerContext = await browser.newContext();
  const viewer = await viewerContext.newPage();
  await viewer.goto(`${root}/app/login`);
  await viewer.getByPlaceholder('your@email.com').fill(email.replace(/^owner-/, 'viewer-'));
  await viewer.getByPlaceholder('请输入你的密码').fill(password);
  await viewer.getByRole('button',{name:'登录工作空间'}).click();
  await viewer.waitForURL('**/app/workbench');
  await viewer.goto(`${root}/app/capabilities`);
  await viewer.getByText('当前 Agent 为只读配置。',{exact:true}).waitFor();
  assert.equal(await viewer.getByRole('tab',{name:'工作空间管理',exact:true}).count(),0);
  assert.equal(await viewer.getByRole('checkbox',{name:'选择服务 业务知识服务',exact:true}).isDisabled(),true);
  await viewerContext.close();
  assert.deepEqual(errors, []);
  if (process.env.AGENTCORE_BROWSER_SCREENSHOT) await page.screenshot({ path: process.env.AGENTCORE_BROWSER_SCREENSHOT, fullPage: true });
  console.log('Browser auth/history + governed research/blocked/loop/cancel + capability RBAC passed');
} finally {
  await context.close();
  await browser.close();
}
