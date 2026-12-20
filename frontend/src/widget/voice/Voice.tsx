import {useEffect, useRef, useState} from 'react';
import {record, type Finish} from './record';
import {speaker} from './speech.mjs';
import type {Turn} from '../session/types';

type Recording = {controller: AbortController; end?: Finish; timer?: number; started: number; elapsed: number; paused: boolean};

function Glyph({mic = false}: {mic?: boolean}) {
  return <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
    {mic ? <><rect x="9" y="2" width="6" height="13" rx="3"/>
      <path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M9 22h6"/></> :
      <path d="M3 9h4l5-4v14l-5-4H3zM16 8q4 4 0 8M19 5q7 7 0 14"/>}
  </svg>;
}

export function useVoice(open: boolean, pending: boolean, latest: Turn | undefined,
  language: string, append: (text: string, detected?: string) => void) {
  const [state, setState] = useState('');
  const [seconds, setSeconds] = useState(0);
  const [notice, setNotice] = useState('');
  const [auto, setAuto] = useState(false);
  const [playing, setPlaying] = useState({id:'', status:''});
  const player = useRef<ReturnType<typeof speaker> | undefined>(undefined);
  const canvas = useRef<HTMLCanvasElement>(null);
  const active = useRef<Recording | undefined>(undefined);
  const awaiting = useRef<string | undefined>(undefined);
  const lastDone = useRef('');
  const submitted = useRef(false);

  function silence() {
    player.current?.stop();
    player.current = undefined;
  }
  function cancel() {
    const session = active.current;
    active.current = undefined;
    clearInterval(session?.timer);
    session?.controller.abort();
    // Aborting releases the microphone, audio context, socket and any pending batch.
    setState('');
  }
  function reset() {
    silence();
    cancel();
    awaiting.current = undefined;
    submitted.current = false;
    setNotice('');
  }
  useEffect(() => {
    if (!open) reset();
    return reset;
  }, [open]);

  function play(id: string, text: string, replyLanguage = language) {
    silence();
    setNotice('');
    try {
      const audio = speaker(status => setPlaying({id:status ? id : '', status}), setNotice, replyLanguage);
      player.current = audio;
      audio.push(text.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
        .replace(/https?:\/\/\S+|www\.\S+|\[\d+\]|【[^】]*】/gu, ''), true);
    } catch {
      setNotice('Playback unavailable. You can still read the answer.');
    }
  }

  // Only a newly completed request is eligible. Never narrate history or a streaming preview.
  useEffect(() => {
    if (!open) return;
    if (pending) {
      silence();
      cancel();
      if (submitted.current) awaiting.current = lastDone.current;
    } else {
      const fresh = awaiting.current !== undefined && latest?.id !== awaiting.current;
      submitted.current = false;
      lastDone.current = latest?.id ?? '';
      awaiting.current = undefined;
      if (fresh && auto && latest?.status === 'complete' && latest.answer) play(latest.id, latest.answer.text, latest.answer.language);
    }
  }, [pending, open]);

  async function finish() {
    const session = active.current;
    if (!session?.end) return;
    clearInterval(session.timer);
    const end = session.end;
    session.end = undefined;
    setState('Transcribing');
    try {
      const result = await end(false);
      if (active.current !== session) return;
      if (result?.text) {
        append(result.text, language === 'auto' ? result.language : undefined);
      } else setNotice('No speech detected. Try again or type.');
    } catch {
      if (active.current === session) setNotice('Transcription unavailable. You can still type.');
    } finally {
      if (active.current === session) cancel();
    }
  }

  async function start() {
    if (!canvas.current || active.current || pending) return;
    reset();
    const session: Recording = {controller:new AbortController(), started:0, elapsed:0, paused:false};
    active.current = session;
    setState('Connecting');
    setSeconds(0);
    try {
      const signal = session.controller.signal;
      const health = await fetch(import.meta.env.VOICE_ORIGIN + '/voice/health', {signal:AbortSignal.any([signal, AbortSignal.timeout(4000)])});
      if (!health.ok || !(await health.json()).stt) throw Error();
      if (signal.aborted || !canvas.current) return;
      setState('Allow microphone');
      const end = await record(canvas.current, language === 'hinglish' ? 'mixed' : language, () => {}, () => {}, signal);
      if (signal.aborted) return void await end(true);
      session.end = end;
      setState('Listening');
      session.started = performance.now();
      session.timer = window.setInterval(() => {
        if (session.paused) return;
        const elapsed = Math.floor((session.elapsed + performance.now() - session.started) / 1000);
        setSeconds(elapsed);
        if (elapsed >= 60) void finish();
      }, 200);
    } catch (error) {
      if (active.current !== session) return;
      cancel();
      setNotice(error instanceof DOMException && error.name === 'NotAllowedError'
        ? 'Microphone blocked. Allow access or type instead.' : 'Voice input unavailable. You can still type.');
    }
  }

  function togglePause() {
    const session = active.current;
    if (!session?.end) return;
    const now = performance.now();
    if (!session.paused) session.elapsed += now - session.started;
    session.started = now;
    session.paused = !session.paused;
    session.end.setPaused(session.paused);
    setSeconds(Math.floor(session.elapsed / 1000));
    setState(session.paused ? 'Paused' : 'Listening');
  }

  const paused = state === 'Paused';
  const recording = paused || state === 'Listening';
  const pauseLabel = paused ? 'Resume recording' : 'Pause recording';
  return {
    reset, submitting: () => { reset(); submitted.current = true; }, busy: !!state, dismiss: () => setNotice(''),
    mic: !state && <button type="button" className="icon-button voice-mic" aria-label="Record voice"
      title="Record voice" disabled={pending} onClick={start}><Glyph mic/></button>,
    notice: notice && <div role="status" className="voice-note">{notice}</div>,
    controls: <div className="voice-record" hidden={!state} data-paused={paused}>
      <button className="record-key discard" type="button" aria-label="Discard recording"
        title="Discard recording" onClick={cancel}>
        <svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20">
          <path d="M5 5l10 10M15 5L5 15" stroke="currentColor" strokeWidth="2" strokeLinecap="round"/>
        </svg>
      </button>
      <canvas ref={canvas} hidden={!recording} aria-label="Microphone waveform"/>
      <span className="record-time">{recording
        ? Math.floor(seconds/60) + ':' + String(seconds%60).padStart(2,'0') : state}</span>
      <span role="status" className="sr-only">{recording ? state : ''}</span>
      {recording && <>
        <button className="record-key voice-pause" type="button" title={pauseLabel}
          aria-label={pauseLabel} onClick={togglePause}>
          <svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20" fill="currentColor">
            {paused ? <path d="M5 3L17 10L5 17Z"/> :
              <><rect x="4" y="3" width="4" height="14" rx="1"/><rect x="12" y="3" width="4" height="14" rx="1"/></>}
          </svg>
        </button>
        <button className="record-key voice-stop" type="button" title="Stop recording and insert text"
          aria-label="Stop recording" onClick={finish}>
          <svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20" fill="currentColor">
            <rect x="4" y="4" width="12" height="12" rx="2"/>
          </svg>
        </button>
      </>}
    </div>,
    playback: (id: string, text: string, replyLanguage?: string) => playing.id === id ?
      <><button className="chat-tool" onClick={() => player.current?.pause()}>
        {playing.status === 'Paused' ? 'Resume' : 'Pause'}</button>
        <button className="chat-tool" onClick={silence}>Stop audio</button></> :
      <button className="chat-tool voice-play" disabled={!!state} title="Listen" aria-label="Listen to answer"
        onClick={() => play(id,text,replyLanguage)}><Glyph/></button>,
    toggle: <button type="button" className="chat-tool voice-auto" aria-pressed={auto}
      onClick={() => {if (auto) silence(); setAuto(!auto);}}>Auto-speak {auto?'on':'off'}</button>
  };
}
