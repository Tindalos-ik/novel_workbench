import type { Locator, Page } from '@playwright/test';
import { button, dialog, submit, text } from './ui.js';

export const library = (page: Page, module: string) => page.getByRole('region', { name: `${module}资源`, exact: true });
export const libraryItem = (sidebar: Locator, title: string) => sidebar.getByRole('button').and(sidebar.getByTitle(title, { exact: true }));
export const select = (scope: Locator, name: string, label: string) => scope.getByRole('combobox', { name, exact: true }).selectOption({ label });

export async function createLibraryItem(sidebar: Locator, kind: string, title: string, parent?: string) {
  await button(sidebar, `新建${kind}`).click();
  const form = dialog(sidebar.page(), `新建${kind}`);
  await text(form, '标题').fill(title);
  if (parent) await select(form, kind === '事件' ? '所属时间线' : '所属分类', parent);
  await submit(form, '创建');
}

export async function libraryAction(sidebar: Locator, title: string, action: string) {
  await button(sidebar, `更多操作：${title}`).click();
  await sidebar.page().getByRole('menuitem', { name: action, exact: true }).click();
}

export async function importCorpus(sidebar: Locator, name: string, content: string, mimeType: string) {
  await button(sidebar, '导入文件').click();
  const form = dialog(sidebar.page(), '导入语料');
  await form.getByLabel(/^本地 Markdown 或 TXT 文件/).setInputFiles({ name, mimeType, buffer: Buffer.from(content, 'utf8') });
  await submit(form, '导入');
}
