import type { APIRequestContext, Locator, Page, TestInfo } from '@playwright/test';
import { expect, test } from '../fixtures/application.js';
import { projectFor } from '../fixtures/project.js';
import { button, dialog } from '../fixtures/ui.js';
import { connectWorkflowNodes, expectSimplifiedNodeConfig, workflowApi, workflowPath } from '../fixtures/workflow.js';

type Point = { x: number; y: number };
type Viewport = Point & { zoom: number };
type Graph = { id: string; nodes: { id: string; name: string; position: Point }[] };
const names = ['验收开始', '验收提示词', '验收结束'];

async function openCanvas(page: Page, request: APIRequestContext, app: { root: string; url: string }) {
  await projectFor(page, app);
  const api = workflowApi(request, page);
  const definition = await api<Graph>('POST', '', {
    name: '画布交互验收',
    layout: { viewport: { x: 82, y: 95, zoom: 1 } },
    nodes: [
      { id: 'start', type: 'start', name: names[0], position: { x: 0, y: 0 } },
      { id: 'prompt', type: 'prompt', name: names[1], position: { x: 220, y: 0 }, config: { template: '无需调用 Agent。' } },
      { id: 'end', type: 'end', name: names[2], position: { x: 450, y: 190 } },
    ],
    edges: [{ id: 'a', source: 'start', target: 'prompt' }, { id: 'b', source: 'prompt', target: 'end' }],
  }, 201);
  await button(page.getByRole('navigation', { name: '工作台模块' }), '工作流').click();
  await page.getByRole('list', { name: '我的工作流' }).getByRole('button', { name: '画布交互验收 创作', exact: true }).click();
  const editor = page.getByRole('region', { name: '工作流编辑器' });
  const canvas = editor.getByLabel('工作流编辑画布', { exact: true });
  const node = (id: string) => canvas.locator(`.react-flow__node[data-id="${id}"]`);
  const nodes = canvas.locator('.react-flow__node');
  await expect(nodes).toHaveCount(3);
  await expect(node('start')).toBeVisible();
  await expect.poll(() => view(canvas)).toMatchObject({ x: 82, y: 95, zoom: 1 });
  return { api, definition, editor, canvas, node, nodes };
}

async function box(locator: Locator) {
  await expect(locator).toBeVisible();
  const rect = await locator.boundingBox();
  if (!rect) throw new Error('元素没有可观察的画布坐标');
  return rect;
}

async function view(canvas: Locator): Promise<Viewport> {
  return canvas.locator('.react-flow__viewport').evaluate(element => {
    const matrix = new DOMMatrixReadOnly(getComputedStyle(element).transform);
    return { x: matrix.e, y: matrix.f, zoom: matrix.a };
  });
}

async function frames(nodes: Locator) {
  return nodes.evaluateAll(elements => elements.map(element => {
    const matrix = new DOMMatrixReadOnly(getComputedStyle(element).transform);
    return {
      id: element.getAttribute('data-id'), title: element.querySelector('.wf-node strong')?.textContent,
      x: matrix.e, y: matrix.f, selected: element.classList.contains('selected'),
    };
  }));
}

async function drag(page: Page, from: Point, to: Point) {
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(to.x, to.y, { steps: 12 });
  await page.mouse.up();
}

async function report(info: TestInfo, observations: Record<string, unknown>) {
  const body = JSON.stringify(observations);
  console.log(`[canvas] ${body}`);
  await info.attach('canvas-observations', { body, contentType: 'application/json' });
}

