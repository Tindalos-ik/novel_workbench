import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { join, relative } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import type { APIRequestContext, Locator, Page } from '@playwright/test';
import { expect, test } from '../fixtures/application.js';
import { projectFor } from '../fixtures/project.js';
import { documents } from '../fixtures/storage.js';
import { button, dialog, text } from '../fixtures/ui.js';
import {
  connectWorkflowNodes, expectSimplifiedNodeConfig, openDocumentInput, workflowApi, workflowInputRow, workflowInputs, workflowPath,
} from '../fixtures/workflow.js';

type ResourceEntry = { id: string; name: string; selector: string };
type Definition = { id: string; name: string; inputs: { id: string; label: string; type: string; default?: unknown }[];
  nodes: { id: string; type: string; name: string; config: { resources?: ResourceEntry[]; provider?: string; prompt?: string } }[] };
const workspace = (page: Page) => page.getByRole('region', { name: '工作流编辑器' });
const canvas = (page: Page) => workspace(page).getByLabel('工作流编辑画布');
const card = (page: Page, id: string) => canvas(page).locator(`.react-flow__node[data-id="${id}"]`);
const inputFields = (page: Page) => workflowInputs(workspace(page));
const nodeKind = (page: Page, type: string) => canvas(page).locator('.react-flow__node').filter({ has: page.locator(`[data-kind="${type}"]`) });
const variables = (scope: Locator) => scope.getByRole('combobox', { name: '插入变量', exact: true });

async function enterWorkflows(page: Page) {
  await button(page.getByRole('navigation', { name: '工作台模块' }), '工作流').click();
}
async function openDefinition(page: Page, name: string) {
  await page.getByRole('list', { name: '我的工作流' }).getByText(name, { exact: true }).click();
  await expect(workspace(page).getByRole('heading', { name, exact: true })).toBeVisible();
}
async function save(page: Page) {
  await button(workspace(page), '保存').click();
  await expect(workspace(page).getByText('已保存', { exact: true })).toBeVisible();
}
async function addNovelResource(request: APIRequestContext, page: Page, collection: string, data: object) {
  const project = new URL(page.url()).pathname.split('/')[2];
  const response = await request.post(new URL(`/api/v1/${collection}`, page.url()).href, { data, headers: { 'X-Project-Id': project } });
  expect(response.status()).toBe(201);
  return (await response.json() as { id: string }).id;
}
function editInput(row: Locator) {
  return row.getByText('编辑输入', { exact: true }).click();
}

async function choose(picker: Locator, title: string, category: string) {
  await picker.getByRole('searchbox', { name: '搜索可引用资源' }).fill(title);
  const match = button(picker, `${title} ${category}`);
  await match.click();
  await expect(match).toBeDisabled();
}

async function expectAutomaticChapterReads(fields: Locator, reads: ResourceEntry[]) {
  for (const id of ['book', 'volume', 'chapter_volume', 'outline', 'preceding']) {
    const row = workflowInputRow(fields, reads.find(read => read.id === id)!.name);
    await expect(row.getByText(`自动读取 / ${id === 'book' ? '根据当前项目' : '根据目标章节'}`, { exact: true })).toBeVisible();
    await editInput(row);
    await expect(text(row, '显示名称')).toBeVisible();
    await expect(row.getByRole('checkbox', { name: '仅读取已有摘要' })).toBeVisible();
    if (id === 'preceding') await expect(row.getByRole('spinbutton', { name: '章节数量' })).toHaveValue('3');
    await expect(row.getByRole('combobox', { name: '读取方式', includeHidden: true })).toHaveCount(0);
    await expect(row.getByRole('group', { name: /目标章节来源|目标分卷/, includeHidden: true })).toHaveCount(0);
    await expect(row.getByRole('button', { name: /指定资源|选择资源|更换资源|变量引用/, includeHidden: true })).toHaveCount(0);
  }
  const chapter = workflowInputRow(fields, '目标章节');
  await expect(chapter.getByText('文档 · 运行时选择 · 必填', { exact: true })).toBeVisible();
  await expect(chapter.getByText('正文 · 自动读取 / 根据目标章节', { exact: true })).toBeVisible();
  await expect(chapter.getByRole('combobox', { name: '读取方式', includeHidden: true })).toHaveCount(0);
}

