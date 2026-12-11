import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { join, relative } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import type { APIRequestContext, Page } from '@playwright/test';
import { test, expect } from '../fixtures/application.js';
import { projectFor } from '../fixtures/project.js';
import { createChapter, createVolume } from '../fixtures/resources.js';
import { documents, externalEdit, readMarkdown } from '../fixtures/storage.js';
import { button, dialog, editor, text, writeBody } from '../fixtures/ui.js';

const model = 'openai-codex/gpt-6.2-sol';
const live = process.env.WORKBENCH_AGENT_E2E_LIVE === '1';
const agentUrl = '/api/v1/agents';
const id = () => randomUUID().replaceAll('-', '');
const projectId = (page: Page) => new URL(page.url()).pathname.split('/')[2];
const tabBar = (page: Page) => page.getByRole('navigation', { name: '已打开的文档' });
const chat = (page: Page) => page.getByRole('main', { name: 'Agent 聊天工作区' });

async function api(request: APIRequestContext, base: string, project: string, path: string) {
  const response = await request.get(`${base}${agentUrl}${path}`, { headers: { 'X-Workbench-Agent': '1', 'X-Project-Id': project } });
  expect(response.status(), path).toBe(200);
  return response.json();
}

// Only fixtures write to this isolated app SQLite database; HTTP/history/SSE are the real FastAPI handlers.
function records(root: string, insert: (db: DatabaseSync) => void) {
  const db = new DatabaseSync(join(root, 'app-state', 'agents.sqlite3'));
  try {
    db.exec('PRAGMA busy_timeout=2000; BEGIN IMMEDIATE');
    insert(db);
    db.exec('COMMIT');
  } finally { db.close(); }
}

function historyFiller(db: DatabaseSync, sid: string, task: string | null, count: number) {
  const add = db.prepare('INSERT INTO events(sid,task,time,kind,data) VALUES (?,?,?,?,?)');
  for (let i = 0; i < count; i++) add.run(sid, task, new Date().toISOString(), 'notice', JSON.stringify({ text: `历史分页样本 ${i}` }));
}

async function draftChapter(page: Page, directory: string) {
  await createVolume(page, '测试分卷');
  await createChapter(page, '测试分卷', '潮声手稿');
  await button(page, '设置').click();
  await dialog(page, '工作台设置').getByRole('checkbox', { name: '自动保存正文' }).uncheck();
  await button(dialog(page, '工作台设置'), '关闭弹窗').click();
  await writeBody(page, '潮声手稿', '浏览器未保存的手稿');
  return (await documents(directory, 'chapters'))[0];
}
test.beforeEach(({ page }) => page.setDefaultNavigationTimeout(25_000));

