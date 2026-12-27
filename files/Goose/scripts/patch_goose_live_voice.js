const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { execFileSync } = require('child_process');

const GOOSE_DIR = process.env.GOOSE_DIR || path.join(process.env.LOCALAPPDATA || path.join(require('os').homedir(), 'AppData', 'Local'), 'Programs', 'Goose');
const ASAR_PATH = path.join(GOOSE_DIR, 'resources', 'app.asar');
const ASAR_BAK = ASAR_PATH + '.bak-before-livevoice';
const EXE_PATH = path.join(GOOSE_DIR, 'Goose.exe');
const EXE_BAK = EXE_PATH + '.bak-before-livevoice';

// 1. Backups (never overwrite existing original backups)
if (!fs.existsSync(ASAR_BAK)) {
  fs.copyFileSync(ASAR_PATH, ASAR_BAK);
  console.log('Backed up app.asar ->', ASAR_BAK);
} else {
  console.log('Using existing original backup:', ASAR_BAK);
}
if (!fs.existsSync(EXE_BAK)) {
  fs.copyFileSync(EXE_PATH, EXE_BAK);
  console.log('Backed up Goose.exe ->', EXE_BAK);
} else {
  console.log('Using existing original backup:', EXE_BAK);
}

// 2. Read original app.asar from backup (idempotent!)
const origBuf = fs.readFileSync(ASAR_BAK);
const origU0 = origBuf.readUInt32LE(0);
const origU1 = origBuf.readUInt32LE(4);
const origU2 = origBuf.readUInt32LE(8);
const origU3 = origBuf.readUInt32LE(12);
console.log('Original ASAR pickle header:', { origU0, origU1, origU2, origU3 });
const origHeader = JSON.parse(origBuf.slice(16, 16 + origU3).toString('utf8'));
const origBase = 8 + origU1;

// Extract all files into memory map
const fileMap = new Map();
function collectFiles(node, prefix) {
  for (const [name, v] of Object.entries(node.files || {})) {
    const p = prefix ? prefix + '/' + name : name;
    if (v.files) {
      collectFiles(v, p);
    } else if (!v.unpacked) {
      const off = Number(v.offset);
      fileMap.set(p, origBuf.slice(origBase + off, origBase + off + v.size));
    }
  }
}
collectFiles(origHeader, '');
console.log('Collected files from app.asar:', fileMap.size);

// 3. Patch .vite/build/main.cjs
const MAIN_KEY = '.vite/build/main.cjs';
let mainJs = fileMap.get(MAIN_KEY).toString('utf8');
const mainAnchor = 'l.app.whenReady().then(async()=>{try{await Ev()}';
if (!mainJs.includes(mainAnchor)) {
  throw new Error('Could not find whenReady anchor in main.cjs');
}
const bridgeLauncher =
  'try{const __cp=require("child_process"),__fs=require("fs"),__py="C:\\\\AI\\\\goose-voice\\\\.venv\\\\Scripts\\\\pythonw.exe",__br="C:\\\\AI\\\\goose-voice\\\\live_bridge.py";if(__fs.existsSync(__py)&&__fs.existsSync(__br)){const __p=__cp.spawn(__py,[__br],{detached:!0,stdio:"ignore",windowsHide:!0});__p.unref()}}catch(__e){console.warn("[LocalLiveVoice] bridge spawn failed:",__e)}';
mainJs = mainJs.replace(
  mainAnchor,
  'l.app.whenReady().then(async()=>{' + bridgeLauncher + 'try{await Ev()}'
);
fileMap.set(MAIN_KEY, Buffer.from(mainJs, 'utf8'));
console.log('Patched', MAIN_KEY);

// 4. Patch .vite/renderer/main_window/assets/App-Bqk3oXrL.js
const APP_KEY = '.vite/renderer/main_window/assets/App-Bqk3oXrL.js';
let appJs = fileMap.get(APP_KEY).toString('utf8');

