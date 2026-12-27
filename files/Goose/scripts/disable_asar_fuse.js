// disable_asar_fuse.js
// Turns off Electron fuse #4 (EnableEmbeddedAsarIntegrityValidation) in Goose.exe,
// so Goose 1.64.0 accepts the patched app.asar. Creates Goose.exe.bak-before-livevoice first.
// Usage:  node scripts\disable_asar_fuse.js
//         node scripts\disable_asar_fuse.js --restore     (put the original Goose.exe back)
// Optional: set GOOSE_DIR if Goose is installed somewhere other than
//           %LOCALAPPDATA%\Programs\Goose
const fs = require('fs');
const path = require('path');

const GOOSE_DIR = process.env.GOOSE_DIR || path.join(process.env.LOCALAPPDATA || path.join(require('os').homedir(), 'AppData', 'Local'), 'Programs', 'Goose');
const EXE_PATH = path.join(GOOSE_DIR, 'Goose.exe');
const EXE_BAK = EXE_PATH + '.bak-before-livevoice';
const restore = process.argv.includes('--restore');

if (!fs.existsSync(EXE_PATH)) {
  console.error('Goose.exe not found:', EXE_PATH);
  process.exit(1);
}

if (restore) {
  if (!fs.existsSync(EXE_BAK)) {
    console.error('Backup not found:', EXE_BAK);
    process.exit(1);
  }
  fs.copyFileSync(EXE_BAK, EXE_PATH);
  console.log('Restored original Goose.exe from', EXE_BAK);
  process.exit(0);
}

if (!fs.existsSync(EXE_BAK)) {
  fs.copyFileSync(EXE_PATH, EXE_BAK);
  console.log('Backed up Goose.exe ->', EXE_BAK);
} else {
  console.log('Backup already exists:', EXE_BAK);
}

const exeBuf = fs.readFileSync(EXE_PATH);
const sentinel = Buffer.from('dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX');
const fIdx = exeBuf.indexOf(sentinel);
if (fIdx === -1) {
  console.error('Electron fuse sentinel not found. Is this Goose Desktop 1.64.0?');
  process.exit(1);
}
const fuseVersion = exeBuf[fIdx + sentinel.length];
const fuseCount = exeBuf[fIdx + sentinel.length + 1];
const fuseOffset = fIdx + sentinel.length + 2 + 4; // fuse #4 = EnableEmbeddedAsarIntegrityValidation
console.log('Fuse wire version:', fuseVersion, 'fuse count:', fuseCount);
const cur = String.fromCharCode(exeBuf[fuseOffset]);
if (cur === '0') {
  console.log('Fuse #4 is already disabled. Nothing to do.');
} else if (cur === '1') {
  exeBuf[fuseOffset] = 0x30; // '0' = DISABLED
  fs.writeFileSync(EXE_PATH, exeBuf);
  console.log('Disabled EnableEmbeddedAsarIntegrityValidation (fuse #4) in', EXE_PATH);
} else {
  console.error('Unexpected fuse #4 value:', JSON.stringify(cur), '- not changed.');
  process.exit(1);
}