async function completedRun(page: Page, request: APIRequestContext, definition: Definition, fill: (launch: Locator) => Promise<void>) {
  await button(workspace(page), '运行').click();
  const launch = dialog(page, `运行「${definition.name}」`);
  await fill(launch);
  const runPath = `${workflowPath}/${definition.id}/runs`;
  const responsePromise = page.waitForResponse(response => new URL(response.url()).pathname === runPath && response.request().method() === 'POST');
  await button(launch, '开始运行').click();
  const response = await responsePromise;
  expect(response.status()).toBe(202);
  const { id } = await response.json() as { id: string };
  await expect(page.getByRole('region', { name: '工作流运行' }).locator('header').getByText('已完成', { exact: true })).toBeVisible();
  return workflowApi(request, page)<{ nodes: Record<string, { output: unknown }>; result: { output: unknown } }>('GET', `/runs/${id}`);
}

function seedLegacyDefinition(stateRoot: string, project: string) {
  const id = randomUUID().replaceAll('-', '');
  const runId = randomUUID().replaceAll('-', '');
  const name = '旧版小说资料流程';
  const at = '2026-01-01T00:00:00.000Z';
  const nodes = [
    { id: 'start', type: 'start', name: '开始', config: {} },
    { id: 'source', type: 'resource', name: '旧资源节点', config: { selector: 'total_outline' } },
    { id: 'end', type: 'end', name: '结束', config: {} },
  ].map((node, i) => ({ ...node, position: { x: i * 220, y: 0 }, inputs: [], outputs: [], strategy: {} }));
  const snapshot = { id, name, project_id: project, created_at: at, updated_at: at, nodes, inputs: [], outputs: {}, layout: {},
    edges: nodes.slice(1).map((node, i) => ({ id: `edge-${i}`, source: nodes[i].id, target: node.id })) };
  const run = {
    id: runId, project_id: project, workflow_id: id, status: 'failed', snapshot, inputs: {}, artifacts: [],
    nodes: { start: { status: 'completed', attempts: [] }, source: { status: 'failed', attempts: [] }, end: { status: 'skipped', attempts: [] } },
    created_at: at, updated_at: at, finished_at: at,
  };
  const db = new DatabaseSync(join(stateRoot, 'app-state', 'workflows.sqlite3'));
  try {
    db.prepare('INSERT INTO definitions (project_id,id,updated_at,data) VALUES (?,?,?,?)').run(project, id, at, JSON.stringify(snapshot));
    db.prepare('INSERT INTO runs (id,project_id,workflow_id,status,created_at,data) VALUES (?,?,?,?,?,?)')
      .run(runId, project, id, run.status, at, JSON.stringify(run));
  } finally { db.close(); }
  return { id, name, runId };
}

test('八个模板的小说输入可编辑，摘要去重且 Agent 默认 agy', async ({ page, request, app }) => {
  await projectFor(page, app);
  const api = workflowApi(request, page);
  const templates = await api<Definition[]>('GET', '/templates');
  expect(templates).toHaveLength(8);
  const registry = await api<{ type: string; fields: { id: string; default?: unknown }[] }[]>('GET', '/registry');
  expect(registry.map(item => item.type)).not.toContain('resource');
  expect(registry.find(item => item.type === 'agent')?.fields.find(field => field.id === 'provider')?.default).toBe('agy');
  for (const template of templates) {
    const starts = template.nodes.filter(node => node.type === 'start');
    expect(starts).toHaveLength(1);
    expect(starts[0].config.resources?.length).toBeGreaterThan(0);
    expect(template.nodes.filter(node => node.type === 'resource')).toEqual([]);
    const agents = template.nodes.filter(node => node.type === 'agent');
    expect(agents.length, template.name).toBeGreaterThan(0);
    expect(agents.map(node => node.config.provider), template.name).toEqual(agents.map(() => 'agy'));
  }
  await enterWorkflows(page);
  const showTemplates = button(page.getByRole('navigation', { name: '工作流导航' }), '工作流模板');
  await showTemplates.click();
  const list = page.getByRole('list', { name: '工作流模板' });
  await expect(list.getByRole('listitem')).toHaveCount(8);
  for (const template of templates) await expect(list.getByText(template.name, { exact: true })).toBeVisible();
  const inputCounts: Record<string, number> = {
    'chapter-writing': 10, 'chapter-outline': 8, 'volume-outline': 8, worldbuilding: 3,
    'character-design': 8, 'consistency-review': 5, 'foreshadowing-analysis': 5, 'prose-polishing': 4,
  };
  for (const preset of templates) {
    await list.getByText(preset.name, { exact: true }).click();
    const create = dialog(page, '从模板创建工作流');
    await expect(text(create, '工作流名称')).toHaveValue(preset.name);
    await button(create, '创建').click();
    await expect(workspace(page).getByRole('heading', { name: preset.name, exact: true })).toBeVisible();
    const start = preset.nodes.find(node => node.type === 'start')!;
    await expect(card(page, start.id)).toHaveAttribute('aria-label', '小说输入');
    await expect(card(page, start.id).getByText(`${inputCounts[preset.id]} 项输入`, { exact: true })).toBeVisible();
    await expect(card(page, start.id).getByText(/份资源/)).toHaveCount(0);
    await card(page, start.id).click();
    const fields = inputFields(page);
    await expect(button(fields, '添加输入')).toHaveCount(1);
    await expect(fields.getByRole('button', { name: /^移除 / })).toHaveCount(inputCounts[preset.id]);
    if (preset.id === 'chapter-writing') await expectAutomaticChapterReads(fields, start.config.resources!);
    const plain = preset.inputs.find(field => field.type === 'text' || field.type === 'long_text')!;
    const document = preset.inputs.find(field => ['chapter', 'volume', 'worldbuilding', 'character'].includes(field.type))!;
    const renamed = new Map<string, string>();
    for (const input of [plain, document]) {
      const row = workflowInputRow(fields, input.label);
      await editInput(row);
      if (input === document) await expect(row.getByRole('group', { name: '默认文档', exact: true })).toBeVisible();
      const changedName = `${input.label}（作者修改）`;
      await text(row, '显示名称').fill(changedName);
      await expect(workflowInputRow(fields, changedName)).toBeVisible();
      renamed.set(input.id, changedName);
    }
    await save(page);
    const stored = (await api<Definition[]>('GET')).find(entry => entry.name === preset.name)!;
    for (const [id, label] of renamed) expect(stored.inputs.find(field => field.id === id)?.label).toBe(label);
    expect(stored.nodes.filter(node => node.type === 'agent').map(node => node.config.provider))
      .toEqual(preset.nodes.filter(node => node.type === 'agent').map(() => 'agy'));
    if (preset !== templates.at(-1)) await showTemplates.click();
  }
});