// 4A. Patch CL(e) availability check
const clAnchor = 'async function CL(e){let{goose:t}=await Je();return t.sessionLiveVoiceAvailability_unstable(e?{sessionId:e}:{})}';
if (!appJs.includes(clAnchor)) throw new Error('Anchor CL not found');
const clReplacement = `async function CL(e){for(let t=0;t<3;t++){try{let n=await fetch("http://127.0.0.1:18765/health",{signal:AbortSignal.timeout(1500)});if(n.ok){let r=await n.json();if(r&&r.ok)return{status:"ready",message:"Локальный Live Voice (Whisper + Piper)"}}}catch{}if(t<2)await new Promise(n=>setTimeout(n,1e3))}return{status:"unavailable",message:"Локальный голосовой мост (127.0.0.1:18765) не запущен"}}`;
appJs = appJs.replace(clAnchor, clReplacement);

// 4B. Patch bwe session registration
const bweAnchor = 'Te=(0,L.useCallback)(e=>de({msg:e,images:[]}),[de]),Ee=M!==void 0,Oe=M?.session_type===`sub_agent`,ke=ce!==rn.Idle;';
if (!appJs.includes(bweAnchor)) throw new Error('Anchor bwe not found');
const bweReplacement =
  bweAnchor +
  '(0,L.useEffect)(()=>{let _m=window.__localLiveVoiceSessions||(window.__localLiveVoiceSessions={});_m[t]={submit:e=>de({msg:e,images:[]}),getState:()=>({isIdle:ce===rn.Idle,chatState:ce,messages:N,extractText:e=>{try{return Kn(e).textContent||""}catch{return""}}})}},[t,de,ce,N]),(0,L.useEffect)(()=>()=>{let _m=window.__localLiveVoiceSessions;_m&&delete _m[t]},[t]);';
appJs = appJs.replace(bweAnchor, bweReplacement);

// 4C. Replace mpe() with Local Live Voice hook
const mpeStart = 'function mpe(){';
const mpeEnd = 'return{activeSessionId:EL(n)?e:null,liveVoiceSessionId:e,phase:n,muted:i,start:d,stop:p,toggleMute:f}}';
const sIdx = appJs.indexOf(mpeStart);
const eIdx = appJs.indexOf(mpeEnd, sIdx);
if (sIdx === -1 || eIdx === -1) throw new Error('Anchor mpe not found');

