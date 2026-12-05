"""Say each voice line in the owner's own voice (Chatterbox, MIT, local GPU). Not imported by the app.

Runs in the separate voice environment (VIDEO_VOICE_PYTHON), which has torch, Chatterbox and Whisper:
    <voice python> owner_voice.py job.json
job.json: {"sample": "owner_ref.wav", "takes": 6, "lines": [{"text": "...", "out": "voice-1.wav"}, ...]}

Chatterbox now and then drops or invents a word, so every line gets up to `takes` tries. Local Whisper
transcribes each take; the first one that matches the text word for word is kept, otherwise the closest.
Prints one JSON line: {"lines": [{"out": ..., "exact": bool, "score": float, "heard": str}, ...]}.
"""
import difflib
import json
import os
import sys

os.environ.setdefault("HF_HUB_OFFLINE", "1")   # models are already in the local cache; never download here

import torch  # noqa: E402
import torchaudio  # noqa: E402
from chatterbox.tts import ChatterboxTTS  # noqa: E402
from transformers import pipeline  # noqa: E402

EXAGGERATION, CFG_WEIGHT = 0.45, 0.4   # the settings of the sample the owner approved (2026-11-26)


def main(job_path):
    with open(job_path, encoding="utf-8") as fh:
        job = json.load(fh)
    model = ChatterboxTTS.from_pretrained(device="cuda" if torch.cuda.is_available() else "cpu")
    asr = pipeline("automatic-speech-recognition", "openai/whisper-small.en",
                   device=0 if torch.cuda.is_available() else -1)

    def norm(text):
        return "".join(ch for ch in asr.tokenizer.normalize(text) if ch.isalnum())

    results = []
    for line in job["lines"]:
        want = norm(line["text"])
        best = None
        for seed in range(int(job.get("takes", 6))):
            torch.manual_seed(seed)
            wav = model.generate(line["text"], audio_prompt_path=job["sample"],
                                 exaggeration=EXAGGERATION, cfg_weight=CFG_WEIGHT)
            mono = torchaudio.functional.resample(wav, model.sr, 16000)[0].numpy()
            heard = asr({"raw": mono, "sampling_rate": 16000})["text"].strip()
            score = difflib.SequenceMatcher(None, norm(heard), want).ratio()
            if best is None or score > best[1]:
                best = (wav, score, heard)
            if score == 1.0:
                break
        torchaudio.save(line["out"], best[0], model.sr)
        results.append({"out": line["out"], "exact": best[1] == 1.0, "score": round(best[1], 3), "heard": best[2]})
    print(json.dumps({"lines": results}))


if __name__ == "__main__":
    main(sys.argv[1])
