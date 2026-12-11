import { relative } from 'node:path';
import type { Locator, Page } from '@playwright/test';
import { test, expect } from '../fixtures/application.js';
import { projectFor } from '../fixtures/project.js';
import { createChapter, createVolume } from '../fixtures/resources.js';
import { documents, externalEdit, readMarkdown } from '../fixtures/storage.js';
import { button, dialog } from '../fixtures/ui.js';
import { authorReviewDefinition, openDocumentInput, workflowApi, workflowInputs, workflowPath } from '../fixtures/workflow.js';

const chapterTitle = '潮声原稿';
const artifactTitle = '待应用的潮声正文';
const tabs = (page: Page) => page.getByRole('navigation', { name: '已打开的文档' });
const workflowModule = (page: Page) => button(page.getByRole('navigation', { name: '工作台模块' }), '工作流');
const workflowNav = (page: Page) => page.getByRole('navigation', { name: '工作流导航' });
const editor = (page: Page) => page.getByRole('region', { name: '工作流编辑器' });
const runScreen = (page: Page) => page.getByRole('region', { name: '工作流运行' });
const artifactScreen = (page: Page) => page.getByRole('region', { name: '创作产物' });
const chapterTab = (page: Page) => tabs(page).getByRole('button').and(tabs(page).getByTitle(chapterTitle, { exact: true }));
const heading = (scope: Locator, name: string) => scope.getByRole('heading', { name, exact: true });

async function chapterProject(page: Page, app: { url: string; root: string }) {
  const root = await projectFor(page, app);
  await createVolume(page, '验收分卷');
  await createChapter(page, '验收分卷', chapterTitle);
  await expect(chapterTab(page)).toHaveAttribute('aria-current', 'page');
  return root;
}

test('从工作台新建工作流、定位无效节点、撤销后保存，同时保留章节标签', async ({ page, request, app }) => {
  await chapterProject(page, app);
  const api = workflowApi(request, page);
  const name = '作者自定义流程';
  await workflowModule(page).click();
  await button(page, '新建工作流').click();
  const create = dialog(page, '新建工作流');
  await create.getByRole('textbox', { name: /名称/ }).fill(name);
  await button(create, '创建').click();
  const workspace = editor(page);
  await expect(heading(workspace, name)).toBeVisible();
  await expect(chapterTab(page)).toBeVisible();
  await expect(button(tabs(page), name)).toHaveAttribute('aria-current', 'page');

  await button(workspace, '添加节点').click();
  await button(workspace, '提示词').click();
  await button(workspace, '验证').click();
  const issues = workspace.getByRole('status');
  await expect(issues.getByText('验证未通过')).toBeVisible();
  await issues.getByRole('button', { name: /缺少配置.*提示词模板/ }).click();
  await expect(workspace.getByText('提示词模板', { exact: true })).toBeVisible();
  await button(workspace, '撤销').click();
  const description = '作者先审核，再保存新的候选稿。';
  await workspace.getByRole('textbox', { name: '说明', exact: true }).fill(description);
  await button(workspace, '保存').click();
  await expect(workspace.getByText('已保存', { exact: true })).toBeVisible();
  await button(workspace, '验证').click();
  await expect(workspace.getByText('验证通过', { exact: true })).toBeVisible();
  const [stored] = await api<{ name: string; description: string; nodes: { type: string }[] }[]>('GET');
  expect(stored).toMatchObject({ name, description, nodes: [{ type: 'start' }, { type: 'end' }] });

  await chapterTab(page).click();
  await expect(chapterTab(page)).toHaveAttribute('aria-current', 'page');
  await button(tabs(page), name).click();
  await expect(heading(workspace, name)).toBeVisible();

  await button(workspace, '运行').click();
  await button(dialog(page, `运行「${name}」`), '开始运行').click();
  const run = runScreen(page);
  await expect(run.locator('header').getByText('已完成', { exact: true })).toBeVisible();
  await chapterTab(page).click();
  await expect(page.getByRole('button', { name: new RegExp(`^${name}\\s*已完成$`) })).toBeVisible({ timeout: 8000 });
});