const localMpe = `function mpe(){
  let [e,t]=(0,L.useState)(null),
      [n,r]=(0,L.useState)("idle"),
      [i,a]=(0,L.useState)(!1),
      o=(0,L.useRef)(!1),
      s=(0,L.useRef)(null);

  const BRIDGE="http://127.0.0.1:18765";

  const setPill=(label,dotColor,onStopCb)=>{
    try{
      let el=document.getElementById("goose-local-live-voice-pill");
      if(!label){el&&el.remove();return}
      if(!el){
        el=document.createElement("div");
        el.id="goose-local-live-voice-pill";
        Object.assign(el.style,{
          position:"fixed",bottom:"86px",left:"50%",transform:"translateX(-50%)",
          zIndex:"99999",display:"flex",alignItems:"center",gap:"8px",
          padding:"6px 14px",borderRadius:"9999px",
          background:"rgba(20,20,24,0.92)",color:"#f4f4f5",
          border:"1px solid rgba(255,255,255,0.14)",
          boxShadow:"0 8px 24px rgba(0,0,0,0.35)",
          fontSize:"12px",fontFamily:"system-ui,sans-serif",
          backdropFilter:"blur(8px)",pointerEvents:"auto"
        });
        document.body.appendChild(el);
      }
      el.innerHTML="";
      let dot=document.createElement("span");
      Object.assign(dot.style,{width:"8px",height:"8px",borderRadius:"50%",background:dotColor||"#22c55e",display:"inline-block"});
      let txt=document.createElement("span");
      txt.textContent=label;
      el.appendChild(dot);
      el.appendChild(txt);
      if(onStopCb){
        let btn=document.createElement("button");
        btn.textContent="\u2715";
        Object.assign(btn.style,{marginLeft:"6px",background:"transparent",border:"none",color:"#a1a1aa",cursor:"pointer",fontSize:"12px",padding:"0 2px"});
        btn.onclick=onStopCb;
        el.appendChild(btn);
      }
    }catch{}
  };

  const encodeWav16k=(chunks,inRate)=>{
    let total=0;for(let c of chunks)total+=c.length;
    let merged=new Float32Array(total),pos=0;
    for(let c of chunks){merged.set(c,pos);pos+=c.length}
    let outLen=inRate===16000?total:Math.max(1,Math.round(total*16000/inRate));
    let out=new Int16Array(outLen);
    if(inRate===16000){
      for(let k=0;k<total;k++){let v=Math.max(-1,Math.min(1,merged[k]));out[k]=v<0?v*32768:v*32767}
    }else{
      let ratio=inRate/16000;
      for(let k=0;k<outLen;k++){
        let idx=k*ratio,i0=Math.floor(idx),i1=Math.min(total-1,i0+1),frac=idx-i0;
        let v=merged[i0]*(1-frac)+merged[i1]*frac;
        v=Math.max(-1,Math.min(1,v));
        out[k]=v<0?v*32768:v*32767;
      }
    }
    let buf=new ArrayBuffer(44+out.length*2),dv=new DataView(buf);
    const ws=(off,str)=>{for(let k=0;k<str.length;k++)dv.setUint8(off+k,str.charCodeAt(k))};
    ws(0,"RIFF");dv.setUint32(4,36+out.length*2,!0);ws(8,"WAVE");
    ws(12,"fmt ");dv.setUint32(16,16,!0);dv.setUint16(20,1,!0);dv.setUint16(22,1,!0);
    dv.setUint32(24,16000,!0);dv.setUint32(28,32000,!0);dv.setUint16(32,2,!0);dv.setUint16(34,16,!0);
    ws(36,"data");dv.setUint32(40,out.length*2,!0);
    for(let k=0;k<out.length;k++)dv.setInt16(44+k*2,out[k],!0);
    return buf;
  };

  const cleanup=st=>{
    if(!st||st.stopped)return;
    st.stopped=!0;
    try{st.abort&&st.abort.abort()}catch{}
    try{st.playSource&&st.playSource.stop()}catch{}
    try{st.proc&&st.proc.disconnect()}catch{}
    try{st.src&&st.src.disconnect()}catch{}
    try{st.gain&&st.gain.disconnect()}catch{}
    try{st.ctx&&st.ctx.close()}catch{}
    try{st.stream&&st.stream.getTracks().forEach(tr=>tr.stop())}catch{}
    setPill(null);
  };

  const p=(0,L.useCallback)(async()=>{
    let st=s.current;
    s.current=null;
    if(st){cleanup(st)}
    o.current=!1;a(!1);t(null);r("idle");
  },[]);

  (0,L.useEffect)(()=>()=>{let st=s.current;s.current=null;st&&cleanup(st)},[]);

  const listenOnce=(st)=>new Promise(resolve=>{
    if(st.stopped){resolve(null);return}
    let ctx=st.ctx,sr=ctx.sampleRate;
    let src=ctx.createMediaStreamSource(st.stream);
    let proc=ctx.createScriptProcessor(4096,1,1);
    let gain=ctx.createGain();gain.gain.value=0;
    st.src=src;st.proc=proc;st.gain=gain;

    let preRoll=[],chunks=[],speaking=!1,speechMs=0,silenceMs=0;
    let chunkMs=(4096/sr)*1000;
    let done=!1;

    const finish=(result)=>{
      if(done)return;done=!0;
      st.abort.signal.removeEventListener("abort",onAbort);
      try{proc.onaudioprocess=null;proc.disconnect();src.disconnect();gain.disconnect()}catch{}
      st.proc=null;st.src=null;st.gain=null;
      resolve(result);
    };
    const onAbort=()=>finish(null);
    st.abort.signal.addEventListener("abort",onAbort,{once:!0});

    setPill(o.current?"Live Voice: микрофон выкл":"Live Voice: слушаю...",o.current?"#71717a":"#22c55e",()=>void p());

    proc.onaudioprocess=ev=>{
      if(done||st.stopped)return;
      let inp=ev.inputBuffer.getChannelData(0);
      if(o.current){
        if(speaking){speaking=!1;chunks=[];speechMs=0;silenceMs=0}
        return;
      }
      let sum=0;for(let k=0;k<inp.length;k++)sum+=inp[k]*inp[k];
      let rms=Math.sqrt(sum/inp.length);
      let copy=new Float32Array(inp);

      if(!speaking){
        preRoll.push(copy);
        if(preRoll.length>5)preRoll.shift();
        if(rms>=0.015){
          speaking=!0;
          chunks=preRoll.slice();
          preRoll=[];
          speechMs=chunkMs;
          silenceMs=0;
          setPill("Live Voice: слушаю речь...", "#ef4444", ()=>void p());
        }
      }else{
        chunks.push(copy);
        if(rms>=0.012){
          speechMs+=chunkMs;
          silenceMs=0;
        }else{
          silenceMs+=chunkMs;
        }
        let totalMs=chunks.length*chunkMs;
        if((silenceMs>=1350&&speechMs>=300)||totalMs>=25000){
          finish(encodeWav16k(chunks,sr));
        }
      }
    };

    src.connect(proc);
    proc.connect(gain);
    gain.connect(ctx.destination);
  });

  const waitForReply=async(st,sessionId,prevCount)=>{
    const sleep=ms=>new Promise(res=>{
      let tid=setTimeout(res,ms);
      st.abort.signal.addEventListener("abort",()=>{clearTimeout(tid);res()},{once:!0});
    });
    const getSess=()=>window.__localLiveVoiceSessions&&window.__localLiveVoiceSessions[sessionId];
    let started=!1,t0=Date.now();
    while(!st.stopped&&Date.now()-t0<8000){
      let sess=getSess();
      if(sess){
        let gs=sess.getState();
        if(!gs.isIdle||gs.messages.length>prevCount){started=!0;break}
      }
      await sleep(150);
    }
    if(st.stopped)return "";
    while(!st.stopped){
      let sess=getSess();
      if(sess){
        let gs=sess.getState();
        if(gs.isIdle&&started)break;
        if(!gs.isIdle)started=!0;
      }
      await sleep(200);
    }
    if(st.stopped)return "";
    await sleep(300);
    let sess=getSess();
    if(!sess)return "";
    let gs=sess.getState();
    let parts=[];
    for(let k=prevCount;k<gs.messages.length;k++){
      let m=gs.messages[k];
      if(m&&m.role==="assistant"&&m.metadata?.userVisible!==!1){
        let txt=(gs.extractText(m)||"").trim();
        if(txt)parts.push(txt);
      }
    }
    return parts.join(" ").trim();
  };

  const playWav=(st,arrayBuf)=>new Promise(async resolve=>{
    if(st.stopped){resolve();return}
    try{
      if(st.ctx.state==="suspended")await st.ctx.resume();
      let audioBuf=await st.ctx.decodeAudioData(arrayBuf.slice(0));
      if(st.stopped){resolve();return}
      let source=st.ctx.createBufferSource();
      source.buffer=audioBuf;
      source.connect(st.ctx.destination);
      st.playSource=source;
      const done=()=>{st.playSource=null;st.abort.signal.removeEventListener("abort",onAbort);resolve()};
      const onAbort=()=>{try{source.stop()}catch{}done()};
      st.abort.signal.addEventListener("abort",onAbort,{once:!0});
      source.onended=done;
      source.start(0);
    }catch(err){
      console.warn("[LocalLiveVoice] audio playback error:",err);
      resolve();
    }
  });

  const d=(0,L.useCallback)(async(sessionId)=>{
    if(s.current)return;
    t(sessionId);o.current=!1;a(!1);r("connecting");
    setPill("Live Voice: подключение...","#f59e0b",()=>void p());
    let st={sessionId,stopped:!1,abort:new AbortController,stream:null,ctx:null,proc:null,src:null,gain:null,playSource:null};
    s.current=st;
    try{
      let hr=await fetch(BRIDGE+"/health",{signal:st.abort.signal});
      if(!hr.ok)throw Error("Bridge unavailable");
      let stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:!0,noiseSuppression:!0,autoGainControl:!0}});
      if(st.stopped){stream.getTracks().forEach(tr=>tr.stop());return}
      st.stream=stream;
      st.ctx=new (window.AudioContext||window.webkitAudioContext)();
      if(st.ctx.state==="suspended")await st.ctx.resume();
      r("live");

      while(!st.stopped&&s.current===st){
        let wavBuf=await listenOnce(st);
        if(st.stopped||!wavBuf)break;

        setPill("Live Voice: распознаю (Whisper)...","#f59e0b",()=>void p());
        let sttResp=await fetch(BRIDGE+"/stt",{method:"POST",headers:{"Content-Type":"audio/wav"},body:wavBuf,signal:st.abort.signal});
        if(!sttResp.ok)continue;
        let sttData=await sttResp.json();
        let text=(sttData&&sttData.text||"").trim();
        if(!text)continue;

        let sess=null;
        for(let w=0;w<20&&!st.stopped;w++){
          sess=window.__localLiveVoiceSessions&&window.__localLiveVoiceSessions[sessionId];
          if(sess)break;
          await new Promise(res=>setTimeout(res,150));
        }
        if(!sess||st.stopped)break;

        setPill("Live Voice: Goose думает...","#3b82f6",()=>void p());
        let prevCount=sess.getState().messages.length;
        sess.submit(text);

        let reply=await waitForReply(st,sessionId,prevCount);
        if(st.stopped||!reply)continue;

        setPill("Live Voice: говорю (Piper)...","#a855f7",()=>void p());
        let ttsResp=await fetch(BRIDGE+"/tts",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({text:reply}),signal:st.abort.signal});
        if(!ttsResp.ok||st.stopped)continue;
        let ttsWav=await ttsResp.arrayBuffer();
        if(st.stopped)break;
        await playWav(st,ttsWav);
      }
    }catch(err){
      if(!st.stopped){
        console.error("[LocalLiveVoice] error:",err);
        if(s.current===st){s.current=null;cleanup(st);a(!1);r("error")}
      }
    }
  },[p]);

  const f=(0,L.useCallback)(()=>{
    let st=s.current;
    if(st&&!st.stopped){
      o.current=!o.current;
      a(o.current);
      setPill(o.current?"Live Voice: микрофон выкл":"Live Voice: слушаю...",o.current?"#71717a":"#22c55e",()=>void p());
    }
  },[p]);

  return{activeSessionId:EL(n)?e:null,liveVoiceSessionId:e,phase:n,muted:i,start:d,stop:p,toggleMute:f};
}`;

