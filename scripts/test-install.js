#!/usr/bin/env node
// Cross-platform smoke test for the harness installer. Creates a throwaway
// home, installs every target, and asserts the documented skill roots.
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync,
         symlinkSync, writeFileSync, cpSync, chmodSync, copyFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';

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
const skipped = [];
let pythonChecked = false;
let pythonPath = null;

// The indexer smoke needs a Python interpreter with the package dependencies.
// CI always has one; a local Node-only checkout skips it with a printed reason.
function findPython() {
  if (pythonChecked) return pythonPath;
  pythonChecked = true;
  const candidates = [];
  if (process.env.AF_SMOKE_PYTHON) candidates.push(process.env.AF_SMOKE_PYTHON);
  candidates.push(
    process.platform === 'win32'
      ? join(REPO, '.venv', 'Scripts', 'python.exe')
      : join(REPO, '.venv', 'bin', 'python'),
    'python3',
    'python',
  );
  for (const candidate of candidates) {
    const probe = spawnSync(candidate, ['--version'], { encoding: 'utf8' });
    if (probe.status === 0) { pythonPath = candidate; break; }
  }
  return pythonPath;
}

function rmFixture(dir) {
  try { rmSync(dir, { recursive: true, force: true }); } catch { /* temp-only cleanup */ }
}

function runSmoke(homeDir, harness) {
  const interpreter = findPython();
  if (!interpreter) { skipped.push(`indexer smoke (${harness}): no Python interpreter`); return null; }
  return spawnSync(interpreter, [join(REPO, 'scripts', 'smoke-test.py'), harness], {
    cwd: REPO,
    env: { ...env, ...fixtureEnv(homeDir) },
    encoding: 'utf8',
  });
}

function spawnInstaller(args, cwd, homeDir) {
  return new Promise((resolvePromise) => {
    let child;
    try {
      child = spawn(process.execPath, [INSTALLER, ...args], {
        cwd,
        env: { ...env, ...fixtureEnv(homeDir) },
      });
    } catch (error) {
      // Some confined hosts deny piped child processes (EPERM); the case is
      // reported as skipped instead of failing the whole matrix.
      resolvePromise({ status: null, output: `spawn unavailable: ${error.message}` });
      return;
    }
    let output = '';
    child.stdout.on('data', (chunk) => { output += chunk; });
    child.stderr.on('data', (chunk) => { output += chunk; });
    child.on('error', (error) => resolvePromise({ status: null, output: String(error) }));
    child.on('close', (status) => resolvePromise({ status, output }));
  });
}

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
    if (r.status !== 0) {
      failures.push(`copy install: exit ${r.status}\n${r.stdout || ''}\n${r.stderr || ''}`);
      return;
    }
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

// N29: manifest v2 -> v3 upgrade must preserve user data and rewrite the marker.
function checkV2Upgrade() {
  const h = mkdtempSync(join(tmpdir(), 'af-v2-'));
  try {
    const root = join(h, '.claude', 'skills');
    const legacy = join(root, 'legacy-skill');
    mkdirSync(legacy, { recursive: true });
    writeFileSync(join(legacy, 'SKILL.md'), 'legacy user skill\n');
    writeFileSync(join(root, '.agent-foundry-installed.json'), JSON.stringify({
      package: '@youcisla/agent-foundry',
      manifest_version: 2,
      skills: ['legacy-skill'],
      entries: [{ name: 'legacy-skill' }],
    }, null, 2));
    const r = runArgs(['--harness=claude-code'], h, fixtureEnv(h));
    if (r.status !== 0) failures.push(`v2 upgrade: exit ${r.status}\n${r.stderr}`);
    const manifest = JSON.parse(readFileSync(join(root, '.agent-foundry-installed.json'), 'utf8'));
    if (manifest.manifest_version !== 3) {
      failures.push(`v2 upgrade: marker stayed at version ${manifest.manifest_version}`);
    }
    if ((manifest.skills || []).length !== expected) {
      failures.push(`v2 upgrade: manifest lists ${(manifest.skills || []).length}/${expected}`);
    }
    if (!existsSync(legacy)) failures.push('v2 upgrade: unrecorded legacy directory was deleted');
  } finally {
    rmFixture(h);
  }
}

// N29: a home path with spaces and non-ASCII characters must install cleanly.
function checkNonAsciiHome() {
  const base = mkdtempSync(join(tmpdir(), 'af-unicode-'));
  const h = join(base, 'naïve üser home');
  try {
    mkdirSync(h, { recursive: true });
    const r = runArgs(['--harness=claude-code'], h, fixtureEnv(h));
    if (r.status !== 0) failures.push(`non-ASCII home: exit ${r.status}\n${r.stderr}`);
    const installed = countSkills(join(h, '.claude', 'skills'));
    if (installed !== expected) failures.push(`non-ASCII home: ${installed}/${expected} skills`);
  } finally {
    rmFixture(base);
  }
}

