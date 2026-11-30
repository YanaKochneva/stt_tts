// SPDX-License-Identifier: Apache-2.0
const $=id=>document.getElementById(id);
let recorder,stream,recording,previewURL;
let liveSocket=null,liveAudio=null,liveNode=null,liveSource=null,liveStream=null;
let liveFinal='',livePartial='',liveSpeaking=false,liveSilenceMs=0,liveSpeechMs=0,livePreRoll=null,liveStopping=false;
async function refresh(){try{const s=await(await fetch('/health')).json();const name=$('asrEngine').value,asr=s.asr_engines?.[name];$('status').textContent=`${({qwen:'Qwen ASR',gigaam:'GigaAM-v3'})[name]}: ${asr?(asr.installed?asr.state:'не установлен'):s.model_state} · ${s.busy?({tts:'идёт синтез',voice:'подготавливается голос',stt:'идёт распознавание'}[s.operation]||'сервис занят'):'сервис свободен'}`;}catch{$('status').textContent='Сервер недоступен';}}
$('asrEngine').onchange=refresh;
refresh();setInterval(refresh,5000);
async function transcribe(file){
 if(!file){$('message').textContent='Сначала выбери файл или запиши голос';return;}
 const form=new FormData();form.append('file',file);form.append('engine',$('asrEngine').value);
 $('send').disabled=$('sendRecording').disabled=true;$('message').textContent='Распознавание… Первая загрузка модели может занять время.';
 try{const response=await fetch('/api/transcribe',{method:'POST',body:form});
 const data=await response.json();if(!response.ok)throw new Error(data.error||JSON.stringify(data));
 $('result').value=data.text;$('message').textContent=`${data.model} · язык: ${data.language||'не определён'}. Аудио: ${data.duration_seconds} с; обработка: ${data.processing_seconds} с; устройство: ${data.device}.`;
 }catch(e){$('message').textContent=e.message;}finally{$('send').disabled=false;$('sendRecording').disabled=!recording;refresh();}
}
$('send').onclick=()=>transcribe($('file').files[0]);
$('record').onclick=async()=>{try{
 stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});
 const type=['audio/webm;codecs=opus','audio/mp4'].find(t=>MediaRecorder.isTypeSupported(t));
 recorder=new MediaRecorder(stream,type?{mimeType:type}:undefined);const parts=[];
 recorder.ondataavailable=e=>{if(e.data.size)parts.push(e.data);};
 recorder.onstop=()=>{recording=new File(parts,'recording',{type:recorder.mimeType});if(previewURL)URL.revokeObjectURL(previewURL);previewURL=URL.createObjectURL(recording);$('preview').src=previewURL;$('preview').hidden=false;$('sendRecording').disabled=false;stream.getTracks().forEach(t=>t.stop());};
 recorder.start();$('record').disabled=true;$('stop').disabled=false;$('message').textContent='Идёт запись…';
 }catch(e){stream?.getTracks().forEach(t=>t.stop());$('message').textContent=e.message;}};