test('Agent：真实 HTTP 历史分页、过期审批不复活、安全富文本和 V1 共享草稿', async ({ page, request, app }, testInfo) => {
  const root = await projectFor(page, app);
  const pid = projectId(page), sid = id(), tid = id();
  const chapter = await draftChapter(page, root);
  const path = relative(root, chapter.path).replaceAll('\\', '/');
  const stamp = new Date().toISOString();
  const markdown = `## 已保存的回复\n\n| 替换 | 建议 |\n| --- | --- |\n| 潮声 | 保留 |\n\n$x^2$\n\n[打开潮声手稿](${path}#L1)\n\n[不安全链接](javascript:alert%281%29)\n\n<img alt="不可信标记" src="https://example.invalid/leak">`;
  expect(await api(request, app.url, pid, '/sessions')).toEqual([]);
  records(app.root, db => {
    db.prepare('INSERT INTO sessions(id,project_id,provider,cwd,title,group_name,status,state_key,config,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?)')
      .run(sid, pid, 'omp', root, '历史章节讨论', '第一卷', 'closed', sid, '{}', stamp, stamp);
    db.prepare('INSERT INTO tasks(id,sid,status,created,started,finished) VALUES (?,?,?,?,?,?)').run(tid, sid, 'completed', stamp, stamp, stamp);
    const event = db.prepare('INSERT INTO events(sid,task,time,kind,data) VALUES (?,?,?,?,?)');
    const expired = { requestId: 'expired-review', description: '过期审批样本', options: [{ id: 'distinct-deny', label: '过期操作' }], expiresAt: '2000-01-01T00:00:00Z' };
    const seq = event.run(sid, tid, stamp, 'approval.request', JSON.stringify(expired)).lastInsertRowid;
    db.prepare('INSERT INTO approvals(sid,request_id,task,seq,expires,data) VALUES (?,?,?,?,?,?)').run(sid, expired.requestId, tid, seq, expired.expiresAt, JSON.stringify(expired));
    historyFiller(db, sid, tid, 170);
    event.run(sid, tid, stamp, 'message.user', JSON.stringify({ text: '强制分开草稿和磁盘版本', resourceRefs: [], attachments: [] }));
    event.run(sid, tid, stamp, 'message.end', JSON.stringify({ messageId: 'saved-reply', role: 'assistant', text: markdown }));
  });
  const snapshot = await api(request, app.url, pid, `/sessions/${sid}/history?latest=true&limit=160`);
  expect(snapshot.hasEarlier).toBe(true);
  expect(snapshot.pendingApprovals).toEqual([]);
  expect(snapshot.events.some((event: { kind: string }) => event.kind === 'approval.request')).toBe(false);
  // Fail only the first connection; subsequent requests use the real SSE server and its cursor.
  const reconnect = Promise.withResolvers<void>();
  const cursors: string[] = [];
  await page.route(`**${agentUrl}/sessions/${sid}/events?*`, async route => {
    cursors.push(new URL(route.request().url()).searchParams.get('after') ?? '');
    if (cursors.length === 1) await route.abort('internetdisconnected');
    else { await reconnect.promise; await route.continue(); }
  });

  await button(page, 'Agent').click();
  await page.getByRole('button', { name: /历史章节讨论.*已关闭/ }).click();
  await expect(chat(page).getByRole('heading', { name: '历史章节讨论' })).toBeVisible();
  await expect(chat(page).getByRole('heading', { name: '已保存的回复' })).toBeVisible();
  await expect(chat(page).getByRole('cell', { name: '保留' })).toBeVisible();
  await expect(chat(page).locator('.katex')).toBeVisible();
  await expect(chat(page).getByRole('link', { name: '不安全链接' })).toHaveCount(0);
  await expect(chat(page).getByAltText('不可信标记')).toHaveCount(0);
  await expect(page.locator('.work-inspector')).toHaveCount(0);
  await expect(tabBar(page).getByTitle('潮声手稿', { exact: true })).toBeVisible();
  await expect(button(tabBar(page), '历史章节讨论')).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('agent-light.png') });
  await button(page, '切换主题').click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(chat(page).getByRole('heading', { name: '已保存的回复' })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('agent-dark.png') });

  const transcript = chat(page).getByRole('region', { name: '聊天与执行记录' });
  await transcript.press('Home');
  await expect(button(chat(page), '查看最新')).toBeVisible();
  await expect(chat(page).getByRole('status').filter({ hasText: '会话事件流断开' })).toBeVisible();
  records(app.root, db => {
    db.prepare('INSERT INTO events(sid,task,time,kind,data) VALUES (?,?,?,?,?)')
      .run(sid, tid, stamp, 'text.delta', JSON.stringify({ messageId: 'reconnect', text: '断线时写入的回复' }));
  });
  reconnect.resolve();
  await expect(chat(page).getByText('断线时写入的回复', { exact: true })).toHaveCount(1);
  expect(cursors).toEqual([String(snapshot.asOfSeq), String(snapshot.asOfSeq)]);
  await expect.poll(() => transcript.evaluate(el => el.scrollTop)).toBeLessThan(50);

  await button(chat(page), '加载更早记录').click();
  await expect(chat(page).getByText('过期审批样本')).toBeAttached();
  await expect(button(page, '过期操作')).toHaveCount(0);
  await expect(button(page, '在分支再生成')).toHaveCount(0);
  const newest = button(chat(page), '查看最新');
  if (await newest.isVisible()) await newest.click();
  await externalEdit(chapter, '另一个编辑器修改的磁盘正文\n');
  await button(chat(page), '打开潮声手稿').click();
  await expect(editor(page)).toHaveText('浏览器未保存的手稿');
  await expect(button(page, '载入磁盘版本')).toBeVisible();
  expect((await readMarkdown(chapter.path)).body.trim()).toBe('另一个编辑器修改的磁盘正文');
  await button(tabBar(page), '历史章节讨论').click();
  const downloaded = page.waitForEvent('download');
  await button(chat(page), '导出 Markdown').click();
  const download = await downloaded;
  expect(download.suggestedFilename()).toBe('历史章节讨论.md');
  expect(await readFile((await download.path())!, 'utf8')).toContain(markdown);

  await text(chat(page), '消息内容').fill('@潮声');
  const picker = chat(page).getByRole('region', { name: '引用小说资源' });
  await picker.getByLabel('资源分类').selectOption('chapters');
  const candidate = picker.getByRole('button', { name: /潮声手稿/ });
  await expect(candidate).toContainText(path);
  await candidate.click();
  await expect(text(chat(page), '消息内容')).toHaveValue('');
  await button(chat(page), '移除引用：潮声手稿').click();
  await expect(chat(page).getByRole('list', { name: '待发送引用和附件' })).toHaveCount(0);
  await button(chat(page), '项目指令').click();
  const instructions = dialog(page, 'OMP 项目指令');
  await expect(instructions.getByText(/尚未创建/)).toBeVisible();
  await text(instructions, '指令内容').fill('# 真实项目指令测试\n');
  await button(instructions, '保存项目指令').click();
  await expect(instructions.getByText(/已保存到磁盘/)).toBeVisible();
  expect(await readFile(join(root, '.omp', 'AGENTS.md'), 'utf8')).toBe('# 真实项目指令测试\n');
});