test('拖拽 React Flow 节点并连线，保存后恢复实际坐标和端口', async ({ page, request, app }) => {
  await projectFor(page, app);
  const api = workflowApi(request, page);
  const name = '画布连线验收';
  const open = () => page.getByRole('list', { name: '我的工作流' }).getByRole('button', { name: new RegExp(`^${name}\\s`) }).click();
  type Graph = { id: string; nodes: { id: string; position: { x: number; y: number } }[];
    edges: { source: string; target: string; source_port: string; target_port: string }[] };
  const initial = await api<Graph>('POST', '', { name, nodes: [
    { id: 'start', type: 'start', name: '画布开始', position: { x: 0, y: 0 } },
    { id: 'prompt', type: 'prompt', name: '画布提示词', position: { x: 260, y: 0 }, config: { template: '真实连线。' } },
    { id: 'end', type: 'end', name: '画布结束', position: { x: 520, y: 0 } },
  ] }, 201);
  await workflowModule(page).click();
  await open();
  const workspace = editor(page);
  const canvas = workspace.getByLabel('工作流编辑画布', { exact: true });
  const card = (id: string) => canvas.locator(`.react-flow__node[data-id="${id}"]`);
  const handle = (id: string, type: 'source' | 'target') => card(id).locator(`.react-flow__handle.${type}`);
  async function drag(from: Locator, to: Locator | { dx: number; dy: number }) {
    await expect(from).toBeVisible();
    const start = (await from.boundingBox())!;
    const x = start.x + start.width / 2, y = start.y + start.height / 2;
    let target: { x: number; y: number };
    if ('dx' in to) target = { x: x + to.dx, y: y + to.dy };
    else {
      await expect(to).toBeVisible();
      const box = (await to.boundingBox())!;
      target = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    }
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(target.x, target.y, { steps: 12 });
    await page.mouse.up();
  }
  await expect(card('prompt').getByText('画布提示词')).toBeVisible();
  await drag(card('prompt').getByText('画布提示词'), { dx: 0, dy: 75 });
  await drag(handle('start', 'source'), handle('prompt', 'target'));
  await drag(handle('prompt', 'source'), handle('end', 'target'));
  await expect(canvas.locator('.react-flow__edge')).toHaveCount(2);
  await button(workspace, '保存').click();
  await expect(workspace.getByText('已保存', { exact: true })).toBeVisible();
  const [stored] = await api<Graph[]>('GET');
  expect(stored.id).toBe(initial.id);
  expect(stored.nodes.find(node => node.id === 'prompt')?.position.y).toBeGreaterThan(0);
  expect(stored.edges).toMatchObject([
    { source: 'start', target: 'prompt', source_port: 'out', target_port: 'in' },
    { source: 'prompt', target: 'end', source_port: 'out', target_port: 'in' },
  ]);
  await page.reload();
  await open();
  await expect(canvas.locator('.react-flow__edge')).toHaveCount(2);
  await button(workspace, '验证').click();
  await expect(workspace.getByText('验证通过', { exact: true })).toBeVisible();
});

