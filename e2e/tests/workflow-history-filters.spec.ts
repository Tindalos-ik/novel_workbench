import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import type { APIRequestContext, Page } from '@playwright/test';
import { test, expect } from '../fixtures/application.js';
import { projectFor } from '../fixtures/project.js';
import { button } from '../fixtures/ui.js';

// Fixed browser-local days. The lower/upper edge records are midnight and 23:59:59.999 in Asia/Shanghai.
test.use({ timezoneId: 'Asia/Shanghai' });
const lower = '2026-04-10';
const upper = '2026-04-12';
const chapterTitle = '雾港灯塔';
const otherTitle = '盐桥驿站';
const names = {
  after: 'Draft · 上界后一刻',
  otherName: 'Outline · 日期上界',
  otherAgent: 'Draft · 换手',
  noAgent: 'Draft · 无 Agent',
  otherChapter: 'Draft · 不同章节',
  failed: 'Draft · 失败',
  target: 'Draft · 日期下界',
  before: 'Draft · 下界前一刻',
} as const;
type Row = keyof typeof names;
const allRows = Object.keys(names) as Row[];
type ChapterRef = { collection: 'chapters'; id: string };
type Sample = {
  at: string;
  provider?: 'omp' | 'codex' | 'dynamic';
  legacyProvider?: boolean;
  status?: 'failed';
  source?: 'input' | 'references' | 'resources' | 'other';
};
const samples: Record<Row, Sample> = {
  after: { at: '2026-04-12T16:00:00.000Z', provider: 'omp' },
  otherName: { at: '2026-04-12T15:59:59.999Z', provider: 'omp', source: 'resources' },
  otherAgent: { at: '2026-04-12T04:00:00.000Z', provider: 'codex', legacyProvider: true },
  noAgent: { at: '2026-04-12T03:00:00.000Z' },
  otherChapter: { at: '2026-04-11T06:00:00.000Z', provider: 'omp', source: 'other' },
  failed: { at: '2026-04-11T04:00:00.000Z', provider: 'omp', status: 'failed', source: 'references' },
  target: { at: '2026-04-09T16:00:00.000Z', provider: 'dynamic' },
  before: { at: '2026-04-09T15:59:59.999Z', provider: 'omp' },
};

async function createResource(request: APIRequestContext, url: string, project: string, group: string, data: object) {
  const response = await request.post(`${url}/api/v1/${group}`, { data, headers: { 'X-Project-Id': project } });
  if (response.status() !== 201) throw new Error(`Creating ${group}: ${response.status()} ${await response.text()}`);
  return (await response.json() as { id: string }).id;
}

// Only historical records are preloaded in the isolated, real FastAPI SQLite store. Dates, terminal states,
// provider provenance and references are controlled independently without executing a CLI or intercepting HTTP.
function seedHistory(root: string, project: string, {
  chapter, other, rows = allRows,
}: { chapter?: ChapterRef; other?: ChapterRef; rows?: Row[] } = {}) {
  const db = new DatabaseSync(join(root, 'app-state', 'workflows.sqlite3'));
  try {
    db.exec('PRAGMA busy_timeout=2000; BEGIN IMMEDIATE');
    const insert = db.prepare('INSERT INTO runs (id,project_id,workflow_id,status,created_at,data) VALUES (?,?,?,?,?,?)');
    for (const key of rows) {
      const { at, provider, legacyProvider, status = 'completed', source = 'input' } = samples[key];
      const id = randomUUID().replaceAll('-', '');
      const workflowId = randomUUID().replaceAll('-', '');
      const metadata = {
        ...(provider && !legacyProvider && { provider: provider === 'dynamic' ? 'omp' : provider }),
        ...(chapter && (source === 'references' || source === 'resources') ? { [source]: [chapter] } : {}),
      };
      const nodes = [
        { id: 'start', type: 'start', name: '开始', config: {} },
        ...(provider ? [{ id: 'agent', type: 'agent', name: '创作', config: { provider: provider === 'dynamic' ? '{{inputs.provider}}' : provider } }] : []),
        { id: 'end', type: 'end', name: '结束', config: {} },
      ].map((entry, i) => ({ ...entry, description: '', inputs: [], outputs: [], position: { x: i * 240, y: 0 }, strategy: {} }));
      const inputRef = source === 'input' ? chapter : source === 'other' ? other : undefined;
      const inputs = [
        ...(inputRef ? [{ id: 'chapter', label: '目标章节', type: 'chapter', required: true }] : []),
        ...(provider === 'dynamic' ? [{ id: 'provider', label: 'Agent Provider', type: 'text', required: true }] : []),
      ];
      const snapshot = {
        id: workflowId, name: names[key], project_id: project, version: 1, category: '验收', description: '',
        inputs, nodes, edges: nodes.slice(1).map((entry, i) => ({ id: `link-${i}`, source: nodes[i].id, target: entry.id })),
        outputs: {}, layout: {}, created_at: at, updated_at: at,
      };
      const row = {
        id, project_id: project, workflow_id: workflowId, snapshot, status,
        inputs: { ...(inputRef && { chapter: inputRef }), ...(provider === 'dynamic' && { provider: 'omp' }) },
        nodes: Object.fromEntries(nodes.map(({ id: nodeId }) => {
          const state = nodeId === 'start' ? 'completed' : status === 'failed' && nodeId === 'end' ? 'skipped' : status;
          return [nodeId, { status: state, attempts: nodeId === 'agent' ? [{ id: `${id}-agent`, status, metadata }] : [] }];
        })),
        artifacts: [], created_at: at, updated_at: at, finished_at: at, result: null,
      };
      insert.run(id, project, workflowId, status, at, JSON.stringify(row));
    }
    db.exec('COMMIT');
  } finally { db.close(); }
}

