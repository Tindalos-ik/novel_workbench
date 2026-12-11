import type { APIRequestContext, Locator, Page } from '@playwright/test';
import { expect } from './application.js';
import { button, drag } from './ui.js';

export const workflowPath = '/api/workflows';

export const workflowInputs = (editor: Locator) => editor.getByRole('region', { name: '工作流输入', exact: true });
export const workflowInputRow = (inputs: Locator, name: string) => inputs.getByRole('group', { name, exact: true });

export async function openDocumentInput(inputs: Locator) {
  await button(inputs, '添加输入').click();
  await button(inputs.getByRole('group', { name: '输入类型', exact: true }), '文档').click();
  const picker = inputs.getByRole('region', { name: '引用小说资源', exact: true });
  await expect(picker).toBeVisible();
  return picker;
}

export async function connectWorkflowNodes(page: Page, from: Locator, to: Locator, sourcePort = 'out') {
  await drag(page, from.locator(`.react-flow__handle.source[data-handleid="${sourcePort}"]`),
    to.locator('.react-flow__handle.target[data-handleid="in"]'));
}

export async function expectSimplifiedNodeConfig(editor: Locator) {
  const inspector = editor.getByRole('complementary', { name: '工作流配置', exact: true });
  const advanced = inspector.getByText('高级配置', { exact: true });
  if (await advanced.isVisible()) await advanced.click();
  await expect(inspector.getByRole('textbox', { name: '节点名称', exact: true })).toBeVisible();
  await expect(inspector.getByLabel('节点说明', { exact: true })).toHaveCount(0);
  await expect(inspector.getByText(/^输出端口/)).toHaveCount(0);
  await expect(inspector.getByRole('button', { name: '添加端口', exact: true })).toHaveCount(0);
}

export function workflowApi(request: APIRequestContext, page: Page) {
  const projectId = new URL(page.url()).pathname.split('/')[2];
  expect(projectId, 'project ID in the workbench URL').toBeTruthy();
  return async <T>(method: string, path = '', data?: object, status = 200): Promise<T> => {
    const response = await request.fetch(new URL(workflowPath + path, page.url()).href, {
      method, data, headers: { 'X-Project-Id': projectId },
    });
    if (response.status() !== status) {
      throw new Error(`${method} ${path}: expected ${status}, got ${response.status()} ${await response.text()}`);
    }
    return response.json();
  };
}

/** The browser drives real workflow HTTP calls; no paid or local CLI provider is needed. */
export function authorReviewDefinition(name: string, chapterId: string) {
  const step = (id: string, type: string, name: string, x: number, config = {}) => ({
    id, type, name, position: { x, y: 0 }, config,
  });
  const nodes = [
    step('start', 'start', '开始', 0),
    step('draft', 'prompt', '确定性草稿', 210, { template: '## 候选正文\n\n{{inputs.note}}' }),
    step('author', 'review', '作者审阅', 420),
    step('save', 'output', '保存候选稿', 630, { name: '待应用的潮声正文', mode: 'update', target: { collection: 'chapters', id: chapterId } }),
    step('end', 'end', '结束', 840),
  ];
  return { name, inputs: [{ id: 'note', label: '作者创作要求', type: 'text', required: true }], nodes,
    edges: nodes.slice(1).map((node, i) => ({ id: `link-${i}`, source: nodes[i].id, target: node.id })) };
}