appJs = appJs.slice(0, sIdx) + localMpe + appJs.slice(eIdx + mpeEnd.length);
fileMap.set(APP_KEY, Buffer.from(appJs, 'utf8'));
console.log('Patched', APP_KEY);


// 4D. Auto-start llama-swap before any chat submit (typed or voice) and before edits
const submitAnchor = 'g=(0,L.useCallback)(async(t,n)=>{await Le.submitMessage(t,n,{getCurrentSnapshot:()=>t===e?m():ii.getSnapshot(t),onFinish:h})},[m,h,e])';
if (!appJs.includes(submitAnchor)) throw new Error('submit anchor not found');
appJs = appJs.replace(submitAnchor, 'g=(0,L.useCallback)(async(t,n)=>{try{await fetch("http://127.0.0.1:18765/ensure-llm",{method:"POST"})}catch{}await Le.submitMessage(t,n,{getCurrentSnapshot:()=>t===e?m():ii.getSnapshot(t),onFinish:h})},[m,h,e])');
const updateAnchor = 'await Le.updateMessage(e,t,n,r,i,{getCurrentSnapshot:m,onFinish:h})';
if (!appJs.includes(updateAnchor)) throw new Error('update anchor not found');
appJs = appJs.replace(updateAnchor, 'await (async()=>{try{await fetch("http://127.0.0.1:18765/ensure-llm",{method:"POST"})}catch{}})(),Le.updateMessage(e,t,n,r,i,{getCurrentSnapshot:m,onFinish:h})');

