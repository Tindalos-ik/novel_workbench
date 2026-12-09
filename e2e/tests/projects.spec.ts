import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import { join, sep } from 'node:path';
import { test, expect } from '../fixtures/application.js';
import { createProject, openProjectDialog, projectFor, projectTitle } from '../fixtures/project.js';
import { button, dialog, submit, text } from '../fixtures/ui.js';

test('拒绝无效项目和越界路径，创建、编辑并在两个真实项目间切换', async ({ page, app }) => {
  const invalid = join(app.root, '普通文件夹');
  const sentinel = join(invalid, '不可覆盖.txt');
  await mkdir(invalid);
  await writeFile(sentinel, '原始资料', 'utf8');
  await page.goto(app.url);

  let form = await openProjectDialog(page, invalid);
  await expect(form.getByRole('alert')).toContainText(/小说项目|project\.json/);
  await button(form, '取消').click();
  form = await openProjectDialog(page, `${invalid}${sep}..${sep}普通文件夹`);
  await expect(form.getByRole('alert')).toContainText(/上级路径|绝对目录/);
  await button(form, '取消').click();
  expect(await readdir(invalid)).toEqual(['不可覆盖.txt']);
  expect(await readFile(sentinel, 'utf8')).toBe('原始资料');

  const first = await createProject(page, join(app.root, '第一部'));
  const original = JSON.parse(await readFile(join(first, 'project.json'), 'utf8'));
  expect(original).toMatchObject({ title: projectTitle, author: '林岚', description: '记述一座随潮迁徙的城。' });
  expect(original.id).toEqual(expect.any(String));

  await button(page, '切换项目').click();
  await page.getByRole('menuitem', { name: '编辑项目信息', exact: true }).click();
  form = dialog(page, '编辑项目信息');
  await text(form, '小说名称').fill('潮汐档案·修订');
  await submit(form, '编辑项目信息');
  expect(JSON.parse(await readFile(join(first, 'project.json'), 'utf8'))).toMatchObject({ id: original.id, title: '潮汐档案·修订' });

  const second = await createProject(page, join(app.root, '第二部'), '冬港手记');
  expect(JSON.parse(await readFile(join(second, 'project.json'), 'utf8')).id).not.toBe(original.id);
  form = await openProjectDialog(page, first);
  await expect(form).toBeHidden();
  await expect(page.getByRole('banner')).toContainText('潮汐档案·修订');
  await button(page, '切换项目').click();
  await page.getByRole('menuitem', { name: '冬港手记', exact: true }).click();
  await expect(page.getByRole('banner')).toContainText('冬港手记');
});

test('深浅主题即时改变渲染，刷新保留偏好，跟随系统随浏览器切换', async ({ page, app }) => {
  await page.emulateMedia({ colorScheme: 'light' });
  await projectFor(page, app);
  const body = page.locator('body');
  const background = () => body.evaluate(element => getComputedStyle(element).backgroundColor);
  const light = await background();

  await button(page, '设置').click();
  let settings = dialog(page, '工作台设置');
  await settings.getByRole('combobox', { name: '主题' }).selectOption({ label: '深色' });
  await expect.poll(background).not.toBe(light);
  const dark = await background();
  await button(settings, '关闭弹窗').click();

  await page.reload();
  await expect(body).toHaveCSS('background-color', dark);
  await button(page, '设置').click();
  settings = dialog(page, '工作台设置');
  const theme = settings.getByRole('combobox', { name: '主题' });
  await expect(theme).toHaveValue('dark');
  await theme.selectOption({ label: '浅色' });
  await expect(body).toHaveCSS('background-color', light);
  await theme.selectOption({ label: '跟随系统' });
  await button(settings, '关闭弹窗').click();
  await page.emulateMedia({ colorScheme: 'dark' });
  await expect(body).toHaveCSS('background-color', dark);
  await page.emulateMedia({ colorScheme: 'light' });
  await expect(body).toHaveCSS('background-color', light);
});
