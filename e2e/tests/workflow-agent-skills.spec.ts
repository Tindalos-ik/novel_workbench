import { mkdir, realpath, rename, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import type { APIRequestContext, Page } from '@playwright/test';
import { expect, test } from '../fixtures/application.js';
import { createProject } from '../fixtures/project.js';
import { button, dialog } from '../fixtures/ui.js';
import { workflowApi, workflowPath } from '../fixtures/workflow.js';

type Definition = { id: string; nodes: { id: string; config: Record<string, unknown> }[] };
const flowName = 'Agent 技能配置';
const placement = '.agents/skills/<名称>/SKILL.md';
const editor = (page: Page) => page.getByRole('region', { name: '工作流编辑器' });
const inspector = (page: Page) => editor(page).getByRole('complementary', { name: '工作流配置' });
const canvas = (page: Page) => editor(page).getByLabel('工作流编辑画布');
const node = (page: Page, id: string) => canvas(page).locator(`.react-flow__node[data-id="${id}"]`);
const skill = (page: Page) => inspector(page).getByRole('combobox', { name: '选择 Skill', exact: true });
const skillOption = (page: Page, id: string) => skill(page).locator(`option[value="${id}"]`);

async function skillProject(page: Page, directory: string, title: string) {
  const created = page.waitForResponse(response => new URL(response.url()).pathname === '/api/v1/projects' && response.request().method() === 'POST');
  await createProject(page, directory, title);
  const project = await (await created).json() as { id: string; path: string };
  expect(await realpath(project.path)).toBe(await realpath(directory));
  return project;
}

async function writeSkill(root: string, id: string) {
  const dir = join(root, '.agents', 'skills', id);
  await mkdir(dir, { recursive: true });
  await writeFile(join(dir, 'SKILL.md'), `---\nname: ${id}\ndescription: Browser fixture\n---\n\n# ${id}\n`, 'utf8');
  return dir;
}

async function seedFlow(request: APIRequestContext, page: Page, reviewSkill?: string) {
  const steps = [
    { id: 'start', type: 'start', name: '开始', config: {} },
    { id: 'draft', type: 'agent', name: '起草 Agent', config: { provider: 'agy', prompt: '拟写一段正文。' } },
    { id: 'review', type: 'agent', name: '校对 Agent', config: { provider: 'agy', prompt: '校对正文。', skill: reviewSkill } },
    { id: 'end', type: 'end', name: '结束', config: {} },
  ];
  return workflowApi(request, page)<Definition>('POST', '', {
    name: flowName,
    nodes: steps.map((step, index) => ({ ...step, position: { x: index * 220, y: 0 } })),
    edges: steps.slice(1).map((step, index) => ({ id: `edge-${index}`, source: steps[index].id, target: step.id })),
  }, 201);
}

async function openFlow(page: Page) {
  await page.getByRole('list', { name: '我的工作流' }).getByText(flowName, { exact: true }).click();
  await expect(editor(page).getByRole('heading', { name: flowName, exact: true })).toBeVisible();
}

async function saveFlow(page: Page) {
  await button(editor(page), '保存').click();
  await expect(editor(page).getByText('已保存', { exact: true })).toBeVisible();
}

function skillResponse(page: Page, project: string) {
  return page.waitForResponse(response => {
    const request = response.request();
    return request.method() === 'GET' && new URL(response.url()).pathname === `${workflowPath}/skills` && request.headers()['x-project-id'] === project;
  });
}

test('AGY 节点从工作台选择 Skill，保存、重开、取消、清空及切换适配器', async ({ page, request, app }) => {
  await page.goto(app.url);
  const project = await skillProject(page, join(app.root, '技能测试小说'), '潮声技能');
  await writeSkill(project.path, 'chapter-draft');
  const { id } = await seedFlow(request, page);
  const stored = async () => {
    const { nodes } = await workflowApi(request, page)<Definition>('GET', `/${id}`);
    return Object.fromEntries(nodes.map(node => [node.id, node.config]));
  };
  await button(page.getByRole('navigation', { name: '工作台模块' }), '工作流').click();
  await openFlow(page);

  const initial = skillResponse(page, project.id);
  await node(page, 'draft').click();
  expect((await initial).status()).toBe(200);
  await expect(skill(page)).toHaveValue('');
  await expect(skill(page).getByRole('option')).toHaveText(['不指定']);
  await expect(inspector(page).getByText('工作台没有可选 Skill。', { exact: true })).toBeVisible();
  await expect(skill(page)).toHaveAccessibleDescription(/所有小说共用 Skill。请在工作台根目录（novel_workbench）下放置/);
  await expect(inspector(page).getByText(placement, { exact: true })).toBeVisible();
  expect((await stored()).draft).not.toHaveProperty('skill');

  const removed = await writeSkill(app.workbenchRoot, 'chapter-draft');
  await writeSkill(app.workbenchRoot, 'style-review');
  await node(page, 'review').click();
  await expect(skillOption(page, 'chapter-draft')).toHaveCount(1);
  await node(page, 'draft').click();
  await skill(page).selectOption('chapter-draft');
  await expect(skill(page)).toHaveValue('chapter-draft');
  await expect(skill(page)).toHaveAccessibleDescription(/所有小说共用 Skill/);
  await expect(inspector(page)).not.toContainText(project.path);
  await expect(inspector(page)).not.toContainText(app.workbenchRoot);
  await expect(canvas(page).locator('.react-flow__node')).toHaveCount(4);
  await node(page, 'review').click();
  await expect(skill(page)).toHaveValue('');
  await saveFlow(page);
  const selected = await stored();
  expect(selected.draft).toMatchObject({ provider: 'agy', prompt: '拟写一段正文。', skill: 'chapter-draft' });
  expect(selected.review).not.toHaveProperty('skill');

  const close = button(page, `关闭：${flowName}`);
  await close.click();
  await openFlow(page);
  await node(page, 'draft').click();
  await expect(skill(page)).toHaveValue('chapter-draft');
  await skill(page).selectOption('style-review');
  await close.click();
  const closing = dialog(page, '关闭未保存的工作流标签？');
  await button(closing, '取消').click();
  await expect(skill(page)).toHaveValue('style-review');
  await close.click();
  await button(closing, '丢弃并关闭').click();
  await openFlow(page);
  await node(page, 'draft').click();
  await expect(skill(page)).toHaveValue('chapter-draft');

  await rm(removed, { recursive: true });
  await page.reload();
  await openFlow(page);
  await node(page, 'draft').click();
  await expect(skill(page)).toHaveValue('chapter-draft');
  await expect(skill(page).getByRole('option', { name: 'chapter-draft（未找到）', exact: true })).toHaveCount(1);
  await expect(inspector(page).getByText(placement, { exact: true })).toBeVisible();
  await skill(page).selectOption('');
  await saveFlow(page);
  expect((await stored()).draft).not.toHaveProperty('skill');

  await skill(page).selectOption('style-review');
  const provider = inspector(page).getByRole('combobox', { name: 'Agent 适配器', exact: true });
  await provider.selectOption('omp');
  await expect(skill(page)).toHaveCount(0);
  await saveFlow(page);
  const switched = (await stored()).draft;
  expect(switched).toMatchObject({ provider: 'omp', prompt: '拟写一段正文。' });
  expect(switched).not.toHaveProperty('skill');
  await page.reload();
  await openFlow(page);
  await node(page, 'draft').click();
  await expect(provider).toHaveValue('omp');
  await expect(skill(page)).toHaveCount(0);
  await provider.selectOption('agy');
  await expect(skillOption(page, 'style-review')).toHaveCount(1);
  await expect(skill(page)).toHaveValue('');
});

test('不同小说共享工作台 Skill，不读取小说目录，读取失败可重试', async ({ page, request, app }) => {
  await page.goto(app.url);
  await writeSkill(app.workbenchRoot, 'shared-draft');
  const first = await skillProject(page, join(app.root, '第一部'), '潮港');
  await writeSkill(first.path, 'harbor-draft');
  await seedFlow(request, page);
  const second = await skillProject(page, join(app.root, '第二部'), '风谷');
  await writeSkill(second.path, 'valley-draft');
  const oldPath = join(second.path, '.agents', 'skills', 'valley-draft', 'SKILL.md');
  const { id } = await seedFlow(request, page, oldPath);

  async function switchProject(title: string) {
    await button(page, '切换项目').click();
    await page.getByRole('menuitem', { name: title, exact: true }).click();
    await expect(page.getByRole('banner')).toContainText(title);
    await button(page.getByRole('navigation', { name: '工作台模块' }), '工作流').click();
    await openFlow(page);
  }

  await switchProject('潮港');
  const firstList = skillResponse(page, first.id);
  await node(page, 'draft').click();
  expect((await firstList).status()).toBe(200);
  await expect(skill(page).getByRole('option')).toHaveText(['不指定', 'shared-draft']);

  await switchProject('风谷');
  const manifest = join(second.path, 'project.json');
  const backup = `${manifest}.offline`;
  await rename(manifest, backup);
  try {
    const failed = skillResponse(page, second.id);
    await node(page, 'draft').click();
    expect((await failed).ok()).toBe(false);
    await expect(inspector(page).getByRole('alert')).toContainText('无法读取工作台 Skill 列表');
    await expect(inspector(page).getByText('工作台没有可选 Skill。', { exact: true })).toHaveCount(0);
    await expect(skill(page).getByRole('option')).toHaveText(['不指定']);
  } finally {
    await rename(backup, manifest);
  }
  const recovered = skillResponse(page, second.id);
  await button(inspector(page), '重试读取 Skill 列表').click();
  expect((await recovered).status()).toBe(200);
  await expect(skill(page).getByRole('option')).toHaveText(['不指定', 'shared-draft']);
  await expect(inspector(page).getByRole('alert')).toHaveCount(0);

  await node(page, 'review').click();
  await expect(skill(page).getByRole('option', { name: '无效的 Skill 标识（未找到）', exact: true })).toHaveCount(1);
  await expect(skill(page)).not.toHaveValue(oldPath);
  await expect(inspector(page)).not.toContainText(second.path);
  await skill(page).selectOption('');
  await saveFlow(page);
  const { nodes } = await workflowApi(request, page)<Definition>('GET', `/${id}`);
  expect(nodes.find(node => node.id === 'review')?.config).not.toHaveProperty('skill');
});
