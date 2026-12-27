// Goose Desktop 1.64.0: local Live Voice patch for app.asar.
//
//   node patch_goose_live_voice.js [--in app.asar.orig] [--out app.asar.test]
//       Sandbox build (default). Writes only the --out file; the installed Goose is not touched.
//   node patch_goose_live_voice.js --install
//       Patches the installed Goose, always starting from the original backup.
const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { execFileSync } = require('child_process');

const GOOSE_DIR = process.env.GOOSE_DIR || path.join(process.env.LOCALAPPDATA || path.join(require('os').homedir(), 'AppData', 'Local'), 'Programs', 'Goose');
const ASAR_PATH = path.join(GOOSE_DIR, 'resources', 'app.asar');
const ASAR_BAK = ASAR_PATH + '.bak-before-livevoice';
const EXE_PATH = path.join(GOOSE_DIR, 'Goose.exe');
const EXE_BAK = EXE_PATH + '.bak-before-livevoice';

const MAIN_KEY = '.vite/build/main.cjs';
const ASSETS = '.vite/renderer/main_window/assets/';
const APP_KEY = ASSETS + 'App-Bqk3oXrL.js';
const INDEX_KEY = ASSETS + 'index-DtTF4UGo.js';
// Strips the note added by "Голосовой стиль" from displayed user messages (see STYLE_NOTE).
const STYLE_NOTE_RE = String.raw`/\s*\[\[голосовой режим:[^\]]*\]\]\s*$/`;