test('章节创作自动读取：已有副本缺少绑定或残留旧目标也只按运行章节取材', async ({ page, request, app }) => {
  await projectFor(page, app);
  const api = workflowApi(request, page);
  const template = (await api<Definition[]>('GET', '/templates')).find(item => item.id === 'chapter-writing')!;
  const start = template.nodes.find(node => node.type === 'start')!;
  const volume = await addNovelResource(request, page, 'volumes', { title: '目标卷', kind: 'volume', body: '当前分卷正文' });
  const former = await addNovelResource(request, page, 'volumes', { title: '旧目标卷', kind: 'volume' });
  const previous = await addNovelResource(request, page, 'chapters', { title: '前文', kind: 'chapter', parent_id: volume });
  const chapter = await addNovelResource(request, page, 'chapters', { title: '指定运行章', kind: 'chapter', parent_id: volume });
  const staleChapter = await addNovelResource(request, page, 'chapters', { title: '旧目标章', kind: 'chapter', parent_id: former });
  const character = await addNovelResource(request, page, 'characters', { kind: 'character', title: '相关人物样本' });
  const setting = await addNovelResource(request, page, 'worldbuilding', { kind: 'worldbuilding', title: '相关设定样本' });
  async function outline(scope: string, title: string, target_id: string | null) {
    return addNovelResource(request, page, 'outlines', { title, kind: 'outline', meta: { scope, target_id } });
  }
  const book = await outline('book', '唯一总纲', null);
  const volumeOutline = await outline('volume', '目标卷大纲', volume);
  const chapterOutline = await outline('chapter', '目标细纲', chapter);
  await outline('chapter', '旧目标细纲', staleChapter);
  const copyReads = start.config.resources!.map(read => {
    if (read.id === 'volume') return { id: read.id, name: read.name, selector: read.selector };
    if (read.id === 'outline') return { ...read, chapter: { collection: 'chapters', id: staleChapter } };
    return read;
  });
  const fixed = { id: 'fixed', name: '自定义附加文档', selector: 'selected', reference: { collection: 'chapters', id: staleChapter } };
  const readback = '{{nodes.start.output.resources}}';
  const copy = await api<Definition>('POST', '', {
    ...template, name: '已有章节创作副本',
    nodes: [{ ...start, config: { ...start.config, resources: [...copyReads, fixed] } },
      { id: 'end', type: 'end', name: '结束', position: { x: 250, y: 0 }, config: { summary: readback } }],
    edges: [{ id: 'read-end', source: 'start', target: 'end' }], outputs: { readback },
  }, 201);
  await enterWorkflows(page);
  await openDefinition(page, copy.name);
  await card(page, 'start').click();
  const fields = inputFields(page);
  await expectAutomaticChapterReads(fields, copyReads);
  const customRead = workflowInputRow(fields, fixed.name);
  await editInput(customRead);
  await expect(customRead.getByRole('combobox', { name: '读取方式' })).toHaveValue('selected');
  await expect(button(customRead, '指定资源')).toBeVisible();

  const run = await completedRun(page, request, copy, async launch => {
    await button(launch, '开始运行').click();
    await expect(launch.getByRole('alert')).toHaveText('请填写「目标章节」。');
    const target = launch.getByRole('group', { name: '目标章节 *', exact: true });
    await expect(launch.getByRole('button', { name: '选择资源', exact: true })).toHaveCount(3);
    await button(target, '选择资源').click();
    const picker = launch.getByRole('region', { name: '引用小说资源', exact: true });
    await button(picker, '指定运行章 章节').click();
    for (const [label, title, category] of [
      ['相关人物', '相关人物样本', '人物'],
      ['相关设定', '相关设定样本', '世界观'],
    ]) {
      const field = launch.getByRole('group', { name: label, exact: true });
      await button(field, '选择资源').click();
      await choose(picker, title, category);
      await button(picker, '关闭资源搜索').click();
    }
  });
  const { resources } = run.nodes.start.output as { resources: Record<string, { resources: { id: string }[] }> };
  expect(Object.fromEntries(Object.entries(resources).map(([key, group]) => [key, group.resources.map(item => item.id)]))).toEqual({
    book: [book], volume: [volumeOutline], chapter_volume: [volume], outline: [chapterOutline],
    preceding: [previous], original: [chapter], characters: [character], world: [setting], fixed: [staleChapter],
  });
});

