import { mkdir, readFile, realpath, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import type { APIRequestContext, Page } from '@playwright/test';
import { expect, test } from '../fixtures/application.js';
import { createProject, projectFor, projectTitle } from '../fixtures/project.js';
import { createChapter, createVolume } from '../fixtures/resources.js';
import { button, dialog, text } from '../fixtures/ui.js';

const api = '/api/v1/agents';
const roles = `${api}/roles`;
const headers = (project?: string) => ({ 'X-Workbench-Agent': '1', ...(project ? { 'X-Project-Id': project } : {}) });
const projectId = (page: Page) => new URL(page.url()).pathname.split('/')[2];
const sessionId = (page: Page) => new URL(page.url()).searchParams.get('session')!;
const roleWorkspace = (page: Page) => page.getByRole('main', { name: 'Agent 角色工作区' });
const chat = (page: Page) => page.getByRole('main', { name: 'Agent 聊天工作区' });
const sidebar = (page: Page) => page.getByRole('complementary', { name: 'Agent 会话侧边栏' });
const tabs = (page: Page) => page.getByRole('navigation', { name: '已打开的文档' });
const tab = (page: Page, title: string) => tabs(page).getByTitle(title, { exact: true });

async function seedRole(request: APIRequestContext, url: string, data: object) {
  const response = await request.post(`${url}${roles}`, { headers: headers(), data });
  expect(response.status(), await response.text()).toBe(201);
  return await response.json() as { id: string };
}

async function readSession(request: APIRequestContext, url: string, project: string, id: string) {
  const response = await request.get(`${url}${api}/sessions/${id}`, { headers: headers(project) });
  expect(response.status(), await response.text()).toBe(200);
  return response.json();
}

async function openRoles(page: Page) {
  await button(page.getByRole('navigation', { name: '工作台模块' }), 'Agent').click();
  await button(sidebar(page), '角色管理').click();
}

async function openLaunch(page: Page, id: string) {
  await button(sidebar(page), '新建会话').click();
  await button(dialog(page, '新建 Agent 会话'), '使用角色创建').click();
  const launch = dialog(page, '新建角色会话');
  await launch.getByLabel('选择角色').selectOption(id);
  return launch;
}

async function installSkill(root: string, id: string) {
  const dir = join(root, '.agents', 'skills', id);
  await mkdir(dir, { recursive: true });
  const file = join(dir, 'SKILL.md');
  await writeFile(file, `---\nname: ${id}\ndescription: Isolated role browser fixture\n---\n\n# ${id}\n`, 'utf8');
  return file;
}

test.use({ scriptedWorkflow: true });

test('角色生命周期：主笔模板、搜索分类、导入冲突、停启及独立复制', async ({ page, app }) => {
  await projectFor(page, app);
  await openRoles(page);
  const workspace = roleWorkspace(page);
  await button(workspace, '角色模板').click();
  await button(dialog(page, '角色模板'), '使用模板 主笔 Agent').click();
  await expect(text(workspace, '角色指令')).toHaveValue(/你是小说主笔/);
  await text(workspace, '角色名称').fill('潮汐主笔');
  await text(workspace, '分类').fill('正文创作');
  await text(workspace, '标签（逗号分隔）').fill('长篇，潮汐');
  await text(workspace, '角色指令').fill('严格依据已确认的细纲写作。');
  await button(workspace, '保存角色').click();
  await expect(tab(page, '潮汐主笔')).toHaveAttribute('aria-current', 'page');
  const originalId = new URL(page.url()).searchParams.get('role');

  await openRoles(page);
  const original = workspace.getByRole('article', { name: '潮汐主笔', exact: true });
  await workspace.getByRole('searchbox', { name: '搜索角色' }).fill('没有这个角色');
  await expect(original).toHaveCount(0);
  await workspace.getByRole('searchbox', { name: '搜索角色' }).fill('潮汐');
  await workspace.getByLabel('角色分类筛选').selectOption('正文创作');
  await workspace.getByLabel('角色标签筛选').selectOption('长篇');
  await expect(original).toBeVisible();

  const downloading = page.waitForEvent('download');
  await button(original, '导出角色').click();
  const download = await downloading;
  const file = await download.path();
  expect(JSON.parse(await readFile(file, 'utf8'))).toMatchObject({
    id: originalId, name: '潮汐主笔', schemaVersion: 1, instructions: '严格依据已确认的细纲写作。',
  });

  await button(workspace, '导入角色').click();
  const importing = dialog(page, '导入角色');
  await importing.getByLabel('角色 JSON 文件').setInputFiles(file);
  await expect(importing.getByLabel('角色 ID 已存在')).toHaveValue('new');
  await button(importing, '确认导入').click();
  await expect(importing).toBeHidden();
  await expect(workspace.getByRole('checkbox', { name: '启用角色' })).not.toBeChecked();
  const importedId = new URL(page.url()).searchParams.get('role');
  expect(importedId).not.toBe(originalId);
  await text(workspace, '角色名称').fill('导入主笔');
  await text(workspace, '角色指令').fill('这是独立导入角色的修改。');
  await button(workspace, '保存角色').click();
  await expect(tab(page, '导入主笔')).toHaveAttribute('aria-current', 'page');

  await openRoles(page);
  const imported = workspace.getByRole('article', { name: '导入主笔', exact: true });
  await expect(button(imported, '创建会话')).toBeDisabled();
  await button(imported, '启用角色').click();
  await expect(button(imported, '创建会话')).toBeEnabled();
  await button(imported, '停用角色').click();
  await expect(button(imported, '创建会话')).toBeDisabled();
  await button(original, '复制角色').click();
  await expect(text(workspace, '角色名称')).toHaveValue('潮汐主笔（副本）');
  await expect(text(workspace, '角色指令')).toHaveValue('严格依据已确认的细纲写作。');
  expect(new URL(page.url()).searchParams.get('role')).not.toBe(originalId);
  await tab(page, '导入主笔').click();
  await expect(text(workspace, '角色指令')).toHaveValue('这是独立导入角色的修改。');
});

test('角色管理：并存文档标签、两个 Skill 的顺序、独立编辑与草稿保留', async ({ page, request, app }, testInfo) => {
  const [skill] = await Promise.all([installSkill(app.workbenchRoot, 'role-dialogue'), installSkill(app.workbenchRoot, 'role-review')]);
  await projectFor(page, app);
  await createVolume(page, '测试分卷');
  await createChapter(page, '测试分卷', '起潮');
  await openRoles(page);
  await button(roleWorkspace(page), '新建角色').click();
  const role = roleWorkspace(page);
  const name = text(role, '角色名称');
  await name.fill('潮汐审稿');
  await role.getByLabel('默认 Provider').selectOption('omp');
  await text(role, '角色指令').fill('# 角色草稿：核对人物动机');
  await button(role, '添加 Skill role-dialogue').click();
  await button(role, '添加 Skill role-review').click();
  await button(role, '上移 Skill role-review').click();
  await expect(tab(page, '起潮')).toBeVisible();
  await expect(tab(page, '新建角色').getByLabel('未保存')).toBeAttached();
  await button(role, '查看 Skill role-dialogue').click();
  await expect(tab(page, 'Skill：role-dialogue')).toHaveAttribute('aria-current', 'page');
  await button(roleWorkspace(page), '编辑 Skill').click();
  await text(roleWorkspace(page), 'Skill 内容').fill('# 改自隔离工作台\n');
  await button(roleWorkspace(page), '保存 Skill').click();
  await button(page, '确认保存 Skill').click();
  await expect.poll(() => readFile(skill, 'utf8')).toBe('# 改自隔离工作台\n');
  await tab(page, '起潮').click();
  await tab(page, '新建角色').click();
  await expect(name).toHaveValue('潮汐审稿');
  await expect(text(role, '角色指令')).toHaveValue('# 角色草稿：核对人物动机');
  await button(role, '查看有效配置').click();
  await expect(role.getByRole('article', { name: '角色配置预览' }).getByText(/与 Provider 不兼容/).first()).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('role-editor-light.png') });
  await button(page, '切换主题').click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.screenshot({ path: testInfo.outputPath('role-editor-dark.png') });
  await button(role, '保存角色').click();
  await expect(tab(page, '潮汐审稿')).toHaveAttribute('aria-current', 'page');
  const id = new URL(page.url()).searchParams.get('role');
  const saved = await request.get(`${app.url}${roles}/${id}`, { headers: headers() });
  expect(saved.status()).toBe(200);
  expect(await saved.json()).toMatchObject({ name: '潮汐审稿', provider: 'omp', instructions: '# 角色草稿：核对人物动机', skills: ['role-review', 'role-dialogue'] });
});