// ---------------------------------------------------------------------------
// Renderer runtime. Injected into the app bundle via Function.prototype.toString(),
// so it must be self-contained: no references to anything outside its own body.
// ---------------------------------------------------------------------------
function liveVoiceRuntime() {
  if (window.__gooseLV) return;

  const BRIDGE = 'http://127.0.0.1:18765';
  // Must match the pattern stripped from user messages in the index chunk (see STYLE_NOTE_RE).
  const STYLE_NOTE = '\n\n[[голосовой режим: отвечай кратко и разговорно, без таблиц, списков и лишней разметки]]';
  const PREFS_KEY = 'goose-lv-prefs';
  const POS_KEY = 'goose-lv-pos';
  const FRAME = 2048;
  const BARS = 15;

  const readJson = (key, fallback) => {
    try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
  };
  const writeJson = (key, value) => {
    try {
      if (value === null) localStorage.removeItem(key);
      else localStorage.setItem(key, JSON.stringify(value));
    } catch {}
  };
  const prefs = { mic: 'auto', tts: true, style: true, ...readJson(PREFS_KEY, {}) };
  const setPref = (key, value) => { prefs[key] = value; writeJson(PREFS_KEY, prefs); };

  const state = { phase: 'idle', sessionId: null, muted: false };
  const listeners = new Set();
  const setState = patch => { Object.assign(state, patch); for (const cb of listeners) cb(); renderControls(); };

  let host = {};            // React-side helpers, refreshed by the mpe() hook on every render
  let route = { path: '', sessionId: null };
  let run = null;           // current live conversation
  let status = 'idle';
  let preview = null;       // { voice, abort } while a voice sample is playing
  let voices = null;        // last GET /voices answer
  let voicesError = '';

  const sleep = (ms, signal) => new Promise(resolve => {
    if (signal && signal.aborted) return resolve();
    const done = () => { clearTimeout(timer); signal && signal.removeEventListener('abort', done); resolve(); };
    const timer = setTimeout(done, ms);
    signal && signal.addEventListener('abort', done);
  });
  const post = (path, body, signal) => fetch(BRIDGE + path, {
    method: 'POST',
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
    signal,
  });
  const ensureLlm = async signal => { try { await post('/ensure-llm', undefined, signal); } catch {} };
  const getSession = id => (window.__localLiveVoiceSessions || {})[id];

  // ---- Conversation -------------------------------------------------------

  const encodeWav16k = (chunks, inRate) => {
    let total = 0;
    for (const c of chunks) total += c.length;
    const merged = new Float32Array(total);
    let pos = 0;
    for (const c of chunks) { merged.set(c, pos); pos += c.length; }
    const outLen = Math.max(1, Math.round(total * 16000 / inRate));
    const ratio = inRate / 16000;
    const dv = new DataView(new ArrayBuffer(44 + outLen * 2));
    const ascii = (off, str) => { for (let k = 0; k < str.length; k++) dv.setUint8(off + k, str.charCodeAt(k)); };
    ascii(0, 'RIFF'); dv.setUint32(4, 36 + outLen * 2, true); ascii(8, 'WAVE');
    ascii(12, 'fmt '); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
    dv.setUint32(24, 16000, true); dv.setUint32(28, 32000, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
    ascii(36, 'data'); dv.setUint32(40, outLen * 2, true);
    for (let k = 0; k < outLen; k++) {
      const idx = k * ratio, i0 = Math.min(total - 1, Math.floor(idx)), i1 = Math.min(total - 1, i0 + 1);
      const v = Math.max(-1, Math.min(1, merged[i0] + (merged[i1] - merged[i0]) * (idx - i0)));
      dv.setInt16(44 + k * 2, v < 0 ? v * 32768 : v * 32767, true);
    }
    return dv.buffer;
  };

  const setStatus = next => { status = next; renderControls(); };
  const resetCapture = st => { st.capture = null; st.preRoll = []; st.bargeMs = 0; };

  // Hand an utterance ({wav} or {text}) to the loop, or queue it while Goose is busy.
  const deliver = (st, input) => {
    resetCapture(st);
    if (st.waiter) { const w = st.waiter; st.waiter = null; w(input); }
    else { st.queue.push(input); renderFeed(); }
  };

  const listen = st => {
    if (st.stopped) return Promise.resolve(null);
    if (st.queue.length) { st.seed = null; return Promise.resolve(st.queue.shift()); }
    // After a barge-in the first words are already recorded.
    st.capture = st.seed ? { chunks: st.seed, speechMs: 200, silenceMs: 0 } : null;
    st.seed = null;
    setStatus(st.capture ? 'hearing' : 'listening');
    return new Promise(resolve => { st.waiter = resolve; });
  };

  const onFrame = (st, frame) => {
    if (st.stopped) return;
    if (state.muted || preview) { if (st.capture || st.preRoll.length) { resetCapture(st); st.waiter && setStatus('listening'); } return; }
    const sr = st.ctx.sampleRate, ms = frame.length / sr * 1000;
    if (prefs.mic === 'ptt') { if (st.ptt) st.ptt.push(frame); return; }

    let sum = 0;
    for (let k = 0; k < frame.length; k++) sum += frame[k] * frame[k];
    const rms = Math.sqrt(sum / frame.length);
    const remember = max => { st.preRoll.push(frame); while (st.preRoll.length * ms > max) st.preRoll.shift(); };

    if (st.seed) { st.seed.push(frame); return; }
    if (st.speech) {
      // Barge-in: sustained voice clearly above the residual echo of our own playback.
      remember(700);
      const settling = st.speech.playingSince && performance.now() - st.speech.playingSince < 350;
      const threshold = Math.min(0.08, Math.max(0.03, st.echo * 2.5));
      if (settling || rms < threshold) {
        if (st.speech.playingSince) st.echo = st.echo * 0.85 + Math.min(rms, 0.04) * 0.15;
        st.bargeMs = Math.max(0, st.bargeMs - ms);
        return;
      }
      st.bargeMs += ms;
      if (st.bargeMs >= 200) { st.seed = st.preRoll; st.preRoll = []; st.bargeMs = 0; stopSpeech(); }
      return;
    }
    if (!st.waiter || performance.now() < st.deafUntil) return;

    const cap = st.capture;
    if (!cap) {
      remember(430);
      if (rms >= 0.015) { st.capture = { chunks: st.preRoll, speechMs: ms, silenceMs: 0 }; st.preRoll = []; setStatus('hearing'); }
      return;
    }
    cap.chunks.push(frame);
    if (rms >= 0.012) { cap.speechMs += ms; cap.silenceMs = 0; } else cap.silenceMs += ms;
    const full = cap.chunks.length * ms >= 25000;
    if (cap.silenceMs >= 1350 || full) {
      if (cap.speechMs >= 250) deliver(st, { wav: encodeWav16k(cap.chunks, sr) });
      else { resetCapture(st); setStatus('listening'); } // a click or a cough, not speech
    }
  };

  const waitSession = async (id, signal) => {
    for (let k = 0; k < 40 && !signal.aborted; k++) { if (getSession(id)) return true; await sleep(150, signal); }
    return false;
  };
  // Goose drops messages submitted while a reply is running, so wait for it to finish.
  const waitIdle = async (id, signal) => {
    while (!signal.aborted) { const s = getSession(id); if (!s || s.getState().isIdle) return; await sleep(200, signal); }
  };
  const waitForReply = async (id, prevCount, signal) => {
    const t0 = Date.now();
    let started = false;
    while (!signal.aborted) {
      const s = getSession(id);
      if (!s) return '';
      const gs = s.getState();
      if (!gs.isIdle) started = true;
      else if (started || gs.messages.slice(prevCount).some(m => m.role === 'assistant')) break;
      else if (Date.now() - t0 > 30000) return '';
      await sleep(150, signal);
    }
    await sleep(300, signal);
    const s = getSession(id);
    if (signal.aborted || !s) return '';
    const gs = s.getState();
    return gs.messages.slice(prevCount)
      .filter(m => m && m.role === 'assistant' && m.metadata?.userVisible !== false)
      .map(m => (gs.extractText(m) || '').trim()).filter(Boolean).join(' ').trim();
  };

  const playWav = async (ctx, buf, signal, output, onStart) => {
    if (ctx.state === 'suspended') await ctx.resume();
    const audio = await ctx.decodeAudioData(buf);
    if (signal.aborted) return;
    await new Promise(resolve => {
      const source = ctx.createBufferSource();
      const halt = () => { try { source.stop(); } catch {} finish(); };
      const finish = () => { signal.removeEventListener('abort', halt); source.disconnect(); resolve(); };
      source.buffer = audio;
      source.connect(output);
      source.onended = finish;
      signal.addEventListener('abort', halt);
      source.start();
      onStart && onStart();
    });
  };

  const speak = async (st, text) => {
    const speech = st.speech = { abort: new AbortController(), playingSince: 0 };
    preview && preview.abort.abort();
    resetCapture(st);
    st.echo = 0;
    setStatus('speaking');
    try {
      const resp = await post('/tts', { text }, speech.abort.signal);
      if (!resp.ok) throw new Error('TTS HTTP ' + resp.status);
      await playWav(st.ctx, await resp.arrayBuffer(), speech.abort.signal, st.output,
        () => { speech.playingSince = performance.now(); });
      if (!speech.abort.signal.aborted) st.deafUntil = performance.now() + 150; // let the echo tail die out
    } catch (err) {
      if (!speech.abort.signal.aborted) { console.warn('[LocalLiveVoice] TTS error:', err); toast('Не удалось озвучить ответ', false); }
    } finally {
      if (st.speech === speech) st.speech = null;
      if (!st.seed) resetCapture(st);
    }
  };
  // Returns true if something was playing (or being synthesized).
  const stopSpeech = () => {
    const speech = run && run.speech;
    if (preview) { preview.abort.abort(); return true; }
    if (!speech || speech.abort.signal.aborted) return false;
    speech.abort.abort();
    return true;
  };

  const converse = async st => {
    const signal = st.abort.signal;
    while (!st.stopped) {
      const input = await listen(st);
      if (st.stopped || !input) return;
      let text = input.text;
      if (input.wav) {
        setStatus('stt');
        const resp = await fetch(BRIDGE + '/stt', { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: input.wav, signal });
        if (!resp.ok) { toast('Не удалось распознать речь', false); continue; }
        text = ((await resp.json()).text || '').trim();
      }
      if (!text) continue;
      setStatus('thinking');
      if (!await waitSession(st.sessionId, signal)) { if (st.stopped) return; throw new Error('чат не найден'); }
      await ensureLlm(signal);
      await waitIdle(st.sessionId, signal);
      const session = getSession(st.sessionId);
      if (st.stopped || !session) return;
      const prevCount = session.getState().messages.length;
      session.submit(input.wav && prefs.style ? text + STYLE_NOTE : text);
      const reply = await waitForReply(st.sessionId, prevCount, signal);
      if (st.stopped) return;
      if (reply && prefs.tts) await speak(st, reply);
    }
  };

  const release = st => {
    if (st.stopped) return;
    st.stopped = true;
    st.abort.abort();
    st.speech && st.speech.abort.abort();
    preview && preview.abort.abort();
    st.waiter && st.waiter(null);
    st.waiter = null;
    if (st.proc) st.proc.onaudioprocess = null;
    for (const node of [st.src, st.proc, st.silent, st.input, st.output]) try { node && node.disconnect(); } catch {}
    st.stream && st.stream.getTracks().forEach(t => t.stop());
    st.ctx && st.ctx.close().catch(() => {});
  };

  const start = async sessionId => {
    if (run || !sessionId) return;
    const st = run = {
      sessionId, stopped: false, abort: new AbortController(), queue: [], waiter: null, capture: null, preRoll: [],
      seed: null, ptt: null, speech: null, bargeMs: 0, echo: 0, deafUntil: 0,
    };
    const signal = st.abort.signal;
    status = 'connecting';
    setState({ phase: 'connecting', sessionId, muted: false });
    showPill();
    try {
      const health = await fetch(BRIDGE + '/health', { signal }).catch(() => null);
      if (st.stopped) return;
      if (!health || !health.ok) throw new Error('голосовой мост 127.0.0.1:18765 не отвечает');
      setStatus('llm');
      await ensureLlm(signal);
      if (st.stopped) return;
      const stream = await navigator.mediaDevices
        .getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } })
        .catch(err => { throw new Error('нет доступа к микрофону (' + err.name + ')'); });
      if (st.stopped) { stream.getTracks().forEach(t => t.stop()); return; }
      st.stream = stream;
      const ctx = st.ctx = new AudioContext();
      if (ctx.state === 'suspended') await ctx.resume();
      if (st.stopped) return;
      st.src = ctx.createMediaStreamSource(stream);
      st.input = ctx.createAnalyser();
      st.output = ctx.createAnalyser();
      st.input.fftSize = st.output.fftSize = 512;
      st.proc = ctx.createScriptProcessor(FRAME, 1, 1);
      st.silent = ctx.createGain();
      st.silent.gain.value = 0;
      st.proc.onaudioprocess = ev => onFrame(st, new Float32Array(ev.inputBuffer.getChannelData(0)));
      st.src.connect(st.input);
      st.src.connect(st.proc);
      st.proc.connect(st.silent);
      st.silent.connect(ctx.destination);
      st.output.connect(ctx.destination);
      setState({ phase: 'live' });
      await converse(st);
      if (!st.stopped) stop();
    } catch (err) {
      if (st.stopped) return;
      console.error('[LocalLiveVoice] error:', err);
      release(st);
      run = null;
      hidePill();
      status = 'idle';
      setState({ phase: 'error', muted: false });
      toast('Live Voice остановлен: ' + (err.message || err), false);
    }
  };

  const stop = async () => {
    const st = run;
    run = null;
    if (st) release(st);
    hidePill();
    status = 'idle';
    setState({ phase: 'idle', sessionId: null, muted: false });
  };

  const toggleMute = () => {
    if (!run) return;
    run.ptt = null;
    resetCapture(run);
    if (run.waiter) status = 'listening';
    setState({ muted: !state.muted });
  };

  const pttDown = () => {
    const st = run;
    if (!st || !st.ctx || st.ptt) return;
    if (state.muted) { toast('Микрофон выключен — включите его кнопкой на панели', false); return; }
    stopSpeech();
    st.ptt = [];
    renderControls();
  };
  const pttUp = async () => {
    const st = run, chunks = st && st.ptt;
    if (!chunks || chunks.closing) return;
    chunks.closing = true;
    await sleep(120); // the last audio block arrives slightly after the key is released
    if (st.ptt !== chunks) return;
    st.ptt = null;
    renderControls();
    if (!st.stopped && chunks.length * FRAME / st.ctx.sampleRate >= 0.3) deliver(st, { wav: encodeWav16k(chunks, st.ctx.sampleRate) });
  };

  const sendText = text => {
    if (!run) return;
    stopSpeech();
    deliver(run, { text });
  };

  const toggleLive = async () => {
    if (run) return stop();
    if (route.sessionId) return start(route.sessionId);
    if (toggleLive.busy) return;
    toggleLive.busy = true;
    try {
      const id = await openChat({});
      if (id) await start(id);
    } finally { toggleLive.busy = false; }
  };
  const openChat = async options => {
    let id = null;
    try {
      id = await host.createChat(options);
      for (let k = 0; k < 50 && route.sessionId !== id; k++) await sleep(100);
    } catch (err) {
      console.error('[LocalLiveVoice] createChat:', err);
      toast('Не удалось создать чат', false);
    }
    return id && route.sessionId === id ? id : null;
  };

  // ---- Voices -------------------------------------------------------------

  const loadVoices = async () => {
    try {
      const resp = await fetch(BRIDGE + '/voices');
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      voices = await resp.json();
      voicesError = '';
    } catch {
      voicesError = 'Список голосов недоступен. Перезапустите голосовой мост новой версии.';
    }
    renderSettings();
  };
  const selectVoice = async patch => {
    try {
      const resp = await post('/voices/select', patch);
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      voices = await resp.json();
    } catch { toast('Не удалось сохранить настройки голоса', false); }
    renderSettings();
  };
  const previewVoice = async voice => {
    const again = preview && preview.voice === voice;
    stopSpeech();
    if (again) return;
    const mine = preview = { voice, abort: new AbortController() };
    renderSettings();
    let ctx = null;
    try {
      const resp = await post('/tts', { text: 'Привет, это тест голоса', voice, speed: speedValue() }, mine.abort.signal);
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const buf = await resp.arrayBuffer();
      ctx = new AudioContext();
      await playWav(ctx, buf, mine.abort.signal, ctx.destination);
    } catch { if (!mine.abort.signal.aborted) toast('Не удалось воспроизвести голос', false); }
    ctx && ctx.close().catch(() => {});
    if (preview === mine) preview = null;
    if (run) run.deafUntil = performance.now() + 200;
    renderSettings();
  };

  // ---- DOM helpers --------------------------------------------------------

  const el = (tag, props, ...children) => {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (k === 'html') node.innerHTML = v; // static icons only
      else if (k in node) node[k] = v;
      else node.setAttribute(k, v);
    }
    node.append(...children.filter(c => c !== null && c !== undefined));
    return node;
  };
  const stroke = body => '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + body + '</svg>';
  const bot = size => '<svg width="' + size + '" height="' + size + '" viewBox="0 0 40 40" aria-hidden="true"><g transform="rotate(-9 20 20)"><rect x="4" y="5" width="32" height="30" rx="12" fill="#2585ff"/><rect x="13" y="14" width="4.2" height="11" rx="2.1" fill="#10151f"/><rect x="22.8" y="14" width="4.2" height="11" rx="2.1" fill="#10151f"/></g></svg>';
  const ICON = {
    gear: stroke('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-2.88 1.2V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-2.9-1.2l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.7 1.7 0 0 0 3.1 14H3a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.2-2.9l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.7 1.7 0 0 0 10 3.1V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 2.9 1.2l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0 1.2 2.88H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.51 1z"/>'),
    chat: stroke('<path d="M21 11.5a8.4 8.4 0 0 1-12.3 7.4L3 21l2.1-5.7A8.4 8.4 0 1 1 21 11.5z"/><path d="M8.5 11.5h.01M12.5 11.5h.01M16.5 11.5h.01"/>'),
    mic: stroke('<rect x="9" y="2.5" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3.5"/>'),
    micOff: stroke('<path d="M3 3l18 18M9 9v2.5a3 3 0 0 0 5 2.2M15 10V5.5a3 3 0 0 0-5.7-1.3M5 11a7 7 0 0 0 11.5 5.4M19 11a7 7 0 0 1-.6 2.8M12 18v3.5"/>'),
    phone: '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 9c-3.4 0-6.6.8-9.2 2.3-.9.5-1.3 1.5-1.1 2.5l.4 1.8c.2.9 1.1 1.5 2 1.3l2.8-.6c.8-.2 1.3-.8 1.4-1.6l.1-1.6c1.1-.3 2.3-.5 3.6-.5s2.5.2 3.6.5l.1 1.6c.1.8.6 1.4 1.4 1.6l2.8.6c.9.2 1.8-.4 2-1.3l.4-1.8c.2-1-.2-2-1.1-2.5C18.6 9.8 15.4 9 12 9z"/></svg>',
    play: '<svg width="10" height="10" viewBox="0 0 10 10" fill="currentColor" aria-hidden="true"><path d="M2 .8v8.4L9 5z"/></svg>',
    stop: '<svg width="10" height="10" viewBox="0 0 10 10" fill="currentColor" aria-hidden="true"><rect x="1.5" y="1.5" width="7" height="7" rx="1"/></svg>',
  };
  const CSS = `
.glv,.glv *{box-sizing:border-box}
.glv{position:fixed;-webkit-app-region:no-drag;font:12px/1.4 system-ui,"Segoe UI",sans-serif;color:#f4f4f5}
.glv button{font:inherit;color:inherit;border:0;background:none;padding:0;margin:0;cursor:pointer}
.glv button:disabled{opacity:.55;cursor:default}
.glv :focus-visible{outline:2px solid #6cacff;outline-offset:2px}
.glv[hidden],.glv [hidden]{display:none!important}
#goose-lv-topbar{top:10px;right:118px;z-index:99998;display:flex;align-items:center;gap:6px}
#goose-lv-topbar>*{height:26px;display:inline-flex;align-items:center;gap:6px;padding:0 10px;border-radius:9999px;background:rgba(24,24,28,.92);border:1px solid rgba(255,255,255,.16);color:#e4e4e7;white-space:nowrap}
#goose-lv-topbar>button:hover:not(:disabled){background:#2e2e32}
#goose-lv-topbar .on{border-color:#2585ff}
#goose-lv-dot{width:8px;height:8px;border-radius:50%;background:#71717a;flex:none}
@media(max-width:1099px){#goose-lv-topbar .lbl{display:none}#goose-lv-topbar>*{padding:0 8px}}
#goose-local-live-voice-pill{top:14px;left:50%;transform:translateX(-50%);z-index:99999;display:flex;align-items:center;gap:12px;height:56px;padding:0 9px;border-radius:9999px;background:#1c1c1e;border:1px solid rgba(255,255,255,.08);box-shadow:0 12px 32px rgba(0,0,0,.45);cursor:grab;user-select:none;touch-action:none}
#goose-local-live-voice-pill.drag{cursor:grabbing}
#goose-local-live-voice-pill>svg{flex:none}
.glv-mid{width:92px;display:flex;flex-direction:column;align-items:center;gap:3px}
.glv-wave{height:26px;display:flex;align-items:center;gap:3px}
.glv-wave i{width:3px;height:26px;border-radius:2px;background:#5a5a62;transform:scaleY(.12)}
.glv-wave.act i{background:#7db7ff}
.glv-cap{font-size:10px;line-height:12px;color:#a1a1aa;white-space:nowrap}
.glv-btns{display:flex;gap:8px}
.glv-btns button{width:40px;height:40px;border-radius:50%;background:#2e2e32;display:grid;place-items:center}
.glv-btns button:hover{background:#3b3b40}
.glv-btns button.on{background:#45454c}
.glv-btns button.off{color:#ff8a80}
.glv-btns button.rec{background:#2585ff;color:#0b1220}
.glv-btns button.end{background:#d93025;color:#fff}
.glv-btns button.end:hover{background:#e5493f}
.glv-panel{z-index:99999;width:340px;max-width:calc(100vw - 16px);background:#202022;border:1px solid rgba(255,255,255,.08);border-radius:18px;box-shadow:0 12px 32px rgba(0,0,0,.45);overflow:hidden;display:flex;flex-direction:column}
#goose-lv-settings{padding:14px;gap:14px;overflow-y:auto;scrollbar-width:thin;scrollbar-color:#4a4a50 transparent}
.glv-h{font-size:11px;color:#a1a1aa;margin-bottom:6px;display:flex;justify-content:space-between}
.glv-voice{display:flex;align-items:center;gap:4px;border-radius:10px}
.glv-voice:hover,.glv-voice.on{background:#2e2e32}
.glv-voice>button:first-child{flex:1;min-width:0;display:flex;align-items:center;gap:8px;padding:7px 8px;text-align:left}
.glv-voice b{font-weight:400;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.glv-check{width:12px;flex:none;color:#6cacff}
.glv-badge{margin-left:auto;flex:none;font-size:10px;padding:1px 6px;border-radius:6px;background:#1c3a5e;color:#a9d0ff}
.glv-badge.sapi{background:#3a3a40;color:#d4d4d8}
.glv-play{width:26px;height:26px;margin-right:4px!important;border-radius:50%;display:grid;place-items:center;background:#3b3b40!important}
.glv input[type=range]{width:100%;margin:0;accent-color:#2585ff}
.glv-seg{display:grid;grid-template-columns:1fr 1fr;gap:3px;padding:3px;border-radius:11px;background:#161618}
.glv-seg button{padding:6px 4px;border-radius:8px;color:#b4b4bb}
.glv-seg button.on{background:#3b3b40;color:#fff}
.glv-sw{display:flex;align-items:center;gap:12px;width:100%;text-align:left}
.glv-sw span{flex:1}
.glv-sw small{display:block;color:#a1a1aa;font-size:11px}
.glv-sw i{width:34px;height:20px;border-radius:10px;background:#4a4a50;flex:none;padding:2px;transition:background .15s}
.glv-sw i::after{content:"";display:block;width:16px;height:16px;border-radius:50%;background:#fff;transition:transform .15s}
.glv-sw[aria-checked=true] i{background:#2585ff}
.glv-sw[aria-checked=true] i::after{transform:translateX(14px)}
.glv-hint{color:#a1a1aa;font-size:11px;overflow-wrap:anywhere}
.glv-link{color:#8fc0ff!important;text-align:left}
.glv-feed{flex:1;min-height:90px;overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:8px;scrollbar-width:thin;scrollbar-color:#4a4a50 transparent}
.glv-msg{max-width:88%;padding:7px 11px;border-radius:13px;background:#2e2e32;font-size:13px;white-space:pre-wrap;overflow-wrap:anywhere;align-self:flex-start;user-select:text}
.glv-msg.user{align-self:flex-end;background:#1d4f8f}
.glv-msg.wait{opacity:.6}
.glv-form{display:flex;gap:8px;padding:10px;border-top:1px solid rgba(255,255,255,.08)}
.glv-form textarea{flex:1;min-width:0;height:34px;resize:none;border-radius:11px;border:1px solid rgba(255,255,255,.12);background:#161618;color:#f4f4f5;font:13px/18px system-ui,"Segoe UI",sans-serif;padding:7px 10px}
.glv-form button,.glv-card .go{background:#2585ff;color:#07111f;border-radius:11px;padding:0 12px;font-weight:600}
#goose-unload-llm-toast{top:44px;right:118px;z-index:100000;max-width:300px;padding:7px 12px;border-radius:10px;background:#202022;border:1px solid rgba(255,255,255,.14);box-shadow:0 6px 18px rgba(0,0,0,.3)}
#goose-lv-context{padding:12px;width:320px;overflow-y:auto}
#goose-lv-context.busy button,#goose-lv-context.busy input{pointer-events:none;opacity:.55}
.glv-ctx{display:flex;align-items:center;gap:8px;padding:7px 8px!important;border-radius:9px;text-align:left}
.glv-ctx:hover,.glv-ctx.on{background:#2e2e32!important}
.glv-ctx b{width:44px;font-weight:600}
.glv-ctx span:nth-child(3){color:#c4c4ca;font-variant-numeric:tabular-nums}
.glv-ctx small{margin-left:auto;font-size:11px;color:#a1a1aa}
#goose-lv-context .glv-form{padding:10px 0;border:0}
#goose-lv-context input{flex:1;min-width:0;height:34px;border-radius:11px;border:1px solid rgba(255,255,255,.12);background:#161618;color:#f4f4f5;font:13px system-ui,"Segoe UI",sans-serif;padding:0 10px}
#goose-lv-router-shade{inset:0;z-index:99998;background:rgba(0,0,0,.4)}
#goose-lv-router{position:absolute;right:8px;bottom:8px;width:min(1080px,calc(100vw - 72px));display:flex;flex-direction:column;overflow:hidden;background:#18181b;border:1px solid rgba(255,255,255,.1);border-radius:16px;box-shadow:0 16px 48px rgba(0,0,0,.55);animation:glv-drawer .18s ease-out}
@keyframes glv-drawer{from{transform:translateX(32px);opacity:0}}
@media(prefers-reduced-motion:reduce){#goose-lv-router{animation:none}}
#goose-lv-router header{flex:none;display:flex;align-items:center;gap:8px;height:46px;padding:0 8px 0 16px;border-bottom:1px solid rgba(255,255,255,.08)}
#goose-lv-router header strong{font-size:14px}
.glv-rstate{display:flex;align-items:center;gap:6px;margin-right:auto;color:#a1a1aa}
.glv-rstate i{width:8px;height:8px;border-radius:50%;background:#71717a}
.glv-rbtn{height:30px;min-width:30px;padding:0 10px!important;border-radius:9px;white-space:nowrap}
.glv-rbtn:hover:not(:disabled){background:#2e2e32!important}
.glv-rbody{flex:1;min-height:0;position:relative;display:flex}
.glv-rbody iframe{flex:1;width:100%;border:0;background:#fff}
.glv-rstub{margin:auto;padding:24px;max-width:380px;display:flex;flex-direction:column;align-items:center;gap:10px;text-align:center;color:#a1a1aa}
.glv-rstub b{font-size:16px;color:#f4f4f5}
.glv-rstub button{height:34px;padding:0 16px!important;margin-top:6px!important;border-radius:11px;background:#2585ff!important;color:#07111f!important;font-weight:600!important}
.glv-card{top:46px;right:118px;padding:14px;gap:10px}
.glv-card p{margin:0;max-height:120px;overflow-y:auto;color:#d4d4d8;white-space:pre-wrap;overflow-wrap:anywhere}
.glv-card div{display:flex;gap:8px}
.glv-card div button{height:30px;border-radius:9px;padding:0 12px;background:#3b3b40}
`;

  // Notices open under the top bar, or under the pill when it occupies the top of the window.
  const noticeTop = () => {
    const p = ui && ui.root.isConnected ? ui.root.getBoundingClientRect() : null;
    return (p && p.top < 120 ? Math.max(46, p.bottom + 10) : 46) + 'px';
  };
  let toastTimer = 0;
  const toast = (msg, ok) => {
    let t = document.getElementById('goose-unload-llm-toast');
    if (!t) { t = el('div', { id: 'goose-unload-llm-toast', className: 'glv', role: 'status' }); document.body.append(t); }
    t.textContent = msg;
    t.style.top = noticeTop();
    t.style.borderColor = ok ? 'rgba(34,197,94,.6)' : 'rgba(239,68,68,.6)';
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.remove(), 4000);
  };

  // ---- Context limit -----------------------------------------------------

  const QWEN_PROVIDER = 'custom_llama_swap';
  let context = null;       // last GET /context answer; context.limit is null until the user picks one
  let picker = null;

  const loadContext = async () => {
    try {
      const resp = await fetch(BRIDGE + '/context', { signal: AbortSignal.timeout(4000) });
      if (resp.ok) { context = await resp.json(); for (const cb of listeners) cb(); }
    } catch {}
    return context;
  };
  // GOOSE_CONTEXT_LIMIT applies to every provider, so it is set only while Qwen4 is in use.
  const syncGooseLimit = async provider => {
    if (!context || context.limit == null || !provider) return;
    await host.setContextLimit(provider === QWEN_PROVIDER ? context.limit : null);
  };
  const beforeSubmit = async provider => {
    await ensureLlm();
    try {
      if (!context) await loadContext();
      await syncGooseLimit(provider);
    } catch (err) { console.warn('[LocalLiveVoice] context limit:', err); }
  };

  const tokensLabel = n => n >= 1e6 ? (n / 1048576 >= 1.95 ? '2M' : n === 1048576 ? '1M' : (n / 1e6).toFixed(2).replace(/\.?0+$/, '') + 'M')
    : n % 1024 === 0 ? n / 1024 + 'K' : Math.round(n / 1000) + 'K';
  // Accepts 32064, "500 000", "500k", "1,5m".
  const parseTokens = text => {
    const m = /^([\d\s]+(?:[.,]\d+)?)\s*([kкmм]?)$/i.exec(text.trim());
    if (!m) return NaN;
    const unit = m[2].toLowerCase();
    return Math.round(Number(m[1].replace(/\s/g, '').replace(',', '.')) * (!unit ? 1 : unit === 'k' || unit === 'к' ? 1e3 : 1e6));
  };

  const closePicker = () => {
    if (!picker) return;
    document.removeEventListener('pointerdown', picker.outside, true);
    document.removeEventListener('keydown', picker.keys, true);
    picker.root.remove();
    picker.anchor.focus?.({ preventScroll: true });
    picker = null;
  };
  const chooseContext = async limit => {
    const mine = picker;
    if (!mine || mine.busy) return;
    if (!Number.isInteger(limit) || limit < context.min || limit > context.max) {
      mine.note.textContent = 'Введите число от ' + context.min.toLocaleString('ru') + ' до ' + context.max.toLocaleString('ru');
      return;
    }
    if (Object.values(window.__localLiveVoiceSessions || {}).some(s => !s.getState().isIdle)) {
      mine.note.textContent = 'Дождитесь, пока Goose закончит ответ: смена контекста перезапускает модель';
      return;
    }
    mine.busy = true;
    mine.root.classList.add('busy');
    mine.note.textContent = 'Применяю…';
    try {
      const resp = await post('/context', { limit });
      const answer = await resp.json();
      if (!resp.ok) throw new Error(answer.error || 'HTTP ' + resp.status);
      context = answer;
      await syncGooseLimit(QWEN_PROVIDER);
      for (const cb of listeners) cb();
      if (picker === mine) closePicker();
      toast('Контекст: ' + limit.toLocaleString('ru') + ' токенов.' + (answer.changed ? ' Модель загрузится с ним при следующем сообщении.' : ''), true);
      pollStatus(true);
    } catch (err) {
      console.error('[LocalLiveVoice] context:', err);
      mine.busy = false;
      mine.root.classList.remove('busy');
      mine.note.textContent = 'Не удалось изменить контекст: ' + (err.message || err);
    }
  };
  const openContext = async (anchor, used) => {
    if (picker) { closePicker(); return; }
    if (!await loadContext()) { toast('Голосовой мост не ответил или старой версии', false); return; }
    const now = context.limit ?? context.router_limit;
    const cache = n => context.kv_bytes_per_token ? '≈ ' + gb(n * context.kv_bytes_per_token / 1048576) + ' ГБ' : '';
    const input = el('input', { type: 'text', inputMode: 'numeric', placeholder: 'Своё число, например 32064', 'aria-label': 'Своё число токенов' });
    const note = el('div', { className: 'glv-hint', role: 'status' });
    const notes = ['Справа — примерная память под кэш контекста. От 1M он хранится в RAM, и ответы заметно медленнее.'];
    if (context.trained) notes.push('Модель обучена на ' + tokensLabel(context.trained) + ': выше качество не гарантировано.');
    if (used) notes.push('В этом чате занято ' + used.toLocaleString('ru') + '. Если новый лимит меньше, Goose сожмёт историю.');
    note.textContent = notes.join(' ');
    const root = el('div', { id: 'goose-lv-context', className: 'glv glv-panel', role: 'dialog', 'aria-label': 'Лимит контекста' },
      el('div', { className: 'glv-h', textContent: 'Лимит контекста Qwen4' }),
      ...context.presets.map(n => el('button', { type: 'button', className: 'glv-ctx' + (n === now ? ' on' : ''), 'aria-pressed': String(n === now), 'data-tokens': String(n), onclick: () => chooseContext(n) },
        el('span', { className: 'glv-check', textContent: n === now ? '✓' : '' }), el('b', { textContent: tokensLabel(n) }),
        el('span', { textContent: n.toLocaleString('ru') }), el('small', { textContent: cache(n) }))),
      el('form', { className: 'glv-form', onsubmit: ev => { ev.preventDefault(); chooseContext(parseTokens(input.value)); } },
        input, el('button', { type: 'submit', textContent: 'Применить' })),
      note);
    if (now && !context.presets.includes(now)) input.value = String(now);
    picker = {
      root, note, anchor, busy: false,
      outside: ev => { if (!root.contains(ev.target) && !anchor.contains(ev.target)) closePicker(); },
      keys: ev => { if (ev.key === 'Escape') { ev.stopPropagation(); closePicker(); } },
    };
    document.addEventListener('pointerdown', picker.outside, true);
    document.addEventListener('keydown', picker.keys, true);
    document.body.append(root);
    const a = anchor.getBoundingClientRect(), w = window.innerWidth, h = window.innerHeight;
    const up = a.top - 16 >= Math.min(root.offsetHeight, h - a.bottom - 16) || a.top > h - a.bottom;
    root.style.maxHeight = Math.max(160, (up ? a.top : h - a.bottom) - 16) + 'px';
    root.style.left = Math.max(8, Math.min(w - root.offsetWidth - 8, a.right - root.offsetWidth)) + 'px';
    root.style.top = (up ? Math.max(8, a.top - 8 - root.offsetHeight) : a.bottom + 8) + 'px';
    (root.querySelector('.glv-ctx.on') || input).focus({ preventScroll: true });
  };

  // ---- Top bar ------------------------------------------------------------

  let bar = null;
  let polling = null;
  let llm = null; // last /llm-status answer, null when the bridge did not give one
  const gb = mb => (mb / 1024).toFixed(1).replace('.', ',');

  const pollStatus = force => {
    if (!bar || (!force && (document.hidden || !document.hasFocus()))) return polling;
    return polling ||= readStatus().finally(() => { polling = null; });
  };
  const readStatus = async () => {
    let s = null;
    try {
      const resp = await fetch(BRIDGE + '/llm-status', { signal: AbortSignal.timeout(4500) });
      if (resp.ok) s = await resp.json();
    } catch {}
    llm = s;
    if (!bar) return;
    const vram = s && s.vram_used_mb != null ? gb(s.vram_used_mb) + ' из ' + gb(s.vram_total_mb) + ' ГБ' : 'нет данных';
    const [color, title, label] = !s
      ? ['#71717a', 'Статус Qwen4 недоступен: голосовой мост не отвечает или старой версии', '—']
      : s.model_loaded
        ? ['#22c55e', 'Qwen4 загружена', s.vram_used_mb != null ? gb(s.vram_used_mb) + ' ГБ' : 'загружена']
        : s.running
          ? ['#eab308', 'Роутер запущен, модель не загружена', 'роутер']
          : ['#71717a', 'Qwen4 выгружена', 'выгружена'];
    bar.dot.style.background = color;
    bar.dotLabel.textContent = label;
    bar.status.title = title + (s ? '\nVRAM всего занято: ' + vram + (s.ram_mb != null ? '\nRAM llama-server: ' + gb(s.ram_mb) + ' ГБ' : '') : '');
    bar.status.title += '\nНажмите, чтобы открыть панель llama-swap';
    bar.status.setAttribute('aria-label', bar.status.title);
    renderRouter();
  };

  // ---- llama-swap panel ----------------------------------------------------
  // Shows the router's own web UI. It never starts the router: that would load Qwen4.

  const ROUTER_UI = 'http://localhost:8085/ui/#/';
  let router = null;

  const closeRouter = () => {
    if (!router) return;
    document.removeEventListener('keydown', router.keys, true);
    router.shade.remove();
    router = null;
    bar?.status.focus({ preventScroll: true });
  };
  const renderRouter = () => {
    if (!router) return;
    const view = !llm ? 'unknown' : llm.running ? 'running' : 'stopped';
    router.dot.style.background = view === 'running' ? '#22c55e' : '#71717a';
    router.state.textContent = { running: 'запущен', stopped: 'остановлен', unknown: 'статус неизвестен' }[view];
    if (router.view === view) return; // keep the open page while nothing changed
    router.view = view;
    if (view === 'running') {
      // sandbox: the page keeps its own origin, but cannot navigate the Goose window.
      router.body.replaceChildren(el('iframe', {
        src: ROUTER_UI, title: 'Веб-интерфейс llama-swap',
        sandbox: 'allow-scripts allow-same-origin allow-forms allow-popups allow-modals allow-downloads', allow: 'clipboard-write',
      }));
      return;
    }
    const [head, text] = view === 'stopped'
      ? ['llama-swap остановлен', 'Он запустится сам вместе с Qwen4, когда вы отправите сообщение в чат. Эта панель ничего не запускает.']
      : ['Не удалось узнать состояние llama-swap', 'Голосовой мост не отвечает или старой версии.'];
    router.body.replaceChildren(el('div', { className: 'glv-rstub', role: 'status' },
      el('b', { textContent: head }), el('span', { textContent: text }),
      el('button', { type: 'button', textContent: 'Обновить', onclick: refreshRouter })));
  };
  const refreshRouter = async () => {
    const mine = router;
    if (!mine || mine.busy) return;
    mine.busy = mine.reload.disabled = true;
    mine.state.textContent = 'проверяю…';
    await polling; // an answer requested before the click may be out of date
    await pollStatus(true);
    if (router !== mine) return;
    mine.busy = mine.reload.disabled = false;
    mine.view = null; // reload the page even if the state is the same
    renderRouter();
  };
  const openRouter = () => {
    if (router) { closeRouter(); return; }
    closePicker();
    togglePanel(null);
    const dot = el('i'), state = el('span', { role: 'status', textContent: 'проверяю…' }), body = el('div', { className: 'glv-rbody' });
    const button = (textContent, label, onclick) => el('button', { type: 'button', className: 'glv-rbtn', textContent, title: label, 'aria-label': label, onclick });
    const reload = button('↻ Обновить', 'Обновить', refreshRouter), close = button('✕', 'Закрыть', closeRouter);
    const external = button('↗ В браузере', 'Открыть в браузере', async () => {
      try { await window.electron.openExternal(ROUTER_UI); } catch { toast('Не удалось открыть браузер', false); }
    });
    const drawer = el('div', { id: 'goose-lv-router', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'llama-swap' },
      el('header', null, el('strong', { textContent: 'llama-swap' }), el('span', { className: 'glv-rstate' }, dot, state), reload, external, close), body);
    drawer.style.top = noticeTop(); // below the window buttons and the voice pill
    const shade = el('div', { id: 'goose-lv-router-shade', className: 'glv', onclick: ev => { if (ev.target === shade) closeRouter(); } }, drawer);
    router = { shade, body, dot, state, reload, view: null, busy: false,
      keys: ev => { if (ev.key === 'Escape') { ev.stopPropagation(); closeRouter(); } } };
    document.addEventListener('keydown', router.keys, true);
    document.body.append(shade);
    close.focus({ preventScroll: true });
    refreshRouter();
  };

  const unload = async () => {
    const btn = bar.unload;
    btn.disabled = true;
    btn.textContent = 'Выгружаю...';
    try {
      const j = await (await post('/unload-llm')).json();
      if (j && j.ok) toast('Модель выгружена — RAM/VRAM свободны', true);
      else toast('Не удалось выгрузить модель', false);
    } catch { toast('Голосовой мост не ответил', false); }
    btn.disabled = false;
    btn.textContent = 'Выгрузить LLM';
    pollStatus(true);
  };

  const handoff = async () => {
    const id = route.sessionId, session = id && getSession(id);
    if (!session) { toast('Откройте чат, который нужно перенести', false); return; }
    const gs = session.getState();
    if (!gs.isIdle) { toast('Дождитесь, пока Goose закончит ответ', false); return; }
    if (!gs.messages.length) { toast('В этом чате пока нечего переносить', false); return; }
    bar.handoff.disabled = true;
    try {
      session.submit('/handoff Сохрани краткую выжимку этого диалога в AGENTS.md: цель, что сделано, ключевые файлы, что осталось, следующий шаг.');
      const reply = await waitForReply(id, gs.messages.length, new AbortController().signal);
      if (reply) showHandoffCard(id, reply);
      else toast('Goose не ответил на команду переноса', false);
    } finally { if (bar) bar.handoff.disabled = false; }
  };
  const showHandoffCard = (id, reply) => {
    document.getElementById('goose-lv-handoff')?.remove();
    const close = () => card.remove();
    const card = el('div', { id: 'goose-lv-handoff', className: 'glv glv-panel glv-card', role: 'dialog', 'aria-label': 'Перенос диалога' },
      el('strong', { textContent: 'Перенос: ответ Goose' }),
      el('p', { textContent: reply.length > 400 ? reply.slice(0, 400) + '…' : reply }),
      el('span', { className: 'glv-hint', textContent: 'Если AGENTS.md сохранён, можно начать чистый чат в той же папке. Первое сообщение уже будет подготовлено.' }),
      el('div', null,
        el('button', { className: 'go', textContent: 'Новый чат', onclick: async () => {
          close();
          if (run) await stop();
          await openChat({ from: id, draft: 'Прочитай AGENTS.md в рабочей папке, коротко напомни, на чём мы остановились, и предложи следующий шаг.' });
        } }),
        el('button', { textContent: 'Остаться здесь', onclick: close })));
    togglePanel(null);
    card.style.top = noticeTop();
    document.body.append(card);
  };

  const mount = () => {
    if (bar) return () => {};
    if (!document.getElementById('goose-lv-style')) document.head.append(el('style', { id: 'goose-lv-style', textContent: CSS }));
    const dot = el('span', { id: 'goose-lv-dot' });
    const dotLabel = el('span', { className: 'lbl', textContent: '…' });
    bar = {
      dot, dotLabel,
      live: el('button', { id: 'goose-lv-open', type: 'button', title: 'Live Voice: открыть или закрыть голосовую панель', 'aria-label': 'Live Voice', html: bot(16) + '<span class="lbl">Live</span>', onclick: toggleLive }),
      handoff: el('button', { id: 'goose-lv-handoff-btn', type: 'button', title: 'Перенос (/handoff): сохранить выжимку диалога в AGENTS.md и начать чистый чат', 'aria-label': 'Перенос', html: stroke('<path d="M4 12h13M12 6l6 6-6 6"/>').replaceAll('"18"', '"14"') + '<span class="lbl">Перенос</span>', onclick: handoff }),
      status: el('button', { id: 'goose-lv-llm-status', type: 'button', 'aria-haspopup': 'dialog', onclick: openRouter }, dot, dotLabel),
      unload: el('button', { id: 'goose-unload-llm-btn', type: 'button', textContent: 'Выгрузить LLM', title: 'Выгрузить модель из RAM/VRAM. Goose останется открыт. Следующее сообщение снова запустит llama-swap.', onclick: unload }),
    };
    bar.root = el('div', { id: 'goose-lv-topbar', className: 'glv' }, bar.live, bar.handoff, bar.status, bar.unload);
    document.body.append(bar.root);
    const timer = setInterval(pollStatus, 5000);
    const onFocus = () => pollStatus();
    window.addEventListener('focus', onFocus);
    window.addEventListener('resize', layout);
    window.addEventListener('keydown', onKeyDown, true);
    window.addEventListener('keyup', onKeyUp, true);
    window.addEventListener('blur', pttUp);
    applyRoute();
    pollStatus(!document.hidden);
    loadContext();
    renderControls();
    return () => {
      clearInterval(timer);
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('resize', layout);
      window.removeEventListener('keydown', onKeyDown, true);
      window.removeEventListener('keyup', onKeyUp, true);
      window.removeEventListener('blur', pttUp);
      bar.root.remove();
      bar = null;
      closeRouter();
      closePicker();
      stop();
    };
  };
  const applyRoute = () => { if (bar) bar.root.hidden = /^\/(launcher|standalone-app)/.test(route.path); };

  // ---- Keyboard -----------------------------------------------------------

  const isTextField = t => !!t && (t.isContentEditable || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' ||
    (t.tagName === 'INPUT' && !/^(range|checkbox|radio|button)$/.test(t.type)));
  const onKeyDown = ev => {
    if (!run) return;
    // ev.code, not ev.key: the shortcut must also work in the Russian layout.
    if (ev.altKey && !ev.ctrlKey && !ev.metaKey && ev.code === 'KeyV') {
      ev.preventDefault();
      ev.stopPropagation();
      if (ev.repeat) return;
      if (prefs.mic === 'ptt') pttDown(); else toggleMute();
    } else if (ev.code === 'Space' && !ev.repeat && !ev.altKey && !ev.ctrlKey && !ev.metaKey && !isTextField(ev.target) && stopSpeech()) {
      ev.preventDefault();
      ev.stopPropagation();
    } else if (ev.key === 'Escape' && ui && ui.open && ui.root.parentNode && document.activeElement?.closest('.glv')) {
      togglePanel(null);
    }
  };
  const onKeyUp = ev => {
    if (!run || !run.ptt || (ev.code !== 'KeyV' && ev.key !== 'Alt')) return;
    ev.preventDefault(); // keeps a released Alt from focusing the window menu
    pttUp();
  };

  // ---- Pill ---------------------------------------------------------------

  let ui = null;
  const CAPTION = {
    connecting: 'подключаюсь', llm: 'запуск LLM', listening: 'слушаю', hearing: 'слышу вас', stt: 'распознаю',
    thinking: 'Goose думает', speaking: 'говорю', idle: '',
  };

  const buildPill = () => {
    const bars = Array.from({ length: BARS }, () => el('i'));
    const button = (cls, icon, label, onclick) => el('button', { type: 'button', className: cls, html: icon, title: label, 'aria-label': label, onclick });
    ui = { bars, open: null, raf: 0, levels: new Float32Array(BARS), rows: [] };
    ui.wave = el('div', { className: 'glv-wave' }, ...bars);
    ui.caption = el('div', { className: 'glv-cap', role: 'status' });
    ui.gear = button('', ICON.gear, 'Настройки голоса', () => togglePanel('settings'));
    ui.chat = button('', ICON.chat, 'Сообщения Live-канала', () => togglePanel('chat'));
    ui.mic = button('', ICON.mic, '', toggleMute);
    ui.end = button('end', ICON.phone, 'Завершить Live Voice', stop);
    ui.root = el('div', { id: 'goose-local-live-voice-pill', className: 'glv', role: 'group', 'aria-label': 'Live Voice', title: 'Перетащите, чтобы передвинуть. Двойной клик — вернуть в центр.', html: bot(38) },
      el('div', { className: 'glv-mid' }, ui.wave, ui.caption),
      el('div', { className: 'glv-btns' }, ui.gear, ui.chat, ui.mic, ui.end));
    ui.settings = el('div', { id: 'goose-lv-settings', className: 'glv glv-panel', role: 'dialog', 'aria-label': 'Настройки Live Voice', hidden: true });
    ui.feed = el('div', { className: 'glv-feed', 'aria-live': 'polite' });
    ui.input = el('textarea', { rows: 1, placeholder: 'Сообщение для Goose', 'aria-label': 'Сообщение для Goose' });
    const send = () => { const text = ui.input.value.trim(); if (text && run) { ui.input.value = ''; sendText(text); } };
    ui.input.onkeydown = ev => { if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); send(); } };
    ui.messages = el('div', { id: 'goose-lv-chat', className: 'glv glv-panel', role: 'dialog', 'aria-label': 'Live-канал', hidden: true },
      ui.feed, el('div', { className: 'glv-form' }, ui.input, el('button', { type: 'button', textContent: 'Отправить', onclick: send })));

    let drag = null;
    ui.root.addEventListener('pointerdown', ev => {
      if (ev.button !== 0 || ev.target.closest('button')) return;
      const r = ui.root.getBoundingClientRect();
      drag = { dx: ev.clientX - r.left, dy: ev.clientY - r.top, x: ev.clientX, y: ev.clientY, moved: false };
      ui.root.setPointerCapture(ev.pointerId);
    });
    ui.root.addEventListener('pointermove', ev => {
      if (!drag) return;
      if (!drag.moved && Math.hypot(ev.clientX - drag.x, ev.clientY - drag.y) < 4) return;
      drag.moved = true;
      ui.root.classList.add('drag');
      ui.pos = { x: ev.clientX - drag.dx, y: ev.clientY - drag.dy };
      layout();
    });
    const drop = () => {
      if (drag && drag.moved) writeJson(POS_KEY, ui.pos);
      drag = null;
      ui.root.classList.remove('drag');
    };
    ui.root.addEventListener('pointerup', drop);
    ui.root.addEventListener('pointercancel', drop);
    ui.root.addEventListener('dblclick', ev => { if (!ev.target.closest('button')) resetPosition(); });
  };
  const resetPosition = () => { ui.pos = null; writeJson(POS_KEY, null); layout(); };

  const showPill = () => {
    if (!ui) buildPill();
    const saved = readJson(POS_KEY, null);
    ui.pos = saved && Number.isFinite(saved.x) && Number.isFinite(saved.y) ? saved : null;
    document.body.append(ui.root, ui.settings, ui.messages);
    layout();
    cancelAnimationFrame(ui.raf);
    ui.raf = requestAnimationFrame(animate);
    renderControls();
  };
  const hidePill = () => {
    if (!ui) return;
    cancelAnimationFrame(ui.raf);
    togglePanel(null);
    ui.root.remove(); ui.settings.remove(); ui.messages.remove();
    layout();
  };

  const layout = () => {
    if (!ui) return;
    const shown = ui.root.isConnected, w = window.innerWidth, h = window.innerHeight;
    if (shown) {
      const s = ui.root.style;
      if (ui.pos) {
        const x = Math.max(8, Math.min(w - ui.root.offsetWidth - 8, ui.pos.x));
        const y = Math.max(8, Math.min(h - ui.root.offsetHeight - 8, ui.pos.y));
        s.left = x + 'px'; s.top = y + 'px'; s.transform = 'none';
      } else { s.left = ''; s.top = ''; s.transform = ''; }
      const p = ui.root.getBoundingClientRect();
      const panel = ui.open === 'settings' ? ui.settings : ui.open === 'chat' ? ui.messages : null;
      if (panel) {
        const below = h - p.bottom - 18, above = p.top - 18, down = below >= 320 || below >= above;
        panel.style.maxHeight = Math.max(120, Math.min(ui.open === 'chat' ? 380 : 620, down ? below : above)) + 'px';
        panel.style.left = Math.max(8, Math.min(w - panel.offsetWidth - 8, p.left + p.width / 2 - panel.offsetWidth / 2)) + 'px';
        panel.style.top = (down ? p.bottom + 10 : p.top - 10 - panel.offsetHeight) + 'px';
      }
    }
    if (bar) {
      // Make room for the pill: move the top bar right, or below the pill in a narrow window.
      bar.root.style.top = bar.root.style.right = '';
      if (shown) {
        const p = ui.root.getBoundingClientRect(), b = bar.root.getBoundingClientRect();
        if (p.right + 8 > b.left && p.left - 8 < b.right && p.top < b.bottom + 4 && p.bottom > b.top - 4) {
          const right = w - p.right - 10 - b.width;
          if (right >= 8 && right < 118) bar.root.style.right = right + 'px';
          else bar.root.style.top = p.bottom + 8 + 'px';
        }
      }
    }
  };

  const animate = now => {
    ui.raf = requestAnimationFrame(animate);
    const st = run;
    const armed = st && !state.muted && (prefs.mic === 'auto' || st.ptt);
    const talking = st && st.speech && st.speech.playingSince;
    const analyser = talking ? st.output : armed && !preview && (status === 'listening' || status === 'hearing' || st.ptt) ? st.input : null;
    let peak = 0;
    if (analyser) {
      const data = ui.data || (ui.data = new Uint8Array(analyser.frequencyBinCount));
      analyser.getByteFrequencyData(data);
      for (let k = 0; k < BARS; k++) {
        // Low speech bands in the middle, higher ones towards the edges.
        const b = 2 + Math.abs(k - (BARS - 1) / 2) * 4;
        const v = Math.max(0, (data[b] + data[b + 1] + data[b + 2]) / 765 - 0.28) / 0.6;
        ui.levels[k] += (Math.min(1, v) * (talking ? 0.7 : 1) - ui.levels[k]) * (talking ? 0.2 : 0.4);
        peak = Math.max(peak, ui.levels[k]);
      }
    } else {
      const waiting = st && /connecting|llm|stt|thinking|speaking/.test(status);
      for (let k = 0; k < BARS; k++) {
        const target = waiting ? 0.12 + 0.12 * Math.sin(now / 260 - k * 0.55) : 0;
        ui.levels[k] += (target - ui.levels[k]) * 0.15;
      }
    }
    for (let k = 0; k < BARS; k++) ui.bars[k].style.transform = 'scaleY(' + (0.12 + 0.88 * ui.levels[k]).toFixed(3) + ')';
    ui.wave.classList.toggle('act', peak > 0.08);
  };

  const togglePanel = name => {
    if (!ui) return;
    ui.open = ui.open === name ? null : name;
    ui.settings.hidden = ui.open !== 'settings';
    ui.messages.hidden = ui.open !== 'chat';
    if (ui.open === 'settings') { renderSettings(); loadVoices(); }
    if (ui.open === 'chat') { ui.rows = []; ui.feed.replaceChildren(); renderFeed(); ui.input.focus(); }
    renderControls();
    layout();
  };

  const renderControls = () => {
    if (bar) { bar.live.classList.toggle('on', !!run); bar.live.setAttribute('aria-pressed', String(!!run)); }
    if (!ui || !run) return;
    const ptt = prefs.mic === 'ptt';
    let caption = CAPTION[status] || '';
    if (run.ptt) caption = 'запись';
    else if (status === 'listening' || status === 'hearing') caption = state.muted ? 'микрофон выкл' : ptt ? 'держите Alt+V' : caption;
    if (ui.caption.textContent !== caption) ui.caption.textContent = caption;
    ui.mic.innerHTML = state.muted ? ICON.micOff : ICON.mic;
    ui.mic.className = state.muted ? 'off' : run.ptt ? 'rec' : '';
    ui.mic.title = (state.muted ? 'Включить микрофон' : 'Выключить микрофон') + (ptt ? '' : ' (Alt+V)');
    ui.mic.setAttribute('aria-label', ui.mic.title);
    ui.gear.classList.toggle('on', ui.open === 'settings');
    ui.chat.classList.toggle('on', ui.open === 'chat');
  };

  const speedValue = () => Math.max(0.8, Math.min(1.4, (voices && voices.speed) || 1));

  const renderSettings = () => {
    if (!ui || ui.open !== 'settings') return;
    const again = () => { renderSettings(); renderControls(); };
    const scroll = ui.settings.scrollTop;
    const focusKey = document.activeElement?.dataset?.glv;
    const list = voices
      ? voices.voices.map(v => {
          const on = v.id === voices.current_voice, playing = preview && preview.voice === v.id;
          return el('div', { className: 'glv-voice' + (on ? ' on' : '') },
            el('button', { type: 'button', 'data-glv': 'v:' + v.id, 'aria-pressed': String(on), title: v.name + ' · ' + v.lang, onclick: () => selectVoice({ voice: v.id }) },
              el('span', { className: 'glv-check', textContent: on ? '✓' : '' }),
              el('b', { textContent: v.name + (v.lang ? ' · ' + v.lang : '') }),
              el('span', { className: 'glv-badge ' + v.engine, textContent: v.engine === 'piper' ? 'Piper' : 'Windows' })),
            el('button', { type: 'button', className: 'glv-play', 'data-glv': 'p:' + v.id, html: playing ? ICON.stop : ICON.play, title: playing ? 'Остановить' : 'Прослушать', 'aria-label': (playing ? 'Остановить ' : 'Прослушать ') + v.name, onclick: () => previewVoice(v.id) }));
        })
      : [el('div', { className: 'glv-hint', textContent: voicesError || 'Загружаю список голосов…' })];
    const speedLabel = el('span', { textContent: speedValue().toFixed(2) + 'x' });
    const toggle = (key, title, note) => el('button', {
      type: 'button', role: 'switch', className: 'glv-sw', 'data-glv': key, 'aria-checked': String(prefs[key]),
      onclick: () => { setPref(key, !prefs[key]); if (key === 'tts' && !prefs.tts) stopSpeech(); again(); },
    }, el('span', { textContent: title }, el('small', { textContent: note })), el('i'));
    const mode = (value, text) => el('button', {
      type: 'button', className: prefs.mic === value ? 'on' : '', textContent: text, 'data-glv': 'm:' + value, 'aria-pressed': String(prefs.mic === value),
      onclick: () => { setPref('mic', value); if (run) { run.ptt = null; resetCapture(run); if (run.waiter) status = 'listening'; } again(); },
    });
    ui.settings.replaceChildren(
      el('div', null, el('div', { className: 'glv-h', textContent: 'Голос' }), ...list),
      el('div', null,
        el('div', { className: 'glv-h' }, 'Скорость речи', speedLabel),
        el('input', {
          type: 'range', min: '0.8', max: '1.4', step: '0.05', value: String(speedValue()), disabled: !voices, 'data-glv': 'speed', 'aria-label': 'Скорость речи',
          oninput: ev => { speedLabel.textContent = Number(ev.target.value).toFixed(2) + 'x'; },
          onchange: ev => selectVoice({ speed: Number(ev.target.value) }),
        })),
      el('div', null,
        el('div', { className: 'glv-h', textContent: 'Режим микрофона' }),
        el('div', { className: 'glv-seg' }, mode('auto', 'Авто (VAD)'), mode('ptt', 'Удерживать Alt+V'))),
      toggle('tts', 'Озвучивать ответы (TTS)', 'Пробел или ваш голос прерывают речь'),
      toggle('style', 'Голосовой стиль', 'Просит отвечать кратко и разговорно, без таблиц'),
      el('button', { type: 'button', className: 'glv-link', 'data-glv': 'reset', textContent: 'Вернуть панель в центр', onclick: resetPosition }),
      el('div', { className: 'glv-hint', textContent: 'Новые голоса Piper (.onnx вместе с .onnx.json) можно класть в C:\\AI\\goose-voice\\voices\\' }));
    ui.settings.scrollTop = scroll;
    if (focusKey) [...ui.settings.querySelectorAll('[data-glv]')].find(n => n.dataset.glv === focusKey)?.focus({ preventScroll: true });
    layout();
  };

  let feedQueued = false;
  const renderFeed = () => {
    if (!ui || ui.open !== 'chat' || feedQueued) return;
    feedQueued = true;
    requestAnimationFrame(() => {
      feedQueued = false;
      if (!run || ui.open !== 'chat') return;
      const session = getSession(run.sessionId);
      const gs = session ? session.getState() : { messages: [], extractText: () => '' };
      const rows = gs.messages.filter(m => m && m.metadata?.userVisible !== false)
        .map(m => ({ cls: m.role === 'user' ? 'user' : '', text: (gs.extractText(m) || '').trim() }))
        .filter(r => r.text).slice(-40);
      for (const q of run.queue) rows.push({ cls: 'user wait', text: q.text || 'Голосовая реплика ждёт очереди' });
      if (!rows.length) rows.push({ cls: 'wait', text: 'Скажите что-нибудь или напишите сообщение' });
      const feed = ui.feed, follow = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 40 || !ui.rows.length;
      rows.forEach((r, k) => {
        const old = ui.rows[k], node = feed.children[k] || feed.appendChild(el('div'));
        if (!old || old.cls !== r.cls) node.className = 'glv-msg ' + r.cls;
        if (!old || old.text !== r.text) node.textContent = r.text;
      });
      while (feed.children.length > rows.length) feed.lastChild.remove();
      ui.rows = rows;
      layout();
      if (follow) feed.scrollTop = feed.scrollHeight;
    });
  };

  window.__gooseLV = {
    state, start, stop, toggleMute, mount,
    subscribe: cb => { listeners.add(cb); return () => listeners.delete(cb); },
    setHost: next => { host = next; },
    setRoute: (path, sessionId) => { route = { path, sessionId }; closePicker(); applyRoute(); },
    beforeSubmit, openContext, closeRouter,
    contextLimit: provider => (provider === QWEN_PROVIDER && context && context.limit) || null,
    canSetContext: provider => provider === QWEN_PROVIDER,
    sessionChanged: id => { if (run && run.sessionId === id) renderFeed(); },
  };
}