test('registry 回退不提供旧节点；小说输入选择器隐藏资源路径和搜索错误中的路径', async ({ page, request, app }) => {
  await page.route('**/api/workflows/registry', route => route.fulfill({ status: 503 }));
  const root = await chapterProject(page, app);
  const [chapter] = await documents(root, 'chapters');
  const id = String(chapter.metadata.id);
  const relativePath = relative(root, chapter.path).replaceAll('\\', '/');
  const absolutePath = chapter.path.replaceAll('\\', '/');
  const api = workflowApi(request, page);
  const name = '指定资源验收';
  type Stored = { id: string; nodes: { id: string; config: { resources?: { reference?: unknown }[] } }[] };
  const created = await api<Stored>('POST', '', { name, nodes: [
    { id: 'start', type: 'start', position: { x: 0, y: 0 } },
    { id: 'end', type: 'end', position: { x: 330, y: 0 } },
  ], edges: [{ id: 'a', source: 'start', target: 'end' }] }, 201);
  await workflowModule(page).click();
  const workspace = editor(page);
  const field = workflowInputs(workspace);
  const picker = field.getByRole('region', { name: '引用小说资源' });
  const search = picker.getByRole('searchbox', { name: '搜索可引用资源' });
  const candidate = picker.getByRole('button', { name: `${chapterTitle} 章节`, exact: true });
  const selected = button(field, `移除 ${chapterTitle}`);
  async function openInputNode() {
    await page.getByRole('list', { name: '我的工作流' }).getByRole('button', { name: new RegExp(`^${name}\\s`) }).click();
    await workspace.getByLabel('工作流编辑画布').locator('.react-flow__node[data-id="start"]').click();
    await expect(heading(workspace, '小说输入')).toBeVisible();
  }
  async function expectNoPath() {
    const markup = await field.evaluate(element => element.outerHTML);
    for (const path of new Set([relativePath, absolutePath, chapter.path])) expect(markup).not.toContain(path);
  }
  const resourceSearch = (term: string) => (url: URL) => url.pathname === '/api/v1/agents/resources' && url.searchParams.get('q') === term;
  await openInputNode();
  await button(workspace, '添加节点').click();
  const menu = workspace.getByLabel('节点类型');
  await expect(button(menu, '提示词')).toBeVisible();
  await expect(button(menu, '小说资源')).toHaveCount(0);
  await expect(button(menu, '小说输入')).toHaveCount(0);
  await button(workspace, '添加节点').click();
  await openDocumentInput(field);
  await picker.getByLabel('资源分类').selectOption('chapters');
  await search.fill('潮声');
  await expect(candidate).toBeVisible();
  await expectNoPath();

  // Keep the real search and identity; exercise a response that exposes an absolute path.
  await page.route(resourceSearch('潮声原'), async route => {
    const response = await route.fetch();
    const listing = await response.json() as { resources: { id: string; path: string }[] };
    await route.fulfill({ response, json: { resources: listing.resources.map(item => item.id === id ? { ...item, path: absolutePath } : item) } });
  }, { times: 1 });
  await search.fill('潮声原');
  await expect(candidate).toBeVisible();
  await expectNoPath();
  await candidate.click();
  await expect(selected).toBeVisible();
  await expect(candidate).toBeDisabled();
  await expectNoPath();

  await page.route(resourceSearch('错误验收'), route => route.fulfill({ status: 409, json: { detail: `无法读取 ${absolutePath}。` } }), { times: 1 });
  await search.fill('错误验收');
  await expect(picker.getByRole('alert')).toContainText('无法搜索小说资源。');
  await expect(picker.getByRole('button', { name: '重试', exact: true })).toBeVisible();
  await expectNoPath();
  await button(workspace, '保存').click();
  await expect(workspace.getByText('已保存', { exact: true })).toBeVisible();
  const stored = (await api<Stored[]>('GET')).find(entry => entry.id === created.id);
  expect(stored?.nodes.find(node => node.id === 'start')?.config.resources).toMatchObject([
    { name: chapterTitle, selector: 'selected', reference: [{ collection: 'chapters', id }] },
  ]);
  await button(workspace, '验证').click();
  await expect(workspace.getByText('验证通过', { exact: true })).toBeVisible();

  await page.reload();
  await openInputNode();
  await expect(selected).toBeVisible();
  await expectNoPath();
  await openDocumentInput(field);
  await search.fill(chapterTitle);
  await expect(candidate).toBeDisabled();
  await expectNoPath();
});

test('在浏览器运行工作流、切换文档后审阅、显式应用产物并从历史打开原始快照', async ({ page, request, app }) => {
  const root = await chapterProject(page, app);
  const [chapter] = await documents(root, 'chapters');
  const original = '正式原稿：灯塔在雨中。\n';
  await externalEdit(chapter, original);
  const api = workflowApi(request, page);
  const name = '潮声正文审阅';
  const record = await api<{ id: string }>('POST', '', authorReviewDefinition(name, String(chapter.metadata.id)), 201);
  await workflowModule(page).click();
  await page.getByRole('list', { name: '我的工作流' }).getByRole('button', { name: new RegExp(`^${name}\\s`) }).click();
  await button(editor(page), '运行').click();
  const launch = dialog(page, `运行「${name}」`);
  const note = '请从雨后初晴写起。';
  await launch.getByRole('textbox', { name: /作者创作要求/ }).fill(note);
  const created = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === `${workflowPath}/${record.id}/runs`);
  await button(launch, '开始运行').click();
  const response = await created;
  expect(response.status()).toBe(202);
  const { id: runId } = await response.json() as { id: string };
  const run = runScreen(page);
  const review = run.getByRole('region', { name: '作者审阅' });
  await expect(heading(review, '候选正文')).toBeVisible();
  await expect(review.getByText(note, { exact: true })).toBeVisible();
  await expect(chapterTab(page)).toBeVisible();
  await expect(tabs(page).getByRole('button').and(tabs(page).getByTitle(name, { exact: true }))).toHaveCount(2);
  await chapterTab(page).click();
  await expect(review).toBeHidden();
  await workflowModule(page).click();
  await expect(heading(review, '候选正文')).toBeVisible();
  await button(review, '编辑草稿').click();
  const edited = '## 作者确认正文\n\n太阳照亮搁浅的小船。\n';
  await review.getByRole('textbox', { name: '审阅草稿' }).fill(edited);
  await expect(button(review, '确认并继续')).toBeDisabled();
  await button(review, '编辑后确认').click();
  await expect(button(run, artifactTitle)).toBeVisible();
  await expect(run.locator('header').getByText('已完成', { exact: true })).toBeVisible();
  await button(run, artifactTitle).click();
  const artifact = artifactScreen(page);
  await expect(heading(artifact, artifactTitle)).toBeVisible();
  await expect(heading(artifact, '作者确认正文')).toBeVisible();
  await expect(button(tabs(page), artifactTitle)).toHaveAttribute('aria-current', 'page');
  expect((await readMarkdown(chapter.path)).body).toBe(original);

  await button(artifact, '对照正式资源后应用').click();
  await expect(heading(artifact, `正式资源 · ${chapterTitle}`)).toBeVisible();
  await expect(artifact.getByText(original.trim(), { exact: true })).toBeVisible();
  expect((await readMarkdown(chapter.path)).body).toBe(original);
  await button(artifact, '确认更新正式资源').click();
  const confirmation = dialog(page, '确认更新正式资源？');
  await expect(confirmation.getByText(new RegExp(chapterTitle))).toBeVisible();
  expect((await readMarkdown(chapter.path)).body).toBe(original);
  await button(confirmation, '确认更新正式资源').click();
  await expect(artifact.getByRole('status')).toHaveText('产物已应用。');
  expect((await readMarkdown(chapter.path)).body).toBe(edited);

  await page.reload();
  await workflowModule(page).click();
  await button(workflowNav(page), '执行历史').click();
  await page.getByRole('list', { name: '执行历史' }).getByRole('button', { name: new RegExp(`${name}.*已完成`) }).click();
  await expect(heading(run, name)).toBeVisible();
  await expect(run.getByText(/运行快照/)).toBeVisible();
  await expect(button(run, artifactTitle)).toBeVisible();
  const completed = await api<{ status: string; inputs: object; result: { output: string } }>('GET', `/runs/${runId}`);
  expect(completed).toMatchObject({ status: 'completed', inputs: { note }, result: { output: edited } });
});

