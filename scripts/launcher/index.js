#!/usr/bin/env node
'use strict';

// Platform-agnostic MCPB entry point.
//
// Reads the sibling manifest.json, selects the CLI archive for this process's
// platform and architecture, downloads it into a local cache when the
// verified bytes are not already there, and runs that CLI's `mcp` subcommand,
// relaying stdin/stdout while keeping diagnostics on stderr.
//
// Uses only Node.js built-ins. Diagnostic output goes to stderr; stdout is
// reserved for the MCP protocol.

const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const https = require('https');
const os = require('os');
const path = require('path');
const { spawn } = require('child_process');
const zlib = require('zlib');

const META_KEY = 'app.schemamarkup';
const MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024;
const DOWNLOAD_TIMEOUT_MS = 120000;
const MAX_REDIRECTS = 5;

const ARCH_MAP = {
  x64: 'amd64',
  arm64: 'arm64',
};

const PLATFORM_MAP = {
  darwin: 'darwin',
  linux: 'linux',
  win32: 'windows',
};

function platformTarget(platform, arch) {
  const osName = PLATFORM_MAP[platform];
  const archName = ARCH_MAP[arch];
  if (!osName || !archName) {
    throw new Error('unsupported platform ' + platform + '/' + arch);
  }
  return osName + '-' + archName;
}

function resolveCacheRoot(env, platform, homedir) {
  if (env.SCHEMAMARKUP_MCP_CACHE) return env.SCHEMAMARKUP_MCP_CACHE;
  if (platform === 'win32') {
    const base = env.LOCALAPPDATA || path.join(homedir, 'AppData', 'Local');
    return path.join(base, 'schemamarkup-mcpb', 'cache');
  }
  if (platform === 'darwin') {
    return path.join(homedir, 'Library', 'Caches', 'schemamarkup-mcpb');
  }
  const base = env.XDG_CACHE_HOME || path.join(homedir, '.cache');
  return path.join(base, 'schemamarkup-mcpb');
}

function readManifest(manifestPath) {
  let parsed;
  try {
    parsed = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
  } catch (err) {
    throw new Error('cannot read manifest.json: ' + err.message);
  }
  const meta = parsed && parsed._meta && parsed._meta[META_KEY];
  if (!meta || !meta.artifacts || typeof meta.artifacts !== 'object') {
    throw new Error('manifest.json is missing ' + META_KEY + ' CLI artifacts');
  }
  return meta;
}

function normalizeSha256(hex) {
  const clean = String(hex).trim().toLowerCase();
  if (!/^[a-f0-9]{64}$/.test(clean)) throw new Error('invalid artifact sha256');
  return clean;
}

function selectArtifact(meta, platform, arch) {
  const target = platformTarget(platform, arch);
  const artifact = meta.artifacts[target];
  if (!artifact) {
    throw new Error('no CLI artifact for ' + platform + '/' + arch + ' (' + target + ')');
  }
  for (const key of ['url', 'sha256', 'path']) {
    if (typeof artifact[key] !== 'string' || artifact[key].length === 0) {
      throw new Error('CLI artifact ' + target + ' is missing ' + key);
    }
  }
  const sha256 = normalizeSha256(artifact.sha256);
  const entryPath = artifact.path.replace(/\\/g, '/');
  if (entryPath.startsWith('/') || entryPath.split('/').includes('..')) {
    throw new Error('CLI artifact ' + target + ' has an invalid path');
  }
  const binName = path.posix.basename(entryPath);
  if (!/^[A-Za-z0-9._-]+$/.test(binName)) {
    throw new Error('CLI artifact ' + target + ' has an invalid binary name');
  }
  return {
    target: target,
    artifact: { url: artifact.url, sha256: sha256, path: entryPath },
  };
}

function assertUrlAllowed(raw) {
  let parsed;
  try {
    parsed = new URL(raw);
  } catch (err) {
    throw new Error('invalid artifact URL');
  }
  if (parsed.protocol === 'https:') return parsed;
  const loopback = parsed.hostname === '127.0.0.1'
    || parsed.hostname === 'localhost'
    || parsed.hostname === '::1';
  if (parsed.protocol === 'http:' && loopback) return parsed;
  throw new Error('refusing non-https artifact URL');
}