// Replacement for Goose's own live voice hook. L, sn, si, oa, Gr, Ki, Er, ii, Rn and EL are
// the bundle's minified names: React, useNavigate, useLocation, setView navigation, extensions
// context, createSession, default working dir, session store, event names, isActivePhase.
// Je (backend client), R (jsx runtime) and xfe (context counter) are used the same way below.
function mpe() {
  let lv = window.__gooseLV, [, force] = (0, L.useState)(0), loc = si(), go = oa(), { extensionsList: ext } = Gr();
  let sid = loc.pathname === '/pair' ? new URLSearchParams(loc.search).get('resumeSessionId') : null;
  (0, L.useEffect)(() => {
    lv.setHost({
      createChat: async ({ from, draft }) => {
        let dir = from ? ii.getSnapshot(from)?.session?.working_dir : void 0;
        let s = await Ki(dir ?? await Er(), { allExtensions: ext });
        window.dispatchEvent(new CustomEvent(Rn.SESSION_CREATED));
        window.dispatchEvent(new CustomEvent(Rn.ADD_ACTIVE_SESSION, { detail: { sessionId: s.id, ...(draft ? { initialMessage: { msg: draft, images: [] }, noAutoSubmit: !0 } : {}) } }));
        go('pair', { disableAnimation: !0, resumeSessionId: s.id });
        return s.id;
      },
      setContextLimit: async limit => {
        let { goose } = await Je(), key = 'GOOSE_CONTEXT_LIMIT', isSecret = !1;
        await (limit == null ? goose.configRemove_unstable({ key, isSecret }) : goose.configUpsert_unstable({ key, isSecret, value: limit }));
      },
    });
  });
  (0, L.useEffect)(() => { lv.setRoute(loc.pathname, sid); }, [lv, loc.pathname, sid]);
  (0, L.useEffect)(() => lv.subscribe(() => force(e => e + 1)), [lv]);
  (0, L.useEffect)(() => lv.mount(), [lv]);
  let { phase: n, sessionId: e, muted: i } = lv.state;
  return { activeSessionId: EL(n) ? e : null, liveVoiceSessionId: e, phase: n, muted: i, start: lv.start, stop: lv.stop, toggleMute: lv.toggleMute };
}

