import type { Locator, Page } from '@playwright/test';
import { expect } from './application.js';

export const button = (scope: Page | Locator, name: string | RegExp) => scope.getByRole('button', { name, exact: true });
export const dialog = (page: Page, name: string | RegExp) => page.getByRole('dialog', { name, exact: true });
export const text = (scope: Page | Locator, name: string | RegExp) => scope.getByRole('textbox', { name, exact: true });
export const editor = (page: Page) => text(page, '正文');

export async function writeBody(page: Page, title: string, markdown: string) {
  const tabs = page.getByRole('navigation', { name: '已打开的文档' });
  const target = tabs.getByRole('button').and(tabs.getByTitle(title, { exact: true }));
  // Dismissing a creation dialog does not prove the intended editor opened.
  await expect(target).toHaveAttribute('aria-current', 'page');
  const body = editor(page);
  await body.press('ControlOrMeta+a');
  await expect(body).toBeFocused();
  await page.keyboard.insertText(markdown);
}

export async function submit(scope: Locator, name: string) {
  await button(scope, name).click();
  await expect(scope).toBeHidden();
}

/** Drive actual PointerSensor input; moving twice over the drop target fires drag-over in Chromium. */
export async function drag(page: Page, handle: Locator, target: Locator, targetVerticalFraction = 0.5) {
  await handle.scrollIntoViewIfNeeded();
  await target.scrollIntoViewIfNeeded();
  const start = await handle.boundingBox();
  const end = await target.boundingBox();
  if (!start || !end) throw new Error('The drag handle and drop target must both be visible');
  const x = start.x + start.width / 2;
  const y = start.y + start.height / 2;
  const dropX = end.x + end.width / 2;
  const dropY = end.y + end.height * targetVerticalFraction;
  await page.mouse.move(x, y);
  await page.mouse.down();
  try {
    await page.mouse.move(x, y + (dropY < y ? -9 : 9), { steps: 3 });
    await page.mouse.move(dropX, dropY, { steps: 12 });
    await page.mouse.move(dropX + 1, dropY);
  } finally {
    await page.mouse.up();
  }
}