function sha256File(filePath) {
  const hash = crypto.createHash('sha256');
  hash.update(fs.readFileSync(filePath));
  return hash.digest('hex');
}

function sha256Equal(actual, expected) {
  const left = Buffer.from(String(actual).trim().toLowerCase(), 'hex');
  const right = Buffer.from(String(expected).trim().toLowerCase(), 'hex');
  if (left.length !== 32 || right.length !== 32) return false;
  return crypto.timingSafeEqual(left, right);
}

function downloadToFile(rawUrl, dest, options) {
  const opts = options || {};
  const remaining = opts.redirectsLeft === undefined ? MAX_REDIRECTS : opts.redirectsLeft;
  const limit = opts.maxBytes || MAX_DOWNLOAD_BYTES;
  const parsed = assertUrlAllowed(rawUrl);
  const lib = parsed.protocol === 'https:' ? https : http;
  return new Promise((resolve, reject) => {
    const req = lib.get(parsed, {
      headers: { 'user-agent': 'schemamarkup-mcpb' },
    }, (res) => {
      const status = res.statusCode || 0;
      if (status >= 300 && status < 400 && res.headers.location) {
        res.resume();
        if (remaining <= 0) {
          reject(new Error('too many redirects downloading ' + rawUrl));
          return;
        }
        let next;
        try {
          next = new URL(res.headers.location, parsed).href;
        } catch (err) {
          reject(new Error('invalid redirect downloading ' + rawUrl));
          return;
        }
        const nextOpts = {
          redirectsLeft: remaining - 1,
          maxBytes: limit,
        };
        resolve(downloadToFile(next, dest, nextOpts));
        return;
      }
      if (status !== 200) {
        res.resume();
        reject(new Error('HTTP ' + status + ' downloading ' + rawUrl));
        return;
      }
      const declared = Number(res.headers['content-length'] || 0);
      if (declared > limit) {
        res.resume();
        reject(new Error('artifact exceeds ' + limit + ' bytes'));
        return;
      }
      const out = fs.createWriteStream(dest);
      let received = 0;
      let failed = false;
      const fail = (err) => {
        if (failed) return;
        failed = true;
        res.destroy();
        out.destroy();
        fs.rmSync(dest, { force: true });
        reject(err);
      };
      res.on('data', (chunk) => {
        received += chunk.length;
        if (received > limit) {
          fail(new Error('artifact exceeds ' + limit + ' bytes'));
        }
      });
      res.on('error', fail);
      out.on('error', fail);
      out.on('finish', () => {
        if (!failed) resolve();
      });
      res.pipe(out);
    });
    req.setTimeout(DOWNLOAD_TIMEOUT_MS, () => {
      req.destroy(new Error('timed out downloading ' + rawUrl));
    });
    req.on('error', reject);
  });
}

function findEocd(buf) {
  const min = Math.max(0, buf.length - 22 - 65535);
  for (let i = buf.length - 22; i >= min; i--) {
    if (buf.readUInt32LE(i) !== 0x06054b50) continue;
    const commentLen = buf.readUInt16LE(i + 20);
    if (i + 22 + commentLen === buf.length) return i;
  }
  throw new Error('ZIP end of central directory not found');
}

