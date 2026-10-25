#!/usr/bin/env node
/**
 * install.js — Cross-platform installer for Agent Foundry.
 *
 * Node.js >=22.14. Zero external dependencies. Mirrors the architecture used by
 * ECC and Ruflo: one Node entry point, thin shell wrappers (.sh/.bat/.ps1)
 * delegate to it.
 *
 * Usage:
 *   node scripts/install.js                          # auto-detect harness
 *   node scripts/install.js --harness=claude-code    # explicit target
 *   node scripts/install.js --harness=claude-code --dry-run
 *   node scripts/install.js --manual                 # print instructions
 *   node scripts/install.js --list                   # list all targets
 *   node scripts/install.js --harness=zed --copy     # portable copy
 *
 * Every target gets each skill as a direct child of its documented skills
 * root. Run --list for the current targets; docs/harness-compatibility.md
 * has the path matrix and dos/don'ts.
 *
 * Link strategy:
 *   1. directory symlink (junction on Windows, no admin rights needed)
 *   2. hard link for files on Windows
 *   3. recursive copy
 */

import { existsSync, lstatSync, mkdirSync, rmSync, symlinkSync, linkSync, cpSync,
         readdirSync, statSync, copyFileSync, readFileSync, writeFileSync,
         realpathSync, unlinkSync, readlinkSync, openSync, closeSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { basename, dirname, join, relative, resolve, sep } from 'node:path';
import { homedir, platform, arch } from 'node:os';
import { fileURLToPath } from 'node:url';

// ---------- paths ----------
const __filename = fileURLToPath(import.meta.url);
const __dirname  = dirname(__filename);
const REPO       = resolve(__dirname, '..');

// ---------- helpers (defined first) ----------
function log(...args) { console.log(...args); }
function vlog(...args) { if (opts.verbose) console.log('  ·', ...args); }
function err(...args) { console.error('  ✗', ...args); }

function home() {
  return process.env.HOME || process.env.USERPROFILE || homedir();
}

function osKind() {
  const p = platform();
  if (p === 'win32') return 'windows';
  if (p === 'darwin') return 'macos';
  return 'linux';
}

function firstExisting(...paths) {
  return paths.find((p) => existsSync(p)) || paths[0];
}

function hermesRoot() {
  return firstExisting(
    join(home(), '.hermes'),
    join(home(), 'AppData', 'Local', 'hermes'),
  );
}

function kimiRoot() {
  return firstExisting(join(home(), '.kimi-code'), join(home(), '.kimi'));
}

function zedConfigRoot() {
  if (platform() === 'win32') {
    return join(process.env.APPDATA || join(home(), 'AppData', 'Roaming'), 'Zed');
  }
  return join(home(), '.config', 'zed');
}

function detectHarness() {
  const h = home();
  const candidates = [
    { name: 'claude-code',  path: join(h, '.claude') },
    { name: 'codex',        path: join(h, '.codex') },
    { name: 'cursor',       path: join(h, '.cursor') },
    { name: 'hermes',       path: join(h, '.hermes') },
    { name: 'hermes',       path: join(h, 'AppData', 'Local', 'hermes') },
    { name: 'opencode',     path: join(h, '.config', 'opencode') },
    { name: 'antigravity',  path: join(h, '.gemini', 'config') },
    { name: 'codebuddy',    path: join(h, '.codebuddy') },
    { name: 'joycode',      path: join(h, '.joycode') },
    { name: 'qwen',         path: join(h, '.qwen') },
    { name: 'kimi',         path: join(h, '.kimi-code') },
    { name: 'kimi',         path: join(h, '.kimi') },
    { name: 'openclaw',     path: join(h, '.openclaw') },
    { name: 'zed',          path: zedConfigRoot() },
    { name: 'gemini-cli',   path: join(h, '.gemini') },
  ];
  for (const c of candidates) {
    if (existsSync(c.path)) return c.name;
  }
  return null;
}

/**
 * linkOrCopy — try symlink, then hard link, then copy.
 * Mirrors the bash version's 3-tier fallback.
 */
function linkOrCopy(src, dst, { force = true, copy = false } = {}) {
  if (!existsSync(src)) {
    err(`source missing: ${src}`);
    return false;
  }
  // Remove existing target if requested
  const dstExists = existsSync(dst) || (() => { try { lstatSync(dst); return true; } catch { return false; } })();
  if (dstExists) {
    if (!force) {
      vlog(`skip (exists): ${dst}`);
      return false;
    }
    try { rmSync(dst, { recursive: true, force: true }); } catch {}
  }

  if (copy) {
    try {
      cpSync(resolve(src), dst, { recursive: true, dereference: false });
      log(`  ✓ copied ${dst}`);
      return true;
    } catch (e) {
      err(`copy failed for ${dst}: ${e.message}`);
      return false;
    }
  }

  // Try 1: symlink. Windows directory junctions need no admin rights;
  // file symlinks do, so files fall through to hard links below.
  try {
    const isDir = statSync(src).isDirectory();
    const type = isDir ? (platform() === 'win32' ? 'junction' : 'dir') : 'file';
    symlinkSync(resolve(src), dst, type);
    log(`  ✓ linked ${dst}`);
    return true;
  } catch (e) { vlog(`symlink failed: ${e.code}`); }

  // Try 2: hard link (works for files on NTFS; not directories)
  try {
    linkSync(resolve(src), dst);
    log(`  ✓ hard-linked ${dst}`);
    return true;
  } catch (e) { vlog(`hard link failed: ${e.code}`); }

  // Try 3: recursive copy
  try {
    cpSync(resolve(src), dst, { recursive: true, dereference: false });
    log(`  ✓ copied ${dst}`);
    return true;
  } catch (e) {
    err(`copy failed for ${dst}: ${e.message}`);
    return false;
  }
}

function ensureDir(p) {
  mkdirSync(p, { recursive: true });
}

function rmIfExists(p) {
  try { rmSync(p, { recursive: true, force: true }); } catch {}
}

function lstatOrNull(p) {
  try { return lstatSync(p); } catch { return null; }
}

function existsLstat(p) {
  return lstatOrNull(p) !== null;
}

// ---------- skill discovery ----------
// Harnesses scan skills as direct children of a skills root. The repo keeps
// them grouped under core/ and optional/, so every adapter installs one link
// per skill instead of linking the grouped tree.
const SKILL_ROOTS = [join(REPO, 'skills', 'core'), join(REPO, 'skills', 'optional')];
const MANAGED_MARKER = '.agent-foundry-installed.json';

function sha256File(path) {
  return createHash('sha256').update(readFileSync(path)).digest('hex');
}

function frontmatterSha256(path) {
  const text = readFileSync(path, 'utf8')
    .replace(/^/, '')
    .replace(/\r\n?/g, '\n');
  if (!text.startsWith('---\n')) {
    return createHash('sha256').update('').digest('hex');
  }
  const end = text.indexOf('\n---', 4);
  const body = end === -1 ? '' : text.slice(4, end);
  return createHash('sha256').update(body).digest('hex');
}

function skillSources() {
  const sources = [];
  for (const root of SKILL_ROOTS) {
    if (!existsSync(root)) continue;
    for (const entry of readdirSync(root, { withFileTypes: true })) {
      if (!entry.isDirectory()) continue;
      const dir = join(root, entry.name);
      if (existsSync(join(dir, 'SKILL.md'))) sources.push(dir);
    }
  }
  return sources.sort((a, b) => basename(a).localeCompare(basename(b)));
}

function insideRepo(p) {
  try {
    return realpathSync(p).startsWith(realpathSync(REPO) + sep);
  } catch {
    return false;
  }
}

// Manifest schema. Version 2 is accepted for upgrades from older installs;
// version 3 adds a per-entry file inventory so copied trees can be proven
// unchanged before removal.
const MANIFEST_VERSION = 3;
const LOCK_NAME = '.agent-foundry-install.lock';
const LOCK_TIMEOUT_MS = 15000;
const LOCK_RETRY_MS = 50;
const STALE_LOCK_MS = 120000;
const SKILL_ID_RE = /^[a-z0-9][a-z0-9-]*$/;
const RESERVED_NAMES = new Set([
  'con', 'prn', 'aux', 'nul',
  ...Array.from({ length: 9 }, (_, i) => `com${i + 1}`),
  ...Array.from({ length: 9 }, (_, i) => `lpt${i + 1}`),
]);

class MarkerError extends Error {}

function isValidSkillId(name) {
  return typeof name === 'string'
    && SKILL_ID_RE.test(name)
    && !RESERVED_NAMES.has(name)
    && name === basename(name)
    && !name.includes('/')
    && !name.includes('\\');
}

function readManaged(target) {
  const marker = join(target, MANAGED_MARKER);
  if (!existsLstat(marker)) return { skills: [], entries: [], entryMap: new Map() };
  let data;
  try {
    data = JSON.parse(readFileSync(marker, 'utf8'));
  } catch {
    throw new MarkerError(`${marker} is not valid JSON`);
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new MarkerError(`${marker} is not a marker object`);
  }
  if (data.manifest_version !== 2 && data.manifest_version !== MANIFEST_VERSION) {
    throw new MarkerError(
      `${marker} has unsupported manifest_version ${JSON.stringify(data.manifest_version)}`);
  }
  if (!Array.isArray(data.skills)) {
    throw new MarkerError(`${marker} has no skills array`);
  }
  const seen = new Set();
  for (const name of data.skills) {
    if (!isValidSkillId(name)) {
      throw new MarkerError(`${marker} contains unsafe skill id ${JSON.stringify(name)}`);
    }
    if (seen.has(name)) throw new MarkerError(`${marker} lists ${name} twice`);
    seen.add(name);
  }
  const entries = Array.isArray(data.entries) ? data.entries : [];
  const entryMap = new Map();
  for (const entry of entries) {
    if (!entry || typeof entry !== 'object' || !isValidSkillId(entry.name)) {
      throw new MarkerError(`${marker} has a malformed entry`);
    }
    if (entryMap.has(entry.name)) {
      throw new MarkerError(`${marker} has duplicate entry ${entry.name}`);
    }
    if (!seen.has(entry.name)) {
      throw new MarkerError(`${marker} entry ${entry.name} is not in skills`);
    }
    if (entry.files !== undefined) {
      if (!entry.files || typeof entry.files !== 'object' || Array.isArray(entry.files)) {
        throw new MarkerError(`${marker} entry ${entry.name} has a malformed inventory`);
      }
    }
    entryMap.set(entry.name, entry);
  }
  return { skills: data.skills, entries, entryMap };
}

function markerGuidance(target, message) {
  err(`refusing to modify ${target}: ${message}`);
  err(`repair: inspect ${join(target, MANAGED_MARKER)}. If its entries are correct,`);
  err('        delete that marker and re-run the installer; otherwise restore it from a backup.');
}

function writeManaged(target, skills, entries = []) {
  writeFileSync(join(target, MANAGED_MARKER), JSON.stringify({
    package: '@youcisla/agent-foundry',
    repo: REPO,
    mode: opts.copy ? 'copy' : 'link',
    manifest_version: MANIFEST_VERSION,
    generated_at: new Date().toISOString(),
    skills,
    entries,
  }, null, 2) + '\n');
}

// Complete copied-tree inventory: hashes, directories, and link targets.
// Directory links are recorded but never traversed.
function treeInventory(root) {
  const out = {};
  function walk(dir, prefix) {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, entry.name);
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      const st = lstatOrNull(full);
      if (!st) continue;
      if (st.isSymbolicLink()) out[rel] = `link:${readlinkSync(full)}`;
      else if (st.isDirectory()) { out[`${rel}/`] = 'dir'; walk(full, rel); }
      else if (st.isFile()) out[rel] = sha256File(full);
      else out[rel] = 'other';
    }
  }
  walk(root, '');
  return out;
}