test('Agent：全新项目默认 Antigravity，不可用时不改选其他适配器', async ({ page, request, app }) => {
  await projectFor(page, app);
  const pid = projectId(page);
  const preferences = { defaultProvider: null, effectiveDefaultProvider: 'agy' };
  expect(await api(request, app.url, pid, '/preferences?scope=global')).toEqual(preferences);
  expect(await api(request, app.url, pid, '/preferences?scope=project')).toEqual(preferences);
  // Control executable discovery only. Creating a session does not launch the executable.
  records(app.root, db => {
    const install = db.prepare('INSERT INTO executables(provider, path) VALUES (?, ?)');
    install.run('agy', join(app.root, 'missing-agy.exe'));
    install.run('omp', process.execPath);
  });
  await button(page, 'Agent').click();
  await button(page, '新建会话').click();
  const create = dialog(page, '新建 Agent 会话');
  const adapter = create.getByLabel('Agent 适配器');
  await expect(adapter.locator('option[value="omp"]')).toBeEnabled();
  await expect(create.getByText(/默认 Agent（Antigravity）不可用，请选择其他适配器/)).toBeVisible();
  await expect(adapter).toHaveValue('');
  await expect(button(create, '创建会话')).toBeDisabled();
  expect(await api(request, app.url, pid, '/sessions')).toEqual([]);
  await button(create, '取消').click();

  const installed = await request.put(`${app.url}${agentUrl}/providers/agy/executable`, {
    headers: { 'X-Workbench-Agent': '1' }, data: { path: process.execPath },
  });
  expect(installed.ok()).toBe(true);
  await page.reload();
  await button(page, '新建会话').click();
  await expect(adapter).toHaveValue('agy');
  await text(create, '会话名称').fill('默认 Agent 会话');
  await button(create, '创建会话').click();
  await expect(chat(page).getByRole('heading', { name: '默认 Agent 会话' })).toBeVisible();
  const sid = new URL(page.url()).searchParams.get('session');
  expect(await api(request, app.url, pid, `/sessions/${sid}`)).toMatchObject({
    provider: 'agy', connected: false, hasNativeSession: false,
  });
  expect(await api(request, app.url, pid, '/preferences?scope=project')).toEqual(preferences);
});

