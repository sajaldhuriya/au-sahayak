from .text_processor import prepare
from pathlib import Path
import io,wave,re,threading
from piper_tts import PiperVoice, SynthesisConfig
from .pronunciation import voice_for
import numpy as np


def trim_edges(wav):
    """Limit only edge padding. Preserve soft onsets, endings and internal pauses."""
    with wave.open(io.BytesIO(wav), 'rb') as reader:
        if reader.getnchannels()!=1 or reader.getsampwidth()!=2:
            return wav
        rate=reader.getframerate()
        samples=np.frombuffer(reader.readframes(reader.getnframes()),dtype='<i2')
    # Conservative threshold near -56 dBFS, plus margins around detected speech.
    active=np.flatnonzero(np.abs(samples.astype(np.int32))>52)
    if not active.size:
        return wav
    start=max(0,int(active[0])-int(rate*0.055))
    end=min(len(samples),int(active[-1])+1+int(rate*0.145))
    if start==0 and end==len(samples):
        return wav
    out=io.BytesIO()
    with wave.open(out,'wb') as writer:
        writer.setparams((1,2,rate,0,'NONE','not compressed'))
        writer.writeframes(samples[start:end].tobytes())
    return out.getvalue()


voices = {}
loaded = {}
lock = threading.Lock()
profiles = {
    "en": SynthesisConfig(length_scale=1.04, noise_scale=0.53, noise_w_scale=0.43, sentence_silence=0.18),
    "hi": SynthesisConfig(length_scale=1.04, noise_scale=0.5, noise_w_scale=0.333, sentence_silence=0.18),
}


def load():
    root = Path(__file__).resolve().parents[1] / "data/voice_models"
    for lang, names in {"en": ["en_IN-spicor-medium"],
                        "hi": ["hi_IN-rohan-medium", "hi_IN-pratham-medium"]}.items():
        for name in names:
            try:
                voices[lang] = PiperVoice.load(str(root / (name + ".onnx")))
                loaded[lang] = name
                break
            except Exception as exc:
                print(name, "voice unavailable", type(exc).__name__)


def render(text, language="auto"):
    lang = voice_for(text, language)
    spoken = prepare(text, lang)
    if not spoken:
        raise ValueError()
    output = io.BytesIO()
    with lock, wave.open(output, "wb") as wav:
        voices[lang].synthesize_wav(spoken, wav, syn_config=profiles[lang])
    return trim_edges(output.getvalue())