function inventoryMatches(current, recorded) {
  const keys = Object.keys(current);
  if (keys.length !== Object.keys(recorded).length) return false;
  return keys.every((key) =>
    Object.prototype.hasOwnProperty.call(recorded, key) && recorded[key] === current[key]);
}

// Prove that `name` resolves to a direct child of `target`, lexically and on
// disk. The candidate's own link target is never resolved here.
function assertDirectChild(target, name) {
  if (!isValidSkillId(name)) throw new MarkerError(`unsafe skill id ${JSON.stringify(name)}`);
  const root = resolve(target);
  const candidate = resolve(root, name);
  if (dirname(candidate) !== root) {
    throw new MarkerError(`refusing path outside ${root}: ${candidate}`);
  }
  if (existsLstat(root) && realpathSync(dirname(candidate)) !== realpathSync(root)) {
    throw new MarkerError(`refusing non-direct child ${candidate}`);
  }
  return candidate;
}

/**
 * Remove one installer-owned entry. Links are unlinked, never followed.
 * Copied directories are removed only when their complete inventory still
 * matches the install record; otherwise the whole tree is preserved.
 */
function removeOwnedEntry(target, name, entry) {
  let candidate;
  try {
    candidate = assertDirectChild(target, name);
  } catch (e) {
    markerGuidance(target, e.message);
    return { removed: false, preserved: true };
  }
  const st = lstatOrNull(candidate);
  if (!st) return { removed: true, absent: true };
  if (st.isSymbolicLink()) {
    try {
      unlinkSync(candidate);
      vlog(`removed link: ${candidate}`);
      return { removed: true, link: true };
    } catch (e) {
      err(`could not remove link ${candidate}: ${e.message}`);
      return { removed: false };
    }
  }
  if (!st.isDirectory()) {
    err(`preserved ${candidate}: expected a directory or link, found a file`);
    return { removed: false, preserved: true };
  }
  if (!entry || !entry.files) {
    err(`preserved ${candidate}: no recorded file inventory to verify`);
    err('        review it and remove manually if it is safe to do so.');
    return { removed: false, preserved: true };
  }
  let current;
  try {
    current = treeInventory(candidate);
  } catch (e) {
    err(`preserved ${candidate}: could not read inventory (${e.message})`);
    return { removed: false, preserved: true };
  }
  if (!inventoryMatches(current, entry.files)) {
    err(`preserved ${candidate}: files were edited or added since install`);
    err('        review it and remove manually if it is safe to do so.');
    return { removed: false, preserved: true };
  }
  try {
    rmSync(candidate, { recursive: true, force: true });
    vlog(`removed stale skill: ${name}`);
    return { removed: true };
  } catch (e) {
    err(`could not remove ${candidate}: ${e.message}`);
    return { removed: false };
  }
}

