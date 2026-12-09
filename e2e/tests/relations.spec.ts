import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { test, expect } from '../fixtures/application.js';
import { createLibraryItem, library, libraryAction, libraryItem, select } from '../fixtures/library.js';
import { projectFor } from '../fixtures/project.js';
import { createChapter, createVolume, resourceAction } from '../fixtures/resources.js';
import { documents } from '../fixtures/storage.js';
import { button, dialog, editor, submit, text, writeBody } from '../fixtures/ui.js';

test('人物：创建两张卡，维护关系、跟随更名目标跳转，搜索和筛选', async ({ page, app }) => {
  const root = await projectFor(page, app);
  await button(page, '人物卡片').click();
  const side = library(page, '人物');
  const details = page.getByRole('region', { name: '资料详情' });
  await createLibraryItem(side, '人物', '游雪');
  await createLibraryItem(side, '人物', '林舟');
  await writeBody(page, '林舟', '## 人物动机\n\n寻找失落航线。');
  await expect.poll(async () => (await documents(root, 'characters')).find(file => file.metadata.title === '林舟')?.body.trim()).toBe('## 人物动机\n\n寻找失落航线。');

  await button(details, '编辑属性').click();
  let form = dialog(page, '编辑属性');
  await text(form, '别名').fill('鹭使');
  await text(form, '身份').fill('引水员');
  await text(form, '标签').fill('港务，主角');
  await button(form, '添加关系').click();
  await select(form, '关联人物', '游雪');
  await text(form, '关系类型').fill('同伴');
  await text(form, '关系描述').fill('共同保守港湾的秘密。');
  await submit(form, '保存');
  await expect(details.getByText('共同保守港湾的秘密。', { exact: true })).toBeVisible();
  await select(side, '按标签筛选', '主角');
  await side.getByRole('searchbox', { name: '搜索人物' }).fill('鹭使');
  await expect(libraryItem(side, '林舟')).toBeVisible();
  await expect(libraryItem(side, '游雪')).toBeHidden();
  await select(side, '按标签筛选', '全部标签');
  await side.getByRole('searchbox', { name: '搜索人物' }).clear();

  const initial = await documents(root, 'characters');
  const destination = initial.find(file => file.metadata.title === '游雪');
  expect(initial.find(file => file.metadata.title === '林舟')?.metadata).toMatchObject({
    tags: ['港务', '主角'], meta: { relationships: [{ character_id: destination?.metadata.id, type: '同伴', description: '共同保守港湾的秘密。' }] },
  });
  await libraryAction(side, '游雪', '重命名');
  form = dialog(page, '重命名资源');
  await text(form, '标题').fill('游雪·领航员');
  await submit(form, '保存');
  await button(details, '游雪·领航员').click();
  await expect(libraryItem(side, '游雪·领航员')).toHaveAttribute('aria-current', 'page');
  expect((await documents(root, 'characters')).find(file => file.metadata.id === destination?.metadata.id)?.metadata.title).toBe('游雪·领航员');

  await libraryItem(side, '林舟').click();
  await button(details, '编辑属性').click();
  form = dialog(page, '编辑属性');
  await button(form, '删除关系').click();
  await submit(form, '保存');
  await expect(button(details, '游雪·领航员')).toBeHidden();
  expect((await documents(root, 'characters')).find(file => file.metadata.title === '林舟')?.metadata.meta).toMatchObject({ relationships: [] });
});

