'use strict';

const assert = require('assert');
const crypto = require('crypto');
const { execFileSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');
const { spawn } = require('child_process');
const zlib = require('zlib');

const launcher = require('./index.js');

const tests = [];
function test(name, fn) {
  tests.push({ name: name, fn: fn });
}

function tmpdir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), 'schemamarkup-mcpb-'));
}

function sha256(file) {
  return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
}

function listen(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

function close(server) {
  return new Promise((resolve) => server.close(resolve));
}

function onceExit(child) {
  return new Promise((resolve, reject) => {
    child.on('error', reject);
    child.on('exit', (code) => resolve(code));
  });
}

test('maps the running process onto a CLI target', () => {
  assert.strictEqual(launcher.platformTarget('darwin', 'arm64'), 'darwin-arm64');
  assert.strictEqual(launcher.platformTarget('darwin', 'x64'), 'darwin-amd64');
  assert.strictEqual(launcher.platformTarget('linux', 'x64'), 'linux-amd64');
  assert.strictEqual(launcher.platformTarget('linux', 'arm64'), 'linux-arm64');
  assert.strictEqual(launcher.platformTarget('win32', 'x64'), 'windows-amd64');
  assert.strictEqual(launcher.platformTarget('win32', 'arm64'), 'windows-arm64');
  assert.throws(() => launcher.platformTarget('linux', 'ia32'), /unsupported platform/);
  assert.throws(() => launcher.platformTarget('freebsd', 'x64'), /unsupported platform/);
});

test('cache directory follows the platform convention', () => {
  assert.strictEqual(
    launcher.resolveCacheRoot({ SCHEMAMARKUP_MCP_CACHE: '/var/cache/custom' }, 'linux', '/home/u'),
    '/var/cache/custom',
  );
  assert.strictEqual(
    launcher.resolveCacheRoot({ XDG_CACHE_HOME: '/xdg' }, 'linux', '/home/u'),
    path.join('/xdg', 'schemamarkup-mcpb'),
  );
  assert.strictEqual(
    launcher.resolveCacheRoot({}, 'linux', '/home/u'),
    path.join('/home/u', '.cache', 'schemamarkup-mcpb'),
  );
  assert.strictEqual(
    launcher.resolveCacheRoot({}, 'darwin', '/Users/u'),
    path.join('/Users/u', 'Library', 'Caches', 'schemamarkup-mcpb'),
  );
  assert.strictEqual(
    launcher.resolveCacheRoot({ LOCALAPPDATA: 'C:\\Users\\u\\AppData\\Local' }, 'win32', 'C:\\Users\\u'),
    path.join('C:\\Users\\u\\AppData\\Local', 'schemamarkup-mcpb', 'cache'),
  );
});

test('drops unexpanded Schema Markup environment placeholders', () => {
  const env = {
    SCHEMAMARKUP_API_TOKEN: '${user_config.api_token}',
    SCHEMAMARKUP_OTHER: '${unexpanded}',
    SCHEMAMARKUP_MCP_CACHE: '/var/cache/schemamarkup',
    OTHER_SETTING: '${user_config.value}',
    SCHEMAMARKUP_PARTIAL: 'prefix-${value}',
  };
  const originalError = console.error;
  const warnings = [];
  console.error = (message) => warnings.push(message);
  try {
    launcher.dropUnexpandedPlaceholders(env);
  } finally {
    console.error = originalError;
  }
  assert.deepStrictEqual(env, {
    SCHEMAMARKUP_MCP_CACHE: '/var/cache/schemamarkup',
    OTHER_SETTING: '${user_config.value}',
    SCHEMAMARKUP_PARTIAL: 'prefix-${value}',
  });
  assert.deepStrictEqual(warnings, [
    'schemamarkup-mcpb: ignoring unexpanded placeholder in SCHEMAMARKUP_API_TOKEN',
    'schemamarkup-mcpb: ignoring unexpanded placeholder in SCHEMAMARKUP_OTHER',
  ]);
});

test('selects the artifact embedded in manifest.json', () => {
  const meta = {
    artifacts: {
      'linux-amd64': {
        url: 'https://releases.example/cli.tar.gz',
        sha256: 'ab'.repeat(32),
        path: 'schemamarkup-cli-1.0.0-linux-amd64/schemamarkup',
      },
    },
  };
  const selected = launcher.selectArtifact(meta, 'linux', 'x64');
  assert.strictEqual(selected.target, 'linux-amd64');
  assert.strictEqual(selected.artifact.path, meta.artifacts['linux-amd64'].path);
  assert.throws(
    () => launcher.selectArtifact(meta, 'darwin', 'arm64'),
    /no CLI artifact/,
  );
  assert.throws(
    () => launcher.selectArtifact({
      artifacts: {
        'linux-amd64': {
          url: 'https://releases.example/cli.tar.gz',
          sha256: 'ab'.repeat(32),
          path: '../schemamarkup',
        },
      },
    }, 'linux', 'x64'),
    /invalid path/,
  );
});

test('refuses artifact URLs that are not https', () => {
  assert.throws(() => launcher.assertUrlAllowed('http://releases.example/cli.tar.gz'), /non-https/);
  assert.throws(() => launcher.assertUrlAllowed('file:///tmp/cli.tar.gz'), /non-https/);
  assert.doesNotThrow(() => launcher.assertUrlAllowed('https://releases.example/cli.tar.gz'));
  assert.doesNotThrow(() => launcher.assertUrlAllowed('http://127.0.0.1:9/cli.tar.gz'));
  assert.doesNotThrow(() => launcher.assertUrlAllowed('http://localhost:9/cli.tar.gz'));
});

test('the launcher imports only Node built-ins', () => {
  const src = fs.readFileSync(path.join(__dirname, 'index.js'), 'utf8');
  const specs = [...src.matchAll(/require\(\s*['"]([^'"]+)['"]\s*\)/g)].map((match) => match[1]);
  const allowed = new Set([
    'crypto', 'fs', 'http', 'https', 'os', 'path', 'child_process', 'zlib',
  ]);
  assert.ok(specs.length > 0);
  for (const spec of specs) assert.ok(allowed.has(spec), spec);
  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, 'package.json.tpl'), 'utf8'));
  assert.deepStrictEqual(pkg.dependencies, {});
});

