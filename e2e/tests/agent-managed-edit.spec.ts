import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { join, relative } from 'node:path';
import type { APIRequestContext } from '@playwright/test';
import { expect, test } from '../fixtures/application.js';
import { createProject } from '../fixtures/project.js';
import { createChapter, createVolume } from '../fixtures/resources.js';
import { documents } from '../fixtures/storage.js';
import { button, dialog, editor, text, writeBody } from '../fixtures/ui.js';

const model = 'openai-codex/gpt-6.2-sol';
const title = '受管章节验收';
const chatTitle = '真实 OMP 单次章节编辑';
const original = 'The harbor bell rang once.';
const retained = 'The lantern beside the door stayed lit.';
const draft = '本地未保存草稿，没有包含在发送给 Agent 的引用中。';

interface Event {
  seq: number;
  taskId: string | null;
  kind: string;
  data: Record<string, unknown>;
}
interface Approval {
  requestId: string;
  taskId: string;
  description: string;
  options: { id: string; label: string }[];
}
interface History { events: Event[]; pendingApprovals: Approval[] }

async function agentGet<T>(request: APIRequestContext, base: string, pid: string, path: string): Promise<T> {
  const response = await request.get(`${base}/api/v1/agents${path}`, { headers: { 'X-Workbench-Agent': '1', 'X-Project-Id': pid } });
  expect(response.status(), `GET ${path}`).toBe(200);
  return response.json();
}

