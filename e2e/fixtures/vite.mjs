import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import { join } from 'node:path';
import { createServer as createHttpServer } from 'node:http';
import { once } from 'node:events';

const [cacheDir, port] = process.argv.slice(2);
const root = process.cwd();
const require = createRequire(join(root, 'package.json'));
// Reuse the configured Vite plugins and API proxy, without live code reload.
const { createServer } = await import(pathToFileURL(require.resolve('vite')).href);
const server = await createServer({
  root,
  cacheDir,
  configLoader: 'runner',
  server: { middlewareMode: true, hmr: false, watch: null },
});
// Node honors port 0 atomically; Vite dev mode treats it as its default port.
const http = createHttpServer(server.middlewares);
await once(http.listen(Number(port), '127.0.0.1'), 'listening');
console.log(`E2E frontend ready at http://127.0.0.1:${http.address().port}`);
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, async () => {
    http.close();
    http.closeAllConnections();
    await server.close();
    process.exit(0);
  });
}