/**
 * Install every skill as a direct child of `root`.
 * A manifest records what this installer created: re-runs replace only those
 * entries, so user-authored skills with the same name are never deleted.
 */
function installSkills(root, dry, { group = '', label = '' } = {}) {
  const target = group ? join(root, group) : root;
  const sources = skillSources();
  const names = sources.map((s) => basename(s));
  let previous;
  try {
    previous = readManaged(target);
  } catch (e) {
    if (e instanceof MarkerError) {
      markerGuidance(target, e.message);
      return false;
    }
    throw e;
  }

  if (dry) {
    log(`Would ${opts.copy ? 'copy' : 'link'} ${sources.length} skills -> ${target}`);
    return true;
  }

  try {
    ensureDir(target);
  } catch (e) {
    err(`cannot create ${target}: ${e.message}`);
    err('        check directory permissions or choose a writable harness root.');
    return false;
  }

  // Two installers racing on the same root used to interleave marker writes.
  // Serialize per target, re-read the marker under the lock, and release it
  // even when a marker error aborts the run.
  return withTargetLock(target, () => {
    let current;
    try {
      current = readManaged(target);
    } catch (e) {
      if (e instanceof MarkerError) {
        markerGuidance(target, e.message);
        return false;
      }
      throw e;
    }
    return installLockedSkills(target, sources, names, label, current);
  });
}

