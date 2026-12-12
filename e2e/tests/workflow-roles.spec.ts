import type { Locator } from '@playwright/test';
import { test, expect } from '../fixtures/application.js';
import { projectFor } from '../fixtures/project.js';
import { button, dialog } from '../fixtures/ui.js';
import { workflowApi, workflowPath } from '../fixtures/workflow.js';

test.use({ scriptedWorkflow: true });

const name = '角色接力验收';
const artifactTitle = '角色审稿产物';

async function expectEffectiveOverrides(snapshot: Locator) {
  await expect(snapshot.locator('dt:text-is("model") + dd:visible')).toHaveText(/^writer-override\s*本次覆盖$/);
  await expect(snapshot.locator('dt:text-is("effort") + dd:visible')).toHaveText(/^high\s*本次覆盖$/);
}

test('从节点选择角色、覆盖原生配置并从运行历史读取冻结快照', async ({ page, request, app }, testInfo) => {
  await projectFor(page, app);
  const workflows = workflowApi(request, page);
  const roles = [
    { key: 'plan', name: '剧情策划', instructions: '明确写出候选方案。' },
    { key: 'writer', name: '章节主笔', instructions: '维持历史配置的主笔约束。' },
    { key: 'reviewer', name: '一致性审稿', instructions: '检查候选正文。' },
  ];
  const roleIds: Record<string, string> = {};
  for (const role of roles) {
    const response = await request.post(new URL('/api/v1/agents/roles', page.url()).href, {
      headers: { 'X-Workbench-Agent': '1' },
      data: { name: role.name, provider: 'omp', instructions: role.instructions,
        ...(role.key === 'writer' && { config: { model: 'writer-default', effort: 'low' } }) },
    });
    expect(response.status(), await response.text()).toBe(201);
    roleIds[role.key] = (await response.json() as { id: string }).id;
  }

  const steps = [
    { id: 'start', type: 'start', name: '开始', config: {} },
    { id: 'plan', type: 'agent', name: '构思情节', config: { provider: 'omp', prompt: '规划潮声场景。' } },
    { id: 'approve', type: 'review', name: '作者确认方案', config: {} },
    { id: 'writer', type: 'agent', name: '写章节', config: { provider: 'omp', prompt: '根据方案写作：{{nodes.approve.output}}。' } },
    { id: 'reviewer', type: 'agent', name: '审查稿件', config: { provider: 'omp', prompt: '审查：{{nodes.writer.output}}。' } },
    { id: 'save', type: 'output', name: '保存审稿', config: { name: artifactTitle } },
    { id: 'end', type: 'end', name: '结束', config: {} },
  ];
  const definition = await workflows<{ id: string }>('POST', '', {
    name, nodes: steps.map((step, index) => ({ ...step, position: { x: index * 205, y: 0 } })),
    edges: steps.slice(1).map((step, index) => ({ id: `edge-${index}`, source: steps[index].id, target: step.id })),
  }, 201);

  const module = page.getByRole('navigation', { name: '工作台模块' });
  const nav = page.getByRole('navigation', { name: '工作流导航' });
  await button(module, '工作流').click();
  await page.getByRole('list', { name: '我的工作流' }).getByRole('button', { name: new RegExp(`^${name}\\s`) }).click();
  const editor = page.getByRole('region', { name: '工作流编辑器' });
  const inspector = editor.getByRole('complementary', { name: '工作流配置' });
  for (const role of roles) {
    await editor.getByLabel('工作流编辑画布').locator(`.react-flow__node[data-id="${role.key}"]`).click();
    await inspector.getByRole('combobox', { name: 'Agent 配置模式' }).selectOption('role');
    const selector = inspector.getByRole('combobox', { name: '选择角色' });
    await selector.selectOption(roleIds[role.key]);
    await expect(selector).toHaveValue(roleIds[role.key]);
    await expect(selector.getByRole('option', { selected: true })).toContainText(role.name);
  }
  await editor.getByLabel('工作流编辑画布').locator('.react-flow__node[data-id="writer"]').click();
  await inspector.getByText('自定义模型 ID', { exact: true }).click();
  await inspector.getByRole('textbox', { name: '自定义模型', exact: true }).fill('writer-override');
  await inspector.getByRole('combobox', { name: '思考强度', exact: true }).selectOption('high');
  await inspector.getByRole('combobox', { name: '输出格式覆盖' }).selectOption('text');
  await button(inspector, '查看有效配置').click();
  const preview = inspector.getByRole('article', { name: '角色配置预览' });
  await expectEffectiveOverrides(preview);
  const warnings = preview.getByText('配置提醒', { exact: true });
  const warning = warnings.locator('..').locator('li').first();
  await expect(warnings).toBeVisible();
  await expect(warning).toBeAttached();
  await expect(warning).toBeHidden();
  await warnings.click();
  await expect(warning).toBeVisible();
  await warnings.click();
  await inspector.screenshot({ path: testInfo.outputPath('workflow-role-config.png') });

  await button(editor, '保存').click();
  await expect(editor.getByText('已保存', { exact: true })).toBeVisible();
  await button(editor, '验证').click();
  await expect(editor.getByText('验证通过', { exact: true })).toBeVisible();
  await button(editor, '运行').click();
  const started = page.waitForResponse(response => response.request().method() === 'POST' &&
    new URL(response.url()).pathname === `${workflowPath}/${definition.id}/runs`);
  await button(dialog(page, `运行「${name}」`), '开始运行').click();
  const runResponse = await started;
  expect(runResponse.status(), await runResponse.text()).toBe(202);
  const { id: runId } = await runResponse.json() as { id: string };
  const run = page.getByRole('region', { name: '工作流运行' });
  const review = run.getByRole('region', { name: '作者审阅' });
  await expect(review.getByRole('heading', { name: '作者确认方案' })).toBeVisible();
  const changed = await request.patch(new URL(`/api/v1/agents/roles/${roleIds.writer}`, page.url()).href, {
    headers: { 'X-Workbench-Agent': '1' }, data: { name: '新版章节主笔', instructions: '不能进入已启动的运行。' },
  });
  expect(changed.status(), await changed.text()).toBe(200);
  await button(review, '确认并继续').click();
  await expect(run.locator('header').getByText('已完成', { exact: true })).toBeVisible();
  await expect(button(run, artifactTitle)).toBeVisible();
  const completed = await workflows<{
    nodes: Record<string, { attempts: { session_id: string; roleSnapshot: { role: { id: string; name: string }; effective: object } }[] }>;
  }>('GET', `/runs/${runId}`);
  const attempts = roles.map(({ key }) => completed.nodes[key].attempts[0]);
  expect(attempts.map(attempt => attempt.roleSnapshot.role.id)).toEqual(roles.map(role => roleIds[role.key]));
  expect(new Set(attempts.map(attempt => attempt.session_id)).size).toBe(3);
  expect(attempts[1].roleSnapshot).toMatchObject({ role: { name: '章节主笔' }, effective: { model: 'writer-override', effort: 'high' } });

  await page.reload();
  await button(module, '工作流').click();
  await button(nav, '执行历史').click();
  await page.getByRole('list', { name: '执行历史' }).getByRole('button', { name: new RegExp(`${name}.*已完成`) }).click();
  await run.getByLabel('运行快照画布').locator('.react-flow__node[data-id="writer"]').click();
  const detail = run.getByRole('complementary', { name: '运行详情' });
  await detail.getByText('节点角色快照 · 章节主笔', { exact: true }).click();
  const snapshot = detail.getByRole('article', { name: '角色配置快照' });
  await expectEffectiveOverrides(snapshot);
  await snapshot.getByText('角色指令', { exact: true }).click();
  await expect(snapshot.getByText('传递：首条普通用户消息 · 来源：角色配置')).toBeVisible();
  await expect(snapshot.getByText('维持历史配置的主笔约束。', { exact: true })).toBeVisible();
  await detail.screenshot({ path: testInfo.outputPath('workflow-role-history.png') });
});