test('Agent native edit：单次批准受管章节，轨迹跳转保留 V1 草稿', async ({ page, request, app }, testInfo) => {
  test.skip(process.env.WORKBENCH_AGENT_E2E_EDIT_LIVE !== '1', 'Requires existing OMP login and 6.2-sol; opt in with WORKBENCH_AGENT_E2E_EDIT_LIVE=1.');
  test.setTimeout(125_000);
  await page.goto(app.url, { timeout: 25_000 });
  const root = await createProject(page, join(app.root, '原生编辑临时小说'));
  const pid = new URL(page.url()).pathname.split('/')[2];
  const tabBar = page.getByRole('navigation', { name: '已打开的文档' });
  const chat = page.getByRole('main', { name: 'Agent 聊天工作区' });
  const marker = `NW_NATIVE_EDIT_${randomUUID().replaceAll('-', '').slice(0, 12).toUpperCase()}`;
  const replacement = `The harbor bell rang twice. ${marker}`;

  const { chapter, before, path } = await test.step('在真实 V1 中保存合成正文并保留不同的未保存草稿', async () => {
    await createVolume(page, '原生编辑验收卷');
    await createChapter(page, '原生编辑验收卷', title);
    await button(page, '设置').click();
    const settings = dialog(page, '工作台设置');
    await settings.getByRole('checkbox', { name: '自动保存正文' }).uncheck();
    await button(settings, '关闭弹窗').click();
    await writeBody(page, title, `${original}\n\n${retained}`);
    await button(page, '保存').click();
    await expect.poll(async () => (await documents(root, 'chapters'))[0]?.body).toBe(`${original}\n\n${retained}`);
    const [chapter] = await documents(root, 'chapters');
    const before = await readFile(chapter.path, 'utf8');
    expect(chapter.metadata).toMatchObject({ title, kind: 'chapter', id: expect.any(String) });
    expect(before).toBe(chapter.header + chapter.body);
    await writeBody(page, title, draft);
    await expect(editor(page)).toHaveText(draft);
    await expect(tabBar.getByTitle(title, { exact: true }).getByLabel('未保存')).toBeVisible();
    expect(await readFile(chapter.path, 'utf8')).toBe(before);
    return { chapter, before, path: relative(root, chapter.path).replaceAll('\\', '/') };
  });

  await button(page, 'Agent').click();
  await button(page, '新建会话').click();
  const create = dialog(page, '新建 Agent 会话');
  await create.getByLabel('Agent 适配器').selectOption('omp');
  await text(create, '会话名称').fill(chatTitle);
  await button(create, '创建会话').click();
  await expect(chat.getByRole('heading', { name: chatTitle })).toBeVisible();
  const sid = new URL(page.url()).searchParams.get('session');
  expect(sid).toBeTruthy();
  const endpoint = `/sessions/${sid}`;
  const history = () => agentGet<History>(request, app.url, pid, `${endpoint}/history?latest=true`);
  await button(chat, '模型与思考').click();
  const config = dialog(page, '会话模型与其他设置');
  await config.getByText('自定义模型 ID', { exact: true }).click();
  await text(config, '自定义模型').fill(model);
  await config.getByLabel('思考强度', { exact: true }).selectOption('low');
  await button(config, '保存会话配置').click();
  await expect(config.getByText('已保存', { exact: true })).toBeVisible();
  await button(config, '关闭弹窗').click();
  expect(await agentGet(request, app.url, pid, `${endpoint}/settings`)).toMatchObject({ effective: { model, thinking: 'low' } });
  const posts: string[] = [];
  page.on('request', outgoing => {
    const pathname = new URL(outgoing.url()).pathname;
    if (outgoing.method() === 'POST' && pathname.startsWith(`/api/v1/agents${endpoint}/`)) posts.push(pathname);
  });

  const textarea = text(chat, '消息内容');
  await textarea.fill(`Open only the existing file ${path}. First, use the native read tool on that one file to obtain the current snapshot hash and anchored line for the native edit tool. Then use native edit exactly once on the same file to replace only this exact sentence:\n${original}\nwith this exact sentence:\n${replacement}\nUse the anchor and snapshot from read. Preserve the YAML front matter, every other line and all existing whitespace. Do not use write or access any other file. Do not retry a failed edit. Reply briefly after the edit.`);
  await button(chat, '引用资源').click();
  const picker = chat.getByRole('region', { name: '引用小说资源' });
  await picker.getByLabel('资源分类').selectOption('chapters');
  await picker.getByRole('button', { name: new RegExp(title) }).click();
  await expect(chat.getByRole('list', { name: '待发送引用和附件' }).getByText(title, { exact: true })).toBeVisible();
  const sent = page.waitForResponse(res => res.url().endsWith(`${endpoint}/messages`) && res.request().method() === 'POST');
  await button(chat, '发送').click();
  const submitted = await sent;
  expect(submitted.status()).toBe(202);
  expect(submitted.request().postDataJSON()).toMatchObject({ resourceRefs: [{ collection: 'chapters', id: chapter.metadata.id }] });
  const task: { id: string } = await submitted.json();
  const waitFor = async (name: string, predicate: (snapshot: History) => boolean) => {
    let snapshot: History | undefined;
    await expect.poll(async () => {
      snapshot = await history();
      return predicate(snapshot) || snapshot.events.some(event => event.taskId === task.id && event.kind === 'task.finished');
    }, { message: name, timeout: 43_000 }).toBe(true);
    return snapshot!;
  };

  await test.step('核对唯一临时路径并提交原生 Approve 一次', async () => {
    const pending = await waitFor('等待原生 edit 审批或任务终态（不重发提示）', s => s.pendingApprovals.some(item => item.taskId === task.id));
    const requests = pending.pendingApprovals.filter(item => item.taskId === task.id);
    const failure = pending.events.find(event => event.taskId === task.id && event.kind === 'task.finished');
    const answer = pending.events.filter(event => event.taskId === task.id && event.kind === 'message.end').map(event => event.data.text);
    expect(requests, `没有原生审批；终态：${JSON.stringify(failure?.data ?? null)}；公开回复：${JSON.stringify(answer)}`).toHaveLength(1);
    const [approval] = requests;
    const desc = approval.description.replaceAll('\\', '/');
    expect(desc).toMatch(/^Allow tool: edit(?:\s|$)/);
    expect(Array.from(new Set(desc.match(/chapters\/[a-f0-9]{32}\/[a-f0-9]{32}\.md/g) ?? []))).toEqual([path]);
    expect(await readFile(chapter.path, 'utf8')).toBe(before);
    const choice = approval.options.find(item => item.label === 'Approve');
    expect(choice, '原生一次性批准选项缺失；禁止用会话或持久授权代替').toBeDefined();
    const area = chat.locator('.agent-approval').filter({ hasText: 'Allow tool: edit' });
    await expect(area).toHaveCount(1);
    await expect(area).toContainText('等待原生审批');
    await expect(button(area, 'Approve')).toBeEnabled();
    await page.screenshot({ path: testInfo.outputPath('agent-edit-once.png') });
    const posted = page.waitForResponse(res => res.url().endsWith(`${endpoint}/approvals/${approval.requestId}`) && res.request().method() === 'POST');
    await button(area, 'Approve').click();
    const reply = await posted;
    expect(reply.status()).toBe(204);
    expect(reply.request().postDataJSON()).toEqual({ optionId: choice!.id });
    await expect(area).toHaveCount(0);
  });

  const expectedFile = before.replace(original, replacement);
  const expectedBody = chapter.body.replace(original, replacement);
  await test.step('核对 OMP 真实落盘、原生文件事件及成功终态', async () => {
    const settled = await waitFor('等待真实 OMP 回合结算', () => false);
    const events = settled.events.filter(event => event.taskId === task.id);
    const finished = events.find(event => event.kind === 'task.finished');
    expect(finished?.data, JSON.stringify(finished?.data ?? null)).toMatchObject({ status: 'completed' });
    expect(posts.filter(path => path.endsWith('/messages'))).toHaveLength(1);
    expect(posts.filter(path => path.includes('/approvals/'))).toHaveLength(1);
    expect(events.filter(event => event.kind === 'approval.request')).toHaveLength(1);
    expect(await readFile(chapter.path, 'utf8'), '只允许指定句改变；YAML、另一句与换行必须逐字保留').toBe(expectedFile);
    const edits = events.filter(event => event.kind === 'file.change' && event.data.operation === 'edit');
    expect(edits, `磁盘已改；实际 file.change：${JSON.stringify(events.filter(event => event.kind === 'file.change'))}`).toHaveLength(1);
    expect(edits[0].data).toMatchObject({ path, operation: 'edit', resource: { collection: 'chapters', id: chapter.metadata.id, path } });
    await testInfo.attach('native-edit-evidence.json', { contentType: 'application/json', body: JSON.stringify({ model, marker, taskStatus: finished?.data.status,
      editSeq: edits[0].seq, resource: edits[0].data.resource, approvalRequests: 1, httpApproval: 204, yamlAndOtherLinesUnchanged: true }, null, 2) });
  });

  await test.step('从文件记录跳到既有标签，保留冲突草稿并由用户显式载入', async () => {
    const trace = chat.locator('details.agent-trace').filter({ hasText: `文件记录 · edit · ${path}` });
    await expect(trace).toHaveCount(1);
    await trace.locator('summary').click();
    await button(trace, path).click();
    const tab = tabBar.getByTitle(title, { exact: true });
    await expect(tab).toHaveAttribute('aria-current', 'page');
    await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible();
    await expect(editor(page)).toHaveText(draft);
    await expect(page.getByRole('alert').filter({ hasText: /磁盘版本已修改/ })).toBeVisible();
    await expect(tab.getByLabel('未保存')).toBeVisible();
    expect(await readFile(chapter.path, 'utf8')).toBe(expectedFile);
    await page.screenshot({ path: testInfo.outputPath('agent-edit-conflict.png') });
    await button(page, '载入磁盘版本').click();
    const confirm = dialog(page, '丢弃当前草稿？');
    // The modal hides the background from the accessibility tree.
    await button(confirm, '取消').click();
    await expect(editor(page)).toHaveText(draft);
    await button(page, '载入磁盘版本').click();
    await button(confirm, '确认丢弃').click();
    await expect(editor(page).locator('.cm-line')).toHaveText(expectedBody.split('\n'));
    await expect(button(page, '载入磁盘版本')).toHaveCount(0);
    await expect(tab.getByLabel('未保存')).toHaveCount(0);
    expect(await readFile(chapter.path, 'utf8')).toBe(expectedFile);
    await page.screenshot({ path: testInfo.outputPath('agent-edit-reloaded.png') });
  });
});