test('唯一添加输入可混合文本和三种文档来源，重开执行与移除不改书', async ({ page, request, app }) => {
  const root = await projectFor(page, app);
  const api = workflowApi(request, page);
  const volume = await addNovelResource(request, page, 'volumes', { kind: 'volume', title: '输入资源卷' });
  const previous = await addNovelResource(request, page, 'chapters', { kind: 'chapter', parent_id: volume, order: 1, title: '潮印前章', body: '灯塔的首段。' });
  const target = await addNovelResource(request, page, 'chapters', { kind: 'chapter', parent_id: volume, order: 2, title: '潮印目标章', body: '第二章。' });
  const character = await addNovelResource(request, page, 'characters', { kind: 'character', title: '潮印船长', body: '船长守着灯塔。' });
  const chapterFile = (await documents(root, 'chapters')).find(file => file.metadata.id === previous)!;
  const characterFile = (await documents(root, 'characters')).find(file => file.metadata.id === character)!;
  const initialBytes = await Promise.all([chapterFile, characterFile].map(file => readFile(file.path)));
  const name = '自动读取试跑';
  await enterWorkflows(page);
  await button(page, '新建工作流').click();
  const create = dialog(page, '新建工作流');
  await text(create, '工作流名称').fill(name);
  await button(create, '创建').click();
  await expect(card(page, 'start')).toHaveAttribute('aria-label', '小说输入');
  await card(page, 'start').click();
  await expect(button(workspace(page), '复制节点')).toBeDisabled();
  await expect(button(workspace(page), '删除选中')).toBeDisabled();
  await page.keyboard.press('Delete');
  await expect(canvas(page).locator('.react-flow__node')).toHaveCount(2);
  await button(workspace(page), '添加节点').click();
  const menu = workspace(page).getByLabel('节点类型');
  await expect(button(menu, '提示词')).toBeVisible();
  await expect(button(menu, '小说资源')).toHaveCount(0);
  await expect(button(menu, '小说输入')).toHaveCount(0);
  await button(workspace(page), '添加节点').click();

  const fields = inputFields(page);
  await expect(button(workspace(page), '添加输入')).toHaveCount(1);
  await expect(button(workspace(page), '添加资源')).toHaveCount(0);
  await button(fields, '添加输入').click();
  const types = fields.getByRole('group', { name: '输入类型', exact: true });
  await expect(types.getByRole('button')).toHaveText(['文本', '长文本', '数字', '布尔', '单选', '多选', '文档']);
  await button(types, '文本').click();
  await text(fields, '显示名称').fill('作者备注');
  await text(workflowInputRow(fields, '作者备注'), '默认值').fill('从港口写起');

  const picker = await openDocumentInput(fields);
  await expect(fields.getByRole('combobox', { name: '文档来源', exact: true })).toHaveValue('fixed');
  await choose(picker, '潮印前章', '章节');
  await choose(picker, '潮印船长', '人物');
  const markup = await fields.evaluate(element => element.outerHTML);
  for (const file of [chapterFile, characterFile]) {
    for (const path of [file.path, file.path.replaceAll('\\', '/'), relative(root, file.path).replaceAll('\\', '/'), `${file.metadata.id}.md`]) {
      expect(markup).not.toContain(path);
    }
  }
  await button(picker, '关闭资源搜索').click();
  await openDocumentInput(fields);
  const source = fields.getByRole('combobox', { name: '文档来源', exact: true });
  await source.selectOption({ label: '运行时选择' });
  await text(workflowInputRow(fields, '文档'), '显示名称').fill('目标章节');

  await openDocumentInput(fields);
  await source.selectOption({ label: '自动读取' });
  await fields.getByRole('combobox', { name: '读取方式', exact: true }).selectOption('previous_chapters');
  const automatic = workflowInputRow(fields, '前若干章节');
  await button(automatic.getByRole('group', { name: '目标章节来源' }), '变量引用').click();
  await variables(automatic).selectOption({ label: '目标章节 · 文档引用' });
  await automatic.getByRole('spinbutton', { name: '章节数量', exact: true }).fill('2');
  const names = ['作者备注', '潮印前章', '潮印船长', '目标章节', '前若干章节'];
  for (const input of names) await expect(workflowInputRow(fields, input)).toBeVisible();
  await expect(card(page, 'start').getByText('5 项输入', { exact: true })).toBeVisible();
  await expect(fields.getByRole('button', { name: /^移除 / })).toHaveCount(5);
  await save(page);
  const stored = (await api<Definition[]>('GET')).find(definition => definition.name === name)!;
  const runtime = stored.inputs.find(input => input.label === '目标章节')!;
  expect(stored.inputs.find(input => input.label === '作者备注')).toMatchObject({ type: 'text', default: '从港口写起' });
  const reads = stored.nodes.find(node => node.type === 'start')!.config.resources!;
  expect(reads.filter(entry => entry.name === '潮印前章' || entry.name === '潮印船长').map(entry => entry.name))
    .toEqual(['潮印前章', '潮印船长']);
  const auto = reads.find(entry => entry.name === '前若干章节')!;
  const fixedChapter = reads.find(entry => entry.name === '潮印前章')!;
  const fixedCharacter = reads.find(entry => entry.name === '潮印船长')!;
  expect([auto, fixedChapter, fixedCharacter]).toMatchObject([
    { selector: 'previous_chapters', chapter: `{{inputs.${runtime.id}}}`, count: 2 },
    { selector: 'selected', reference: [{ collection: 'chapters', id: previous }] },
    { selector: 'selected', reference: [{ collection: 'characters', id: character }] },
  ]);

  await page.reload();
  await openDefinition(page, name);
  await expect(canvas(page).locator('.react-flow__node')).toHaveCount(2);
  await card(page, 'start').click();
  for (const input of names) await expect(workflowInputRow(fields, input)).toBeVisible();
  const reopenedPicker = await openDocumentInput(fields);
  await reopenedPicker.getByRole('searchbox', { name: '搜索可引用资源' }).fill('潮印');
  await expect(button(reopenedPicker, '潮印前章 章节')).toBeDisabled();
  await expect(button(reopenedPicker, '潮印船长 人物')).toBeDisabled();
  await button(reopenedPicker, '关闭资源搜索').click();
  await button(workspace(page), '添加节点').click();
  await button(menu, '提示词').click();
  const prompt = nodeKind(page, 'prompt');
  const end = stored.nodes.find(node => node.type === 'end')!.id;
  await button(canvas(page), 'Fit View').click();
  await connectWorkflowNodes(page, card(page, 'start'), prompt);
  await connectWorkflowNodes(page, prompt, card(page, end));
  await expect(canvas(page).locator('.react-flow__edge')).toHaveCount(3);
  await prompt.click();
  await expectSimplifiedNodeConfig(workspace(page));
  const template = text(workspace(page), '提示词模板');
  await template.clear();
  const startPath = 'nodes.start.output.resources';
  await expect(variables(workspace(page)).getByRole('option', { name: '潮印船长 · 正文', exact: true })).toHaveCount(1);
  await variables(workspace(page)).selectOption({ label: '潮印前章 · 正文' });
  await expect(template).toHaveValue(`{{${startPath}.${fixedChapter.id}.content}}`);
  const promptId = (await prompt.getAttribute('data-id'))!;

  await card(page, end).click();
  const summary = text(workspace(page), /^汇总结果/);
  const selectVariable = async (label: string) => {
    await summary.clear();
    await variables(workspace(page)).selectOption({ label });
    return summary.inputValue();
  };
  const body = await selectVariable('前若干章节 · 正文');
  expect(body).toBe(`{{${startPath}.${auto.id}.content}}`);
  const chapters = await selectVariable('潮印前章 · 文档列表');
  expect(chapters).toBe(`{{${startPath}.${fixedChapter.id}.resources}}`);
  const targetBody = await selectVariable('目标章节 · 正文');
  await summary.fill(JSON.stringify({
    body, chapters, targetBody, originalInput: `{{inputs.${runtime.id}}}`, prompt: `{{nodes.${promptId}.output}}`,
  }));
  const run = await completedRun(page, request, stored, async launch => {
    await expect(text(launch, '作者备注')).toHaveValue('从港口写起');
    const targetField = launch.getByRole('group', { name: /^目标章节(?: \*)?$/ });
    await button(targetField, '选择资源').click();
    const livePicker = targetField.getByRole('region', { name: '引用小说资源', exact: true });
    await livePicker.getByRole('searchbox', { name: '搜索可引用资源' }).fill('潮印目标章');
    await button(livePicker, '潮印目标章 章节').click();
  });
  expect(run.result.output).toMatchObject({
    body: '灯塔的首段。', chapters: [{ collection: 'chapters', id: previous }], targetBody: '第二章。',
    originalInput: { collection: 'chapters', id: target }, prompt: '灯塔的首段。',
  });
  expect(run.nodes[promptId].output).toBe('灯塔的首段。');
  expect(run.nodes.start.output).toMatchObject({ resources: { [fixedCharacter.id]: { content: '船长守着灯塔。' } } });

  await openDefinition(page, name);
  await card(page, 'start').click();
  await button(workflowInputRow(fields, '潮印船长'), '移除 潮印船长').click();
  await save(page);
  await page.reload();
  await openDefinition(page, name);
  await card(page, 'start').click();
  await expect(workflowInputRow(fields, '潮印船长')).toHaveCount(0);
  await expect(card(page, 'start').getByText('4 项输入', { exact: true })).toBeVisible();
  expect(await Promise.all([chapterFile, characterFile].map(file => readFile(file.path)))).toEqual(initialBytes);
  const pickerAfterRemoval = await openDocumentInput(fields);
  await pickerAfterRemoval.getByRole('searchbox', { name: '搜索可引用资源' }).fill('潮印船长');
  await expect(button(pickerAfterRemoval, '潮印船长 人物')).toBeEnabled();
});

