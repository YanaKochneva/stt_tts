// SPDX-License-Identifier: Apache-2.0
const el=id=>document.getElementById(id);
let socket=null,mic=null,context=null,source=null,node=null,playingURL=null,playbackSource=null;
let fallbackAudio=null,lastReplyBlob=null;
let streamReply=null,audioQueue=Promise.resolve();
const streamSources=new Set();
let sessionTimer=null,sessionEndsAt=0,sessionExpired=false,dialogError=false;
let speaking=false,speechMs=0,silenceMs=0,turnMs=0,waiting=false,stopping=false,lastChunkAt=0;
const status=text=>el('dialogStatus').textContent=text;
const micOptions=()=>({audio:{echoCancellation:true,noiseSuppression:true,channelCount:1,
 ...(el('dialogMicSelect').value?{deviceId:{exact:el('dialogMicSelect').value}}:{})}});
function meter(rms){
 const percent=Math.min(100,Math.round(rms*1200));
 el('dialogMeter').value=percent;
 el('dialogLevel').textContent=percent+'%';
}
async function refreshDevices(){
 try{
  const current=el('dialogMicSelect').value;
  const devices=(await navigator.mediaDevices.enumerateDevices()).filter(d=>d.kind==='audioinput');
  el('dialogMicSelect').replaceChildren(new Option('Системный по умолчанию',''),
   ...devices.map((d,i)=>new Option(d.label||`Микрофон ${i+1}`,d.deviceId)));
  if([...el('dialogMicSelect').options].some(o=>o.value===current))el('dialogMicSelect').value=current;
 }catch{}
}
function friendlyError(error){
 const message=String(error?.message||error);
 if(error?.name==='NotAllowedError'||/permission denied|not allowed|доступ.*микрофон/i.test(message))
  return 'Доступ к микрофону запрещён браузером или Windows. Разрешите микрофон для этой страницы и для настольных приложений в Параметры Windows → Конфиденциальность и безопасность → Микрофон, затем обновите страницу. Если страница открыта во встроенном браузере, попробуйте Chrome или Edge.';
 if(error?.name==='NotFoundError')return 'Микрофон не найден. Подключите его и проверьте устройство ввода Windows.';
 if(error?.name==='NotReadableError')return 'Микрофон занят или недоступен. Закройте приложение, которое его использует, и повторите попытку.';
 return message;
}
const add=(who,text)=>{const p=document.createElement('p');const b=document.createElement('strong');b.textContent=who+': ';p.append(b,document.createTextNode(text));el('dialogHistory').append(p);p.scrollIntoView({block:'nearest'});};