// Wraps Goose's "used / limit" counter (xfe) and adds the limit picker for the local Qwen4.
function LvContext({ provider, ...props }) {
  let lv = window.__gooseLV, [, force] = (0, L.useState)(0);
  (0, L.useEffect)(() => lv.subscribe(() => force(e => e + 1)), [lv]);
  let counter = (0, R.jsx)(xfe, { ...props, tokenLimit: lv.contextLimit(provider) ?? props.tokenLimit });
  if (!lv.canSetContext(provider)) return counter;
  return (0, R.jsxs)(R.Fragment, { children: [counter, (0, R.jsx)('button', {
    type: 'button', 'data-goose-context': '', 'aria-label': 'Изменить лимит контекста', title: 'Изменить лимит контекста: от 32K до 2M',
    className: 'text-base leading-none text-text-primary/70 hover:text-text-primary cursor-pointer transition-colors px-1.5 py-1',
    onClick: e => lv.openContext(e.currentTarget, props.totalTokens),
    children: '▾',
  })] });
}

// ---------------------------------------------------------------------------
// Patcher
// ---------------------------------------------------------------------------
function parseArgs(argv) {
  const opts = { install: false, in: path.join(__dirname, 'app.asar.orig'), out: path.join(__dirname, 'app.asar.test') };
  for (let k = 0; k < argv.length; k++) {
    if (argv[k] === '--install') opts.install = true;
    else if ((argv[k] === '--in' || argv[k] === '--out') && argv[k + 1]) { opts[argv[k].slice(2)] = path.resolve(argv[k + 1]); k++; }
    else throw new Error('Unknown argument: ' + argv[k]);
  }
  if (!opts.install && opts.out.toLowerCase().startsWith(GOOSE_DIR.toLowerCase() + path.sep)) {
    throw new Error('Refusing to write into the installed Goose without --install');
  }
  return opts;
}