test('时间线：虚构时间、独立排序与持久化的当前剧情位置', async ({ page, app }) => {
  const root = await projectFor(page, app);
  await button(page, '时间线').click();
  const side = library(page, '时间线');
  const details = page.getByRole('region', { name: '资料详情' });
  await createLibraryItem(side, '时间线', '港史');
  await createLibraryItem(side, '事件', '初次远航', '港史');
  const displayOrder = details.getByText('排序值', { exact: true }).locator('xpath=following-sibling::dd[1]');
  await expect(displayOrder).toHaveText('0');
  expect((await documents(root, 'timelines')).find(file => file.metadata.title === '初次远航')?.metadata.order).toBe(0);
  await button(details, '编辑属性').click();
  let form = dialog(page, '编辑属性');
  await text(form, '时间描述').fill('潮王纪元七年');
  await text(form, '地点').fill('雁门湾');
  await submit(form, '保存');
  await createLibraryItem(side, '事件', '风暴来临', '港史');
  await expect(displayOrder).toHaveText('1');
  expect((await documents(root, 'timelines')).find(file => file.metadata.title === '风暴来临')?.metadata.order).toBe(1);
  const rows = side.getByTitle(/^(初次远航|风暴来临)$/);
  await expect(rows.nth(0)).toHaveAccessibleName(/初次远航/);
  await expect(rows.nth(1)).toHaveAccessibleName(/风暴来临/);
  await button(details, '编辑属性').click();
  form = dialog(page, '编辑属性');
  await text(form, '时间描述').fill('三次小潮之后');
  await form.getByRole('spinbutton', { name: /^排序值/ }).fill('-0.5');
  await submit(form, '保存');
  await expect(displayOrder).toHaveText('-0.5');
  await button(details, '设为当前剧情时间').click();
  await expect(button(details, '取消当前剧情时间')).toBeVisible();
  await expect(rows.nth(0)).toHaveAccessibleName(/风暴来临.*三次小潮之后/);
  await expect(rows.nth(1)).toHaveAccessibleName(/初次远航.*潮王纪元七年/);
  await expect(side.getByRole('listitem').filter({ has: page.getByTitle('风暴来临', { exact: true }) }).getByText('当前', { exact: true })).toBeVisible();

  const events = await documents(root, 'timelines');
  const storm = events.find(file => file.metadata.title === '风暴来临');
  expect(storm?.metadata).toMatchObject({ order: -0.5, meta: { time: '三次小潮之后' } });
  expect(events.find(file => file.metadata.title === '初次远航')?.metadata.meta).toMatchObject({ time: '潮王纪元七年', location: '雁门湾' });
  const timeline = JSON.parse(await readFile(join(root, 'timelines', `${storm?.metadata.parent_id}.json`), 'utf8'));
  expect(timeline.meta.current_event_id).toBe(storm?.metadata.id);
  await libraryItem(side, '港史').click();
  await expect(button(details, '风暴来临')).toHaveCount(2); // Current-position link and ordered event link.
});

test('伏笔：回收计划、状态和章节筛选，更名后仍可跳到原章节', async ({ page, app }) => {
  const root = await projectFor(page, app);
  await createVolume(page, '沉沙卷');
  await createChapter(page, '沉沙卷', '旧桥');
  await writeBody(page, '旧桥', '桥柱里藏了一封信。');
  await expect.poll(async () => (await documents(root, 'chapters'))[0]?.body.trim()).toBe('桥柱里藏了一封信。');
  const [chapter] = await documents(root, 'chapters');
  await button(page, '伏笔').click();
  const side = library(page, '伏笔');
  const details = page.getByRole('region', { name: '资料详情' });
  await createLibraryItem(side, '伏笔', '桥柱密信');
  await button(details, '编辑属性').click();
  const form = dialog(page, '编辑属性');
  await select(form, '状态', '已埋设');
  await select(form, '埋设章节', '沉沙卷 / 旧桥');
  await text(form, '回收计划').fill('主人公重返石桥时打开密信。');
  await submit(form, '保存');
  await select(side, '按状态筛选', '计划埋设');
  await expect(libraryItem(side, '桥柱密信')).toBeHidden();
  await select(side, '按状态筛选', '已埋设');
  await select(side, '按关联章节筛选', '沉沙卷 / 旧桥');
  await expect(libraryItem(side, '桥柱密信')).toBeVisible();
  await expect(details.getByText('主人公重返石桥时打开密信。', { exact: true })).toBeVisible();
  await button(details, '旧桥').click();
  await expect(editor(page)).toHaveText('桥柱里藏了一封信。');

  await resourceAction(page, '旧桥', '重命名');
  const rename = dialog(page, '重命名资源');
  await text(rename, '标题').fill('石拱桥');
  await submit(rename, '重命名');
  await button(page, '伏笔').click();
  await libraryItem(side, '桥柱密信').click();
  await button(details, '石拱桥').click();
  await expect(editor(page)).toHaveText('桥柱里藏了一封信。');
  const [stored] = await documents(root, 'foreshadowing');
  expect(stored.metadata.meta).toMatchObject({ status: 'planted', setup_chapter_id: chapter.metadata.id, payoff_plan: '主人公重返石桥时打开密信。' });
});
