import { readFile } from 'node:fs/promises';
import { basename, dirname, join } from 'node:path';
import { test, expect } from '../fixtures/application.js';
import { projectFor } from '../fixtures/project.js';
import { chapters, createChapter, createResource, createVolume, resource, resourceAction } from '../fixtures/resources.js';
import { documents, readMarkdown } from '../fixtures/storage.js';
import { button, dialog, drag, editor, submit, text, writeBody } from '../fixtures/ui.js';

test('拖拽重排分卷及章节并跨卷移动；三层大纲落盘，章节更名后仍能双向跳转', async ({ page, app }) => {
  const root = await projectFor(page, app);
  await createVolume(page, '破晓卷');
  await expect(resource(page, '破晓卷')).toHaveAccessibleName(/^第 1 卷 · 破晓卷/);
  await createVolume(page, '返航卷');
  await createChapter(page, '破晓卷', '序幕');
  await expect(resource(page, '序幕')).toHaveAccessibleName(/^第 1 章 · 序幕/);
  await writeBody(page, '序幕', '第一束光穿过舷窗。');
  await expect.poll(async () => (await documents(root, 'chapters'))[0]?.body.trim()).toBe('第一束光穿过舷窗。');
  const [original] = await documents(root, 'chapters');
  await createChapter(page, '破晓卷', '风向');
  await createChapter(page, '返航卷', '远岸');
  const before = await documents(root, 'chapters');
  const targetVolumeId = basename(dirname(before.find(file => file.metadata.title === '远岸')!.path));
  const sourceVolumeId = basename(dirname(original.path));
  const volumeOrder = async (id: string) => JSON.parse(await readFile(join(root, 'chapters', id, 'volume.json'), 'utf8')).order as number;
  expect(await volumeOrder(sourceVolumeId)).toBe(0);
  expect(await volumeOrder(targetVolumeId)).toBeGreaterThan(1);
  expect(original.metadata.order).toBe(0);
  expect(before.find(file => file.metadata.title === '风向')?.metadata.order).toBeGreaterThan(1);
  expect(before.find(file => file.metadata.title === '远岸')?.metadata.order).toBe(0);

  await button(page, '大纲').click();
  await createResource(page, '新建总纲', '总纲', '航线蓝图');
  await writeBody(page, '航线蓝图', '# 追光与返乡');
  await createResource(page, '新建分卷大纲：破晓卷', '分卷大纲', '破晓路线');
  await writeBody(page, '破晓路线', '# 第一次离岸');
  await createResource(page, '新建章节细纲：序幕', '章节细纲', '序幕节点');
  await writeBody(page, '序幕节点', '找到启程的理由。');
  await expect.poll(async () => Object.fromEntries((await documents(root, 'outlines')).map(file => [String(file.metadata.title), file.body.trim()]))).toEqual({
    航线蓝图: '# 追光与返乡', 破晓路线: '# 第一次离岸', 序幕节点: '找到启程的理由。',
  });
  const outlines = await documents(root, 'outlines');
  expect(outlines.find(file => file.metadata.title === '航线蓝图')?.metadata.meta).toEqual({ scope: 'book', target_id: null });
  expect(outlines.find(file => file.metadata.title === '破晓路线')?.metadata.meta).toEqual({ scope: 'volume', target_id: sourceVolumeId });
  const outline = outlines.find(file => file.metadata.title === '序幕节点');
  expect(outline?.metadata.meta).toEqual({ scope: 'chapter', target_id: original.metadata.id });
  await button(page, '打开章节：序幕').click();
  await expect(editor(page)).toHaveText('第一束光穿过舷窗。');
  await button(page, '展开文档属性').click();
  const inspector = page.getByRole('complementary').filter({ has: page.getByRole('heading', { name: '文档属性' }) });
  const chapterPath = (volumeId: string) => `chapters/${volumeId}/${basename(original.path)}`;
  await expect(inspector.getByText(chapterPath(sourceVolumeId), { exact: true })).toBeVisible();

  const side = chapters(page);
  await drag(page, button(side, '拖动 风向'), resource(page, '序幕'));
  await expect(resource(page, '风向')).toHaveAccessibleName(/^第 1 章 · 风向/);
  await expect(resource(page, '序幕')).toHaveAccessibleName(/^第 2 章 · 序幕/);
  const reordered = await documents(root, 'chapters');
  expect(Number(reordered.find(file => file.metadata.title === '风向')?.metadata.order)).toBeLessThan(Number(reordered.find(file => file.metadata.id === original.metadata.id)?.metadata.order));

  await drag(page, button(side, '拖动 序幕'), resource(page, '返航卷'));
  await expect(resource(page, '远岸')).toHaveAccessibleName(/^第 1 章/);
  await expect(resource(page, '序幕')).toHaveAccessibleName(/^第 2 章/);
  await expect(inspector.getByText(chapterPath(targetVolumeId), { exact: true })).toBeVisible();
  await expect(inspector.getByText(chapterPath(sourceVolumeId), { exact: true })).toHaveCount(0);
  const movedPath = join(root, 'chapters', targetVolumeId, basename(original.path));
  expect((await readMarkdown(movedPath)).metadata.id).toBe(original.metadata.id);
  await drag(page, button(side, '拖动 返航卷'), resource(page, '破晓卷'));
  await expect(resource(page, '返航卷')).toHaveAccessibleName(/^第 1 卷/);
  await expect(resource(page, '破晓卷')).toHaveAccessibleName(/^第 2 卷/);
  expect(await volumeOrder(targetVolumeId)).toBeLessThan(await volumeOrder(sourceVolumeId));

  await resourceAction(page, '序幕', '重命名');
  const rename = dialog(page, '重命名资源');
  await text(rename, '标题').fill('初光');
  await submit(rename, '重命名');
  await resource(page, '初光').click();
  const chapterLinks = page.locator('.document-links');
  await expect(button(chapterLinks, '返航卷')).toBeVisible();
  await expect(button(chapterLinks, '破晓卷')).toHaveCount(0);
  await button(chapterLinks, '返航卷').click();
  await expect(inspector.getByText(`chapters/${targetVolumeId}/volume.json`, { exact: true })).toBeVisible();
  await resource(page, '初光').click();
  await writeBody(page, '初光', '航灯照亮返航的水道。');
  await expect.poll(async () => (await documents(root, 'chapters')).find(file => file.metadata.id === original.metadata.id)?.body.trim())
    .toBe('航灯照亮返航的水道。');
  await button(page, '打开章节细纲').click();
  await expect(editor(page)).toHaveText('找到启程的理由。');
  await expect(inspector.getByText(`outlines/chapter/${basename(outline!.path)}`, { exact: true })).toBeVisible();
  await expect(button(page, '打开章节：序幕')).toHaveCount(0);
  await writeBody(page, '序幕节点', '找到返航的理由。');
  await expect.poll(async () => (await documents(root, 'outlines')).find(file => file.metadata.id === outline?.metadata.id)?.body.trim())
    .toBe('找到返航的理由。');
  await button(page, '打开章节：初光').click();
  await expect(editor(page)).toHaveText('航灯照亮返航的水道。');
  await expect(inspector.getByText(chapterPath(targetVolumeId), { exact: true })).toBeVisible();
  expect((await documents(root, 'chapters')).find(file => file.metadata.id === original.metadata.id)?.metadata.title).toBe('初光');
  expect((await documents(root, 'outlines')).find(file => file.metadata.id === outline?.metadata.id)?.metadata.meta).toMatchObject({ target_id: original.metadata.id });

  await createVolume(page, '空卷');
  await drag(page, button(side, '拖动 初光'), resource(page, '空卷'));
  await expect(resource(page, '初光')).toHaveAccessibleName(/^第 1 章 · 初光/);
  const moved = (await documents(root, 'chapters')).find(file => file.metadata.id === original.metadata.id)!;
  const volume = JSON.parse(await readFile(join(dirname(moved.path), 'volume.json'), 'utf8'));
  expect({ volume: volume.title, order: moved.metadata.order }).toEqual({ volume: '空卷', order: 0 });
  await resource(page, '初光').click();
  await expect(inspector.getByText(chapterPath(basename(dirname(moved.path))), { exact: true })).toBeVisible();
});