function extractZipEntry(buf, want, dest) {
  const eocd = findEocd(buf);
  const count = buf.readUInt16LE(eocd + 10);
  let cursor = buf.readUInt32LE(eocd + 16);
  const normalizedWant = want.replace(/\\/g, '/');
  for (let i = 0; i < count; i++) {
    if (cursor + 46 > buf.length || buf.readUInt32LE(cursor) !== 0x02014b50) {
      throw new Error('truncated ZIP central directory');
    }
    const flags = buf.readUInt16LE(cursor + 8);
    const method = buf.readUInt16LE(cursor + 10);
    const compSize = buf.readUInt32LE(cursor + 20);
    const nameLen = buf.readUInt16LE(cursor + 28);
    const extraLen = buf.readUInt16LE(cursor + 30);
    const commentLen = buf.readUInt16LE(cursor + 32);
    const localOff = buf.readUInt32LE(cursor + 42);
    const name = buf.toString('utf8', cursor + 46, cursor + 46 + nameLen).replace(/\\/g, '/');
    cursor += 46 + nameLen + extraLen + commentLen;
    if (name !== normalizedWant) continue;
    if (flags & 0x1) throw new Error('encrypted ZIP entries are not supported');
    if (compSize === 0xffffffff || localOff === 0xffffffff) {
      throw new Error('ZIP64 archives are not supported');
    }
    if (localOff + 30 > buf.length || buf.readUInt32LE(localOff) !== 0x04034b50) {
      throw new Error('truncated ZIP local header');
    }
    const localNameLen = buf.readUInt16LE(localOff + 26);
    const localExtraLen = buf.readUInt16LE(localOff + 28);
    const dataOff = localOff + 30 + localNameLen + localExtraLen;
    const dataEnd = dataOff + compSize;
    if (dataEnd > buf.length) throw new Error('truncated ZIP entry');
    const compressed = buf.subarray(dataOff, dataEnd);
    let data;
    if (method === 0) data = Buffer.from(compressed);
    else if (method === 8) data = zlib.inflateRawSync(compressed);
    else throw new Error('unsupported ZIP compression method ' + method);
    writeFileAtomic(dest, data);
    return;
  }
  throw new Error('archive entry not found: ' + want);
}

function readTarString(header, start, length) {
  const end = start + length;
  let stop = start;
  while (stop < end && header[stop] !== 0) stop++;
  return header.toString('utf8', start, stop);
}

function parseTarSize(header) {
  if (header[124] & 0x80) {
    throw new Error('binary tar sizes are not supported');
  }
  const text = readTarString(header, 124, 12).trim();
  if (text.length === 0) return 0;
  const size = parseInt(text, 8);
  if (!Number.isFinite(size) || size < 0) throw new Error('invalid tar entry size');
  return size;
}

function extractTarEntry(buf, want, dest) {
  let offset = 0;
  let longName = null;
  while (offset + 512 <= buf.length) {
    const header = buf.subarray(offset, offset + 512);
    offset += 512;
    if (header.every((byte) => byte === 0)) break;
    const size = parseTarSize(header);
    const type = header[156];
    const nameField = readTarString(header, 0, 100);
    const prefix = readTarString(header, 345, 155);
    let name = prefix ? prefix + '/' + nameField : nameField;
    if (longName) {
      name = longName;
      longName = null;
    }
    const dataEnd = offset + size;
    if (dataEnd > buf.length) throw new Error('truncated tar entry');
    const data = buf.subarray(offset, dataEnd);
    offset += Math.ceil(size / 512) * 512;
    // GNU long-name header. The following entry uses this path.
    if (type === 76) {
      longName = data.toString('utf8').replace(/\0+$/, '');
      continue;
    }
    if (name !== want) continue;
    // Regular file ('0') or the legacy blank typeflag.
    if (type !== 0 && type !== 48) {
      throw new Error('archive entry is not a regular file: ' + want);
    }
    writeFileAtomic(dest, data);
    return;
  }
  throw new Error('archive entry not found: ' + want);
}