test('extracts a deflated zip, a stored zip, and a tar.gz', () => {
  const dir = tmpdir();
  const nested = path.join(dir, 'pkg');
  fs.mkdirSync(nested);
  const payload = Buffer.from('cli-bytes-' + 'xyz'.repeat(100));
  fs.writeFileSync(path.join(nested, 'schemamarkup'), payload);

  const deflated = path.join(dir, 'deflated.zip');
  const stored = path.join(dir, 'stored.zip');
  const tarball = path.join(dir, 'cli.tar.gz');
  execFileSync('zip', ['-r', '-X', deflated, 'pkg/schemamarkup'], { cwd: dir });
  execFileSync('zip', ['-r', '-X', '-0', stored, 'pkg/schemamarkup'], { cwd: dir });
  execFileSync('tar', ['-czf', tarball, '-C', dir, 'pkg/schemamarkup']);

  for (const archive of [deflated, stored, tarball]) {
    const dest = path.join(dir, path.basename(archive) + '.out');
    launcher.extractEntry(archive, 'pkg/schemamarkup', dest);
    assert.deepStrictEqual(fs.readFileSync(dest), payload);
    if (process.platform !== 'win32') {
      assert.ok(fs.statSync(dest).mode & 0o111);
    }
  }

  assert.throws(
    () => launcher.extractEntry(tarball, 'pkg/missing', path.join(dir, 'missing')),
    /not found/,
  );
});