function readAsar(file) {
  const buf = fs.readFileSync(file);
  const header = JSON.parse(buf.subarray(16, 16 + buf.readUInt32LE(12)).toString('utf8'));
  const base = 8 + buf.readUInt32LE(4);
  const files = new Map();
  (function walk(node, prefix) {
    for (const [name, v] of Object.entries(node.files)) {
      const p = prefix + name;
      if (v.files) walk(v, p + '/');
      else if (!v.unpacked) files.set(p, buf.subarray(base + Number(v.offset), base + Number(v.offset) + v.size));
    }
  })(header, '');
  return { header, files };
}

function calcIntegrity(buf) {
  const BLOCK_SIZE = 4 * 1024 * 1024;
  const sha = b => crypto.createHash('sha256').update(b).digest('hex');
  const blocks = [];
  for (let off = 0; off < buf.length || off === 0; off += BLOCK_SIZE) blocks.push(sha(buf.subarray(off, off + BLOCK_SIZE)));
  return { algorithm: 'SHA256', hash: sha(buf), blockSize: BLOCK_SIZE, blocks };
}

function packAsar(header, files) {
  const chunks = [];
  let offset = 0;
  const rebuild = (node, prefix) => {
    const out = { files: {} };
    for (const [name, v] of Object.entries(node.files)) {
      const p = prefix + name;
      if (v.files) { out.files[name] = rebuild(v, p + '/'); continue; }
      if (v.unpacked) { out.files[name] = { ...v }; continue; }
      const buf = files.get(p);
      out.files[name] = { size: buf.length, offset: String(offset), integrity: calcIntegrity(buf), ...(v.executable ? { executable: true } : {}) };
      chunks.push(buf);
      offset += buf.length;
    }
    return out;
  };
  const json = Buffer.from(JSON.stringify(rebuild(header, '')), 'utf8');
  const padded = (json.length + 3) & ~3;
  const prefix = Buffer.alloc(16);
  [4, padded + 8, padded + 4, json.length].forEach((n, k) => prefix.writeUInt32LE(n, k * 4));
  return Buffer.concat([prefix, json, Buffer.alloc(padded - json.length), ...chunks]);
}