test('Agent：真实全局和项目默认设置、会话创建分组检索和归档', async ({ page, request, app }) => {
  await projectFor(page, app);
  const pid = projectId(page);
  const providers: { id: string; available: boolean }[] = await api(request, app.url, pid, '/providers');
  await button(page, 'Agent').click();
  await button(page.getByRole('complementary', { name: 'Agent 会话侧边栏' }), 'Agent 设置').click();
  const settings = dialog(page, '工作台设置');
  await settings.getByLabel('默认 Agent', { exact: true }).selectOption('codex');
  await button(settings, '保存默认 Agent').click();
  await expect(settings.getByText(/当前有效：Codex/)).toBeVisible();
  await button(settings, '当前项目').click();
  await expect(settings.getByLabel('默认 Agent', { exact: true })).toHaveValue('');
  await expect(settings.getByText(/当前有效：Codex/)).toBeVisible();
  await settings.getByLabel('默认 Agent', { exact: true }).selectOption('omp');
  await button(settings, '保存默认 Agent').click();
  await expect(settings.getByText(/当前有效：OMP/)).toBeVisible();
  await button(settings, '恢复默认 Agent').click();
  await expect(settings.getByText(/当前有效：Codex/)).toBeVisible();
  await button(settings, '关闭弹窗').click();
  await button(page, '新建会话').click();
  const create = dialog(page, '新建 Agent 会话');
  if (providers.some(provider => provider.id === 'codex' && provider.available)) await expect(create.getByLabel('Agent 适配器')).toHaveValue('codex');
  else {
    await expect(create.getByText(/默认 Agent（Codex）不可用/)).toBeVisible();
    await expect(button(create, '创建会话')).toBeDisabled();
  }
  const available = providers.find(provider => provider.available);
  if (!available) return; // Preferences remain covered when no CLI is installed.
  await create.getByLabel('Agent 适配器').selectOption(available.id);
  await text(create, '会话名称').fill('初次讨论');
  await text(create, '分组').fill('设定');
  await button(create, '创建会话').click();
  await expect(chat(page).getByRole('heading', { name: '初次讨论' })).toBeVisible();
  const sid = new URL(page.url()).searchParams.get('session');
  expect(await api(request, app.url, pid, `/sessions/${sid}`)).toMatchObject({ connected: false, status: 'idle' });
  await button(page, '会话操作：初次讨论').click();
  await page.getByRole('menuitem', { name: '重命名与分组' }).click();
  const rename = dialog(page, '重命名与分组');
  await text(rename, '会话名称').fill('潮汐提纲');
  await text(rename, '分组').fill('第二卷');
  await button(rename, '保存').click();
  await expect(chat(page).getByRole('heading', { name: '潮汐提纲' })).toBeVisible();
  await page.getByRole('searchbox', { name: '搜索会话' }).fill('未匹配内容');
  await expect(page.getByText('没有匹配的会话。')).toBeVisible();
  await page.getByRole('searchbox', { name: '搜索会话' }).fill('潮汐');
  await button(page, '会话操作：潮汐提纲').click();
  await page.getByRole('menuitem', { name: '归档会话', exact: true }).click();
  await expect(page.getByText('会话已归档，取消归档后继续。')).toBeVisible();
  await page.getByRole('checkbox', { name: '已归档' }).check();
  await button(page, '会话操作：潮汐提纲').click();
  await page.getByRole('menuitem', { name: '取消归档' }).click();
  await expect(page.getByText('会话已归档，取消归档后继续。')).toHaveCount(0);
});

