import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const PORT = 9333;
const FPS = 30;
const W = 1920;
const H = 1080;

const args = process.argv.slice(2);
const stillsArg = args.includes('--stills') ? args[args.indexOf('--stills') + 1] : null;
const keep = args.includes('--keep');

const framesDir = path.join(ROOT, 'frames');
const previewDir = path.join(ROOT, 'preview');
const profileDir = path.join(ROOT, '.chrome-profile');
const outFile = path.join(ROOT, 'demo.mp4');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitForTarget(timeoutMs) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const res = await fetch(`http://127.0.0.1:${PORT}/json/list`);
      const list = await res.json();
      const page = list.find((t) => t.type === 'page' && t.webSocketDebuggerUrl);
      if (page) return page;
    } catch (_) {}
    await sleep(200);
  }
  throw new Error('Chrome debug target not found');
}

class CDP {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.id = 0;
    this.pending = new Map();
  }
  async open() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener('open', resolve);
      this.ws.addEventListener('error', reject);
    });
    this.ws.addEventListener('message', (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      }
    });
  }
  send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++this.id;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  close() {
    try { this.ws.close(); } catch (_) {}
  }
}

async function main() {
  if (!fs.existsSync(CHROME)) throw new Error('Chrome not found: ' + CHROME);

  fs.rmSync(profileDir, { recursive: true, force: true });
  fs.mkdirSync(profileDir, { recursive: true });
  if (stillsArg) fs.mkdirSync(previewDir, { recursive: true });
  else {
    fs.rmSync(framesDir, { recursive: true, force: true });
    fs.mkdirSync(framesDir, { recursive: true });
  }

  const url = 'file://' + path.join(ROOT, 'index.html');
  const chrome = spawn(CHROME, [
    '--headless=new',
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${profileDir}`,
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-extensions',
    '--disable-background-networking',
    '--disable-sync',
    '--hide-scrollbars',
    '--mute-audio',
    '--force-device-scale-factor=1',
    `--window-size=${W},${H}`,
    url
  ], { stdio: 'ignore' });

  let cdp;
  try {
    const target = await waitForTarget(30000);
    cdp = new CDP(target.webSocketDebuggerUrl);
    await cdp.open();

    await cdp.send('Page.enable');
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: W, height: H, deviceScaleFactor: 1, mobile: false
    });

    const readyStart = Date.now();
    while (Date.now() - readyStart < 20000) {
      const r = await cdp.send('Runtime.evaluate', {
        expression: '!!window.__ready && document.fonts.status === "loaded" && !!document.querySelector("#s1-word")',
        returnByValue: true
      });
      if (r.result && r.result.value) break;
      await sleep(120);
    }

    const duration = (await cdp.send('Runtime.evaluate', {
      expression: 'window.__duration', returnByValue: true
    })).result.value;
    console.log('duration:', duration);

    const shot = async (t, file) => {
      await cdp.send('Runtime.evaluate', {
        expression: `(async()=>{window.renderAt(${t});await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));return true})()`,
        awaitPromise: true,
        returnByValue: true
      });
      const res = await cdp.send('Page.captureScreenshot', {
        format: 'jpeg', quality: 95, fromSurface: true, captureBeyondViewport: false
      });
      fs.writeFileSync(file, Buffer.from(res.data, 'base64'));
    };

    if (stillsArg) {
      const times = stillsArg.split(',').map((s) => parseFloat(s.trim())).filter((n) => !isNaN(n));
      for (const t of times) {
        const file = path.join(previewDir, 't_' + t.toFixed(1).replace('.', '_') + '.jpg');
        await shot(t, file);
        console.log('still:', file);
      }
    } else {
      const total = Math.ceil(duration * FPS);
      console.log(`rendering ${total} frames @ ${FPS}fps ...`);
      const start = Date.now();
      for (let i = 0; i < total; i++) {
        const t = i / FPS;
        const file = path.join(framesDir, 'frame_' + String(i).padStart(5, '0') + '.jpg');
        await shot(t, file);
        if (i % 60 === 0 || i === total - 1) {
          const elapsed = (Date.now() - start) / 1000;
          const eta = elapsed / (i + 1) * (total - i - 1);
          console.log(`frame ${i + 1}/${total}  elapsed ${elapsed.toFixed(0)}s  eta ${eta.toFixed(0)}s`);
        }
      }
      console.log('encoding mp4 ...');
      const ff = spawnSync('ffmpeg', [
        '-y',
        '-framerate', String(FPS),
        '-i', path.join(framesDir, 'frame_%05d.jpg'),
        '-c:v', 'libx264',
        '-preset', 'slow',
        '-crf', '18',
        '-vf', 'scale=in_range=full:out_range=limited,format=yuv420p',
        '-color_range', 'tv',
        '-pix_fmt', 'yuv420p',
        '-movflags', '+faststart',
        outFile
      ], { stdio: 'inherit' });
      if (ff.status !== 0) throw new Error('ffmpeg failed: ' + ff.status);
      console.log('done:', outFile);
      if (!keep) fs.rmSync(framesDir, { recursive: true, force: true });
    }
  } finally {
    if (cdp) cdp.close();
    chrome.kill('SIGKILL');
    await sleep(300);
    if (!keep) fs.rmSync(profileDir, { recursive: true, force: true });
  }
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