async function releaseAudio(){
 for(const src of streamSources){try{src.onended=null;src.stop();}catch{}src.disconnect();}
 streamSources.clear();streamReply=null;audioQueue=Promise.resolve();
 if(playbackSource){try{playbackSource.onended=null;playbackSource.stop();}catch{}playbackSource.disconnect();playbackSource=null;}
 fallbackAudio?.pause();fallbackAudio=null;
 if(playingURL)URL.revokeObjectURL(playingURL);playingURL=null;lastReplyBlob=null;
 el('dialogReplay').hidden=true;
 node?.disconnect();source?.disconnect();mic?.getTracks().forEach(t=>{t.onended=null;t.stop();});
 if(context)await context.close().catch(()=>{});
 node=source=mic=context=null;
}
function finish(){
 if(sessionTimer)clearInterval(sessionTimer);sessionTimer=null;sessionEndsAt=0;
 releaseAudio();socket=null;waiting=false;stopping=false;
 el('dialogStart').disabled=false;el('dialogStop').disabled=true;el('dialogSend').disabled=true;
 meter(0);
}
function resetExpired(){
 sessionExpired=true;
 el('dialogHistory').replaceChildren();el('dialogPartial').textContent='';
 socket?.close();finish();
 el('dialogRemaining').textContent='Сессия завершена';
 status('Пять минут истекли. История диалога сброшена. Нажмите «Начать диалог» для новой беседы.');
}
function updateTimer(){
 if(!sessionEndsAt)return;
 const seconds=Math.max(0,Math.ceil((sessionEndsAt-Date.now())/1000));
 el('dialogRemaining').textContent=`До сброса диалога: ${Math.floor(seconds/60)}:${String(seconds%60).padStart(2,'0')}`;
 if(seconds===0)resetExpired();
}
function flush(){
 if(!socket||socket.readyState!==WebSocket.OPEN||waiting||stopping)return;
 if(turnMs<200){status('Сначала произнесите фразу.');return;}
 socket.send(JSON.stringify({type:'flush'}));waiting=true;speaking=false;
 speechMs=silenceMs=turnMs=0;el('dialogSend').disabled=true;
 el('dialogPartial').textContent='';status('Звук отправлен. Жду подтверждения сервера…');
}
function audioChunk(event){
 if(!socket||socket.readyState!==WebSocket.OPEN||waiting||stopping)return;
 const {pcm,rms}=event.data,voiced=rms>=0.006;
 lastChunkAt=performance.now();meter(rms);
 socket.send(pcm);turnMs+=200;el('dialogSend').disabled=false;
 if(voiced){speaking=true;speechMs+=200;silenceMs=0;}
 else if(speaking)silenceMs+=200;
 if((speaking&&silenceMs>=800&&speechMs>=600)||turnMs>=25000)flush();
}
async function playReply(blob){
 lastReplyBlob=blob;el('dialogReplay').hidden=false;el('dialogReplay').textContent='Повторить голосовой ответ';
 waiting=true;
 if(playbackSource){try{playbackSource.onended=null;playbackSource.stop();}catch{}playbackSource.disconnect();playbackSource=null;}
 fallbackAudio?.pause();fallbackAudio=null;
 try{
  if(!context||context.state==='closed')throw new Error('Аудиоустройство закрыто');
  if(context.state!=='running'){
   el('dialogReplay').textContent='Включить звук и озвучить ответ';
   status('Браузер ждёт разрешения на звук. Нажмите «Включить звук и озвучить ответ».');
   return;
  }
  const decoded=await context.decodeAudioData(await blob.arrayBuffer());
  if(!socket||stopping||sessionExpired)return;
  playbackSource=context.createBufferSource();playbackSource.buffer=decoded;
  playbackSource.connect(context.destination);
  playbackSource.onended=()=>{playbackSource?.disconnect();playbackSource=null;if(!stopping&&socket){waiting=false;status('Ответ прозвучал. Слушаю следующий вопрос…');}};
  playbackSource.start();status('Агент отвечает голосом…');
 }catch(error){
  if(playingURL)URL.revokeObjectURL(playingURL);
  playingURL=URL.createObjectURL(blob);
  fallbackAudio=new Audio(playingURL);
  fallbackAudio.onended=()=>{if(!stopping&&socket){waiting=false;status('Ответ прозвучал. Слушаю следующий вопрос…');}};
  try{await fallbackAudio.play();status('Агент отвечает голосом…');}
  catch{el('dialogReplay').textContent='Включить звук и озвучить ответ';status('Браузер заблокировал звук. Нажмите «Включить звук и озвучить ответ».');}
 }
}
function wavFromPcm(chunks,byteLength,sampleRate){
 const header=new ArrayBuffer(44),view=new DataView(header);
 const ascii=(offset,value)=>{for(let i=0;i<value.length;i++)view.setUint8(offset+i,value.charCodeAt(i));};
 ascii(0,'RIFF');view.setUint32(4,36+byteLength,true);ascii(8,'WAVE');ascii(12,'fmt ');
 view.setUint32(16,16,true);view.setUint16(20,1,true);view.setUint16(22,1,true);
 view.setUint32(24,sampleRate,true);view.setUint32(28,sampleRate*2,true);
 view.setUint16(32,2,true);view.setUint16(34,16,true);
 ascii(36,'data');view.setUint32(40,byteLength,true);
 return new Blob([header,...chunks],{type:'audio/wav'});
}
function finishStreamPlayback(stream){
 if(streamReply!==stream||!stream.ended||stream.pending)return;
 if(!stopping&&socket){waiting=false;status(stream.blocked?'Звук заблокирован браузером. Нажмите «Включить звук и озвучить ответ».':'Ответ прозвучал. Слушаю следующий вопрос…');}
}
async function receivePcm(blob){
 const stream=streamReply;
 if(!stream){await playReply(blob);return;}
 const bytes=await blob.arrayBuffer();
 if(!bytes.byteLength)return;
 stream.chunks.push(bytes);stream.byteLength+=bytes.byteLength;
 if(!context||context.state!=='running'){
  stream.blocked=true;status('Браузер ждёт разрешения на звук. После ответа нажмите «Включить звук и озвучить ответ».');
  return;
 }
 const samples=Math.floor(bytes.byteLength/2);
 const buffer=context.createBuffer(1,samples,stream.sampleRate);
 const output=buffer.getChannelData(0),input=new DataView(bytes);
 for(let i=0;i<samples;i++)output[i]=input.getInt16(i*2,true)/32768;
 const src=context.createBufferSource();src.buffer=buffer;src.connect(context.destination);
 const start=Math.max(context.currentTime+0.03,stream.nextTime);
 stream.nextTime=start+buffer.duration;stream.pending++;streamSources.add(src);
 src.onended=()=>{streamSources.delete(src);src.disconnect();stream.pending--;finishStreamPlayback(stream);};
 src.start(start);status('Агент отвечает голосом…');
}
function endAudioStream(){
 const stream=streamReply;
 if(!stream)return;
 stream.ended=true;
 if(stream.byteLength){
  lastReplyBlob=wavFromPcm(stream.chunks,stream.byteLength,stream.sampleRate);
  el('dialogReplay').hidden=false;
  el('dialogReplay').textContent=stream.blocked?'Включить звук и озвучить ответ':'Повторить голосовой ответ';
 }
 finishStreamPlayback(stream);
}
el('dialogReplay').onclick=async()=>{
 if(!lastReplyBlob)return;
 try{if(context?.state==='suspended')await context.resume();await playReply(lastReplyBlob);}
 catch(error){status('Не удалось воспроизвести ответ: '+error.message);}
};
el('dialogSend').onclick=flush;
el('dialogTestMic').onclick=async()=>{
 if(socket){status('Завершите диалог перед проверкой микрофона.');return;}
 el('dialogTestMic').disabled=true;status('Проверяю микрофон: скажите несколько слов…');
 let testStream,testContext;
 try{
  testStream=await navigator.mediaDevices.getUserMedia(micOptions());
  await refreshDevices();
  const track=testStream.getAudioTracks()[0];
  testContext=new AudioContext();const analyser=testContext.createAnalyser();analyser.fftSize=2048;
  testContext.createMediaStreamSource(testStream).connect(analyser);
  const values=new Float32Array(analyser.fftSize);let peak=0;
  for(let i=0;i<40;i++){
   analyser.getFloatTimeDomainData(values);
   const rms=Math.sqrt(values.reduce((sum,x)=>sum+x*x,0)/values.length);
   peak=Math.max(peak,rms);meter(rms);
   await new Promise(resolve=>setTimeout(resolve,100));
  }
  status(peak>0.003?`Микрофон «${track.label||'системный'}» работает. Пиковый уровень ${Math.round(peak*1200)}%. Теперь начните диалог.`:
   `Микрофон «${track.label||'системный'}» открыт, но звука почти нет. Выберите другое устройство или проверьте уровень входа Windows.`);
 }catch(error){status(friendlyError(error));}
 finally{testStream?.getTracks().forEach(t=>t.stop());if(testContext)await testContext.close().catch(()=>{});el('dialogTestMic').disabled=false;}
};
el('dialogStart').onclick=async()=>{
 if(socket)return;
 el('dialogStart').disabled=true;el('dialogHistory').replaceChildren();sessionExpired=false;dialogError=false;status('Подключаюсь…');
 try{
  context=new AudioContext();await context.resume();
  mic=await navigator.mediaDevices.getUserMedia(micOptions());
  await refreshDevices();
  mic.getAudioTracks()[0].onended=()=>{if(socket){status('Микрофон отключился. Проверьте устройство ввода.');socket.close();finish();}};
  const url=new URL('/api/dialog',location.href);url.protocol=location.protocol==='https:'?'wss:':'ws:';
  const ws=new WebSocket(url);ws.binaryType='blob';socket=ws;
  const ready=new Promise((resolve,reject)=>{
   const timer=setTimeout(()=>reject(new Error('Сервер не ответил за 15 секунд')),15000);
   ws.onopen=()=>ws.send(JSON.stringify({type:'start',sample_rate:16000,token:el('token').value}));
   ws.onmessage=event=>{
    if(event.data instanceof Blob){
     audioQueue=audioQueue.then(()=>receivePcm(event.data)).catch(error=>status('Ошибка воспроизведения: '+error.message));
     return;
    }
    try{const data=JSON.parse(event.data);
     if(data.type==='ready'){
      clearTimeout(timer);sessionEndsAt=Date.now()+(data.session_seconds||300)*1000;
      updateTimer();sessionTimer=setInterval(updateTimer,1000);resolve();
     }
     else if(data.type==='partial')el('dialogPartial').textContent='Предварительно распознано: '+data.text;
     else if(data.type==='received')status(`Сервер получил ${data.audio_seconds} с звука. T-one распознаёт фразу…`);
     else if(data.type==='transcript'){add('Вы',data.text);el('dialogPartial').textContent='';status('Вопрос распознан и передан Gemma 4. Жду ответ…');}
     else if(data.type==='synthesizing')status('Gemma ответила. Vosk начинает озвучивание…');
     else if(data.type==='answer'){add('Агент',data.text);status('Ответ получен. Жду первые звуковые фрагменты…');}
     else if(data.type==='audio_start'){
      streamReply={sampleRate:data.sample_rate,chunks:[],byteLength:0,nextTime:0,pending:0,ended:false,blocked:false};
      lastReplyBlob=null;el('dialogReplay').hidden=true;
     }
     else if(data.type==='audio_end')audioQueue=audioQueue.then(endAudioStream);
     else if(data.type==='empty'){waiting=false;status('T-one не расслышала речь. Проверьте уровень сигнала или нажмите «Отправить фразу» после записи.');}
     else if(data.type==='expired'){resetExpired();}
     else if(data.type==='error'){dialogError=true;clearTimeout(timer);status(data.error);reject(new Error(data.error));ws.close();}
     else if(data.type==='stopped'){ws.close();status('Диалог завершён');}
    }catch(error){reject(error);}
   };
   ws.onerror=()=>{clearTimeout(timer);reject(new Error('Ошибка соединения'));};
   ws.onclose=()=>{clearTimeout(timer);if(socket===ws){if(!stopping&&!sessionExpired&&!dialogError)status('Соединение завершено');finish();}};
  });
  await ready;
  await context.audioWorklet.addModule('/pcm-worklet.js');
  source=context.createMediaStreamSource(mic);node=new AudioWorkletNode(context,'pcm-worklet');node.port.onmessage=audioChunk;
  const mute=context.createGain();mute.gain.value=0;source.connect(node);node.connect(mute);mute.connect(context.destination);
  await context.resume();speaking=false;waiting=false;speechMs=silenceMs=turnMs=0;lastChunkAt=performance.now();
  el('dialogStop').disabled=false;status(`Микрофон «${mic.getAudioTracks()[0].label||'системный'}» подключён. Слушаю вопрос…`);
  setTimeout(()=>{if(socket&&!waiting&&lastChunkAt&&performance.now()-lastChunkAt>2500)status('Микрофон открыт, но аудиоданные не поступают. Обновите страницу или выберите другое устройство.');},3000);
 }catch(error){const message=friendlyError(error);socket?.close();finish();status(message);}
};
el('dialogStop').onclick=()=>{
 stopping=true;el('dialogStop').disabled=true;fallbackAudio?.pause();
 if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify({type:'stop'}));
 else finish();
};
status('Голосовой диалог на порту 8090 отключён.');
refreshDevices();
window.addEventListener('beforeunload',()=>{mic?.getTracks().forEach(t=>t.stop());socket?.close();if(playingURL)URL.revokeObjectURL(playingURL);});