// N29: an unwritable root must fail with guidance, never a stack trace or a
// half-written marker. Where the platform ignores directory modes (Windows
// read-only attribute) the install must instead be complete.
function checkReadOnlyRoot() {
  const h = mkdtempSync(join(tmpdir(), 'af-readonly-'));
  const root = join(h, '.claude', 'skills');
  try {
    mkdirSync(root, { recursive: true });
    let restricted = false;
    try { chmodSync(root, 0o500); restricted = true; } catch { /* platform ignores dir modes */ }
    const r = runArgs(['--harness=claude-code'], h, fixtureEnv(h));
    const text = `${r.stdout}${r.stderr}`;
    const marker = join(root, '.agent-foundry-installed.json');
    if (r.status === 0) {
      if (countSkills(root) !== expected) {
        failures.push('read-only root: exit 0 but the install is incomplete');
      }
    } else {
      if (!/incomplete|refus|cannot create|permission|denied|EACCES|EPERM/i.test(text)) {
        failures.push(`read-only root: exit ${r.status} without actionable guidance\n${text}`);
      }
      if (/\bat .*\.js:\d+|UnhandledPromiseRejection|TypeError:/.test(text)) {
        failures.push('read-only root: leaked a stack trace instead of guidance');
      }
    }
    if (r.status !== 0 && existsSync(marker)) {
      const manifest = JSON.parse(readFileSync(marker, 'utf8'));
      if ((manifest.skills || []).length !== expected) {
        failures.push('read-only root: failure left a partial marker');
      }
    }
    if (!restricted) skipped.push('read-only root: platform ignored directory mode');
  } finally {
    try { chmodSync(root, 0o700); } catch { /* best effort */ }
    rmFixture(h);
  }
}

// N29: two installers racing on one root must serialize, not corrupt the marker.
async function checkConcurrentInstall() {
  const h = mkdtempSync(join(tmpdir(), 'af-concurrent-'));
  try {
    const [first, second] = await Promise.all([
      spawnInstaller(['--harness=claude-code'], h, h),
      spawnInstaller(['--harness=claude-code'], h, h),
    ]);
    if (first.status === null || second.status === null) {
      skipped.push(`concurrent install: child processes unavailable (${first.output})`);
      return;
    }
    for (const [label, result] of [['first', first], ['second', second]]) {
      if (result.status !== 0) failures.push(`concurrent install (${label}): exit ${result.status}\n${result.output}`);
      if (/UnhandledPromiseRejection|TypeError:/.test(result.output)) {
        failures.push(`concurrent install (${label}): stack trace leaked`);
      }
    }
    const root = join(h, '.claude', 'skills');
    const marker = join(root, '.agent-foundry-installed.json');
    if (!existsSync(marker)) {
      failures.push('concurrent install: marker missing');
      return;
    }
    let manifest;
    try {
      manifest = JSON.parse(readFileSync(marker, 'utf8'));
    } catch (error) {
      failures.push(`concurrent install: marker is not valid JSON (${error.message})`);
      return;
    }
    if ((manifest.skills || []).length !== expected) {
      failures.push(`concurrent install: manifest lists ${(manifest.skills || []).length}/${expected}`);
    }
    if (countSkills(root) !== expected) {
      failures.push(`concurrent install: ${countSkills(root)}/${expected} skill dirs`);
    }
  } finally {
    rmFixture(h);
  }
}

// N29: shell wrappers must forward arguments and propagate the installer's exit
// code. Documented codes: 0 success (--list), 1 unknown harness.
function checkWrapperForwarding() {
  const cases = [
    { label: 'scripts/install.sh --list', command: 'bash', args: [join(REPO, 'scripts', 'install.sh'), '--list'], code: 0, text: 'Targets' },
    { label: 'install.sh --list', command: 'bash', args: [join(REPO, 'install.sh'), '--list'], code: 0, text: 'Targets' },
    { label: 'scripts/install.sh bad harness', command: 'bash', args: [join(REPO, 'scripts', 'install.sh'), '--harness=__not-a-harness__'], code: 1, text: 'Unknown harness' },
    { label: 'install.ps1 --list', command: 'pwsh', args: ['-NoProfile', '-File', join(REPO, 'scripts', 'install.ps1'), '--list'], code: 0, text: 'Targets' },
    { label: 'install.ps1 bad harness', command: 'pwsh', args: ['-NoProfile', '-File', join(REPO, 'scripts', 'install.ps1'), '--harness=__not-a-harness__'], code: 1, text: 'Unknown harness' },
  ];
  if (process.platform === 'win32') {
    cases.push(
      { label: 'install.bat --list', command: 'cmd.exe', args: ['/c', join(REPO, 'scripts', 'install.bat'), '--list'], code: 0, text: 'Targets' },
      { label: 'install.bat bad harness', command: 'cmd.exe', args: ['/c', join(REPO, 'scripts', 'install.bat'), '--harness=__not-a-harness__'], code: 1, text: 'Unknown harness' },
    );
  }
  const available = new Map();
  for (const { command } of cases) {
    if (available.has(command)) continue;
    const probe = spawnSync(command, ['--version'], { encoding: 'utf8' });
    available.set(command, probe.status === 0);
  }
  for (const testCase of cases) {
    if (!available.get(testCase.command)) {
      skipped.push(`wrapper ${testCase.label}: ${testCase.command} unavailable`);
      continue;
    }
    const r = spawnSync(testCase.command, testCase.args, { cwd: REPO, env, encoding: 'utf8' });
    if (r.status !== testCase.code) {
      failures.push(`wrapper ${testCase.label}: exit ${r.status}, expected ${testCase.code}\n${r.stderr}`);
      continue;
    }
    if (!`${r.stdout}${r.stderr}`.includes(testCase.text)) {
      failures.push(`wrapper ${testCase.label}: output missing ${JSON.stringify(testCase.text)}`);
    }
  }
}

