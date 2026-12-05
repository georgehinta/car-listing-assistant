"""Voice and music for the car video: a short opener, then each on-screen fact said the way a person says it.

The voice says what is on screen at that moment, in spoken form, so a viewer with the sound on hears what
a viewer with it off reads. It adds nothing the approved wording does not contain, apart from the fixed
opener. Owner choices (2026-11-20): Kokoro voice af_heart, a CC0 trap beat under it, a short opener.

    script(fields)      the lines to say, one per scene: (scene, text)
    schedule(lengths)   when each line starts, so it plays over its own scene and never overlaps the next
    add_sound(...)      record the lines, fit them into 24 s and write the <audio> tags into index.html

The voice runs locally (HyperFrames' `tts` command, Kokoro-82M). No service is called.
"""

from __future__ import annotations

import re
import wave
from pathlib import Path

from agents.car_video.render import RenderError

VOICE = "af_heart"
SPEED = 1.05
OPENER = "Check this one out."
MUSIC_FILE = "assets/audio/trap-beat.mp3"   # in the template; CC0, see the README's credits
MUSIC_UNDER_VOICE = 0.25
MUSIC_ALONE = 0.6
SOUNDS = {"voice_music": "Voice and music", "music": "Music only", "off": "No sound"}
DEFAULT_SOUND = "voice_music"
VIDEO_END = 24.0
LAST_END = 23.8          # the voice is finished before the music fades out
GAP = 0.12               # silence between two lines
LEAD = 0.35              # a line may start this much before its scene, as editors do (a J-cut)
MAX_TEMPO = 1.3          # faster than this sounds rushed
MIN_OWNER_SCORE = 0.9    # transcript match below this on any line: the standard voice is used instead
OPENER_TEMPO = 1.15      # past this the opener is left out rather than rushing every line
SCENE_START = {"opener": 0.0, "hook": 0.0, "drive": 3.6, "gallery": 7.0, "history": 10.4, "finance": 13.8,
               "notes": 13.8, "contact": 18.6}
KEEP_UPPER = {"SUV", "GT", "LE", "SE", "XLE", "XSE", "LX", "EX", "EX-L", "SR", "SR5",
              "TRD", "GTI", "RS", "ST", "SS", "LT", "LTZ", "RST", "SV", "SL", "SXT", "GLE", "GLS", "AMG", "BMW", "GMC",
              "RAM", "KIA", "XLT", "TRX", "ZR2", "AT4", "XC", "CX", "HR-V", "CR-V", "RAV4", "RDX", "MDX", "TLX", "ES",
              "IS", "NX", "RX", "UX", "GX", "QX"}
ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
        "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
PERIOD_WORDS = {"week": " a week", "biweekly": " every two weeks", "month": " a month"}


# ---- words ----------------------------------------------------------------------------------------------

