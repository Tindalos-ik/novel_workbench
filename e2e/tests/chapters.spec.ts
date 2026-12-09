import { join } from 'node:path';
import type { Page } from '@playwright/test';
import { test, expect } from '../fixtures/application.js';
import { openProjectDialog, projectFor, projectTitle } from '../fixtures/project.js';
import { documents, externalEdit, readMarkdown } from '../fixtures/storage.js';
import { button, dialog, editor, submit, writeBody } from '../fixtures/ui.js';
import { createChapter, createVolume, resource, resourceAction } from '../fixtures/resources.js';

const markdown = '# 第一夜\n\n潮声 **不眠**，river 2026。\n\n> 星光';

test('分卷与章节增删，Markdown 正文自动保存，三级字数与重启后手稿一致', async ({ page, browser, app }) => {
  const root = await projectFor(page, app);
  await createVolume(page, '潮生卷');
  await createVolume(page, '月落卷');
  await createChapter(page, '潮生卷', '夜航');
  await writeBody(page, '夜航', markdown);
  await expect.poll(async () => (await documents(root, 'chapters')).find(file => file.metadata.title === '夜航')?.body.trim()).toBe(markdown);
  const [saved] = await documents(root, 'chapters');
  expect(saved.metadata).toMatchObject({ title: '夜航', kind: 'chapter', id: expect.any(String) });
  await expect(editor(page)).not.toContainText(/kind: chapter|^---/);
  await button(page, '预览').click();
  await expect(page.getByRole('heading', { name: '第一夜', exact: true })).toBeVisible();
  await expect(page.getByRole('strong').filter({ hasText: /^不眠$/ })).toBeVisible();
  await button(page, '编辑正文').click();

  await createChapter(page, '潮生卷', '归港');
  await writeBody(page, '归港', '归港');
  await expect.poll(async () => (await documents(root, 'chapters')).find(file => file.metadata.title === '归港')?.body.trim()).toBe('归港');
  await createChapter(page, '月落卷', '拾月');
  await writeBody(page, '拾月', '月');
  await expect.poll(async () => (await documents(root, 'chapters')).find(file => file.metadata.title === '拾月')?.body.trim()).toBe('月');

  await resource(page, '夜航').click();
  await expect(page.getByText(/^11\s*字$/)).toBeVisible();
  await resource(page, '潮生卷').click();
  await expect(resource(page, '潮生卷')).toHaveAccessibleName(/^第 1 卷 · 潮生卷\s*13$/);
  await expect(page.getByText(/全书.*14\s*字/)).toBeVisible();
  await button(page, /^折叠 第 1 卷 · 潮生卷$/).click();
  await expect(resource(page, '归港')).toBeHidden();
  await button(page, /^展开 第 1 卷 · 潮生卷$/).click();
  await expect(resource(page, '归港')).toBeVisible();

  await resourceAction(page, '拾月', '删除');
  await button(dialog(page, /删除/), '删除').click();
  await expect(resource(page, '拾月')).toBeHidden();
  await resourceAction(page, '月落卷', '删除');
  await button(dialog(page, /删除/), '删除').click();
  await expect(resource(page, '月落卷')).toBeHidden();
  expect((await documents(root, 'chapters')).map(file => file.metadata.title).sort()).toEqual(['夜航', '归港']);

  await page.close();
  await app.restart();
  const reopened = await browser.newPage({ locale: 'zh-CN' });
  try {
    await reopened.goto(app.url);
    await expect(reopened.getByRole('region', { name: '最近使用' }).getByRole('button', { name: new RegExp(projectTitle) })).toBeVisible();
    await expect(await openProjectDialog(reopened, root)).toBeHidden();
    await resource(reopened, '夜航').click();
    await expect(editor(reopened)).toContainText('潮声 **不眠**，river 2026。');
    expect((await readMarkdown(saved.path)).body.trim()).toBe(markdown);
  } finally {
    await reopened.close();
  }
});