test('框选两个节点，成组拖动；复制时保留单一小说输入', async ({ page, request, app }, info) => {
  const observations: Record<string, unknown> = {};
  try {
    const { api, definition, editor, node, nodes } = await openCanvas(page, request, app);
    observations.initial = await frames(nodes);
    const first = await box(node('start')), second = await box(node('prompt'));
    await drag(page, { x: first.x - 20, y: first.y - 22 }, { x: second.x + second.width + 20, y: second.y + second.height + 24 });
    observations.marquee = await frames(nodes);
    await expect(node('start')).toHaveClass(/\bselected\b/);
    await expect(node('prompt')).toHaveClass(/\bselected\b/);
    await expect(node('end')).not.toHaveClass(/\bselected\b/);
    await expect(editor.getByRole('heading', { name: '已选 2 个节点' })).toBeVisible();

    const center = { x: first.x + first.width / 2, y: first.y + first.height / 2 };
    const delta = { x: 56, y: 85 };
    await drag(page, center, { x: center.x + delta.x, y: center.y + delta.y });
    const moved = await frames(nodes);
    observations.afterGroupDrag = moved;
    const [start, prompt, end] = moved;
    expect(start).toMatchObject({ id: 'start', selected: true });
    expect(prompt).toMatchObject({ id: 'prompt', selected: true });
    expect(end).toMatchObject({ id: 'end', x: 450, y: 190, selected: false });
    // The drag begins only after pointer movement crosses the library's threshold.
    expect(Math.abs(start.x - delta.x)).toBeLessThanOrEqual(10);
    expect(Math.abs(start.y - delta.y)).toBeLessThanOrEqual(10);
    expect({ x: prompt.x - start.x, y: prompt.y - start.y }).toEqual({ x: 220, y: 0 });

    await button(editor, '保存').click();
    await expect(editor.getByText('已保存', { exact: true })).toBeVisible();
    const saved = (await api<Graph[]>('GET')).find(item => item.id === definition.id);
    observations.savedPositions = saved?.nodes.map(({ id, position }) => ({ id, ...position }));
    expect(saved?.nodes).toMatchObject(moved.map(({ id, x, y }) => ({ id, position: { x, y } })));

    // Saving temporarily disables graph editing; select via the canvas again before the batch action.
    const a = await box(node('start')), b = await box(node('prompt'));
    await drag(page, { x: a.x - 20, y: a.y - 22 }, { x: b.x + b.width + 20, y: b.y + b.height + 24 });
    await expect(editor.getByRole('heading', { name: '已选 2 个节点' })).toBeVisible();
    await button(editor, '复制节点').click();
    await expect(nodes).toHaveCount(4);
    const copied = await frames(nodes);
    observations.afterCopy = copied;
    expect(copied.filter(item => item.selected).map(item => item.title)).toEqual([`${names[1]} 副本`]);
    await expect(nodes.locator('[data-kind="start"]')).toHaveCount(1);
    expect(copied.slice(0, 3)).toMatchObject(moved.map(item => ({ ...item, selected: false })));
  } finally {
    await report(info, observations);
  }
});

test('画布原生控件缩放、空格拖动平移，以及将全部节点重新适应视图', async ({ page, request, app }, info) => {
  const observations: Record<string, unknown> = {};
  try {
    const { canvas, nodes } = await openCanvas(page, request, app);
    const initial = await view(canvas);
    const originalNodes = await frames(nodes);
    observations.initial = initial;
    await button(canvas, 'Zoom In').click();
    await expect.poll(async () => (await view(canvas)).zoom).toBeGreaterThan(initial.zoom);
    const zoomedIn = await view(canvas);
    observations.zoomIn = zoomedIn;
    await button(canvas, 'Zoom Out').click();
    await expect.poll(async () => (await view(canvas)).zoom).toBeCloseTo(initial.zoom, 3);
    const zoomedOut = await view(canvas);
    observations.zoomOut = zoomedOut;

    const bounds = await box(canvas);
    const from = { x: bounds.x + 230, y: bounds.y + 355 };
    const delta = { x: 310, y: 170 };
    await page.mouse.click(from.x, from.y);
    await page.keyboard.down('Space');
    try {
      await drag(page, from, { x: from.x + delta.x, y: from.y + delta.y });
    } finally {
      await page.keyboard.up('Space');
    }
    const panned = await view(canvas);
    observations.spacePan = panned;
    expect(panned.x - zoomedOut.x, '画布水平平移').toBeCloseTo(delta.x, 0);
    expect(panned.y - zoomedOut.y, '画布垂直平移').toBeCloseTo(delta.y, 0);
    expect(panned.zoom).toBeCloseTo(zoomedOut.zoom, 3);

    const clipped = () => nodes.evaluateAll(elements => {
      const pane = elements[0].closest('.react-flow')!.getBoundingClientRect();
      return elements.filter(element => {
        const rect = element.getBoundingClientRect();
        return rect.left < pane.left - 1 || rect.top < pane.top - 1 || rect.right > pane.right + 1 || rect.bottom > pane.bottom + 1;
      }).map(element => element.getAttribute('data-id'));
    });
    const outsideBeforeFit = await clipped();
    observations.outsideBeforeFit = outsideBeforeFit;
    expect(outsideBeforeFit).toContain('end');
    await button(canvas, 'Fit View').click();
    await expect.poll(clipped).toEqual([]);
    observations.fit = await view(canvas);
    observations.outsideAfterFit = await clipped();
    expect(await view(canvas)).not.toEqual(panned);
    expect(await frames(nodes)).toEqual(originalNodes);
  } finally {
    await report(info, observations);
  }
});