test('新建 Agent 默认 agy，单独引用目标文档并手选 OMP 后保存重开', async ({ page, request, app }) => {
  await projectFor(page, app);
  const api = workflowApi(request, page);
  const target = await addNovelResource(request, page, 'characters', { kind: 'character', title: '绳桥守卫', body: '守卫只在晨雾中交接。' });
  const other = await addNovelResource(request, page, 'characters', { kind: 'character', title: '暗礁舵手', body: '舵手隐瞒航海笔记。' });
  const name = 'Agent 仅使用指定正文';
  const graph = await api<Definition>('POST', '', {
    name,
    nodes: [
      { id: 'start', type: 'start', name: '小说输入', position: { x: 0, y: 0 }, config: { resources: [
        { id: 'read_target', name: '指定文档', selector: 'selected', reference: [{ collection: 'characters', id: target }] },
        { id: 'read_other', name: '另一份文档', selector: 'selected', reference: [{ collection: 'characters', id: other }] },
      ] } },
      { id: 'end', type: 'end', name: '结束', position: { x: 500, y: 0 } },
    ],
    edges: [{ id: 'a', source: 'start', target: 'end' }],
  }, 201);
  await enterWorkflows(page);
  await openDefinition(page, name);
  await card(page, 'start').click();
  await button(workspace(page), '添加节点').click();
  await button(workspace(page).getByLabel('节点类型'), 'Agent').click();
  const agent = nodeKind(page, 'agent');
  const provider = workspace(page).getByRole('combobox', { name: 'Agent 适配器', exact: true });
  await expect(provider).toHaveValue('agy');
  await expectSimplifiedNodeConfig(workspace(page));
  await button(canvas(page), 'Fit View').click();
  await connectWorkflowNodes(page, card(page, 'start'), agent);
  await connectWorkflowNodes(page, agent, card(page, 'end'));
  await expect(canvas(page).locator('.react-flow__edge')).toHaveCount(3);
  await agent.click();
  const task = text(workspace(page), '任务提示词 / 输入变量');
  const picker = variables(workspace(page));
  await task.clear();
  await button(workspace(page), '运行').click();
  await expect(workspace(page).getByRole('status').getByText(/避免把小说文档随上游的完整输出发给 Agent/)).toBeVisible();
  await expect(dialog(page, `运行「${name}」`)).toHaveCount(0);
  await expect(picker.getByRole('option', { name: '另一份文档 · 正文', exact: true })).toHaveCount(1);
  await picker.selectOption({ label: '指定文档 · 正文' });
  const expression = '{{nodes.start.output.resources.read_target.content}}';
  await expect(task).toHaveValue(expression);
  await provider.selectOption('omp');
  await save(page);
  const stored = await api<Definition>('GET', `/${graph.id}`);
  expect(stored.nodes.find(node => node.type === 'agent')?.config).toMatchObject({ provider: 'omp', prompt: expression });
  await page.reload();
  await openDefinition(page, name);
  await agent.click();
  await expect(provider).toHaveValue('omp');
  await expect(task).toHaveValue(expression);
});

