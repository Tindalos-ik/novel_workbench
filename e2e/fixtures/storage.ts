import { readFile, readdir, rename, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { parse } from 'yaml';

export interface MarkdownFile {
  path: string;
  header: string;
  metadata: Record<string, unknown>;
  body: string;
}

export async function readMarkdown(path: string): Promise<MarkdownFile> {
  const text = await readFile(path, 'utf8');
  const sections = /^(---\r?\n([\s\S]*?)\r?\n---\r?\n)([\s\S]*)$/.exec(text);
  if (!sections) throw new Error(`No YAML Front Matter in ${path}`);
  const [, header, yaml, body] = sections;
  return { path, header, metadata: parse(yaml), body: body.replaceAll('\r\n', '\n') };
}

export async function documents(root: string, collection: string): Promise<MarkdownFile[]> {
  const entries = await readdir(join(root, collection), { recursive: true, withFileTypes: true });
  return Promise.all(entries.filter(entry => entry.isFile() && entry.name.endsWith('.md'))
    .map(entry => readMarkdown(join(entry.parentPath, entry.name))));
}

/** Behave like a second editor: replace only this project's real Markdown file. */
export async function externalEdit(file: MarkdownFile, body: string) {
  const staging = `${file.path}.external-edit`;
  await writeFile(staging, file.header + body, 'utf8');
  await rename(staging, file.path);
}