test('extracts ustar prefix and GNU long-name entries', () => {
  const dir = tmpdir();
  const prefix = 'schemamarkup-cli-1.0.0-linux-amd64';
  const prefixed = tarGz([
    tarEntry({
      name: 'schemamarkup',
      prefix: prefix,
      data: Buffer.from('prefixed'),
    }),
  ]);
  const prefixedDest = path.join(dir, 'prefixed');
  fs.writeFileSync(path.join(dir, 'prefixed.tar.gz'), prefixed);
  launcher.extractEntry(path.join(dir, 'prefixed.tar.gz'), prefix + '/schemamarkup', prefixedDest);
  assert.strictEqual(fs.readFileSync(prefixedDest, 'utf8'), 'prefixed');

  const longPath = 'd'.repeat(80) + '/schemamarkup';
  const longArchive = tarGz([
    tarEntry({ name: '././@LongLink', type: 76, data: Buffer.from(longPath + '\0') }),
    tarEntry({ name: 'short', data: Buffer.from('long-name-bytes') }),
  ]);
  fs.writeFileSync(path.join(dir, 'long.tar.gz'), longArchive);
  const longDest = path.join(dir, 'long');
  launcher.extractEntry(path.join(dir, 'long.tar.gz'), longPath, longDest);
  assert.strictEqual(fs.readFileSync(longDest, 'utf8'), 'long-name-bytes');
});

test('downloads once, verifies sha256, and reuses the cache', async () => {
  const dir = tmpdir();
  const archive = await makeScriptArchive(dir, 'tar.gz');
  let hits = 0;
  const server = await listen((req, res) => {
    if (req.url === '/go') {
      res.writeHead(302, { location: '/cli.tar.gz' });
      res.end();
      return;
    }
    hits += 1;
    res.writeHead(200, { 'content-type': 'application/gzip' });
    fs.createReadStream(archive).pipe(res);
  });
  const port = server.address().port;
  const cache = path.join(dir, 'cache');
  const artifact = {
    url: 'http://127.0.0.1:' + port + '/go',
    sha256: sha256(archive),
    path: 'pkg/schemamarkup',
  };

  const first = await launcher.materialize(artifact, cache);
  const second = await launcher.materialize(artifact, cache);
  assert.strictEqual(first, second);
  assert.strictEqual(hits, 1);
  assert.strictEqual(fs.readFileSync(first, 'utf8').includes('mcp'), true);

  const bad = { ...artifact, sha256: 'ab'.repeat(32), url: 'http://127.0.0.1:' + port + '/cli.tar.gz' };
  await assert.rejects(() => launcher.materialize(bad, path.join(dir, 'bad-cache')), /SHA256 mismatch/);
  await close(server);
});

test('rejects oversized and failed downloads', async () => {
  const dir = tmpdir();
  const server = await listen((req, res) => {
    if (req.url === '/loop') {
      res.writeHead(302, { location: '/loop' });
      res.end();
      return;
    }
    if (req.url === '/missing') {
      res.writeHead(404);
      res.end('nope');
      return;
    }
    res.writeHead(200, { 'content-length': '32' });
    res.end(Buffer.alloc(32, 1));
  });
  const port = server.address().port;
  const base = 'http://127.0.0.1:' + port;
  await assert.rejects(
    launcher.downloadToFile(base + '/big', path.join(dir, 'big'), { maxBytes: 8 }),
    /exceeds 8 bytes/,
  );
  assert.ok(!fs.existsSync(path.join(dir, 'big')));
  await assert.rejects(
    launcher.downloadToFile(base + '/loop', path.join(dir, 'loop')),
    /too many redirects/,
  );
  await assert.rejects(
    launcher.downloadToFile(base + '/missing', path.join(dir, 'missing')),
    /HTTP 404/,
  );
  await close(server);
});