async function openHistory(page: Page) {
  await page.reload(); // Discard any history query cached before seeding.
  await button(page.getByRole('navigation', { name: '工作台模块' }), '工作流').click();
  const sidebar = page.getByRole('complementary', { name: '工作流侧边栏' });
  await button(sidebar.getByRole('navigation', { name: '工作流导航' }), '执行历史').click();
  await sidebar.getByText('筛选执行历史', { exact: true }).click();
  return sidebar;
}

test('工作流历史：逐项筛选、日期边界、全部条件取交集、空结果与清除恢复', async ({ page, request, app }) => {
  await projectFor(page, app);
  const project = new URL(page.url()).pathname.split('/')[2];
  const volume = await createResource(request, app.url, project, 'volumes', { kind: 'volume', title: '历史筛选卷' });
  const chapter = await createResource(request, app.url, project, 'chapters', { kind: 'chapter', title: chapterTitle, parent_id: volume });
  const other = await createResource(request, app.url, project, 'chapters', { kind: 'chapter', title: otherTitle, parent_id: volume });
  seedHistory(app.root, project, { chapter: { collection: 'chapters', id: chapter }, other: { collection: 'chapters', id: other } });

  const sidebar = await openHistory(page);
  const history = sidebar.getByRole('list', { name: '执行历史' });
  const name = sidebar.getByRole('searchbox', { name: '搜索执行历史' });
  const start = sidebar.getByLabel('起始日期', { exact: true });
  const end = sidebar.getByLabel('结束日期', { exact: true });
  const status = sidebar.getByRole('combobox', { name: '状态', exact: true });
  const resource = sidebar.getByRole('searchbox', { name: '相关小说资源' });
  const agent = sidebar.getByRole('combobox', { name: 'Agent', exact: true });
  const empty = sidebar.getByText('没有匹配的记录。', { exact: true });
  async function expectRows(...expected: Row[]) {
    await expect(history.getByRole('listitem')).toHaveCount(expected.length);
    for (const row of expected) await expect(history.getByText(names[row], { exact: true })).toBeVisible();
    if (expected.length) await expect(empty).toBeHidden();
    else await expect(empty).toBeVisible();
  }
  await expectRows(...allRows);

  await test.step('名称：快照名的子串、忽略大小写与首尾空格', async () => {
    await name.fill('  dRaFt  ');
    await expectRows('after', 'otherAgent', 'noAgent', 'otherChapter', 'failed', 'target', 'before');
    await name.fill('不存在的快照');
    await expectRows();
    await name.clear();
    await expectRows(...allRows);
  });

  await test.step('日期：单侧、含首尾整日、同日、反向区间', async () => {
    await start.fill(lower);
    await expectRows('after', 'otherName', 'otherAgent', 'noAgent', 'otherChapter', 'failed', 'target');
    await start.clear();
    await end.fill(upper);
    await expectRows('otherName', 'otherAgent', 'noAgent', 'otherChapter', 'failed', 'target', 'before');
    await start.fill(lower);
    await expectRows('otherName', 'otherAgent', 'noAgent', 'otherChapter', 'failed', 'target');
    await end.fill(lower);
    await expectRows('target');
    await end.fill('2026-04-09');
    await expectRows();
    await start.clear();
    await end.clear();
    await expectRows(...allRows);
  });

  await test.step('状态、关联资源与 Agent 分别匹配不同记录', async () => {
    await status.selectOption({ label: '已完成' });
    await expectRows('after', 'otherName', 'otherAgent', 'noAgent', 'otherChapter', 'target', 'before');
    await status.selectOption({ label: '失败' });
    await expectRows('failed');
    await status.selectOption({ label: '全部状态' });
    await resource.fill('雾港');
    await expectRows('after', 'otherName', 'otherAgent', 'noAgent', 'failed', 'target', 'before');
    await resource.fill(chapter);
    await expectRows('after', 'otherName', 'otherAgent', 'noAgent', 'failed', 'target', 'before');
    await resource.fill(otherTitle);
    await expectRows('otherChapter');
    await resource.clear();
    await agent.selectOption({ label: 'OMP' });
    await expectRows('after', 'otherName', 'otherChapter', 'failed', 'target', 'before');
    await agent.selectOption({ label: 'Codex' });
    await expectRows('otherAgent');
    await agent.selectOption({ label: '全部 Agent' });
    await expectRows(...allRows);
  });

  await test.step('组合：每个条件都排除独立对照；冲突时无结果，清除后完全恢复', async () => {
    await name.fill('draft');
    await start.fill(lower);
    await end.fill(upper);
    await status.selectOption({ label: '已完成' });
    await resource.fill(chapterTitle);
    await agent.selectOption({ label: 'OMP' });
    await expectRows('target');

    await name.clear();
    await expectRows('otherName', 'target');
    await name.fill('draft');
    await start.clear();
    await expectRows('target', 'before');
    await start.fill(lower);
    await end.clear();
    await expectRows('after', 'target');
    await end.fill(upper);
    await status.selectOption({ label: '全部状态' });
    await expectRows('failed', 'target');
    await status.selectOption({ label: '已完成' });
    await resource.clear();
    await expectRows('otherChapter', 'target');
    await resource.fill(chapterTitle);
    await agent.selectOption({ label: '全部 Agent' });
    await expectRows('otherAgent', 'noAgent', 'target');
    await agent.selectOption({ label: 'OMP' });
    await expectRows('target');

    await status.selectOption({ label: '失败' });
    await agent.selectOption({ label: 'Codex' });
    await expectRows();
    await agent.selectOption({ label: '全部 Agent' });
    await expectRows('failed');
    await status.selectOption({ label: '全部状态' });
    await name.clear();
    await start.clear();
    await end.clear();
    await resource.clear();
    await expectRows(...allRows);
  });
});

test('工作流历史：仅动态配置时，下拉候选应显示实际执行的 OMP', async ({ page, app }) => {
  await projectFor(page, app);
  const project = new URL(page.url()).pathname.split('/')[2];
  seedHistory(app.root, project, { rows: ['target', 'noAgent'] });
  const sidebar = await openHistory(page);
  const history = sidebar.getByRole('list', { name: '执行历史' });
  await expect(history.getByRole('listitem')).toHaveCount(2);
  await expect(history.getByText(names.target, { exact: true })).toBeVisible();
  await expect(history.getByText(names.noAgent, { exact: true })).toBeVisible();
  const agent = sidebar.getByRole('combobox', { name: 'Agent', exact: true });
  await expect(agent).toBeVisible();

  await expect(agent.getByRole('option')).toHaveText(['全部 Agent', 'OMP'], { timeout: 2000 });
  await agent.selectOption({ label: 'OMP' });
  await expect(agent).toHaveValue('omp');
  await expect(history.getByRole('listitem')).toHaveCount(1);
  await expect(history.getByText(names.target, { exact: true })).toBeVisible();
  await expect(history.getByText(names.noAgent, { exact: true })).toHaveCount(0);
});