// 4E. Live Voice start also ensures llama-swap
const lvHealth = 'let hr=await fetch(BRIDGE+"/health",{signal:st.abort.signal});';
if (!appJs.includes(lvHealth)) throw new Error('live voice health anchor not found');
appJs = appJs.replace(lvHealth, lvHealth + 'setPill("Live Voice: запускаю llama-swap...","#f59e0b",()=>void p());try{await fetch(BRIDGE+"/ensure-llm",{method:"POST",signal:st.abort.signal})}catch{}');
const lvSubmit = 'sess.submit(text);';
if (!appJs.includes(lvSubmit)) throw new Error('voice submit anchor not found');
appJs = appJs.replace(lvSubmit, 'try{await fetch(BRIDGE+"/ensure-llm",{method:"POST",signal:st.abort.signal})}catch{}sess.submit(text);');

// 4F. Unload LLM button, mounted from the app-level live voice hook
const mpeHead = 'function mpe(){';
if (!appJs.includes(mpeHead)) throw new Error('mpe head not found');
const unloadUi = [
'function mpe(){',
'  (0,L.useEffect)(()=>{',
'    if(document.getElementById("goose-unload-llm-btn")) return;',
'    const btn=document.createElement("button");',
'    btn.id="goose-unload-llm-btn";',
'    btn.type="button";',
'    btn.textContent="Выгрузить LLM";',
'    btn.title="Выгрузить модель из RAM/VRAM. Goose останется открыт. Следующее сообщение снова запустит llama-swap.";',
'    Object.assign(btn.style,{',
'      position:"fixed",top:"10px",right:"118px",zIndex:"99998",',
'      padding:"4px 10px",borderRadius:"9999px",',
'      background:"rgba(24,24,28,0.92)",color:"#e4e4e7",',
'      border:"1px solid rgba(255,255,255,0.16)",',
'      fontSize:"12px",fontFamily:"system-ui,sans-serif",',
'      cursor:"pointer",boxShadow:"0 4px 14px rgba(0,0,0,0.28)"',
'    });',
'    const toast=(msg,ok)=>{',
'      let t=document.getElementById("goose-unload-llm-toast");',
'      if(!t){',
'        t=document.createElement("div");',
'        t.id="goose-unload-llm-toast";',
'        Object.assign(t.style,{',
'          position:"fixed",top:"42px",right:"118px",zIndex:"99998",',
'          padding:"6px 12px",borderRadius:"10px",',
'          background:"rgba(24,24,28,0.95)",color:"#f4f4f5",',
'          border:"1px solid rgba(255,255,255,0.14)",',
'          fontSize:"12px",fontFamily:"system-ui,sans-serif",',
'          boxShadow:"0 6px 18px rgba(0,0,0,0.3)",maxWidth:"280px"',
'        });',
'        document.body.appendChild(t);',
'      }',
'      t.textContent=msg;',
'      t.style.borderColor=ok?"rgba(34,197,94,0.6)":"rgba(239,68,68,0.6)";',
'      clearTimeout(t._hide);',
'      t._hide=setTimeout(()=>{t.remove()},3500);',
'    };',
'    btn.onclick=async()=>{',
'      btn.disabled=true;',
'      btn.textContent="Выгружаю...";',
'      try{',
'        const r=await fetch("http://127.0.0.1:18765/unload-llm",{method:"POST"});',
'        const j=await r.json();',
'        if(j&&j.ok) toast("Модель выгружена — RAM/VRAM свободны", true);',
'        else toast("Не удалось выгрузить модель", false);',
'      }catch(e){',
'        toast("Голосовой мост не ответил", false);',
'      }',
'      btn.disabled=false;',
'      btn.textContent="Выгрузить LLM";',
'    };',
'    document.body.appendChild(btn);',
'    return ()=>{btn.remove()};',
'  },[]);',
''
].join('\n');
appJs = appJs.replace(mpeHead, unloadUi);
fileMap.set(APP_KEY, Buffer.from(appJs, 'utf8'));
console.log('Added llama-swap autostart, voice ensure, and unload button');

