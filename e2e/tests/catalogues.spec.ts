import { test, expect } from '../fixtures/application.js';
import { createLibraryItem, importCorpus, library, libraryAction, libraryItem, select } from '../fixtures/library.js';
import { projectFor } from '../fixtures/project.js';
import { documents } from '../fixtures/storage.js';
import { button, dialog, editor, submit, writeBody } from '../fixtures/ui.js';

test('世界观：默认分类、自定义嵌套分类、正文落盘、移动和标题搜索', async ({ page, app }) => {
  const root = await projectFor(page, app);
  await button(page, '世界观').click();
  const side = library(page, '世界观');
  for (const title of ['世界结构', '力量体系', '势力', '规则']) await expect(libraryItem(side, title)).toBeVisible();
  await createLibraryItem(side, '分类', '南岸诸岛');
  await createLibraryItem(side, '分类', '外海', '南岸诸岛');
  await createLibraryItem(side, '设定', '渡潮法则', '南岸诸岛 / 外海');
  await writeBody(page, '渡潮法则', '# 渡潮\n\n只有满月时可以渡海。');
  await expect.poll(async () => (await documents(root, 'worldbuilding')).find(file => file.metadata.title === '渡潮法则')?.body.trim()).toBe('# 渡潮\n\n只有满月时可以渡海。');

  const initial = await documents(root, 'worldbuilding');
  const id = initial.find(file => file.metadata.title === '渡潮法则')?.metadata.id;
  expect(id).toEqual(expect.any(String));
  expect(initial.find(file => file.metadata.title === '渡潮法则')?.metadata.parent_id).toBe(initial.find(file => file.metadata.title === '外海')?.metadata.id);
  await libraryAction(side, '渡潮法则', '移动');
  const move = dialog(page, '移动资源');
  await select(move, '所属分类', '规则');
  await submit(move, '保存');
  const moved = (await documents(root, 'worldbuilding')).find(file => file.metadata.id === id);
  expect(moved?.metadata.parent_id).toBe(initial.find(file => file.metadata.title === '规则')?.metadata.id);

  await side.getByRole('searchbox', { name: '搜索设定标题' }).fill('渡潮');
  await expect(libraryItem(side, '渡潮法则')).toBeVisible();
  await expect(libraryItem(side, '南岸诸岛')).toBeHidden();
  await libraryItem(side, '渡潮法则').click();
  await expect(editor(page)).toContainText('只有满月时可以渡海。');
});

test('语料库：新建编辑、导入 Markdown 与 TXT、正文搜索与剪贴板复制', async ({ page, context, app }) => {
  const root = await projectFor(page, app);
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: app.url });
  await button(page, '语料库').click();
  const side = library(page, '语料库');
  await createLibraryItem(side, '分类', '港湾辞典');
  await createLibraryItem(side, '语料', '春汛侧写', '港湾辞典');
  await writeBody(page, '春汛侧写', '湿绳上凝着春潮。');
  await expect.poll(async () => (await documents(root, 'corpus')).find(file => file.metadata.title === '春汛侧写')?.body.trim()).toBe('湿绳上凝着春潮。');

  const markdown = '# 收帆\n\n**晚潮**靠岸。  \n听到钟声。\n';
  const plain = '潮汐过后，铁锚落地。\n';
  await importCorpus(side, '港口描写.md', markdown, 'text/markdown');
  await importCorpus(side, '临风对白.txt', plain, 'text/plain');
  await expect(editor(page)).toContainText('潮汐过后，铁锚落地。');
  const stored = await documents(root, 'corpus');
  const category = stored.find(file => file.metadata.title === '港湾辞典');
  for (const [title, source, body] of [['港口描写', '港口描写.md', markdown], ['临风对白', '临风对白.txt', plain]]) {
    const file = stored.find(file => file.metadata.title === title);
    expect(file?.metadata).toMatchObject({ kind: 'corpus', parent_id: category?.metadata.id, meta: { source } });
    expect(file?.body).toBe(body);
  }

  await side.getByRole('searchbox', { name: '搜索语料' }).fill('晚潮');
  await expect(libraryItem(side, '临风对白')).toBeHidden();
  await libraryItem(side, '港口描写').click();
  await expect(editor(page)).toContainText('**晚潮**靠岸。');
  await button(page, '复制正文').click();
  // Windows clipboard may round-trip LF as CRLF. Keep all Markdown whitespace.
  await expect.poll(async () => (await page.evaluate(() => navigator.clipboard.readText())).replaceAll('\r\n', '\n')).toBe(markdown);
});
