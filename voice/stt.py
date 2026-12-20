import asyncio, os, time
from pathlib import Path
import numpy as np
from faster_whisper.vad import get_speech_timestamps
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from .speech_language import mixed_text, label
from . import access

router=APIRouter()
limit=32000*30
languages=('auto','en','hi','mixed','hi-whisper')
live=os.getenv('LIVE_TRANSCRIPT','true').lower()=='true'
pool=ThreadPoolExecutor(1)
gate=asyncio.Lock()
start=time.perf_counter()
model=None
try:
    from faster_whisper import WhisperModel
    model=WhisperModel(str(Path(__file__).resolve().parents[1]/'data/voice_models/kalam'),device='cpu',compute_type='int8',cpu_threads=4,local_files_only=True)
except Exception as e:
    print('Kalam unavailable',type(e).__name__)
load_ms=round((time.perf_counter()-start)*1000)

from faster_whisper.audio import pad_or_trim
from faster_whisper.tokenizer import Tokenizer


def decode(data, lang):
    samples = np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768
    if np.max(np.abs(samples)) < 0.002:
        return ''
    if not get_speech_timestamps(samples,threshold=0.32,min_speech_duration_ms=100):
        return ''
    # Encode once, sharing the same Kalam features for language and text.
    encoded = model.encode(pad_or_trim(model.feature_extractor(samples)))
    automatic = lang in ('auto','mixed')
    if lang == 'auto':
        scores = dict(model.model.detect_language(encoded)[0])
        lang = 'en' if scores.get('<|en|>',0) > scores.get('<|hi|>',0) else 'hi'
    elif lang != 'en':
        lang = 'hi'
    tok = Tokenizer(model.hf_tokenizer, True, task='transcribe', language=lang)
    result = model.model.generate(
        encoded, [tok.sot_sequence + [tok.no_timestamps]],
        beam_size=1, suppress_blank=False, max_length=224,
    )[0]
    text = tok.decode(result.sequences_ids[0]).strip()
    return mixed_text(text) if automatic else text


async def infer(data,lang):
    if model is None:raise HTTPException(503,'Kalam unavailable')
    async with gate:
        job=asyncio.get_running_loop().run_in_executor(pool,decode,data,lang)
        try:return await asyncio.shield(job)
        except asyncio.CancelledError:
            await job
            raise
        except Exception:raise HTTPException(503,'Transcription failed')

@router.post('/voice/transcribe')
async def batch(request:Request,lang:str='auto'):
    if lang not in languages or request.headers.get('content-type')!='application/octet-stream':
        raise HTTPException(400,'Expected mono PCM16LE at 16000 Hz')
    data=bytearray()
    async for part in request.stream():
        if len(data)+len(part)>limit:raise HTTPException(413)
        data.extend(part)
    if not data or len(data)%2:raise HTTPException(400)
    if lang=='auto':
        # Use the same segmentation as live mode when the socket disconnects.
        session = Dictation(lang,None)
        session.feed(data)
        session.done = True
        await session.advance()
        return {'text':session.confirmed,'language':label(session.confirmed)} if session.confirmed else {'text':''}
    return {'text':await infer(bytes(data),lang)}

# Byte offsets throughout. 20 ms frames at 16 kHz mono PCM16.
FRAME = 640
STREAM_LIMIT = 60 * 32000