// 5. Syntax-check both patched JS files with node --check!
const tmpMain = 'C:\\AI\\goose-voice\\_check_main.cjs';
const tmpApp = 'C:\\AI\\goose-voice\\_check_app.mjs';
fs.writeFileSync(tmpMain, mainJs, 'utf8');
fs.writeFileSync(tmpApp, appJs, 'utf8');
execFileSync(process.execPath, ['--check', tmpMain]);
execFileSync(process.execPath, ['--check', tmpApp]);
console.log('Syntax check PASSED for both main.cjs and App-Bqk3oXrL.js!');

// 6. Rebuild ASAR with updated sizes, offsets, and SHA256 integrity blocks
const BLOCK_SIZE = 4 * 1024 * 1024;
function calcIntegrity(buf) {
  const hash = crypto.createHash('sha256').update(buf).digest('hex');
  const blocks = [];
  if (buf.length === 0) {
    blocks.push(hash);
  } else {
    for (let off = 0; off < buf.length; off += BLOCK_SIZE) {
      blocks.push(crypto.createHash('sha256').update(buf.subarray(off, Math.min(buf.length, off + BLOCK_SIZE))).digest('hex'));
    }
  }
  return { algorithm: 'SHA256', hash, blockSize: BLOCK_SIZE, blocks };
}