test.describe('章节创作退回', () => {
  test.use({ scriptedWorkflow: true });

  test('从正文审阅退回时定位到重做的 Agent，不停在之前浏览的节点', async ({ page, request, app }) => {
    await chapterProject(page, app);
    const api = workflowApi(request, page);
    const project = new URL(page.url()).pathname.split('/')[2];
    const preferences = await request.put(`${app.url}/api/v1/agents/preferences?scope=project`, {
      headers: { 'X-Workbench-Agent': '1', 'X-Project-Id': project }, data: { defaultProvider: 'omp' },
    });
    expect(preferences.status()).toBe(200);
    const template = (await api<{ id: string }[]>('GET', '/templates')).find(item => item.id === 'chapter-writing')!;
    const name = '正文退回流程';
    await api('POST', '', { ...template, name }, 201);

    await workflowModule(page).click();
    await page.getByRole('list', { name: '我的工作流' }).getByRole('button', { name: new RegExp(`^${name}\\s`) }).click();
    await button(editor(page), '运行').click();
    const launch = dialog(page, `运行「${name}」`);
    await button(launch.getByRole('group', { name: '目标章节 *', exact: true }), '选择资源').click();
    await button(launch.getByRole('region', { name: '引用小说资源' }), `${chapterTitle} 章节`).click();
    await button(launch, '开始运行').click();
    const run = runScreen(page);
    const review = run.getByRole('region', { name: '作者审阅' });
    for (const title of ['审阅剧情分析', '审阅创作方案']) {
      await expect(heading(review, title)).toBeVisible();
      await button(review, '确认并继续').click();
    }
    await expect(heading(review, '审阅章节正文')).toBeVisible();
    await expect(review.getByText('退回将重跑「创作正文草稿」', { exact: false })).toBeVisible();
    await button(run, '运行画布').click();
    const canvas = run.getByLabel('运行快照画布');
    const inspector = run.getByRole('complementary', { name: '运行详情' });
    await canvas.locator('.react-flow__node[data-id="plan"]').click();
    await expect(heading(inspector, '生成创作方案')).toBeVisible();
    await button(run, '作者审阅').click();

    const feedback = '改写章尾 [approval]';
    await review.getByRole('textbox', { name: '作者意见' }).fill(feedback);
    await button(review, '退回修改').click();
    await expect(heading(inspector, '创作正文草稿')).toBeVisible();
    await expect(canvas.locator('.react-flow__node[data-id="writer"]')).toHaveClass(/\bselected\b/);
    await expect(inspector.getByText(`上次退回意见：${feedback}`, { exact: true })).toBeVisible();
    await button(inspector, '查看原生权限请求').click();
    await button(inspector, '允许').click();
    await expect(heading(review, '审阅章节正文')).toBeVisible();
    await expect(heading(review, '稳定草稿 4')).toBeVisible();
  });
});
