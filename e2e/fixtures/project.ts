import { join } from 'node:path';
import type { Page } from '@playwright/test';
import { expect } from './application.js';
import { button, dialog, submit, text } from './ui.js';

export const projectTitle = '潮汐档案';

export async function createProject(page: Page, directory: string, title = projectTitle) {
  await button(page, '创建项目').click();
  const form = dialog(page, '创建小说项目');
  await form.getByRole('textbox', { name: /^本地项目目录/ }).fill(directory);
  await text(form, '小说名称').fill(title);
  await text(form, '作者').fill('林岚');
  await text(form, '简介').fill('记述一座随潮迁徙的城。');
  await submit(form, '创建小说项目');
  await expect(page.getByRole('navigation', { name: '工作台模块' })).toBeVisible();
  return directory;
}

export async function projectFor(page: Page, app: { root: string; url: string }) {
  await page.goto(app.url);
  return createProject(page, join(app.root, '临时 小说'));
}

export async function openProjectDialog(page: Page, directory: string) {
  await button(page, '打开项目').click();
  const form = dialog(page, '打开小说项目');
  await form.getByRole('textbox', { name: /^本地项目目录/ }).fill(directory);
  await button(form, '打开小说项目').click();
  return form;
}