/**
 * Take an exclusive per-root lock so concurrent installer runs serialize.
 * A lock older than STALE_LOCK_MS is treated as abandoned and replaced.
 */
function withTargetLock(target, fn) {
  const lock = join(target, LOCK_NAME);
  const deadline = Date.now() + LOCK_TIMEOUT_MS;
  let fd = null;
  while (fd === null) {
    try {
      fd = openSync(lock, 'wx');
    } catch (e) {
      if (e.code !== 'EEXIST') {
        err(`cannot lock ${target}: ${e.message}`);
        return false;
      }
      const stat = lstatOrNull(lock);
      if (stat && Date.now() - stat.mtimeMs > STALE_LOCK_MS) {
        rmIfExists(lock);
        continue;
      }
      if (Date.now() > deadline) {
        err(`timed out waiting for another installer run in ${target}`);
        return false;
      }
      sleepMs(LOCK_RETRY_MS);
    }
  }
  try {
    return fn();
  } finally {
    try { closeSync(fd); } catch {}
    rmIfExists(lock);
  }
}

function sleepMs(ms) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
}

function installLockedSkills(target, sources, names, label, previous) {
  // Drop entries this installer owned that no longer exist upstream. Only
  // unchanged, fully recorded trees are removed; anything else is preserved.
  for (const stale of previous.skills) {
    if (!names.includes(stale)) {
      removeOwnedEntry(target, stale, previous.entryMap.get(stale));
    }
  }

  let installed = 0;
  let ok = true;
  const managed = [];
  const entries = [];
  for (const src of sources) {
    const name = basename(src);
    if (!isValidSkillId(name)) {
      err(`refusing unsafe skill directory name: ${JSON.stringify(name)}`);
      ok = false;
      continue;
    }
    const dst = join(target, name);
    const exists = existsLstat(dst);

    if (exists) {
      const owned = previous.skills.includes(name) || insideRepo(dst);
      if (!owned) {
        log(`  ! skipped ${name}: unmanaged skill already exists at ${dst}`);
        continue;
      }
      const removal = removeOwnedEntry(target, name, previous.entryMap.get(name));
      if (!removal.removed) {
        log(`  ! skipped ${name}: existing install preserved at ${dst}`);
        ok = false;
        continue;
      }
    }

    if (linkOrCopy(src, dst, { force: false, copy: opts.copy })) {
      installed++;
      managed.push(name);
      const skillMd = join(src, 'SKILL.md');
      entries.push({
        name,
        sha256: sha256File(skillMd),
        frontmatter_sha256: frontmatterSha256(skillMd),
        installed_at: new Date().toISOString(),
        ...(opts.copy ? { files: treeInventory(src) } : {}),
      });
    } else {
      ok = false;
    }
  }

  writeManaged(target, managed, entries);
  log(`  ${installed}/${sources.length} skills ${opts.copy ? 'copied' : 'linked'}${label ? ` for ${label}` : ''}`);
  return ok && installed === sources.length;
}

