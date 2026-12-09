import type { Page } from '@playwright/test';
import { expect } from './application.js';
import { button, dialog, submit, text } from './ui.js';

export const chapters = (page: Page) => page.getByRole('region', { name: '章节资源' });

function numberedTitle(title: string) {
  return `第 \\d+ [卷章] · ${title.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`;
}

export function resource(page: Page, title: string) {
  const side = chapters(page);
  return side.getByRole('button').and(side.getByTitle(new RegExp(`^${numberedTitle(title)}$`)));
}

export async function resourceAction(page: Page, title: string, action: string) {
  await button(chapters(page), new RegExp(`^更多操作：${numberedTitle(title)}$`)).click();
  await page.getByRole('menuitem', { name: action, exact: true }).click();
}

export async function createResource(page: Page, trigger: string, type: string, title: string) {
  await button(page, trigger).click();
  const form = dialog(page, `新建${type}`);
  await text(form, '标题').fill(title);
  await submit(form, '新建');
}

export async function createVolume(page: Page, title: string) {
  await createResource(page, '新建分卷', '分卷', title);
  await expect(resource(page, title)).toBeVisible();
}

export async function createChapter(page: Page, volume: string, title: string) {
  await createResource(page, `新建章节：${volume}`, '章节', title);
  await expect(resource(page, title)).toBeVisible();
}