const dataChunks = [];
let curOffset = 0;
function rebuildHeader(node, prefix) {
  const out = { files: {} };
  for (const [name, v] of Object.entries(node.files || {})) {
    const p = prefix ? prefix + '/' + name : name;
    if (v.files) {
      out.files[name] = rebuildHeader(v, p);
    } else if (v.unpacked) {
      out.files[name] = { ...v };
    } else {
      const buf = fileMap.get(p);
      const entry = {
        size: buf.length,
        offset: String(curOffset),
        integrity: calcIntegrity(buf),
      };
      if (v.executable) entry.executable = true;
      out.files[name] = entry;
      dataChunks.push(buf);
      curOffset += buf.length;
    }
  }
  return out;
}

const newHeader = rebuildHeader(origHeader, '');
const headerJsonBuf = Buffer.from(JSON.stringify(newHeader), 'utf8');
const paddedJsonLen = (headerJsonBuf.length + 3) & ~3;
const padBuf = Buffer.alloc(paddedJsonLen - headerJsonBuf.length);
const picklePrefix = Buffer.alloc(16);
picklePrefix.writeUInt32LE(4, 0);
picklePrefix.writeUInt32LE(paddedJsonLen + 8, 4);
picklePrefix.writeUInt32LE(paddedJsonLen + 4, 8);
picklePrefix.writeUInt32LE(headerJsonBuf.length, 12);

const newAsar = Buffer.concat([picklePrefix, headerJsonBuf, padBuf, ...dataChunks]);
const stagedAsar = 'C:\\AI\\goose-voice\\app.asar.patched';
fs.writeFileSync(stagedAsar, newAsar);
console.log('Wrote staged ASAR:', stagedAsar, 'bytes:', newAsar.length);

// Self-verify staged ASAR
const vBuf = fs.readFileSync(stagedAsar);
const vHdrLen = vBuf.readUInt32LE(12);
const vHdr = JSON.parse(vBuf.slice(16, 16 + vHdrLen).toString('utf8'));
const vBase = 8 + vBuf.readUInt32LE(4);
const appEntry = vHdr.files['.vite'].files.renderer.files.main_window.files.assets.files['App-Bqk3oXrL.js'];
const extractedApp = vBuf.slice(vBase + Number(appEntry.offset), vBase + Number(appEntry.offset) + appEntry.size).toString('utf8');
if (!extractedApp.includes('goose-local-live-voice-pill')) throw new Error('ASAR self-verify failed!');
if (!extractedApp.includes('goose-unload-llm-btn')) throw new Error('ASAR self-verify missing unload button');
if (!extractedApp.includes('/ensure-llm')) throw new Error('ASAR self-verify missing ensure-llm');
console.log('ASAR self-verify PASSED!');

// 7. Install patched app.asar and flip Electron ASAR integrity fuse (#4) in Goose.exe
fs.copyFileSync(stagedAsar, ASAR_PATH);
console.log('Installed patched app.asar ->', ASAR_PATH);

const exeBuf = fs.readFileSync(EXE_BAK);
const sentinel = Buffer.from('dL7pKGdnNz796PbbjQWNKmHXBZaB9tsX');
const fIdx = exeBuf.indexOf(sentinel);
if (fIdx === -1) throw new Error('Electron fuse sentinel not found in Goose.exe');
const fuseOffset = fIdx + sentinel.length + 2 + 4; // fuse #4 = EnableEmbeddedAsarIntegrityValidation
if (exeBuf[fuseOffset] !== 0x31) {
  console.log('Fuse #4 was already:', String.fromCharCode(exeBuf[fuseOffset]));
} else {
  exeBuf[fuseOffset] = 0x30; // '0' = DISABLED
  fs.writeFileSync(EXE_PATH, exeBuf);
  console.log('Flipped EnableEmbeddedAsarIntegrityValidation fuse (1 -> 0) in', EXE_PATH);
}