function copyTree(src, dst, dry, label = '') {
  if (!existsSync(src)) {
    vlog(`(no ${label || src} — skipping)`);
    return true;
  }
  if (dry) {
    log(`Would copy: ${src} -> ${dst}`);
    return true;
  }
  ensureDir(dst);
  try {
    cpSync(src, dst, { recursive: true, force: true });
    log(`  ✓ copied ${label || dst}`);
    return true;
  } catch (e) {
    err(`copy failed for ${dst}: ${e.message}`);
    return false;
  }
}

function sameFileContent(a, b) {
  try { return sha256File(a) === sha256File(b); } catch { return false; }
}

// Missing-only copy: an existing file is never overwritten. Identical files
// are left alone; differing files are reported for a manual merge.
function copyFileIfMissing(src, dst, dry) {
  if (!existsSync(src)) return true;
  if (existsLstat(dst)) {
    if (sameFileContent(src, dst)) {
      vlog(`unchanged: ${dst}`);
      return true;
    }
    err(`conflict: ${dst} differs from ${src}; not overwritten`);
    log(`    merge manually, then re-run: ${src} -> ${dst}`);
    return false;
  }
  if (dry) {
    log(`Would copy: ${src} -> ${dst} (only if missing)`);
    return true;
  }
  ensureDir(dirname(dst));
  copyFileSync(src, dst);
  log(`  ✓ copied ${dst}`);
  return true;
}

const SHARED_SKILLS = () => join(home(), '.agents', 'skills');
// Dedicated root for the CLI indexer, so `agent-foundry plan` ranks only
// Agent Foundry skills instead of every third-party skill in a harness root.
const INDEX_SKILLS = () => join(home(), '.config', 'agent-foundry', 'skills');

function pkgVersion() {
  try {
    return JSON.parse(readFileSync(join(REPO, 'package.json'), 'utf8')).version;
  } catch {
    return '0.0.0';
  }
}

function copyFiles(srcDir, dstDir, dry, { ext = null, label = '' } = {}) {
  if (!existsSync(srcDir)) return true;
  const files = readdirSync(srcDir, { withFileTypes: true })
    .filter((e) => e.isFile() && (!ext || e.name.endsWith(ext)))
    .map((e) => e.name);
  if (dry) {
    log(`Would copy: ${srcDir}/${ext ? '*' + ext : '*'} -> ${dstDir} (only if missing)`);
    return true;
  }
  ensureDir(dstDir);
  let ok = true;
  let copied = 0;
  for (const f of files) {
    const src = join(srcDir, f);
    const dst = join(dstDir, f);
    if (existsLstat(dst)) {
      if (sameFileContent(src, dst)) {
        vlog(`unchanged: ${dst}`);
      } else {
        err(`conflict: ${dst} differs from ${src}; not overwritten`);
        log(`    merge manually, then re-run: ${src} -> ${dst}`);
        ok = false;
      }
      continue;
    }
    copyFileSync(src, dst);
    copied++;
  }
  if (copied) log(`  ✓ copied ${copied} ${label || 'file(s)'} -> ${dstDir}`);
  return ok;
}