// N29: the published package layout (what npx extracts) must work from any
// directory: package.json + scripts/install.js + content, not the repo path.
function checkInstalledPackageLayout() {
  const base = mkdtempSync(join(tmpdir(), 'af-npx-'));
  const h = mkdtempSync(join(tmpdir(), 'af-npx-home-'));
  try {
    const pkg = join(base, 'node_modules', '@youcisla', 'agent-foundry');
    mkdirSync(join(pkg, 'scripts'), { recursive: true });
    copyFileSync(join(REPO, 'package.json'), join(pkg, 'package.json'));
    copyFileSync(join(REPO, 'scripts', 'install.js'), join(pkg, 'scripts', 'install.js'));
    cpSync(join(REPO, 'skills'), join(pkg, 'skills'), { recursive: true });
    cpSync(join(REPO, 'agents'), join(pkg, 'agents'), { recursive: true });
    const manifest = JSON.parse(readFileSync(join(pkg, 'package.json'), 'utf8'));
    for (const target of Object.values(manifest.bin || {})) {
      if (!existsSync(join(pkg, target))) {
        failures.push(`installed layout: bin target missing from payload: ${target}`);
      }
    }
    const r = spawnSync(process.execPath, [join(pkg, 'scripts', 'install.js'), '--harness=claude-code'], {
      cwd: pkg, env: fixtureEnv(h), encoding: 'utf8',
    });
    if (r.status !== 0) failures.push(`installed layout: exit ${r.status}\n${r.stderr}`);
    const installed = countSkills(join(h, '.claude', 'skills'));
    if (installed !== expected) failures.push(`installed layout: ${installed}/${expected} skills`);
  } finally {
    rmFixture(base);
    rmFixture(h);
  }
}

// N29: the documented "tested" claim is executable: the real indexer must
// accept three representative installed roots and reject a malformed SKILL.md.
function checkIndexerSmoke() {
  if (!findPython()) {
    skipped.push('indexer smoke: no Python interpreter found (set AF_SMOKE_PYTHON)');
    return;
  }
  for (const harness of ['claude-code', 'codex', 'cursor']) {
    const result = runSmoke(home, harness);
    if (!result) continue;
    if (result.status !== 0) {
      failures.push(`indexer smoke ${harness}: exit ${result.status}\n${result.stdout || ''}\n${result.stderr || ''}`);
    }
  }
  const corruptHome = mkdtempSync(join(tmpdir(), 'af-smoke-bad-'));
  try {
    const installed = spawnSync(process.execPath, [INSTALLER, '--harness=claude-code'], {
      cwd: corruptHome, env: fixtureEnv(corruptHome), encoding: 'utf8',
    });
    if (installed.status !== 0) {
      failures.push(`indexer smoke fixture: install failed (${installed.status})`);
      return;
    }
    const root = join(corruptHome, '.claude', 'skills');
    const manifest = JSON.parse(readFileSync(join(root, '.agent-foundry-installed.json'), 'utf8'));
    const victim = manifest.skills[0];
    writeFileSync(join(root, victim, 'SKILL.md'), 'frontmatter deliberately removed\n');
    const result = runSmoke(corruptHome, 'claude-code');
    if (!result) return;
    if (result.status === 0) {
      failures.push('indexer smoke: malformed installed SKILL.md was accepted');
    } else if (!/no frontmatter|indexer error|FAIL/.test(`${result.stdout}${result.stderr}`)) {
      failures.push('indexer smoke: malformed SKILL.md failed without an actionable message');
    }
  } finally {
    rmFixture(corruptHome);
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

  // N29 matrix: upgrade, hostile user state, wrappers, package layout, and the
  // real indexer smoke that backs the "tested" claim in the docs.
  checkV2Upgrade();
  checkNonAsciiHome();
  checkReadOnlyRoot();
  await checkConcurrentInstall();
  checkWrapperForwarding();
  checkInstalledPackageLayout();
  checkIndexerSmoke();
} finally {
  rmSync(home, { recursive: true, force: true });
}

if (failures.length) {
  console.error('installer test failed:\n' + failures.join('\n'));
  process.exit(1);
}
const skippedNote = skipped.length ? `; skipped: ${skipped.join('; ')}` : '';
console.log(`installer ok: ${Object.keys(roots).length} targets, ${expected} skills each${skippedNote}`);