test('不暴露端口编辑，但真假连线保存重开后分别生成对应产物', async ({ page, request, app }) => {
  await projectFor(page, app);
  const api = workflowApi(request, page);
  const name = '真假连线验收';
  const artifactTitle = '分支正文产物';
  const graph = await api<{ id: string }>('POST', '', {
    name,
    inputs: [{ id: 'go', label: '选真分支', type: 'boolean', required: true }],
    nodes: [
      { id: 'start', type: 'start', name: '小说输入', position: { x: 0, y: 130 } },
      { id: 'condition', type: 'condition', name: '选择正文路线', position: { x: 220, y: 130 },
        config: { conditions: [{ left: '{{inputs.go}}', op: 'true' }] } },
      { id: 'yes', type: 'prompt', name: '真路线提示词', position: { x: 440, y: 15 },
        config: { template: '真分支的正文。' } },
      { id: 'no', type: 'prompt', name: '假路线提示词', position: { x: 440, y: 245 },
        config: { template: '假分支的正文。' } },
      { id: 'save', type: 'output', name: '保存分支正文', position: { x: 660, y: 130 },
        config: { name: artifactTitle, mode: 'artifact' } },
      { id: 'end', type: 'end', name: '汇总分支处理', position: { x: 880, y: 130 } },
    ],
    edges: [
      { id: 'a', source: 'start', target: 'condition' },
      { id: 'b', source: 'yes', target: 'save' },
      { id: 'c', source: 'no', target: 'save' },
      { id: 'd', source: 'save', target: 'end' },
    ],
  }, 201);
  const open = () => page.getByRole('list', { name: '我的工作流' }).getByText(name, { exact: true }).click();
  await button(page.getByRole('navigation', { name: '工作台模块' }), '工作流').click();
  await open();
  const editor = page.getByRole('region', { name: '工作流编辑器' });
  const canvas = editor.getByLabel('工作流编辑画布', { exact: true });
  const node = (id: string) => canvas.locator(`.react-flow__node[data-id="${id}"]`);
  for (const id of ['start', 'condition', 'yes', 'save', 'end']) {
    await node(id).click();
    await expectSimplifiedNodeConfig(editor);
  }
  await connectWorkflowNodes(page, node('condition'), node('yes'), 'true');
  await connectWorkflowNodes(page, node('condition'), node('no'), 'false');
  await expect(canvas.locator('.react-flow__edge')).toHaveCount(6);
  await button(editor, '保存').click();
  await expect(editor.getByText('已保存', { exact: true })).toBeVisible();
  const [saved] = await api<{ edges: { source: string; target: string; source_port: string; branch: string | null }[] }[]>('GET');
  expect(saved.edges.filter(edge => edge.source === 'condition')).toMatchObject([
    { target: 'yes', source_port: 'true', branch: 'true' },
    { target: 'no', source_port: 'false', branch: 'false' },
  ]);
  await page.reload();
  await open();
  await expect(canvas.locator('.react-flow__edge')).toHaveCount(6);

  for (const [branch, chosen, skipped, content] of [
    ['true', 'yes', 'no', '真分支的正文。'],
    ['false', 'no', 'yes', '假分支的正文。'],
  ]) {
    await button(editor, '运行').click();
    const launch = dialog(page, `运行「${name}」`);
    await launch.getByRole('combobox', { name: '选真分支 *', exact: true }).selectOption(branch);
    const created = page.waitForResponse(response => response.request().method() === 'POST' &&
      new URL(response.url()).pathname === `${workflowPath}/${graph.id}/runs`);
    await button(launch, '开始运行').click();
    const response = await created;
    expect(response.status()).toBe(202);
    const { id } = await response.json() as { id: string };
    const run = page.getByRole('region', { name: '工作流运行' });
    await expect(run.locator('header').getByText('已完成', { exact: true })).toBeVisible();
    await expect(button(run, artifactTitle)).toBeVisible();
    const result = await api<{ nodes: Record<string, { status: string; output: unknown }>; artifacts: string[] }>('GET', `/runs/${id}`);
    expect(result.nodes[chosen]).toMatchObject({ status: 'completed', output: content });
    expect(result.nodes[skipped].status).toBe('skipped');
    const [artifact] = result.artifacts;
    expect(await api('GET', `/artifacts/${artifact}`)).toMatchObject({ name: artifactTitle, content });
    await open();
  }
});