// Every anchor must match exactly once, and replacements are inserted literally ($ is not special).
function replaceOnce(src, anchor, replacement, label) {
  const n = src.split(anchor).length - 1;
  if (n !== 1) throw new Error(`Anchor "${label}" found ${n} times, expected 1`);
  return src.replace(anchor, () => replacement);
}

function patchMain(src) {
  const launcher =
    'try{const __cp=require("child_process"),__fs=require("fs"),__py="C:\\\\AI\\\\goose-voice\\\\.venv\\\\Scripts\\\\pythonw.exe",__br="C:\\\\AI\\\\goose-voice\\\\live_bridge.py";if(__fs.existsSync(__py)&&__fs.existsSync(__br)){const __p=__cp.spawn(__py,[__br],{detached:!0,stdio:"ignore",windowsHide:!0});__p.unref()}}catch(__e){console.warn("[LocalLiveVoice] bridge spawn failed:",__e)}';
  // Keys pressed inside the llama-swap iframe never reach the page, so Esc is forwarded from here.
  const keys = 'S.webContents.on(`before-input-event`,(e,t)=>{';
  src = replaceOnce(src, keys, keys +
    't.key==="Escape"&&t.type==="keyDown"&&S.webContents.executeJavaScript("window.__gooseLV&&window.__gooseLV.closeRouter()").catch(()=>{});', 'before-input-event');
  return replaceOnce(src, 'l.app.whenReady().then(async()=>{try{await Ev()}',
    'l.app.whenReady().then(async()=>{' + launcher + 'try{await Ev()}', 'whenReady');
}