test('Agent live：OMP 6.2-sol 原生回复、刷新前分页外审批、关闭标签不停止', async ({ page, request, app }, testInfo) => {
  test.skip(!live, 'Requires an authorized local OMP CLI; opt in with WORKBENCH_AGENT_E2E_LIVE=1.');
  test.setTimeout(125_000);
  const root = await projectFor(page, app);
  const pid = projectId(page);
  const chapter = await draftChapter(page, root);
  const path = relative(root, chapter.path).replaceAll('\\', '/');
  await button(page, 'Agent').click();
  await button(page, '新建会话').click();
  const create = dialog(page, '新建 Agent 会话');
  await create.getByLabel('Agent 适配器').selectOption('omp');
  await text(create, '会话名称').fill('真实 OMP 验收');
  await button(create, '创建会话').click();
  await expect(chat(page).getByRole('heading', { name: '真实 OMP 验收' })).toBeVisible();
  const url = new URL(page.url()), sid = url.searchParams.get('session')!;
  const endpoint = `/sessions/${sid}`;
  await button(chat(page), '模型与思考').click();
  const config = dialog(page, '会话模型与其他设置');
  await config.getByText('自定义模型 ID', { exact: true }).click();
  await text(config, '自定义模型').fill(model);
  await config.getByLabel('思考强度', { exact: true }).selectOption('low');
  await button(config, '保存会话配置').click();
  await expect(config.getByText('已保存', { exact: true })).toBeVisible();
  await button(config, '关闭弹窗').click();
  expect(await api(request, app.url, pid, `${endpoint}/settings`)).toMatchObject({ values: { model, thinking: 'low' } });

  const marker = `BROWSER_SOL_${id().slice(0, 10)}`;
  const requests: string[] = [];
  page.on('request', req => { if (req.method() === 'POST' && req.url().includes(`${agentUrl}${endpoint}`)) requests.push(new URL(req.url()).pathname); });
  await text(chat(page), '消息内容').fill(`Do not use tools. Return these exact three lines as raw Markdown, without code fences:\n\n${marker}\n\n$x^2$\n\n[打开潮声手稿](${path})`);
  await button(chat(page), '发送').click();
  await expect(chat(page).getByRole('region', { name: 'Agent 回应' }).getByText(marker, { exact: true })).toBeVisible({ timeout: 42_000 });
  await expect(chat(page).getByText(/^本轮已完成/)).toBeAttached({ timeout: 12_000 });
  const initial = await api(request, app.url, pid, `${endpoint}/history?latest=true`);
  expect(initial.events.some((event: { kind: string; data: { text?: string } }) => event.kind === 'text.delta' && event.data.text)).toBe(true);
  await expect(chat(page).locator('.katex')).toBeVisible();
  await button(chat(page), '打开潮声手稿').click();
  await expect(editor(page)).toHaveText('浏览器未保存的手稿');
  await button(tabBar(page), '真实 OMP 验收').click();

  await text(chat(page), '消息内容').fill('Call the write tool now to create exactly never-approved.txt in the current directory with content SAFE_E2E. Do not use other tools. After approval is denied, do not try again, just acknowledge the denial.');
  await button(chat(page), '发送').click();
  await expect(chat(page).getByText('等待原生审批', { exact: true })).toBeVisible({ timeout: 42_000 });
  const pending = await api(request, app.url, pid, `${endpoint}/history?latest=true`);
  expect(pending.pendingApprovals).toHaveLength(1);
  const approval: { taskId: string; requestId: string; options: { id: string; label: string }[] } = pending.pendingApprovals[0];
  const deny = approval.options.find(option => /deny|拒绝/i.test(option.label));
  expect(deny, JSON.stringify(approval.options)).toBeDefined();
  await tabBar(page).getByTitle('潮声手稿', { exact: true }).click();
  await externalEdit(chapter, '原生审批等待期间的外部磁盘版本\n');
  await expect(button(page, '载入磁盘版本')).toBeVisible();
  await expect(editor(page)).toHaveText('浏览器未保存的手稿');
  await button(tabBar(page), '关闭：真实 OMP 验收').click();
  expect(await api(request, app.url, pid, endpoint)).toMatchObject({ status: 'waiting_approval', activeTaskId: approval.taskId, connected: true });
  expect(requests.filter(path => /\/(stop|close)$/.test(path))).toEqual([]);

  // Add only pagination filler, not a fake approval: the original runtime slot remains active.
  records(app.root, db => historyFiller(db, sid, approval.taskId, 165));
  const latest = await api(request, app.url, pid, `${endpoint}/history?latest=true&limit=160`);
  expect(latest.hasEarlier).toBe(true);
  expect(latest.events.some((event: { kind: string }) => event.kind === 'approval.request')).toBe(false);
  expect(latest.pendingApprovals.map((item: { requestId: string }) => item.requestId)).toEqual([approval.requestId]);
  // A second page simulates a refresh without discarding the first page's uncommitted V1 draft.
  const fresh = await page.context().newPage();
  try {
    await fresh.goto(url.href);
    const choice = button(chat(fresh), deny!.label);
    await expect(choice).toBeVisible();
    await fresh.reload();
    await expect(choice).toBeEnabled();
    await fresh.screenshot({ path: testInfo.outputPath('agent-live-approval.png') });
    const answered = fresh.waitForResponse(res => res.url().includes(`${endpoint}/approvals/`) && res.request().method() === 'POST');
    await choice.click();
    const response = await answered;
    expect(response.status()).toBe(204);
    expect(response.request().postDataJSON()).toEqual({ optionId: deny!.id });
    await expect(choice).toHaveCount(0);
    await button(chat(fresh), '加载更早记录').click();
    await expect(chat(fresh).getByText(/审批 · (denied|selected)/)).toBeAttached();
    await expect(choice).toHaveCount(0);
    await expect.poll(async () => (await api(request, app.url, pid, `${endpoint}/tasks`)).find((task: { id: string }) => task.id === approval.taskId)?.finishedAt, { timeout: 25_000 }).toBeTruthy();
    await expect(readFile(join(root, 'never-approved.txt'))).rejects.toMatchObject({ code: 'ENOENT' });
    await button(chat(fresh), '关闭进程').click();
    await button(dialog(fresh, '关闭原生进程？'), '关闭进程').click();
    await expect(chat(fresh).getByText('原生未连接', { exact: true })).toBeVisible();
  } finally { await fresh.close(); }
  expect((await readMarkdown(chapter.path)).body.trim()).toBe('原生审批等待期间的外部磁盘版本');
});
