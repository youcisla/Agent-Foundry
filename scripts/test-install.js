#!/usr/bin/env node
// Cross-platform smoke test for the harness installer. Creates a throwaway
// home, installs every target, and asserts the documented skill roots.
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync,
         symlinkSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';

const REPO = new URL('..', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1');
const INSTALLER = join(REPO, 'scripts', 'install.js');
const home = mkdtempSync(join(tmpdir(), 'af-installer-'));
const project = join(home, 'project');
mkdirSync(project, { recursive: true });
const env = {
  ...process.env,
  HOME: home,
  USERPROFILE: home,
  APPDATA: join(home, 'AppData', 'Roaming'),
};
const expected = ['core', 'optional'].reduce((count, category) => {
  const dir = join(REPO, 'skills', category);
  if (!existsSync(dir)) return count;
  return count + readdirSync(dir, { withFileTypes: true })
    .filter((e) => e.isDirectory() && existsSync(join(dir, e.name, 'SKILL.md')))
    .length;
}, 0);
const failures = [];

function run(harness, cwd = home) {
  const r = spawnSync(process.execPath, [INSTALLER, `--harness=${harness}`], {
    cwd, env, encoding: 'utf8',
  });
  if (r.status !== 0) failures.push(`${harness}: exit ${r.status}\n${r.stderr}`);
  return r.stdout || '';
}

function countSkills(root) {
  if (!existsSync(root)) return 0;
  return readdirSync(root, { withFileTypes: true })
    .filter((e) => e.isDirectory() || e.isSymbolicLink()).length;
}

function runArgs(args, cwd, extraEnv = {}) {
  return spawnSync(process.execPath, [INSTALLER, ...args], {
    cwd, env: { ...env, ...extraEnv }, encoding: 'utf8',
  });
}

function fixtureEnv(h) {
  return { HOME: h, USERPROFILE: h, APPDATA: join(h, 'AppData', 'Roaming') };
}

function sha256(path) {
  return createHash('sha256').update(readFileSync(path)).digest('hex');
}

function writeMarker(root, skills, entries) {
  writeFileSync(join(root, '.agent-foundry-installed.json'), JSON.stringify({
    manifest_version: 3, skills, entries,
  }));
}

// Hostile marker names must be refused before any path is touched.
function checkHostileMarker() {
  const h = mkdtempSync(join(tmpdir(), 'af-hostile-'));
  try {
    const root = join(h, '.claude', 'skills');
    mkdirSync(root, { recursive: true });
    const sentinel = join(h, 'outside-sentinel.txt');
    const sentinelBytes = 'OUTSIDE-SENTINEL-DO-NOT-DELETE\n';
    writeFileSync(sentinel, sentinelBytes);
    mkdirSync(join(h, 'outside'));
    writeFileSync(join(h, 'outside', 'keep.txt'), sentinelBytes);
    writeMarker(root, [
      '../outside', '..\\outside', 'C:\\Windows\\Temp\\evil', '\\\\server\\share\\evil',
      'a/b', 'a\\b', '.', '..', 'con', 'NUL', 'com1', 'Bad', '-lead', 'trail-',
      'same', 'same', '',
    ], []);

    const r = runArgs(['--harness=claude-code'], h, fixtureEnv(h));
    if (r.status === 0) failures.push('hostile marker: installer exited 0');
    if (!/refusing to modify|repair:/.test(`${r.stdout}${r.stderr}`)) {
      failures.push('hostile marker: no repair guidance');
    }
    if (readFileSync(sentinel, 'utf8') !== sentinelBytes) {
      failures.push('hostile marker: outside sentinel changed');
    }
    if (readFileSync(join(h, 'outside', 'keep.txt'), 'utf8') !== sentinelBytes) {
      failures.push('hostile marker: outside directory changed');
    }
    if (existsSync(join(h, '.claude', 'outside'))) {
      failures.push('hostile marker: sibling cleanup path created');
    }
  } finally {
    rmSync(h, { recursive: true, force: true });
  }
}

function checkCorruptMarker() {
  const h = mkdtempSync(join(tmpdir(), 'af-corrupt-'));
  try {
    const root = join(h, '.claude', 'skills');
    mkdirSync(root, { recursive: true });
    writeFileSync(join(root, '.agent-foundry-installed.json'), '{not json');
    const r = runArgs(['--harness=claude-code'], h, fixtureEnv(h));
    if (r.status === 0) failures.push('corrupt marker: installer exited 0');
    if (!/not valid JSON/.test(`${r.stdout}${r.stderr}`)) {
      failures.push('corrupt marker: parse failure not reported');
    }
    if (!/repair:/.test(`${r.stdout}${r.stderr}`)) {
      failures.push('corrupt marker: no repair guidance');
    }
  } finally {
    rmSync(h, { recursive: true, force: true });
  }
}

// Edited/user-extended copied trees and link targets must survive cleanup;
// only a fully matching owned tree is removed.
function checkStalePreservation() {
  const h = mkdtempSync(join(tmpdir(), 'af-stale-'));
  try {
    const root = join(h, '.claude', 'skills');
    const edited = join(root, 'fake-edited');
    const owned = join(root, 'fake-owned');
    mkdirSync(join(edited, 'references'), { recursive: true });
    mkdirSync(owned);
    writeFileSync(join(edited, 'SKILL.md'), 'original\n');
    writeFileSync(join(edited, 'references', 'ref.md'), 'reference\n');
    writeFileSync(join(edited, 'local-notes.md'), 'user file\n');
    writeFileSync(join(owned, 'SKILL.md'), 'stale\n');

    const editedInventory = {
      'SKILL.md': sha256(join(edited, 'SKILL.md')),
      'references/': 'dir',
      'references/ref.md': sha256(join(edited, 'references', 'ref.md')),
    };
    const ownedInventory = { 'SKILL.md': sha256(join(owned, 'SKILL.md')) };

    const outside = join(h, 'outside');
    mkdirSync(outside);
    writeFileSync(join(outside, 'keep.txt'), 'link target\n');
    let linked = true;
    try {
      symlinkSync(outside, join(root, 'fake-link'), 'junction');
    } catch {
      linked = false;
    }

    const skills = ['fake-edited', 'fake-owned'];
    const entries = [
      { name: 'fake-edited', files: editedInventory },
      { name: 'fake-owned', files: ownedInventory },
    ];
    if (linked) {
      skills.push('fake-link');
      entries.push({ name: 'fake-link' });
    }
    writeMarker(root, skills, entries);
    // Edit after the inventory was recorded.
    writeFileSync(join(edited, 'SKILL.md'), 'edited after install\n');

    runArgs(['--harness=claude-code'], h, fixtureEnv(h));
    if (!existsSync(join(edited, 'SKILL.md'))
        || readFileSync(join(edited, 'SKILL.md'), 'utf8') !== 'edited after install\n') {
      failures.push('stale cleanup: edited tree was removed or changed');
    }
    if (!existsSync(join(edited, 'local-notes.md'))) {
      failures.push('stale cleanup: user-added file was removed');
    }
    if (existsSync(owned)) failures.push('stale cleanup: unchanged owned tree survived');
    if (linked) {
      if (existsSync(join(root, 'fake-link'))) failures.push('stale cleanup: link was not removed');
      if (readFileSync(join(outside, 'keep.txt'), 'utf8') !== 'link target\n') {
        failures.push('stale cleanup: link target was modified');
      }
    }
  } finally {
    rmSync(h, { recursive: true, force: true });
  }
}

function checkCopyInventory() {
  const h = mkdtempSync(join(tmpdir(), 'af-copy-'));
  try {
    const r = runArgs(['--harness=claude-code', '--copy'], h, fixtureEnv(h));
    if (r.status !== 0) failures.push(`copy install: exit ${r.status}\n${r.stderr}`);
    const manifest = JSON.parse(readFileSync(
      join(h, '.claude', 'skills', '.agent-foundry-installed.json'), 'utf8'));
    const entries = manifest.entries || [];
    if (manifest.manifest_version !== 3 || !entries.length) {
      failures.push('copy install: missing v3 entries');
    }
    if (!entries.every((e) => e.files && typeof e.files['SKILL.md'] === 'string')) {
      failures.push('copy install: entries lack complete file inventories');
    }
  } finally {
    rmSync(h, { recursive: true, force: true });
  }
}

// Ancillary rules are copy-missing only, and a conflict is visible.
function checkAncillaryPreservation() {
  const srcRules = join(REPO, '.cursor', 'rules');
  if (!existsSync(srcRules)) return;
  const names = readdirSync(srcRules).filter((f) => f.endsWith('.mdc'));
  if (!names.length) return;
  const h = mkdtempSync(join(tmpdir(), 'af-ancillary-'));
  try {
    const dstRules = join(h, '.cursor', 'rules');
    mkdirSync(dstRules, { recursive: true });
    const local = 'local rule edit — must survive\n';
    writeFileSync(join(dstRules, names[0]), local);
    const r = runArgs(['--harness=cursor'], h, fixtureEnv(h));
    if (r.status === 0) failures.push('ancillary conflict: installer exited 0');
    if (readFileSync(join(dstRules, names[0]), 'utf8') !== local) {
      failures.push('ancillary conflict: user rule was overwritten');
    }
    if (!/conflict:/.test(`${r.stdout}${r.stderr}`)) {
      failures.push('ancillary conflict: not reported');
    }
  } finally {
    rmSync(h, { recursive: true, force: true });
  }
}

const roots = {
  'claude-code': join(home, '.claude', 'skills'),
  'claude-project': join(project, '.claude', 'skills'),
  'codex': join(home, '.agents', 'skills'),
  'cursor': join(home, '.cursor', 'skills'),
  'hermes': join(home, '.hermes', 'skills', 'agent-foundry'),
  'gemini-cli': join(home, '.gemini', 'skills'),
  'opencode': join(home, '.config', 'opencode', 'skills'),
  'antigravity': join(home, '.gemini', 'config', 'skills'),
  'codebuddy': join(home, '.codebuddy', 'skills'),
  'joycode': join(home, '.joycode', 'skills'),
  'qwen': join(home, '.qwen', 'skills'),
  'kimi': join(home, '.kimi-code', 'skills'),
  'openclaw': join(home, '.openclaw', 'skills', 'agent-foundry'),
  'zed': join(home, '.agents', 'skills'),
};

try {
  for (const harness of Object.keys(roots)) {
    run(harness, harness === 'claude-project' ? project : home);
  }

  for (const [harness, root] of Object.entries(roots)) {
    const n = countSkills(root);
    if (n !== expected) failures.push(`${harness}: ${n}/${expected} skills at ${root}`);
    const marker = join(root, '.agent-foundry-installed.json');
    if (!existsSync(marker)) {
      failures.push(`${harness}: missing ${marker}`);
    } else {
      const manifest = JSON.parse(readFileSync(marker, 'utf8'));
      const managed = manifest.skills || [];
      if (managed.length !== expected) {
        failures.push(`${harness}: manifest lists ${managed.length}/${expected}`);
      }
      const entries = manifest.entries || [];
      if (manifest.manifest_version !== 3 || entries.length !== expected) {
        failures.push(`${harness}: manifest v3 entries ${entries.length}/${expected}`);
      }
      const hash = /^[a-f0-9]{64}$/;
      if (!entries.every((e) => hash.test(e.sha256) && hash.test(e.frontmatter_sha256))) {
        failures.push(`${harness}: manifest entry hashes malformed`);
      }
    }
  }

  const ext = join(home, '.gemini', 'extensions', 'agent-foundry', 'skills');
  if (countSkills(ext) !== expected) {
    failures.push(`gemini extension: ${countSkills(ext)}/${expected} skills at ${ext}`);
  }

  const indexRoot = join(home, '.config', 'agent-foundry', 'skills');
  if (countSkills(indexRoot) !== expected) {
    failures.push(`CLI index: ${countSkills(indexRoot)}/${expected} skills at ${indexRoot}`);
  }

  // Re-run must be idempotent and must not duplicate links.
  run('claude-code');
  if (countSkills(roots['claude-code']) !== expected) {
    failures.push('claude-code: re-run changed the skill count');
  }

  checkHostileMarker();
  checkCorruptMarker();
  checkStalePreservation();
  checkCopyInventory();
  checkAncillaryPreservation();
} finally {
  rmSync(home, { recursive: true, force: true });
}

if (failures.length) {
  console.error('installer test failed:\n' + failures.join('\n'));
  process.exit(1);
}
console.log(`installer ok: ${Object.keys(roots).length} targets, ${expected} skills each`);