def phrase_end(data):
    """Choose a non-overlapping cut in a pause, or a local energy minimum."""
    frames = min(len(data) // FRAME, 350)
    if frames < 75:
        return 0
    pcm = np.frombuffer(data, '<i2', count=frames*320).astype(np.float32)
    rms = np.sqrt(np.mean(pcm.reshape(-1,320)**2, axis=1))
    threshold = max(65, min(310, np.percentile(rms, 85)*0.10))
    quiet = 0
    for i, level in enumerate(rms):
        quiet = quiet+1 if level < threshold else 0
        if quiet >= 19 and i >= 74:
            return (i-8)*FRAME
    if frames < 350:
        return 0
    # Continuous speech: choose the softest 100 ms between 4.5 and 6.9 s.
    return (227+int(np.argmin(np.convolve(rms[225:],np.ones(5),'valid'))))*FRAME


class Dictation:
    def __init__(self, lang, send):
        self.lang = lang
        self.send = send
        self.buffer = bytearray()
        self.total = 0
        self.confirmed = ''
        self.draft = ''
        self.decoded = 0
        self.done = False
        self.interval = 22400 if lang in ('hi','auto','mixed') else 51200
        self.last_sent = None

    def feed(self,chunk):
        self.total += len(chunk)
        if not chunk or len(chunk)%2 or self.total > STREAM_LIMIT:
            raise ValueError()
        self.buffer.extend(chunk)

    async def advance(self):
        # One worker per session. While inference runs, new frames accumulate
        # in the current tail instead of queuing more snapshots.
        while self.buffer:
            cut = phrase_end(self.buffer)
            length = cut or len(self.buffer)
            if not cut and not self.done and length-self.decoded < self.interval:
                return
            reuse = (self.decoded and length >= self.decoded and
                     not any(self.buffer[self.decoded:length]))
            if not reuse:
                self.draft = await infer(bytes(self.buffer[:length]), self.lang)
            self.decoded = length
            if cut or (self.done and length == len(self.buffer)):
                self.confirmed = (self.confirmed+' '+self.draft).strip()
                del self.buffer[:length]
                self.draft = ''
                self.decoded = 0
            pair = (self.confirmed,self.draft)
            if not self.done and pair != self.last_sent and (any(pair) or self.last_sent):
                await self.send('partial', (self.confirmed+' '+self.draft).strip(),
                                confirmed=self.confirmed,draft=self.draft)
                self.last_sent = pair
            if not cut and not self.done and len(self.buffer)-self.decoded < self.interval:
                return


@router.websocket('/voice/stream')
async def stream(ws:WebSocket):
    import json
    if not access.allowed(ws.headers) or not access.admitted(ws.headers, 'stream'):
        return await ws.close()
    await ws.accept()
    sid = uuid4().hex
    job = None
    async def send(kind,text='',**fields):
        if kind in ('partial','final'):
            fields['language'] = label(text)
        await ws.send_json(dict(type=kind,id=sid,text=text,**fields))
    try:
        msg = await asyncio.wait_for(ws.receive_json(),10)
        if not isinstance(msg,dict): raise ValueError()
        lang = msg.get('lang','auto')
        if msg.get('type')!='start' or lang not in languages:
            raise ValueError()
        session = Dictation(lang,send)
        await send('started',live=live)
        deadline = time.monotonic() + 150 if access.site else float('inf')
        while True:
            frame = await asyncio.wait_for(ws.receive(), min(40, deadline - time.monotonic()))
            if frame['type']=='websocket.disconnect':
                return
            chunk = frame.get('bytes')
            if chunk is not None:
                session.feed(chunk)
                if job and job.done():
                    await job
                    job = None
                if live and not job and len(session.buffer) >= session.interval:
                    job = asyncio.create_task(session.advance())
                continue
            event = json.loads(frame['text'])
            if event.get('id')!=sid:
                raise ValueError()
            if event.get('type')=='cancel':
                return
            if event.get('type')!='stop' or not session.total:
                raise ValueError()
            session.done = True
            await send('processing')
            if job:
                await job
            await session.advance()
            await send('final',session.confirmed)
            return
    except WebSocketDisconnect:
        return
    except Exception:
        if ws.client_state.name=='CONNECTED':
            await send('error','Check audio or model availability')
    finally:
        if job:
            job.cancel()
            await asyncio.gather(job,return_exceptions=True)
        if ws.client_state.name=='CONNECTED':
            await ws.close()
