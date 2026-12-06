import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import * as fs from 'node:fs/promises'
import path from 'node:path'
import { promisify } from 'node:util'

const run = promisify(execFile)

export function defaultDiscoveryFile() {
  const root = process.env.LOCALAPPDATA
  if (process.platform !== 'win32' || !root || !path.isAbsolute(root) || root.startsWith('\\\\')) {
    throw new Error('local-windows-directory-required')
  }
  return path.join(root, 'LessonScribeCommercial', 'harness-desktop-bridge.json')
}

function systemProgram(name) {
  const root = process.env.SystemRoot || process.env.WINDIR
  if (!root || !path.isAbsolute(root)) throw new Error('windows-system-directory-required')
  return path.join(root, 'System32', name)
}

/** Create an explicit Windows ACL before any credential bytes are written. */
export async function privateFile(filename) {
  if (process.platform !== 'win32') {
    // Used for isolated test portability only; production activation is Windows.
    await fs.chmod(filename, 0o600)
    return
  }
  const options = { windowsHide: true, timeout: 5000, encoding: 'utf8', maxBuffer: 24 * 1024 }
  const { stdout } = await run(systemProgram('whoami.exe'), ['/user', '/fo', 'csv', '/nh'], options)
  const sids = [...stdout.matchAll(/\bS-\d+(?:-\d+){2,}\b/g)]
  if (sids.length !== 1) throw new Error('cannot-identify-windows-user')
  const sid = sids[0][0]
  // Set an explicit grant, then remove inherited ACEs. Both steps must succeed
  // while the file is still EMPTY; no shared group access is retained.
  await run(systemProgram('icacls.exe'), [filename, '/grant:r', '*' + sid + ':(F)'], options)
  await run(systemProgram('icacls.exe'), [filename, '/inheritance:r'], options)
}

async function lstatOrMissing(file) {
  try { return await fs.lstat(file) } catch (error) {
    if (error?.code === 'ENOENT') return undefined
    throw error
  }
}

/** Publish just the bridge's own temporary pairing data, never DSH credentials. */
export async function publishDiscovery(file, record) {
  const dirname = path.dirname(file)
  const temp = path.join(dirname, '.lessonscribe-bridge-' + randomUUID() + '.tmp')
  let tempCreated = false
  try {
    await fs.mkdir(dirname, { recursive: true, mode: 0o700 })
    const folder = await fs.lstat(dirname)
    if (!folder.isDirectory() || folder.isSymbolicLink()) throw new Error('invalid-discovery-directory')
    const existing = await lstatOrMissing(file)
    if (existing && (!existing.isFile() || existing.isSymbolicLink())) {
      throw new Error('invalid-discovery-file')
    }
    const handle = await fs.open(temp, 'wx', 0o600)
    tempCreated = true
    await handle.close()
    await privateFile(temp)
    const stat = await fs.lstat(temp)
    if (!stat.isFile() || stat.isSymbolicLink() || stat.size !== 0) throw new Error('invalid-private-file')
    await fs.writeFile(temp, JSON.stringify(record), { encoding: 'utf8' })
    // Rename within the same directory preserves the secured file's ACL.
    await fs.rename(temp, file)
    tempCreated = false
  } catch {
    throw new Error('private-discovery-publication-failed')
  } finally {
    if (tempCreated) await fs.unlink(temp).catch(() => {})
  }
}

/** An obsolete/reloaded instance must not remove a different instance's record. */
export async function removeDiscovery(file, record) {
  try {
    const stat = await lstatOrMissing(file)
    if (!stat || !stat.isFile() || stat.isSymbolicLink() || stat.size > 4096) return false
    const current = JSON.parse(await fs.readFile(file, 'utf8'))
    if (
      current?.protocol !== record.protocol || current.pid !== record.pid
      || current.port !== record.port || current.token !== record.token
    ) return false
    const next = await lstatOrMissing(file)
    if (!next || next.ino !== stat.ino || next.dev !== stat.dev || next.mtimeMs !== stat.mtimeMs) return false
    await fs.unlink(file)
    return true
  } catch {
    return false
  }
}