// ---------- harness installers ----------
// Status values:
//   'tested'      — scripts/test-install.js installs 41 skills at the documented
//                   root and asserts the marker; the indexer smoke-test.py is
//                   additionally executed for claude-code, codex and cursor when
//                   a Python interpreter is available (see docs/harness-compatibility.md).
//   'coming-soon' — adapter not yet implemented (refuses to install, prints note)
const HARNESSES = {
  'claude-code': {
    label: 'Claude Code',
    status: 'tested',
    install: (dry) => {
      // Claude Code scans only direct children of ~/.claude/skills.
      const root = join(home(), '.claude', 'skills');
      return installSkills(root, dry, { label: 'Claude Code' });
    },
  },
  'claude-project': {
    label: 'Claude Code (project-local)',
    status: 'tested',
    install: (dry) => {
      const root = join(process.cwd(), '.claude', 'skills');
      return installSkills(root, dry, { label: 'this project' });
    },
  },
  'codex': {
    label: 'Codex CLI',
    status: 'tested',
    install: (dry) => {
      // Current Codex scans .agents/skills at every repo level plus
      // $HOME/.agents/skills. ~/.codex/skills is legacy.
      const ok = installSkills(SHARED_SKILLS(), dry, { label: 'Codex' });
      return copyFileIfMissing(join(REPO, '.codex', 'AGENTS.md'),
                               join(home(), '.codex', 'AGENTS.md'), dry) && ok;
    },
  },
  'cursor': {
    label: 'Cursor',
    status: 'tested',
    install: (dry) => {
      const root = join(home(), '.cursor', 'skills');
      let ok = installSkills(root, dry, { label: 'Cursor' });
      ok = copyFiles(join(REPO, '.cursor', 'rules'), join(home(), '.cursor', 'rules'),
                     dry, { ext: '.mdc', label: 'Cursor rule(s)' }) && ok;
      ok = copyFileIfMissing(join(REPO, '.cursor', 'hooks.json'),
                             join(home(), '.cursor', 'hooks.json'), dry) && ok;
      if (!dry) log('Cursor: restart to pick up skills, rules, and hooks.');
      return ok;
    },
  },
  'hermes': {
    label: 'Hermes',
    status: 'tested',
    install: (dry) => {
      // Hermes scans category folders under ~/.hermes/skills.
      const root = join(hermesRoot(), 'skills');
      return installSkills(root, dry, { group: 'agent-foundry', label: 'Hermes' });
    },
  },
  'gemini-cli': {
    label: 'Gemini CLI / Antigravity CLI',
    status: 'tested',
    install: (dry) => {
      const gemini = join(home(), '.gemini');
      let ok = installSkills(join(gemini, 'skills'), dry, { label: 'Gemini CLI' });

      // Also ship a real extension so commands/context/MCP travel together.
      const ext = join(gemini, 'extensions', 'agent-foundry');
      if (dry) {
        log(`Would create Gemini extension: ${ext}`);
      } else {
        ensureDir(ext);
        // Migrate an early layout that put skills at the extension root.
        try {
          const legacy = readManaged(ext);
          for (const stale of legacy.skills) {
            removeOwnedEntry(ext, stale, legacy.entryMap.get(stale));
          }
          rmIfExists(join(ext, MANAGED_MARKER));
        } catch (e) {
          if (!(e instanceof MarkerError)) throw e;
          markerGuidance(ext, e.message);
          ok = false;
        }
        writeFileSync(join(ext, 'gemini-extension.json'), JSON.stringify({
          name: 'agent-foundry',
          version: pkgVersion(),
          description: 'Curated, harness-agnostic agent skills from Agent Foundry.',
          contextFileName: 'GEMINI.md',
        }, null, 2) + '\n');
        copyFileSync(join(REPO, '.gemini', 'AGENTS.md'), join(ext, 'GEMINI.md'));
        log(`  ✓ wrote ${join(ext, 'gemini-extension.json')}`);
      }
      // The extension contract is extensions/<name>/skills/<skill>/SKILL.md.
      ok = installSkills(join(ext, 'skills'), dry, { label: 'Gemini extension' }) && ok;
      return ok;
    },
  },
  'opencode': {
    label: 'OpenCode',
    status: 'tested',
    install: (dry) => {
      const cfg = join(home(), '.config', 'opencode');
      let ok = installSkills(join(cfg, 'skills'), dry, { label: 'OpenCode' });
      ok = copyTree(join(REPO, '.opencode', 'instructions'),
                    join(cfg, 'agent-foundry', 'instructions'), dry,
                    'OpenCode instructions') && ok;
      if (!dry) {
        log('');
        log('Optional: merge agents/commands into your opencode.json:');
        log(`  ${join(REPO, '.opencode', 'opencode.json')}`);
        log(`  ${join(cfg, 'opencode.json')}`);
      }
      return ok;
    },
  },
  'antigravity': {
    label: 'Antigravity (App / IDE / CLI)',
    status: 'tested',
    install: (dry) => {
      // Three products, three global roots. Workspace .agents/skills is
      // intentionally not touched; the shared root covers it.
      const roots = [
        join(home(), '.gemini', 'config', 'skills'),
        join(home(), '.gemini', 'antigravity-cli', 'skills'),
        SHARED_SKILLS(),
      ];
      let ok = true;
      for (const root of roots) {
        ok = installSkills(root, dry, { label: 'Antigravity' }) && ok;
      }
      ok = copyFiles(join(REPO, '.antigravity', 'rules'),
                     join(home(), '.gemini', 'config', 'rules'), dry,
                     { ext: '.md', label: 'Antigravity rule(s)' }) && ok;
      ok = copyFiles(join(REPO, '.antigravity', 'rules'),
                     join(home(), '.gemini', 'antigravity-cli', 'rules'), dry,
                     { ext: '.md', label: 'Antigravity CLI rule(s)' }) && ok;
      return ok;
    },
  },
  'codebuddy': {
    label: 'CodeBuddy',
    status: 'tested',
    install: (dry) => {
      const cfg = join(home(), '.codebuddy');
      let ok = installSkills(join(cfg, 'skills'), dry, { label: 'CodeBuddy' });
      ok = copyFiles(join(REPO, '.codebuddy', 'commands'), join(cfg, 'commands'), dry,
                     { ext: '.md', label: 'CodeBuddy command(s)' }) && ok;
      return ok;
    },
  },
  'joycode': {
    label: 'JoyCode',
    status: 'tested',
    install: (dry) => {
      const cfg = join(home(), '.joycode');
      let ok = installSkills(join(cfg, 'skills'), dry, { label: 'JoyCode' });
      ok = copyFiles(join(REPO, '.joycode', 'commands'), join(cfg, 'commands'), dry,
                     { ext: '.md', label: 'JoyCode command(s)' }) && ok;
      return ok;
    },
  },
  'qwen': {
    label: 'Qwen Code',
    status: 'tested',
    install: (dry) => installSkills(join(home(), '.qwen', 'skills'), dry,
                                     { label: 'Qwen Code' }),
  },
  'kimi': {
    label: 'Kimi CLI',
    status: 'tested',
    install: (dry) => {
      const ok = installSkills(join(kimiRoot(), 'skills'), dry, { label: 'Kimi' });
      installSkills(SHARED_SKILLS(), dry, { label: 'cross-tool agents' });
      return ok;
    },
  },
  'openclaw': {
    label: 'OpenClaw',
    status: 'tested',
    install: (dry) => {
      const ok = installSkills(join(home(), '.openclaw', 'skills'), dry,
                               { group: 'agent-foundry', label: 'OpenClaw' });
      installSkills(SHARED_SKILLS(), dry, { label: 'cross-tool agents' });
      return ok;
    },
  },
  'zed': {
    label: 'Zed',
    status: 'tested',
    install: (dry) => {
      // Zed loads skills only from ~/.agents/skills (global) and
      // .agents/skills (project). Nesting is explicitly unsupported.
      const ok = installSkills(SHARED_SKILLS(), dry, { label: 'Zed' });
      if (!dry) {
        log('');
        log(`Zed personal instructions: ${join(zedConfigRoot(), 'AGENTS.md')}`);
        log('Project instructions: AGENTS.md or .rules');
      }
      return ok;
    },
  },
};