function patchApp(src) {
  // Live Voice is available when the local bridge answers.
  src = replaceOnce(src,
    'async function CL(e){let{goose:t}=await Je();return t.sessionLiveVoiceAvailability_unstable(e?{sessionId:e}:{})}',
    'async function CL(e){for(let t=0;t<3;t++){try{let n=await fetch("http://127.0.0.1:18765/health",{signal:AbortSignal.timeout(1500)});if(n.ok){let r=await n.json();if(r&&r.ok)return{status:"ready",message:"Локальный Live Voice (Whisper + Piper)"}}}catch{}if(t<2)await new Promise(n=>setTimeout(n,1e3))}return{status:"unavailable",message:"Локальный голосовой мост (127.0.0.1:18765) не запущен"}}',
    'CL');

  // Each mounted chat registers itself so the voice loop can submit and read replies.
  const bwe = 'Te=(0,L.useCallback)(e=>de({msg:e,images:[]}),[de]),Ee=M!==void 0,Oe=M?.session_type===`sub_agent`,ke=ce!==rn.Idle;';
  src = replaceOnce(src, bwe, bwe +
    '(0,L.useEffect)(()=>{let _m=window.__localLiveVoiceSessions||(window.__localLiveVoiceSessions={});_m[t]={submit:e=>de({msg:e,images:[]}),getState:()=>({isIdle:ce===rn.Idle,chatState:ce,messages:N,extractText:e=>{try{return Kn(e).textContent||""}catch{return""}}})};window.__gooseLV?.sessionChanged(t)},[t,de,ce,N]),(0,L.useEffect)(()=>()=>{let _m=window.__localLiveVoiceSessions;_m&&delete _m[t]},[t]);',
    'bwe');

  // Before any submitted or edited message: start llama-swap and apply the chosen context limit.
  const ensure = id => `await window.__gooseLV.beforeSubmit(ii.getSnapshot(${id})?.session?.provider_name);`;
  const submit = 'await Le.submitMessage(t,n,{getCurrentSnapshot:()=>t===e?m():ii.getSnapshot(t),onFinish:h})';
  src = replaceOnce(src, submit, ensure('t') + submit, 'submitMessage');
  const update = 'await Le.updateMessage(e,t,n,r,i,{getCurrentSnapshot:m,onFinish:h})';
  src = replaceOnce(src, update, ensure('e') + update, 'updateMessage');

  // Context counter in the composer.
  src = replaceOnce(src, '(0,R.jsx)(xfe,{totalTokens:h||0,tokenLimit:qe,onOpen:e?()=>Qe(!0):void 0})',
    '(0,R.jsx)(LvContext,{provider:Ke,totalTokens:h||0,tokenLimit:qe,onOpen:e?()=>Qe(!0):void 0})', 'context counter');

  // Swap Goose's cloud live voice hook for the local runtime.
  const start = src.indexOf('function mpe(){');
  const endMark = 'return{activeSessionId:EL(n)?e:null,liveVoiceSessionId:e,phase:n,muted:i,start:d,stop:p,toggleMute:f}}';
  const end = src.indexOf(endMark, start);
  if (start === -1 || end === -1) throw new Error('Anchor "mpe" not found');
  // The hook relies on these minified names; make sure this is the build they were taken from.
  for (const probe of ['function $9(){let[e,t]=(0,L.useState)(null),n=sn(),r=si(),i=oa(),a=mpe()', '{addExtension:m,extensionsList:h}=Gr()',
    'n=await Ki(t,e)', 'await Er(a)', 'ii.getSnapshot(e)?.session?.working_dir', 'Rn.ADD_ACTIVE_SESSION', 'function EL(e){',
    'Ni as Je', 'function xfe({totalTokens:e,tokenLimit:t,onOpen:n})']) {
    if (!src.includes(probe)) throw new Error('Unexpected bundle, missing: ' + probe);
  }
  return src.slice(0, start) + `(${liveVoiceRuntime})();${mpe}${LvContext}` + src.slice(end + endMark.length);
}