function writeFileAtomic(dest, data) {
  const dir = path.dirname(dest);
  fs.mkdirSync(dir, { recursive: true });
  const tmp = path.join(dir, '.' + path.basename(dest) + '.' + process.pid + '.tmp');
  let published = false;
  try {
    const fd = fs.openSync(tmp, 'w', 0o755);
    try {
      fs.writeSync(fd, data);
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    try {
      fs.renameSync(tmp, dest);
    } catch (err) {
      if (!fs.existsSync(dest)) throw err;
    }
    published = true;
  } finally {
    if (!published) fs.rmSync(tmp, { force: true });
  }
  try {
    fs.chmodSync(dest, 0o755);
  } catch (err) {
    // Windows has no executable bit.
  }
}

function extractEntry(archivePath, entryPath, dest) {
  const buf = fs.readFileSync(archivePath);
  if (buf.length >= 4 && buf.readUInt32LE(0) === 0x04034b50) {
    extractZipEntry(buf, entryPath, dest);
    return;
  }
  if (buf.length >= 2 && buf[0] === 0x1f && buf[1] === 0x8b) {
    extractTarEntry(zlib.gunzipSync(buf), entryPath, dest);
    return;
  }
  throw new Error('unsupported archive format');
}

function cachedBinary(artifact, root) {
  const binName = path.posix.basename(artifact.path);
  const bin = path.join(root, normalizeSha256(artifact.sha256), binName);
  if (!fs.existsSync(bin)) return null;
  const stat = fs.statSync(bin);
  if (!stat.isFile() || stat.size === 0) return null;
  return bin;
}

async function materialize(artifact, root) {
  const hit = cachedBinary(artifact, root);
  if (hit) return hit;
  const binName = path.posix.basename(artifact.path);
  const dir = path.join(root, normalizeSha256(artifact.sha256));
  fs.mkdirSync(dir, { recursive: true });
  const bin = path.join(dir, binName);
  const tmpArchive = path.join(
    os.tmpdir(),
    'schemamarkup-' + process.pid + '-' + Date.now() + '.archive',
  );
  console.error('schemamarkup-mcpb: downloading ' + artifact.url);
  try {
    await downloadToFile(artifact.url, tmpArchive);
    const got = sha256File(tmpArchive);
    if (!sha256Equal(got, artifact.sha256)) {
      throw new Error(
        'SHA256 mismatch for ' + artifact.url + ' (got ' + got + ')',
      );
    }
    extractEntry(tmpArchive, artifact.path, bin);
    try {
      fs.chmodSync(bin, 0o755);
    } catch (err) {
      // Windows has no executable bit.
    }
    return bin;
  } finally {
    fs.rmSync(tmpArchive, { force: true });
  }
}

function launch(bin) {
  return new Promise((resolve, reject) => {
    let child;
    try {
      child = spawn(bin, ['mcp'], {
        stdio: ['pipe', 'pipe', 'inherit'],
        env: process.env,
        windowsHide: true,
      });
    } catch (err) {
      reject(err);
      return;
    }
    child.on('error', reject);
    process.stdin.pipe(child.stdin);
    child.stdout.pipe(process.stdout);
    child.stdin.on('error', (err) => {
      if (err.code !== 'EPIPE') reject(err);
    });
    const forward = (signal) => {
      if (child.exitCode === null && child.signalCode === null) child.kill(signal);
    };
    const signals = ['SIGINT', 'SIGTERM'];
    if (process.platform !== 'win32') signals.push('SIGHUP');
    for (const signal of signals) process.on(signal, () => forward(signal));
    child.on('exit', (code, signal) => {
      if (signal) {
        const number = os.constants.signals[signal] || 1;
        resolve(128 + number);
        return;
      }
      resolve(code === null ? 1 : code);
    });
  });
}

function dropUnexpandedPlaceholders(env) {
  for (const key of Object.keys(env)) {
    if (/^SCHEMAMARKUP_/.test(key) && /^\$\{[^}]*\}$/.test(env[key])) {
      console.error('schemamarkup-mcpb: ignoring unexpanded placeholder in ' + key);
      delete env[key];
    }
  }
}

async function main() {
  dropUnexpandedPlaceholders(process.env);
  const manifestPath = path.join(__dirname, 'manifest.json');
  const meta = readManifest(manifestPath);
  const selected = selectArtifact(meta, process.platform, process.arch);
  const root = resolveCacheRoot(process.env, process.platform, os.homedir());
  const bin = await materialize(selected.artifact, root);
  const code = await launch(bin);
  process.exit(code);
}

if (require.main === module || process.type === 'utility') {
  main().catch((err) => {
    console.error('schemamarkup-mcpb: ' + (err && err.message ? err.message : err));
    process.exit(1);
  });
}

module.exports = {
  META_KEY,
  platformTarget,
  resolveCacheRoot,
  readManifest,
  selectArtifact,
  assertUrlAllowed,
  sha256File,
  sha256Equal,
  downloadToFile,
  extractEntry,
  cachedBinary,
  materialize,
  launch,
  dropUnexpandedPlaceholders,
};