test('旧版定义提示重新创建、不能编辑复制，手动删除不影响只读历史', async ({ page, request, app }) => {
  await projectFor(page, app);
  const api = workflowApi(request, page);
  const project = new URL(page.url()).pathname.split('/')[2];
  const { id, name, runId } = seedLegacyDefinition(app.root, project);

  await enterWorkflows(page);
  const definitions = page.getByRole('list', { name: '我的工作流' });
  const row = definitions.getByRole('listitem').filter({ hasText: name });
  await expect(row.getByText('旧版 · 需重新创建', { exact: true })).toBeVisible();
  await row.getByText(name, { exact: true }).click();
  const legacy = page.getByRole('region', { name: '不支持的旧工作流' });
  await expect(legacy.getByText(/请新建工作流/)).toBeVisible();
  await expect(workspace(page)).toHaveCount(0);
  expect((await api<Definition[]>('GET')).find(item => item.id === id)?.nodes.map(node => node.type)).toContain('resource');

  await button(row, `${name}的操作`).click();
  await expect(page.getByRole('menuitem', { name: '复制', exact: true })).toHaveCount(0);
  await expect(page.getByRole('menuitem', { name: '重命名', exact: true })).toHaveCount(0);
  await page.getByRole('menuitem', { name: '删除', exact: true }).click();
  await button(dialog(page, `删除「${name}」？`), '删除定义').click();
  await expect(row).toHaveCount(0);
  expect((await api<Definition[]>('GET')).some(item => item.id === id)).toBe(false);

  await button(page.getByRole('navigation', { name: '工作流导航' }), '执行历史').click();
  await page.getByRole('list', { name: '执行历史' }).getByText(name, { exact: true }).click();
  const history = page.getByRole('region', { name: '工作流运行' });
  await expect(history.getByText('旧版历史 · 只读', { exact: true })).toBeVisible();
  await expect(history.getByLabel('运行快照画布').locator('[data-kind="resource"]')).toHaveCount(1);
  await expect(button(history, '重试节点')).toHaveCount(0);
  expect((await api<{ id: string }>('GET', `/runs/${runId}`)).id).toBe(runId);
});