test('角色会话：显式 Provider、项目资源解析、实时聊天与删除后仍可查看快照', async ({ page, request, app }, testInfo) => {
  testInfo.setTimeout(75_000);
  const firstRoot = await projectFor(page, app);
  const firstProject = projectId(page);
  await createVolume(page, '第一分卷');
  await createChapter(page, '第一分卷', '第一小说章节');
  const definition = await seedRole(request, app.url, {
    name: '跨项目策划', instructions: '保留候选大纲与正式正文的边界。',
    resourceRules: [{ selector: 'chapter', required: true, delivery: 'reference' }],
  });
  await button(page.getByRole('navigation', { name: '工作台模块' }), 'Agent').click();
  const launch = await openLaunch(page, definition.id);
  const create = button(launch, '创建角色会话');
  await expect(launch.getByText(/未绑定 Agent Provider/)).toBeVisible();
  await expect(create).toBeDisabled();
  await launch.getByLabel('覆盖 Provider').selectOption('codex');
  await expect(launch.getByText(/Agent Provider（codex）不可用/)).toBeVisible();
  await expect(create).toBeDisabled();
  await launch.getByLabel('覆盖 Provider').selectOption('omp');
  await expect(launch.getByText(/请选择当前章节/)).toBeVisible();
  await expect(create).toBeDisabled();
  await button(launch, '选择当前章节').click();
  await launch.getByRole('region', { name: '引用小说资源' }).getByRole('button', { name: /第一小说章节/ }).click();
  await launch.getByText('自定义模型 ID', { exact: true }).click();
  await text(launch, '自定义模型').fill('scheduled-fixture');
  await launch.getByLabel('思考强度', { exact: true }).selectOption('high');
  await text(launch, '会话名称').fill('第一小说策划记录');
  await create.click();
  await expect(chat(page).getByRole('heading', { name: '第一小说策划记录' })).toBeVisible();
  await expect(chat(page).getByText('模型：scheduled-fixture')).toBeVisible();
  await expect(chat(page).getByText('思考强度：high')).toBeVisible();
  const firstSession = sessionId(page);
  const firstRecord = await readSession(request, app.url, firstProject, firstSession);
  expect(firstRecord).toMatchObject({ projectId: firstProject, provider: 'omp', connected: false, roleSnapshot: {
    role: { id: definition.id, provider: null, config: {} }, effective: { model: 'scheduled-fixture', effort: 'high' },
  } });
  const [firstRef] = firstRecord.roleSnapshot.resources;
  expect(firstRecord.roleSnapshot.resources).toHaveLength(1);
  expect(firstRef.collection).toBe('chapters');
  expect(await realpath(firstRecord.cwd)).toBe(await realpath(firstRoot));
  await text(chat(page), '消息内容').fill('请给出首章的简要策划。');
  await button(chat(page), '发送').click();
  await expect(chat(page).getByRole('heading', { name: /稳定草稿/ })).toBeVisible();
  await chat(page).getByText('角色上下文传递', { exact: true }).click();
  await expect(chat(page).getByText('角色指令已随首条普通用户消息传递')).toBeVisible();
  await button(chat(page), '角色配置快照').click();
  const snapshot = dialog(page, '角色配置快照');
  await snapshot.getByText('角色指令', { exact: true }).click();
  await expect(snapshot.getByText('传递：首条普通用户消息 · 来源：角色配置')).toBeVisible();
  await expect(snapshot.getByText('保留候选大纲与正式正文的边界。')).toBeVisible();
  await expect(snapshot.getByText(/第一小说章节/)).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('role-chat-snapshot-light.png') });
  await button(snapshot, '关闭弹窗').click();
  await button(page, '切换主题').click();
  await page.screenshot({ path: testInfo.outputPath('role-chat-dark.png') });
  await button(chat(page), '查看角色定义：跨项目策划').click();
  await expect(text(roleWorkspace(page), '角色名称')).toHaveValue('跨项目策划');
  await text(roleWorkspace(page), '角色指令').fill('修改后的规则，仅在新建会话生效。');
  await button(roleWorkspace(page), '保存角色').click();
  await expect(tab(page, '跨项目策划').getByLabel('未保存')).toHaveCount(0);
  await tab(page, '第一小说策划记录').click();
  const secondRoot = join(app.root, '第二小说');
  await createProject(page, secondRoot, '第二小说');
  const secondProject = projectId(page);
  expect(secondProject).not.toBe(firstProject);
  const wrongProject = await request.get(`${app.url}${api}/sessions/${firstSession}`, { headers: headers(secondProject) });
  expect(wrongProject.status()).toBe(404);
  await createVolume(page, '第二分卷');
  await createChapter(page, '第二分卷', '第二小说章节');
  await button(page.getByRole('navigation', { name: '工作台模块' }), 'Agent').click();
  await expect(sidebar(page).getByText('第一小说策划记录')).toHaveCount(0);
  const second = await openLaunch(page, definition.id);
  await second.getByLabel('覆盖 Provider').selectOption('omp');
  await button(second, '选择当前章节').click();
  const picker = second.getByRole('region', { name: '引用小说资源' });
  await expect(picker.getByRole('button', { name: /第一小说章节/ })).toHaveCount(0);
  await picker.getByRole('button', { name: /第二小说章节/ }).click();
  await button(second, '创建角色会话').click();
  await expect(chat(page).getByRole('heading', { name: '跨项目策划' })).toBeVisible();
  const secondSession = sessionId(page);
  const secondRecord = await readSession(request, app.url, secondProject, secondSession);
  expect(secondSession).not.toBe(firstSession);
  expect(await realpath(secondRecord.cwd)).toBe(await realpath(secondRoot));
  expect(secondRecord).toMatchObject({ projectId: secondProject, hasNativeSession: false, roleSnapshot: {
    role: { id: definition.id, instructions: '修改后的规则，仅在新建会话生效。' },
  } });
  expect(secondRecord.roleSnapshot.resources).toHaveLength(1);
  expect(secondRecord.roleSnapshot.resources).not.toContainEqual(firstRef);
  await openRoles(page);
  const card = roleWorkspace(page).getByRole('article', { name: '跨项目策划' });
  await button(card, '删除角色').click();
  const removal = dialog(page, '删除角色「跨项目策划」');
  await expect(removal.getByText(/历史会话 2/)).toBeVisible();
  await button(removal, '确认删除角色').click();
  await expect(card).toHaveCount(0);
  await button(page, '切换项目').click();
  await page.getByRole('menuitem', { name: projectTitle }).click();
  await button(page.getByRole('navigation', { name: '工作台模块' }), 'Agent').click();
  await sidebar(page).getByRole('button', { name: /^第一小说策划记录/ }).click();
  await button(chat(page), '角色配置快照').click();
  await snapshot.getByText('角色指令', { exact: true }).click();
  await expect(snapshot.getByText('保留候选大纲与正式正文的边界。')).toBeVisible();
  await expect(snapshot.getByText('修改后的规则，仅在新建会话生效。')).toHaveCount(0);
});