// ---------- CLI parsing ----------
const args = process.argv.slice(2);
const opts = {
  harness: null,
  dryRun: false,
  manual: false,
  list: false,
  verbose: false,
  force: false,
  copy: false,
};
for (const a of args) {
  if (a === '--dry-run')           opts.dryRun = true;
  else if (a === '--manual')        opts.manual = true;
  else if (a === '--list')          opts.list = true;
  else if (a === '--copy')          opts.copy = true;
  else if (a === '--verbose' || a === '-v') opts.verbose = true;
  else if (a === '--force' || a === '-f') opts.force = true;
  else if (a.startsWith('--harness=')) opts.harness = a.slice('--harness='.length);
  else if (a === '--help' || a === '-h') { printHelp(); process.exit(0); }
  else { console.error(`Unknown arg: ${a}`); printHelp(); process.exit(2); }
}

// ---------- main ----------
function printHelp() {
  const STATUS_BADGE = { 'tested': '✓', 'coming-soon': '○' };
  const list = Object.entries(HARNESSES)
    .map(([k, v]) => `  ${k.padEnd(16)} ${STATUS_BADGE[v.status] || ' '} ${v.label}`)
    .join('\n');
  console.log(`Agent Foundry installer

Usage:
  node scripts/install.js                          auto-detect harness
  node scripts/install.js --harness=<name>          explicit target
  node scripts/install.js --harness=<name> --dry-run
  node scripts/install.js --manual                  show manual instructions
  node scripts/install.js --list                    list supported targets

Options:
  --harness=<name>    Target harness (see list)
  --dry-run           Show what would happen
  --manual            Print manual install instructions
  --list              List supported targets
  --copy              Copy skills instead of linking (portable, no live updates)
  --force, -f         Legacy; managed entries are always refreshed
  --verbose, -v       Verbose output
  --help, -h          Show this help

Targets (✓ tested):
${list}
`);
}