test('提示词可预填及显式删空，人工审阅无超时', async ({ page, request, app }) => {
  await projectFor(page, app);
  const api = workflowApi(request, page);
  const name = '输入值类型验收';
  const nodes = [
    { id: 'start', type: 'start', name: '作者的运行入口', description: '输入节点说明仍保留' },
    { id: 'review', type: 'review', name: '作者慢慢确认', config: { content: '审阅这段正文。' }, strategy: { timeout_seconds: 1 } },
    { id: 'end', type: 'end', name: '结束' },
  ].map((node, i) => ({ ...node, position: { x: i * 240, y: 0 } }));
  const initial = await api<Definition>('POST', '', { name, description: '工作流说明仍保留', nodes,
    edges: nodes.slice(1).map((node, index) => ({ id: `link-${index}`, source: nodes[index].id, target: node.id })),
    inputs: [
      { id: 'draft', label: '保存时清空', type: 'long_text', required: false, default: '要从定义移除的文字', description: '旧字段不应显示' },
      { id: 'text_clear', label: '运行时清空文本', type: 'text', required: false, default: '不可偷偷回填' },
      { id: 'num_clear', label: '运行时清空数字', type: 'number', required: false, default: 42 },
      { id: 'multi_clear', label: '运行时清空多选', type: 'multiselect', required: false, options: ['甲', '乙'], default: ['甲'] },
      { id: 'zero', label: '保留零', type: 'number', required: false, default: 0 },
      { id: 'no', label: '保留否', type: 'boolean', required: false, default: false },
      { id: 'required', label: '必须输入', type: 'text', required: true, default: '必填预填' },
      { id: 'unset', label: '未填写', type: 'text', required: false },
    ] }, 201);
  await enterWorkflows(page);
  await openDefinition(page, name);
  await expect(text(workspace(page), '说明')).toHaveValue('工作流说明仍保留');
  await card(page, 'start').click();
  await expectSimplifiedNodeConfig(workspace(page));
  await expect(text(workspace(page), '节点名称')).toHaveValue('作者的运行入口');
  const fields = inputFields(page);
  const from = (label: string) => workflowInputRow(fields, label);
  await editInput(from('保留零'));
  await expect(from('保留零').getByRole('spinbutton', { name: '默认值' })).toHaveValue('0');
  await editInput(from('保留否'));
  await expect(from('保留否').getByRole('combobox', { name: '默认值' })).toHaveValue('false');
  await editInput(from('保存时清空'));
  const draftPrompt = text(from('保存时清空'), '默认值');
  await expect(draftPrompt).toHaveValue('要从定义移除的文字');
  await expect(fields.getByLabel('说明', { exact: true })).toHaveCount(0);
  await expect(button(fields, '清除默认值')).toHaveCount(0);
  await draftPrompt.clear();

  await card(page, 'review').click();
  await expectSimplifiedNodeConfig(workspace(page));
  await workspace(page).getByText('执行策略', { exact: true }).click();
  await expect(workspace(page).getByRole('spinbutton', { name: '最大重试次数', exact: true })).toBeVisible();
  await expect(workspace(page).getByLabel('超时（秒）', { exact: true })).toHaveCount(0);
  await save(page);
  const stored = (await api<Definition[]>('GET')).find(definition => definition.id === initial.id)!;
  expect(stored.inputs.find(input => input.id === 'draft')).toMatchObject({ default: '' });
  expect(stored.inputs.find(input => input.id === 'draft')).not.toHaveProperty('description');
  await page.reload();
  await openDefinition(page, name);
  await card(page, 'start').click();
  await editInput(from('保存时清空'));
  await expect(draftPrompt).toHaveValue('');

  await button(workspace(page), '运行').click();
  const launch = dialog(page, `运行「${name}」`);
  await expect(text(launch, '保存时清空')).toHaveValue('');
  const clearText = text(launch, '运行时清空文本');
  const clearNumber = launch.getByRole('spinbutton', { name: '运行时清空数字' });
  const clearMulti = launch.getByRole('listbox', { name: '运行时清空多选' });
  const required = text(launch, '必须输入 *');
  await expect(clearText).toHaveValue('不可偷偷回填');
  await expect(clearNumber).toHaveValue('42');
  await expect(clearMulti).toHaveValues(['甲']);
  await expect(required).toHaveValue('必填预填');
  await expect(launch.getByRole('spinbutton', { name: '保留零' })).toHaveValue('0');
  await expect(launch.getByRole('combobox', { name: '保留否' })).toHaveValue('false');
  await clearText.clear();
  await clearNumber.clear();
  await clearMulti.selectOption([]);
  await required.fill('   ');
  await button(launch, '开始运行').click();
  await expect(launch.getByRole('alert')).toHaveText('请填写「必须输入」。');
  await required.fill('作者手填');
  const runPath = `${workflowPath}/${stored.id}/runs`;
  const responsePromise = page.waitForResponse(response => new URL(response.url()).pathname === runPath && response.request().method() === 'POST');
  await button(launch, '开始运行').click();
  const response = await responsePromise;
  expect(response.status()).toBe(202);
  expect(response.request().postDataJSON()).toEqual({ inputs: { text_clear: '', num_clear: null, multi_clear: [], required: '作者手填' } });
  const run = await response.json() as { inputs: unknown };
  expect(run.inputs).toEqual({ draft: '', text_clear: '', num_clear: null, multi_clear: [], zero: 0, no: false, required: '作者手填', unset: null });
  const review = page.getByRole('region', { name: '作者审阅' });
  await expect(review.getByText('审阅这段正文。', { exact: true })).toBeVisible();
  await expect(review.getByText(/超时|倒计时/)).toHaveCount(0);
});