test('未保存角色测试：原生审批、流式历史、定义未写入', async ({ page, request, app }) => {
  await projectFor(page, app);
  await openRoles(page);
  await button(roleWorkspace(page), '新建角色').click();
  const editor = roleWorkspace(page);
  await text(editor, '角色名称').fill('临时测试角色');
  await text(editor, '角色指令').fill('仅报告一致性问题。');
  await editor.getByLabel('默认 Provider').selectOption('omp');
  await button(editor, '测试角色').click();
  const testDialog = dialog(page, '测试 Agent 角色');
  await expect(testDialog.getByRole('article', { name: '角色配置预览' }).getByText('角色测试 · 未保存草稿')).toBeVisible();
  await expect(testDialog.getByText(/测试可能写入文件/)).toBeVisible();
  await expect(button(testDialog, '启动测试')).toBeDisabled();
  await text(testDialog, '测试任务').fill('[approval] 检查这里的前后设定。');
  await button(testDialog, '启动测试').click();
  await expect(chat(page).getByText('角色测试 · 未保存草稿')).toBeVisible();
  await expect(chat(page).getByText('测试原生权限', { exact: true }).last()).toBeVisible();
  await button(chat(page), '拒绝').click();
  await expect(chat(page).getByRole('heading', { name: /稳定草稿/ })).toBeVisible();
  const saved = await readSession(request, app.url, projectId(page), sessionId(page));
  expect(saved).toMatchObject({ roleTest: true, roleSnapshot: { draft: true, role: { name: '临时测试角色', instructions: '仅报告一致性问题。' } } });
  const list = await request.get(`${app.url}${roles}`, { headers: headers() });
  expect(await list.json()).toEqual([]);
  await tab(page, '新建角色').click();
  await expect(text(editor, '角色指令')).toHaveValue('仅报告一致性问题。');
  await button(tabs(page), '关闭：新建角色').click();
  await button(page, '丢弃并关闭').click();
  await expect(tab(page, '新建角色')).toHaveCount(0);
  await expect(chat(page).getByText('角色测试 · 未保存草稿')).toBeVisible();
});
