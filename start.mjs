import { accessSync } from 'node:fs'
import { spawn, spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'

const frontend = fileURLToPath(new URL('./frontend/', import.meta.url))
const backend = fileURLToPath(new URL('./backend/', import.meta.url))
const vite = fileURLToPath(new URL('./frontend/node_modules/vite/bin/vite.js', import.meta.url))
const win = process.platform === 'win32'
const autoOpen = win && process.argv.includes('--open')
const workbenchUrl = 'http://127.0.0.1:5173'
const children = []
let stopping = false

async function workbenchReady() {
  const options = { signal: AbortSignal.timeout(1000), redirect: 'error' }
  try {
    const page = await fetch(workbenchUrl, options)
    if (!page.ok) {
      await page.body?.cancel()
      return false
    }
    if (!(await page.text()).includes('<title>小说工作台</title>')) return false
    const health = await fetch(`${workbenchUrl}/api/v1/health`, options)
    if (!health.ok) {
      await health.body?.cancel()
      return false
    }
    return (await health.json()).status === 'ok'
  } catch {
    return false
  }
}

function openBrowser() {
  const shell = process.env.ComSpec || 'cmd.exe'
  const result = spawnSync(shell, ['/d', '/c', 'start', '""', workbenchUrl], {
    stdio: 'ignore',
    windowsHide: true,
    windowsVerbatimArguments: true,
  })
  if (result.status === 0) return true
  console.error(`无法打开默认浏览器，请手动访问 ${workbenchUrl}。`)
  return false
}

async function openWhenReady() {
  const deadline = performance.now() + 90_000
  while (!stopping && performance.now() < deadline) {
    if (await workbenchReady()) {
      if (!stopping) openBrowser()
      return
    }
    if (!stopping) await delay(500)
  }
  if (!stopping) {
    console.error('工作台未能在 90 秒内就绪，请查看上方日志。')
    stop(1)
  }
}

function stop(code) {
  if (stopping) return
  stopping = true
  process.exitCode = code
  for (const child of children) {
    if (!child.pid || child.exitCode !== null || child.signalCode !== null) continue
    if (win) spawnSync('taskkill.exe', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true })
    else {
      try { process.kill(-child.pid, 'SIGTERM') }
      catch (error) { if (error.code !== 'ESRCH') throw error }
    }
  }
}

function run(label, command, args, cwd, env = process.env) {
  const child = spawn(command, args, { cwd, env, stdio: 'inherit', detached: !win, windowsHide: true })
  children.push(child)
  child.on('error', (error) => {
    console.error(error.code === 'ENOENT' ? label + '启动程序不存在，请先安装 Node.js 与 uv。' : label + '启动失败：' + error.code)
    stop(1)
  })
  child.on('exit', (code) => {
    if (!stopping) {
      console.error(label + '已退出，正在关闭工作台服务。')
      stop(code || 1)
    }
  })
}

if (autoOpen && await workbenchReady()) {
  process.exit(openBrowser() ? 0 : 1)
}

try { accessSync(vite) }
catch {
  console.error('未安装前端依赖。请在项目根目录运行 npm --prefix frontend ci。')
  process.exit(1)
}

process.once('SIGINT', () => stop(0))
process.once('SIGTERM', () => stop(0))
console.log(`小说工作台：${workbenchUrl}（按 Ctrl+C 停止）`)
run('本地后端', 'uv', ['run', '--locked', 'python', '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000'], backend)
run('网页前端', process.execPath, [vite], frontend, { ...process.env, NOVEL_API_URL: 'http://127.0.0.1:8000' })

if (autoOpen) await openWhenReady()