function patchIndex(src) {
  return replaceOnce(src, 'return e.role===`assistant`&&(t=Gz(t)),{textContent:t,imagePaths:n}',
    `return e.role===\`assistant\`?t=Gz(t):t=t.replace(${STYLE_NOTE_RE},""),{textContent:t,imagePaths:n}`, 'message text');
}

function checkSyntax(files) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'goose-lv-check-'));
  try {
    for (const [name, src] of Object.entries(files)) {
      const file = path.join(dir, name);
      fs.writeFileSync(file, src, 'utf8');
      execFileSync(process.execPath, ['--check', file]);
      fs.unlinkSync(file);
    }
  } finally {
    for (const f of fs.readdirSync(dir)) fs.unlinkSync(path.join(dir, f));
    fs.rmdirSync(dir);
  }
}

// Marker -> [file, how many times it must appear in the patched bundle].
const MARKERS = {
  'function liveVoiceRuntime()': [APP_KEY, 1],
  'function mpe()': [APP_KEY, 1],
  "id: 'goose-local-live-voice-pill'": [APP_KEY, 1],
  "id: 'goose-unload-llm-btn'": [APP_KEY, 1],
  'function LvContext(': [APP_KEY, 1],
  '__gooseLV.beforeSubmit(': [APP_KEY, 2],
  'http://localhost:8085/ui/#/': [APP_KEY, 1],
  '__gooseLV.closeRouter()': [MAIN_KEY, 1],
  '[LocalLiveVoice] bridge spawn failed': [MAIN_KEY, 1],
  'голосовой режим:': [INDEX_KEY, 1],
};
const count = (files, marker, key) => files.get(key).toString('utf8').split(marker).length - 1;

function build(input, output) {
  const { header, files } = readAsar(input);
  console.log('Read', input, '-', files.size, 'files');
  for (const key of [MAIN_KEY, APP_KEY, INDEX_KEY]) {
    if (!files.has(key)) throw new Error('Not Goose 1.64.0, missing ' + key);
    if (/LocalLiveVoice|goose-unload-llm-btn|__gooseLV/.test(files.get(key).toString('utf8'))) throw new Error(input + ' is already patched; use the original app.asar');
  }
  const main = patchMain(files.get(MAIN_KEY).toString('utf8'));
  const app = patchApp(files.get(APP_KEY).toString('utf8'));
  const index = patchIndex(files.get(INDEX_KEY).toString('utf8'));
  checkSyntax({ 'main.cjs': main, 'app.mjs': app, 'index.mjs': index });
  console.log('Syntax check passed: main.cjs, App, index');
  const patched = new Map(files);
  patched.set(MAIN_KEY, Buffer.from(main, 'utf8'));
  patched.set(APP_KEY, Buffer.from(app, 'utf8'));
  patched.set(INDEX_KEY, Buffer.from(index, 'utf8'));
  fs.writeFileSync(output, packAsar(header, patched));

  // Read the result back from disk: untouched files are identical, every injection is present once.
  const check = readAsar(output).files;
  if (check.size !== files.size) throw new Error('Self-check: file count changed');
  for (const [p, buf] of patched) if (!buf.equals(check.get(p))) throw new Error('Self-check: ' + p + ' is corrupted');
  for (const [marker, [key, n]] of Object.entries(MARKERS)) {
    const got = count(check, marker, key);
    if (got !== n) throw new Error(`Self-check: "${marker}" appears ${got} times, expected ${n}`);
  }
  console.log('Self-check passed:', output, fs.statSync(output).size, 'bytes');
}

function install() {
  for (const [file, bak] of [[ASAR_PATH, ASAR_BAK], [EXE_PATH, EXE_BAK]]) {
    if (fs.existsSync(bak)) console.log('Using existing original backup:', bak);
    else { fs.copyFileSync(file, bak, fs.constants.COPYFILE_EXCL); console.log('Backed up ->', bak); }
  }
  const staged = path.join(__dirname, 'app.asar.patched');
  build(ASAR_BAK, staged);

  // Fuse #4 = EnableEmbeddedAsarIntegrityValidation. Done first: it fails cleanly if Goose is running.
  const exe = fs.readFileSync(EXE_PATH);
  const sentinel = Buffer.from('dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX');
  const at = exe.indexOf(sentinel);
  if (at === -1) throw new Error('Electron fuse sentinel not found in Goose.exe');
  const fuse = at + sentinel.length + 2 + 4;
  if (exe[fuse] === 0x31) {
    exe[fuse] = 0x30;
    fs.writeFileSync(EXE_PATH, exe);
    console.log('Disabled the ASAR integrity fuse in', EXE_PATH);
  } else console.log('ASAR integrity fuse is already', String.fromCharCode(exe[fuse]));
  fs.copyFileSync(staged, ASAR_PATH);
  console.log('Installed ->', ASAR_PATH);
}

const opts = parseArgs(process.argv.slice(2));
if (opts.install) install();
else {
  console.log('SANDBOX BUILD: the installed Goose is not touched');
  build(opts.in, opts.out);
}