def number_words(n: int) -> str:
    """0 to 999,999 in words: 12430 -> 'twelve thousand four hundred thirty'."""
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("-" + ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return ONES[n // 100] + " hundred" + (" " + number_words(n % 100) if n % 100 else "")
    return number_words(n // 1000) + " thousand" + (" " + number_words(n % 1000) if n % 1000 else "")


def year_words(year: int) -> str:
    """2026 -> 'twenty twenty-six'; 2005 -> 'two thousand five'."""
    if 2010 <= year <= 2099:
        return "twenty " + number_words(year % 100)
    return number_words(year)


# Short forms said in full, the way a person reads them out (owner, 2026-11-20: "AWD" is "all-wheel drive").
SAY = {
    "AWD": "all-wheel drive", "4WD": "four-wheel drive", "4X4": "four-by-four", "FWD": "front-wheel drive",
    "RWD": "rear-wheel drive", "OAC": "on approved credit", "O.A.C.": "on approved credit", "KM": "kilometres",
    "KMS": "kilometres", "PHEV": "plug-in hybrid", "EV": "electric", "HEV": "hybrid", "NAV": "navigation",
    "A/C": "air conditioning", "AC": "air conditioning", "HP": "horsepower", "MPG": "miles per gallon",
    "AUTO": "automatic", "CVT": "automatic", "CYL": "cylinder", "W/": "with", "W": "with", "&": "and",
    "APPLE CARPLAY": "Apple CarPlay", "CARPLAY": "CarPlay", "BLUETOOTH": "Bluetooth",
}


def _expand(text: str) -> str:
    """Write out short forms and engine sizes: '2.0L 4-CYL AWD' -> '2.0 litre four cylinder all-wheel drive'."""
    text = re.sub(r"\b(\d+(?:\.\d+)?)\s*L\b", r"\1 litre", text, flags=re.I)
    text = re.sub(r"\b(\d+)-CYL\b", lambda m: f"{number_words(int(m.group(1)))}-cylinder", text, flags=re.I)
    text = re.sub(r"\bA/C\b", "air conditioning", text, flags=re.I)
    text = re.sub(r"\bW/\s*", "with ", text, flags=re.I)
    for short, said in sorted(SAY.items(), key=lambda item: -len(item[0])):
        if re.fullmatch(r"[A-Z0-9]+", short):
            text = re.sub(rf"\b{re.escape(short)}\b", said, text, flags=re.I)
    return text


def spoken(line: str) -> str:
    """A screen line (capital letters) as a person would say it."""
    words = []
    for i, token in enumerate(_expand(str(line or "")).replace("/", " / ").split()):
        bare = token.strip(".,!?:;()")
        if re.fullmatch(r"\d+\.\d+", bare):
            whole, _, tenth = bare.partition(".")
            words.append(token.replace(bare, number_words(int(whole)) + " point " + " ".join(
                "oh" if d == "0" else ONES[int(d)] for d in tenth)))
        elif i == 0 and re.fullmatch(r"(19|20)\d\d", bare):
            words.append(token.replace(bare, year_words(int(bare))))
        elif re.fullmatch(r"\d{1,3}(,\d{3})*|\d+", bare) and int(bare.replace(",", "")) < 1_000_000:
            words.append(token.replace(bare, number_words(int(bare.replace(",", "")))))
        elif bare.upper() in KEEP_UPPER or any(c.isdigit() for c in bare):
            words.append(token)
        else:
            words.append("-".join(part.capitalize() for part in token.lower().split("-")))
    text = " ".join(words).replace(" / ", " or ")
    return re.sub(r"\bKm\b", "kilometres", text)


def money_words(amount: str) -> str:
    """'$1,250' -> 'twelve hundred fifty dollars' style: 'one thousand two hundred fifty dollars'."""
    digits = re.sub(r"[^\d]", "", amount or "")
    if not digits or int(digits) >= 1_000_000:
        return ""
    return number_words(int(digits)) + " dollars"


def sentence(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" ,")
    return (text[0].upper() + text[1:] + ("" if text.endswith((".", "!", "?")) else ".")) if text else ""


# ---- the script -------------------------------------------------------------------------------------------

def script(fields: dict[str, str], opener: str = OPENER) -> list[tuple[str, str]]:
    """(scene, text) for each line to say. Lines whose screen text is empty are left out."""
    f = {key: str(value or "").strip() for key, value in fields.items()}
    lines = [("opener", opener)] if opener else []
    title = " ".join(part for part in (f.get("hook.title"), f.get("hook.trim")) if part)
    if title:
        lines.append(("hook", sentence(spoken(title))))
    features = [spoken(f[k]).lower() for k in ("drive.feature_1", "drive.feature_2") if f.get(k)]
    if features:
        lines.append(("drive", sentence(", ".join(features))))
    if f.get("hook.km"):
        lines.append(("gallery", sentence(spoken(f["hook.km"]).lower())))
    history = [spoken(f[k]).lower() for k in ("history.line_1", "history.line_2") if f.get(k)]
    if history:
        lines.append(("history", sentence(", ".join(history))))
    money = money_words(f.get("finance.amount", ""))
    # finance.full_price is on screen only: it is never read out (owner, 2026-11-22).
    if money and f.get("finance.kicker", "").upper().startswith("PRICED"):
        lines.append(("finance", sentence("Priced at " + money)))
    elif money:
        payment = "Payments as low as " + money + PERIOD_WORDS.get(f.get("finance.period", ""), "")
        if "OAC" in " ".join(f.get(k, "") for k in ("finance.amount", "finance.terms", "finance.down")).upper():
            payment += ", on approved credit"
        if re.match(r"\$?0 DOWN", f.get("finance.down", "").upper()):
            payment += ", with zero down"
        lines.append(("finance", sentence(payment)))
    notes = [spoken(f[k]) for k in ("finance.note_1", "finance.note_2", "finance.note_3") if f.get(k)]
    if notes:
        said = " ".join(notes).lower().strip()
        lines.append(("notes", sentence(re.sub(r"\?\s*(\w)", lambda m: "? " + m.group(1).upper(), said))))
    who = f.get("contact.who", "")
    if who:
        lines.append(("contact", sentence(spoken(who).replace("Text or Call", "Text or call"))))
    return [(scene, text) for scene, text in lines if text]


def schedule(scenes: list[str], lengths: list[float]) -> list[float] | None:
    """Start times: each line just before its scene starts or right after the previous line, whichever is later.
    None when the lines do not fit before LAST_END."""
    starts: list[float] = []
    end = 0.0
    for scene, length in zip(scenes, lengths):
        start = max(0.05, SCENE_START.get(scene, 0.0) - LEAD)
        if starts:
            start = max(start, end + GAP)
        starts.append(round(start, 2))
        end = starts[-1] + length
    return starts if end <= LAST_END else None


def fit(scenes: list[str], lengths: list[float], max_tempo: float = MAX_TEMPO) -> tuple[int, float, list[float]]:
    """How many lines to keep (from the start), the tempo, and their start times. Speeds the voice up to
    MAX_TEMPO first; if it still runs past LAST_END, the later lines that do not fit are left out."""
    tempo = 1.0
    while True:
        starts = schedule(scenes, [length / tempo for length in lengths])
        if starts is not None:
            return len(scenes), tempo, starts
        if tempo >= max_tempo:
            break
        tempo = round(min(max_tempo, tempo + 0.05), 2)
    for kept in range(len(scenes) - 1, 0, -1):
        starts = schedule(scenes[:kept], [length / tempo for length in lengths[:kept]])
        if starts is not None:
            return kept, tempo, starts
    return 0, tempo, []


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as audio:
        return audio.getnframes() / float(audio.getframerate())


def audio_tags(lines: list[tuple[str, str, float, float]], music: bool, voice: bool) -> str:
    """<audio> elements for index.html: (id, src, start, duration) per voice line, and the music bed."""
    tags = []
    if music:
        volume = MUSIC_UNDER_VOICE if voice and lines else MUSIC_ALONE
        tags.append(f'<audio id="music" class="clip" src="{MUSIC_FILE}" data-start="0" data-duration="{VIDEO_END:g}" '
                    f'data-track-index="2" data-volume="{volume}"></audio>')
    for index, (line_id, src, start, length) in enumerate(lines):
        tags.append(f'<audio id="{line_id}" class="clip" src="{src}" data-start="{start:.2f}" '
                    f'data-duration="{length:.2f}" data-track-index="{3 + index % 2}" data-volume="1"></audio>')
    return "\n      ".join(tags)


def add_sound(project: Path, fields: dict[str, str], sound: str, renderer) -> dict:
    """Record the voice into project/assets/audio and put the audio tags into project/index.html.
    Returns what was done, for the version record: {"sound", "lines", "tempo"}."""
    index = project / "index.html"
    music, voice = sound in ("voice_music", "music"), sound == "voice_music"
    placed: list[tuple[str, str, float, float]] = []
    tempo = 1.0
    said: list[str] = []
    speaker, problem = "", ""
    if voice:
        lines = script(fields)
        folder = project / "assets" / "audio"
        folder.mkdir(parents=True, exist_ok=True)
        raw = [folder / f"voice-{number}-{scene}.wav" for number, (scene, _) in enumerate(lines, 1)]
        speaker = "kokoro"
        tools = getattr(renderer, "tools", None)
        if getattr(tools, "voice_python", None) and getattr(tools, "voice_sample", None):
            try:
                checks = renderer.owner_voice([text for _, text in lines], raw)
                worst = min((c["score"] for c in checks), default=1.0)
                if worst >= MIN_OWNER_SCORE:
                    speaker = "owner"
                else:
                    problem = f"Owner's voice misread a line ({worst:.2f}); used the standard voice."
            except RenderError as exc:
                problem = f"Owner's voice failed; used the standard voice. {exc}"[:300]
        if speaker == "kokoro":
            for (scene, text), out in zip(lines, raw):
                renderer.tts(text, out, VOICE, SPEED)
        scenes, lengths = [s for s, _ in lines], [wav_seconds(p) for p in raw]
        has_opener = bool(scenes) and scenes[0] == "opener"
        kept, tempo, starts = fit(scenes, lengths, OPENER_TEMPO if has_opener else MAX_TEMPO)
        if kept < len(scenes) and has_opener:   # rather lose the opener than rush every line or lose a fact
            kept, tempo, starts = fit(scenes[1:], lengths[1:])
            lines, raw = lines[1:], raw[1:]
        for (scene, text), path, start in zip(lines[:kept], raw[:kept], starts):
            if tempo != 1.0:
                faster = path.with_name(path.stem + "-fit.wav")
                renderer.retime(path, faster, tempo)
                path = faster
            placed.append((f"voice-{scene}", f"assets/audio/{path.name}", start, wav_seconds(path)))
            said.append(text)
    text = index.read_text(encoding="utf-8")
    new, count = re.subn(r"<!-- sound:begin -->.*?<!-- sound:end -->",
                         lambda _: "<!-- sound:begin -->\n      " + audio_tags(placed, music, voice)
                         + "\n      <!-- sound:end -->", text, count=1, flags=re.S)
    if count != 1:
        raise ValueError("The template's sound block is missing.")
    index.write_text(new, encoding="utf-8")
    done = {"sound": sound, "lines": said, "tempo": tempo}
    if speaker:
        done["voice"] = speaker
    if problem:
        done["voice_problem"] = problem
    return done