$('stop').onclick=()=>{if(recorder?.state==='recording')recorder.stop();$('record').disabled=false;$('stop').disabled=true;};
$('sendRecording').onclick=()=>transcribe(recording);
function liveResult(){ $('result').value=liveFinal+(livePartial?(liveFinal?'\n':'')+livePartial:''); }
async function stopLiveAudio(){
 liveNode?.disconnect();liveSource?.disconnect();
 liveStream?.getTracks().forEach(t=>t.stop());
 if(liveAudio)await liveAudio.close().catch(()=>{});
 liveNode=liveSource=liveStream=liveAudio=null;
}
function finishLive(){
 stopLiveAudio();liveSocket=null;liveStopping=false;
 $('liveStart').disabled=false;$('liveStop').disabled=true;
 $('record').disabled=false;$('send').disabled=false;
}
function sendLiveChunk(event){
 if(!liveSocket||liveSocket.readyState!==WebSocket.OPEN||liveStopping)return;
 const {pcm,rms}=event.data;
 const voiced=rms>=0.012;
 if(!liveSpeaking){
  if(!voiced){livePreRoll=pcm;return;}
  liveSpeaking=true;liveSpeechMs=0;liveSilenceMs=0;
  if(livePreRoll)liveSocket.send(livePreRoll);
  livePreRoll=null;
 }
 liveSocket.send(pcm);
 liveSpeechMs+=200;
 liveSilenceMs=voiced?0:liveSilenceMs+200;
 if((liveSilenceMs>=800&&liveSpeechMs>=600)||liveSpeechMs>=25000){
  liveSocket.send(JSON.stringify({type:'flush'}));
  liveSpeaking=false;liveSilenceMs=liveSpeechMs=0;
 }
}
$('liveStart').onclick=async()=>{
 if(liveSocket)return;
 $('liveStart').disabled=true;$('record').disabled=true;$('send').disabled=true;
 liveFinal=livePartial='';liveResult();liveSpeaking=false;liveSilenceMs=liveSpeechMs=0;livePreRoll=null;liveStopping=false;
 try{
  const url=new URL('/api/stream',location.href);url.protocol=location.protocol==='https:'?'wss:':'ws:';
  const socket=new WebSocket(url);socket.binaryType='arraybuffer';liveSocket=socket;
  const ready=new Promise((resolve,reject)=>{
   const timer=setTimeout(()=>reject(new Error('Сервер не ответил на подключение')),15000);
   socket.onopen=()=>socket.send(JSON.stringify({type:'start',sample_rate:16000,engine:'qwen'}));
   socket.onmessage=e=>{try{
    const data=JSON.parse(e.data);
    if(data.type==='ready'){clearTimeout(timer);resolve();return;}
    if(data.type==='error'){clearTimeout(timer);$('message').textContent=data.error;reject(new Error(data.error));socket.close();return;}
    if(data.type==='partial'){livePartial=data.text||'';liveResult();$('message').textContent='Предварительный текст · '+data.audio_seconds+' с речи';}
    if(data.type==='final'){liveFinal+=(liveFinal?'\n':'')+(data.text||'');livePartial='';liveResult();$('message').textContent='Фраза распознана · обработка '+data.processing_seconds+' с';}
    if(data.type==='stopped'){socket.close();$('message').textContent='Живое распознавание завершено';}
   }catch(error){reject(error);}};
   socket.onerror=()=>{clearTimeout(timer);reject(new Error('Ошибка соединения с сервером'));};
   socket.onclose=()=>{clearTimeout(timer);if(liveSocket===socket){if(!liveStopping)$('message').textContent='Соединение прервано';finishLive();}};
  });
  await ready;
  liveStream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,channelCount:1}});
  liveAudio=new AudioContext();
  await liveAudio.audioWorklet.addModule('/pcm-worklet.js');
  liveSource=liveAudio.createMediaStreamSource(liveStream);
  liveNode=new AudioWorkletNode(liveAudio,'pcm-worklet');
  liveNode.port.onmessage=sendLiveChunk;
  const mute=liveAudio.createGain();mute.gain.value=0;
  liveSource.connect(liveNode);liveNode.connect(mute);mute.connect(liveAudio.destination);
  await liveAudio.resume();
  $('liveStop').disabled=false;$('message').textContent='Слушаю. Говорите — текст появится во время речи.';
 }catch(error){$('message').textContent=error.message;liveSocket?.close();finishLive();}
};
$('liveStop').onclick=async()=>{
 if(!liveSocket||liveStopping)return;
 liveStopping=true;$('liveStop').disabled=true;
 await stopLiveAudio();
 if(liveSocket.readyState===WebSocket.OPEN){
  liveSocket.send(JSON.stringify({type:'stop'}));
  $('message').textContent='Завершаю последнюю фразу…';
 }else finishLive();
};
$('copy').onclick=()=>navigator.clipboard.writeText($('result').value).catch(e=>{$('message').textContent=e.message;});
$('save').onclick=()=>{const url=URL.createObjectURL(new Blob([$ ('result').value],{type:'text/plain;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download='transcript.txt';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
window.addEventListener('beforeunload',()=>{stream?.getTracks().forEach(t=>t.stop());liveStream?.getTracks().forEach(t=>t.stop());liveSocket?.close();});

const v2History = [];
let v2Recorder, v2Stream, v2DialogPending = false;
async function v2Request(path, form) {
 const response = await fetch(path, {method:'POST', body:form});
 if (!response.ok) throw new Error((await response.json()).error || 'Ошибка сервера');
 return response;
}
function v2Play(id, audio) {
 const player = $(id);
 if (player.src.startsWith('blob:')) URL.revokeObjectURL(player.src);
 player.src = URL.createObjectURL(audio);
 player.hidden = false;
 player.play().catch(() => {});
}
function updateSpeechMode() {
 const clone = $('v2Mode').value === 'clone';
 $('v2Preset').hidden = clone;
 $('v2Clone').hidden = !clone;
}
$('v2Mode').onchange = updateSpeechMode;
updateSpeechMode();
const xmlText = value => value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const markup = $('v2Markup');
$('v2UseSsml').onchange = () => {
 $('v2MarkupTools').hidden = !$('v2UseSsml').checked;
 if (!markup.value) {
  markup.value = '<speak>\n' + xmlText($('v2Text').value) + '\n</speak>';
  markup.setSelectionRange(8, 8);
 }
};
const markupStatus = message => { $('v2MarkupStatus').textContent = message; };
function selectedWord() {
 const word = markup.value.slice(markup.selectionStart, markup.selectionEnd);
 if (!word.trim() || /[<>]/.test(word)) {
  markupStatus('Выделите слово или фразу без тегов.');
  return null;
 }
 return word;
}
function substitute(word, alias, start = markup.selectionStart, end = markup.selectionEnd) {
 markup.setRangeText('<sub alias="' + xmlText(alias) + '">' + word + '</sub>', start, end, 'end');
 $('v2StressChoices').replaceChildren();
 markupStatus('');
 markup.focus();
}
$('v2Sub').onclick = () => {
 const word = selectedWord(), alias = $('v2Alias').value.trim();
 if (!word) return;
 if (!alias) { markupStatus('Введите вариант произношения.'); return; }
 substitute(word, alias);
};
$('v2Stress').onclick = () => {
 const word = selectedWord(), choices = $('v2StressChoices');
 choices.replaceChildren();
 if (!word) return;
 if (!/^[а-яё-]+$/i.test(word)) { markupStatus('Выделите одно русское слово.'); return; }
 const positions = [...word.matchAll(/[аеёиоуыэюя]/gi)];
 if (!positions.length) { markupStatus('В выделенном слове нет гласных.'); return; }
 const start = markup.selectionStart, end = markup.selectionEnd, original = markup.value;
 for (const {index} of positions) {
  const alias = word.slice(0, index + 1) + '\u0301' + word.slice(index + 1);
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = alias;
  button.onclick = () => {
   if (markup.value !== original) { choices.replaceChildren(); markupStatus('Выделите слово заново.'); return; }
   substitute(word, alias, start, end);
  };
  choices.append(button);
 }
 markupStatus('Выберите ударную гласную.');
};
$('v2Break').onclick = () => {
 const pause = $('v2Pause');
 if (pause.value === '' || !pause.checkValidity()) { markupStatus('Укажите паузу от 0 до 10 000 мс.'); return; }
 markup.setRangeText('<break time="' + pause.value + 'ms"/>', markup.selectionEnd, markup.selectionEnd, 'end');
 markupStatus('');
 markup.focus();
};
$('v2Speak').onclick = async () => {
 const status = $('v2SpeechStatus'), form = new FormData();
 const useSsml = $('v2UseSsml').checked;
 const text = (useSsml ? markup : $('v2Text')).value.trim();
 if (useSsml) form.set('ssml','true');
 if (!text) { status.textContent = 'Введите текст.'; return; }
 form.set('text',text);
 const mode = $('v2Mode').value;
 form.set('mode',mode);
 if (mode === 'clone') {
  const sample = $('v2Reference').files[0], start = $('v2ReferenceStart');
  if (!sample) { status.textContent = 'Добавьте аудиообразец.'; return; }
  if (!start.checkValidity()) { start.reportValidity(); return; }
  form.set('reference',sample);
  form.set('reference_start',start.value || '0');
 } else {
  form.set('voice',$('v2Voice').value);
  form.set('intonation',$('v2Intonation').value);
 }
 $('v2Speak').disabled = true;
 status.textContent = 'Озвучиваю…';
 try {
  const result = await v2Request('/api/v2/speech',form);
  v2Play('v2SpeechAudio',await result.blob());
  $('v2Download').href = $('v2SpeechAudio').src;
  $('v2Download').hidden = false;
  status.textContent = 'Готово.';
 } catch (error) { status.textContent = error.message; }
 finally { $('v2Speak').disabled = false; }
};
$('v2Record').onclick = async () => {
 const status = $('v2DialogStatus');
 $('v2Record').disabled = true;
 try {
  v2Stream = await navigator.mediaDevices.getUserMedia({audio:true});
  v2Recorder = new MediaRecorder(v2Stream);
  const chunks = [];
  v2Recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
  v2Recorder.onstop = async () => {
   v2Stream.getTracks().forEach(track => track.stop());
   v2DialogPending = true;
   $('v2Reset').disabled = true;
   status.textContent = 'Распознаю реплику и готовлю ответ…';
   try {
    const form = new FormData();
    form.set('audio',new Blob(chunks,{type:v2Recorder.mimeType}),'turn.webm');
    form.set('history',JSON.stringify(v2History.slice(-12)));
    const result = await (await v2Request('/api/v2/dialog',form)).json();
    v2History.push({role:'user',content:result.text},{role:'assistant',content:result.answer});
    for (const line of ['Вы — '+result.text,'Ответ — '+result.answer]) {
     const row = document.createElement('p');
     row.textContent = line;
     $('v2History').append(row);
    }
    const samples = Uint8Array.from(atob(result.wav),character=>character.charCodeAt(0));
    v2Play('v2DialogAudio',new Blob([samples],{type:'audio/wav'}));
    status.textContent = 'Можно записать следующую реплику.';
   } catch (error) { status.textContent = error.message; }
   finally { v2DialogPending = false; $('v2Record').disabled = $('v2Reset').disabled = false; }
  };
  v2Recorder.start();
  $('v2Send').disabled = false;
  status.textContent = 'Идёт запись.';
 } catch (error) {
  v2Stream?.getTracks().forEach(track => track.stop());
  status.textContent = error.message;
  $('v2Record').disabled = false;
 }
};
$('v2Send').onclick = () => {
 $('v2Send').disabled = true;
 if (v2Recorder?.state === 'recording') v2Recorder.stop();
};
$('v2Reset').onclick = () => {
 if (v2DialogPending) return;
 v2History.length = 0;
 $('v2History').replaceChildren();
 const player = $('v2DialogAudio');
 player.pause();
 if (player.src.startsWith('blob:')) URL.revokeObjectURL(player.src);
 player.removeAttribute('src');
 player.hidden = true;
 $('v2DialogStatus').textContent = '';
};


let speakerResultUrl;
$('speakerSend').onclick = async () => {
 const file = $('speakerFile').files[0], status = $('speakerStatus');
 if (!file) { status.textContent = 'Выберите запись.'; return; }
 if (file.size > 64 * 1024 * 1024) { status.textContent = 'Запись должна быть не больше 64 МиБ.'; return; }
 const form = new FormData();
 form.set('audio', file);
 $('speakerSend').disabled = true;
 $('speakerSegments').replaceChildren();
 $('speakerDownload').hidden = true;
 status.textContent = 'Определяю спикеров…';
 try {
  const {segments, rttm} = await (await v2Request('/api/v2/speakers', form)).json();
  const names = new Map();
  for (const segment of segments) {
   if (!names.has(segment.speaker)) names.set(segment.speaker, names.size + 1);
   const row = document.createElement('li');
   row.textContent = `Спикер ${names.get(segment.speaker)} · ${segment.start.toFixed(2)}–${segment.end.toFixed(2)} с`;
   $('speakerSegments').append(row);
  }
  status.textContent = segments.length ? `Спикеров: ${names.size} · интервалов: ${segments.length}` : 'Речь не обнаружена.';
  if (speakerResultUrl) URL.revokeObjectURL(speakerResultUrl);
  speakerResultUrl = URL.createObjectURL(new Blob([rttm], {type:'text/plain'}));
  $('speakerDownload').href = speakerResultUrl;
  $('speakerDownload').hidden = !segments.length;
 } catch (error) { status.textContent = error.message; }
 finally { $('speakerSend').disabled = false; refresh(); }
};

const tabs = document.querySelectorAll('nav [data-pane]');
for (const tab of tabs) {
 tab.onclick = () => {
  for (const item of tabs) {
   const active = item === tab;
   item.setAttribute('aria-pressed', String(active));
   $(item.dataset.pane).hidden = !active;
  }
 };
}