test('stdio pipe reaches the cached CLI mcp subcommand', async () => {
  const dir = tmpdir();
  const archive = await makeScriptArchive(dir, 'tar.gz');
  const server = await listen((req, res) => {
    res.writeHead(200);
    fs.createReadStream(archive).pipe(res);
  });
  const port = server.address().port;
  const target = launcher.platformTarget(process.platform, process.arch);
  const home = path.join(dir, 'bundle');
  fs.mkdirSync(home);
  fs.copyFileSync(path.join(__dirname, 'index.js'), path.join(home, 'index.js'));
  const manifest = {
    _meta: {
      'app.schemamarkup': {
        cliVersion: '9.9.9',
        artifacts: {
          [target]: {
            url: 'http://127.0.0.1:' + port + '/cli.tar.gz',
            sha256: sha256(archive),
            path: 'pkg/schemamarkup',
          },
        },
      },
    },
  };
  fs.writeFileSync(path.join(home, 'manifest.json'), JSON.stringify(manifest));
  const cache = path.join(dir, 'cache');

  const first = await runBundle(home, cache, 'ping\n', true);
  assert.strictEqual(first.code, 0);
  assert.strictEqual(first.stdout, 'ping\n');
  assert.match(first.stderr, /downloading/);

  await close(server);
  const second = await runBundle(home, cache, 'again\n');
  assert.strictEqual(second.code, 0);
  assert.strictEqual(second.stdout, 'again\n');
  assert.doesNotMatch(second.stderr, /downloading/);
});

function runBundle(home, cache, stdin, utilityProcess) {
  const entry = path.join(home, 'index.js');
  const args = utilityProcess
    ? ['-e', 'process.type = "utility"; require(' + JSON.stringify(entry) + ')']
    : [entry];
  const child = spawn(process.execPath, args, {
    env: Object.assign({}, process.env, {
      SCHEMAMARKUP_MCP_CACHE: cache,
      SCHEMAMARKUP_API_TOKEN: '${user_config.api_token}',
    }),
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  let stdout = '';
  let stderr = '';
  child.stdout.on('data', (chunk) => { stdout += chunk; });
  child.stderr.on('data', (chunk) => { stderr += chunk; });
  child.stdin.end(stdin);
  return onceExit(child).then((code) => ({ code: code, stdout: stdout, stderr: stderr }));
}

function makeScriptArchive(dir, ext) {
  const nested = path.join(dir, 'pkg');
  fs.mkdirSync(nested, { recursive: true });
  const script = [
    '#!/bin/sh',
    'if [ "$1" != "mcp" ]; then',
    '  echo "bad:$1" >&2',
    '  exit 4',
    'fi',
    'cat',
    '',
  ].join('\n');
  fs.writeFileSync(path.join(nested, 'schemamarkup'), script, { mode: 0o755 });
  const archive = path.join(dir, 'cli.' + ext);
  if (ext === 'tar.gz') {
    execFileSync('tar', ['-czf', archive, '-C', dir, 'pkg/schemamarkup']);
  } else {
    execFileSync('zip', ['-r', '-X', archive, 'pkg/schemamarkup'], { cwd: dir });
  }
  return archive;
}

function tarEntry(spec) {
  const data = spec.data;
  const header = Buffer.alloc(512);
  header.write(spec.name, 0, Math.min(spec.name.length, 100), 'utf8');
  header.write('0000644\0', 100);
  header.write('0000000\0', 108);
  header.write('0000000\0', 116);
  header.write(data.length.toString(8).padStart(11, '0') + '\0', 124);
  header.write('00000000000\0', 136);
  header[156] = spec.type === undefined ? 48 : spec.type;
  header.write('ustar\0', 257);
  header.write('00', 263);
  if (spec.prefix) header.write(spec.prefix, 345, 155, 'utf8');
  const blocks = Math.ceil(data.length / 512);
  const body = Buffer.alloc(blocks * 512);
  data.copy(body);
  return Buffer.concat([header, body]);
}

function tarGz(entries) {
  return zlib.gzipSync(Buffer.concat(entries.concat([Buffer.alloc(1024)])));
}

(async () => {
  let failed = 0;
  for (const entry of tests) {
    try {
      await entry.fn();
      console.log('ok ' + entry.name);
    } catch (err) {
      failed += 1;
      console.error('FAIL ' + entry.name);
      console.error(err);
    }
  }
  if (failed > 0) process.exit(1);
})();
