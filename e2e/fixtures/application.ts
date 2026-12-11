import { spawn, execFile, type ChildProcess } from 'node:child_process';
import { mkdir, mkdtemp, realpath, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { test as base } from '@playwright/test';

const windows = process.platform === 'win32';
const backend = fileURLToPath(new URL('../../backend/', import.meta.url));
const frontend = fileURLToPath(new URL('../../frontend/', import.meta.url));
const viteLauncher = fileURLToPath(new URL('./vite.mjs', import.meta.url));
const python = process.env.E2E_PYTHON ?? join(backend, '.venv', windows ? 'Scripts/python.exe' : 'bin/python');
const run = promisify(execFile);

type Service = {
  ready: Promise<string>;
  stop: () => Promise<void>;
  logs: () => string;
};

function spawnService(label: string, exe: string, args: string[], cwd: string, env: NodeJS.ProcessEnv, marker: RegExp): Service {
  const child = spawn(exe, args, { cwd, env: { ...process.env, ...env }, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
  let output = '';
  let stopped: Promise<void> | undefined;
  const { promise: ready, resolve, reject } = Promise.withResolvers<string>();
  const timer = setTimeout(() => fail(`did not start within 15s. Check the setup in e2e/README.md.`), 15_000);
  function fail(message: string) {
    clearTimeout(timer);
    reject(new Error(`${label} ${message}\n${output}`));
  }
  const read = (chunk: string) => {
    output = (output + chunk).slice(-24_000);
    const match = output.match(marker);
    if (match) {
      clearTimeout(timer);
      resolve(match[1]);
    }
  };
  child.stdout.setEncoding('utf8').on('data', read);
  child.stderr.setEncoding('utf8').on('data', read);
  child.once('error', error => fail(`could not spawn: ${error.message}`));
  child.once('exit', (code, signal) => fail(`exited before readiness (${signal ?? code})`));
  return { ready, logs: () => output, stop: () => (stopped ??= stopTree(child)) };
}

async function stopTree(child: ChildProcess) {
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  const { promise: exited, resolve } = Promise.withResolvers<void>();
  child.once('exit', () => resolve());
  if (windows) {
    try {
      // Windows Python venv launchers spawn the interpreter as a child.
      await run('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], { timeout: 5_000, windowsHide: true });
    } catch (error) {
      if (child.exitCode === null && child.signalCode === null) throw error;
    }
  } else {
    child.kill('SIGTERM');
    const timer = setTimeout(() => child.kill('SIGKILL'), 3_000);
    try {
      await exited;
    } finally {
      clearTimeout(timer);
    }
  }
  await exited;
}

interface Application {
  url: string;
  root: string;
  workbenchRoot: string;
  restart(): Promise<void>;
}

export const test = base.extend<{ app: Application; scriptedWorkflow: boolean }>({
  scriptedWorkflow: [false, { option: true }],
  app: async ({ scriptedWorkflow }, use, testInfo) => {
    const root = await mkdtemp(join(await realpath(tmpdir()), 'novel-workbench-e2e-'));
    const workbenchRoot = join(root, 'novel_workbench');
    const services: Service[] = [];
    let api: Service;
    let web: Service;
    let apiPort = '0';
    let webPort = '0';

    async function start() {
      const entry = scriptedWorkflow ? ['--app-dir', 'tests', '--factory', 'workflow_fixtures:scripted_asgi_app'] : ['app.main:app'];
      api = spawnService('FastAPI', python, ['-m', 'uvicorn', ...entry, '--host', '127.0.0.1', '--port', apiPort], backend,
        { NOVEL_WORKBENCH_ROOT: workbenchRoot, NOVEL_WORKBENCH_STATE_DIR: join(root, 'app-state'), PYTHONDONTWRITEBYTECODE: '1', PYTHONIOENCODING: 'utf-8' },
        /Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/);
      services.push(api);
      const apiUrl = await api.ready;
      apiPort = new URL(apiUrl).port;
      web = spawnService('Vite', process.execPath, [viteLauncher, join(root, 'vite-cache'), webPort], frontend,
        { NOVEL_API_URL: apiUrl }, /E2E frontend ready at (http:\/\/127\.0\.0\.1:\d+)/);
      services.push(web);
      const url = await web.ready;
      webPort = new URL(url).port;
      return url;
    }

    try {
      await mkdir(workbenchRoot);
      const url = await start();
      await use({ url, root, workbenchRoot, restart: async () => { await web.stop(); await api.stop(); await start(); } });
    } finally {
      try {
        const stopResults = await Promise.allSettled(services.map(service => service.stop()));
        if (testInfo.status !== testInfo.expectedStatus) {
          await testInfo.attach('application-logs', {
            body: services.map(service => service.logs()).join('\n=== restarted service / next process ===\n'),
            contentType: 'text/plain',
          });
        }
        for (const result of stopResults) if (result.status === 'rejected') throw result.reason;
      } finally {
        await rm(root, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
      }
    }
  },
});

export { expect } from '@playwright/test';