if (opts.list) { printHelp(); process.exit(0); }

if (opts.manual) {
  console.log('Manual install instructions:');
  console.log('');
  console.log('  1. Pick a target from the list (run with --list)');
  console.log('  2. Put each skill directory in the harness\'s skills root:');
  console.log(`       ${REPO}/skills/core/<skill> -> <root>/<skill>`);
  console.log(`       ${REPO}/skills/optional/<skill> -> <root>/<skill>`);
  console.log('     Do not nest a parent folder: most harnesses scan direct children only.');
  console.log('  3. Restart the harness');
  console.log('');
  console.log('  Example for Claude Code:');
  console.log(`    for d in "${REPO}"/skills/*/*; do ln -s "$d" "${home()}/.claude/skills/$(basename "$d")"; done`);
  process.exit(0);
}

if (!opts.harness) opts.harness = detectHarness();
if (!opts.harness) {
  err('No harness detected. Pass --harness=<name> or use --list');
  process.exit(1);
}

const installer = HARNESSES[opts.harness];
if (!installer) {
  err(`Unknown harness: ${opts.harness}`);
  console.log('Use --list to see supported targets');
  process.exit(1);
}

log(`Agent Foundry installer — ${osKind()} ${arch()}`);
log(`Target: ${opts.harness} (${installer.label})`);
log(`Repo:   ${REPO}`);
log(`Mode:   ${opts.dryRun ? 'dry-run' : 'install'}`);
log('');

let ok = false;
try {
  ok = installer.install(opts.dryRun);
} catch (e) {
  // A filesystem error must become an actionable failure, not a stack trace.
  err(`install failed: ${e.message}`);
}

if (ok && opts.dryRun) {
  log(`Would ${opts.copy ? 'copy' : 'link'} ${skillSources().length} skills -> ${INDEX_SKILLS()} (CLI index)`);
}

if (ok && !opts.dryRun) {
  ok = installSkills(INDEX_SKILLS(), false, { label: 'Agent Foundry CLI index' }) && ok;
  log('');
  log('Done. Restart your harness so it picks up the new skills.');
}

if (!ok) err('install incomplete; review the messages above and re-run.');
process.exitCode = ok ? 0 : 1;