async function openWatchedChapter(page: Page, app: { root: string; url: string }) {
  const root = await projectFor(page, app);
  await expect(page.getByText('文件监听已连接', { exact: true })).toBeVisible();
  await createVolume(page, '观察卷');
  await createChapter(page, '观察卷', '观潮');
  await writeBody(page, '观潮', '原始稿');
  await expect.poll(async () => (await documents(root, 'chapters'))[0]?.body.trim()).toBe('原始稿');
  await expect(page.getByRole('status').filter({ hasText: /^已保存$/ })).toBeVisible();
  return (await documents(root, 'chapters'))[0];
}

test('外部修改自动刷新未编辑的已打开文档', async ({ page, app }) => {
  const chapter = await openWatchedChapter(page, app);
  await externalEdit(chapter, '外部编辑器已更新正文\n');
  await expect(editor(page)).toHaveText('外部编辑器已更新正文');
  await expect(button(page, '载入磁盘版本')).toBeHidden();
});

test('外部修改造成脏冲突时不丢稿、不静默覆写，且覆盖和丢弃均须确认', async ({ page, app }) => {
  const chapter = await openWatchedChapter(page, app);
  await button(page, '设置').click();
  const settings = dialog(page, '工作台设置');
  await settings.getByRole('checkbox', { name: '自动保存正文' }).uncheck();
  await button(settings, '关闭弹窗').click();

  await writeBody(page, '观潮', '浏览器尚未保存的草稿');
  await expect(editor(page)).toHaveText('浏览器尚未保存的草稿');
  await button(page, '关闭：观潮').click();
  const closing = dialog(page, '关闭未保存的文档？');
  await expect(button(closing, '丢弃并关闭')).toBeVisible();
  await button(closing, '取消').click();
  await expect(editor(page)).toHaveText('浏览器尚未保存的草稿');
  await externalEdit(chapter, '磁盘上的并发改动\n');
  await expect(button(page, '载入磁盘版本')).toBeVisible();
  await expect(editor(page)).toHaveText('浏览器尚未保存的草稿');
  expect((await readMarkdown(chapter.path)).body.trim()).toBe('磁盘上的并发改动');

  await editor(page).press('ControlOrMeta+s');
  await expect(button(page, '用草稿覆盖')).toBeVisible();
  await expect(editor(page)).toHaveText('浏览器尚未保存的草稿');
  expect((await readMarkdown(chapter.path)).body.trim()).toBe('磁盘上的并发改动');
  await button(page, '用草稿覆盖').click();
  await submit(dialog(page, '用草稿覆盖磁盘正文？'), '确认覆盖');
  await expect.poll(async () => (await readMarkdown(chapter.path)).body.trim()).toBe('浏览器尚未保存的草稿');
  await expect(button(page, '载入磁盘版本')).toBeHidden();

  await writeBody(page, '观潮', '键盘快捷键手动保存的修订');
  await editor(page).press('ControlOrMeta+s');
  await expect.poll(async () => (await readMarkdown(chapter.path)).body.trim()).toBe('键盘快捷键手动保存的修订');
  await expect(page.getByRole('status').filter({ hasText: /^已保存$/ })).toBeVisible();

  await writeBody(page, '观潮', '续写的未保存草稿');
  await externalEdit(chapter, '这次保留外部编辑的文字\n');
  await button(page, '载入磁盘版本').click();
  const discard = dialog(page, '丢弃当前草稿？');
  await button(discard, '取消').click();
  await expect(editor(page)).toHaveText('续写的未保存草稿');
  await button(page, '载入磁盘版本').click();
  await submit(discard, '确认丢弃');
  await expect(editor(page)).toHaveText('这次保留外部编辑的文字');
  await expect(button(page, '用草稿覆盖')).toBeHidden();
  expect((await readMarkdown(chapter.path)).body.trim()).toBe('这次保留外部编辑的文字');
});
