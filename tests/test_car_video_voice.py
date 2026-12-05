"""Voice and music for car videos: spoken wording, timing, and the audio written into the project."""

import re
import shutil
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

from agents.car_video import builder, voice
from agents.car_video.render import RenderError

FIELDS = {
    "hook.title": "2025 KIA SORENTO", "hook.trim": "PLUG-IN HYBRID SX", "hook.km": "ONLY 12,430 KM",
    "drive.feature_1": "ALL-WHEEL DRIVE", "drive.feature_2": "PANORAMIC ROOF",
    "history.line_1": "NO REPORTED ACCIDENTS", "history.line_2": "ONE OWNER",
    "finance.kicker": "PAYMENTS AS LOW AS", "finance.amount": "$200", "finance.period": "", "finance.terms": "(OAC)",
    "finance.down": "$0 DOWN", "contact.who": "TEXT/CALL GEORGE", "contact.phone": "604-555-0123",
}


def silent_wav(path: Path, seconds: float) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * int(8000 * seconds))


class FakeRenderer:
    """Writes silent WAVs whose length grows with the text, like speech does."""

    def __init__(self, seconds_per_char=0.05, fail=False):
        self.seconds_per_char, self.fail, self.said = seconds_per_char, fail, []

    def tts(self, text, out, voice_id, speed):
        if self.fail:
            raise RuntimeError("voice missing")
        self.said.append((text, voice_id))
        silent_wav(out, len(text) * self.seconds_per_char / speed)

    def retime(self, source, out, tempo):
        with wave.open(str(source), "rb") as audio:
            seconds = audio.getnframes() / audio.getframerate()
        silent_wav(out, seconds / tempo)


class SpokenTest(unittest.TestCase):
    def test_short_forms_and_numbers_are_said_in_full(self):
        self.assertEqual(voice.spoken("2019 HONDA CR-V EX-L AWD"), "twenty nineteen Honda CR-V EX-L All-Wheel Drive")
        self.assertEqual(voice.spoken("ONLY 12,430 KM"), "Only twelve thousand four hundred thirty Kilometres")
        self.assertIn("Four-Cylinder", voice.spoken("2.0L 4-CYL"))
        self.assertIn("Navigation", voice.spoken("HEATED SEATS W/ NAV"))
        self.assertEqual(voice.number_words(1250), "one thousand two hundred fifty")

    def test_script_has_the_opener_then_one_line_per_scene(self):
        lines = voice.script(FIELDS)
        self.assertEqual([scene for scene, _ in lines], ["opener", "hook", "drive", "gallery", "history", "finance", "contact"])
        said = dict(lines)
        self.assertEqual(said["opener"], voice.OPENER)
        self.assertEqual(said["drive"], "All-wheel drive, panoramic roof.")
        self.assertEqual(said["gallery"], "Only twelve thousand four hundred thirty kilometres.")
        self.assertEqual(said["finance"], "Payments as low as two hundred dollars, on approved credit, with zero down.")
        self.assertEqual(said["contact"], "Text or call George.")
        self.assertNotIn("week", said["finance"])

    def test_international_licence_note_is_said_after_the_payment(self):
        lines = voice.script(dict(FIELDS, **{"finance.note_1": "INTERNATIONAL LICENSE", "finance.note_2": "OR LOW CREDIT?",
                                             "finance.note_3": "NO PROBLEM."}))
        self.assertEqual(lines[-2], ("notes", "International license or low credit? No problem."))

    def test_period_only_when_chosen_and_empty_screens_are_not_spoken(self):
        said = dict(voice.script(dict(FIELDS, **{"finance.period": "month", "history.line_1": "",
                                                 "history.line_2": ""})))
        self.assertIn("two hundred dollars a month", said["finance"])
        self.assertNotIn("history", said)


class FitTest(unittest.TestCase):
    def test_lines_start_on_their_scene_and_never_overlap(self):
        scenes = ["opener", "hook", "drive", "gallery", "history", "finance", "notes", "contact"]
        lengths = [1.0, 2.5, 1.8, 2.4, 1.9, 3.4, 2.6, 1.2]
        kept, tempo, starts = voice.fit(scenes, lengths)
        self.assertEqual((kept, tempo), (8, 1.0))
        for i in range(1, kept):
            self.assertGreaterEqual(starts[i], starts[i - 1] + lengths[i - 1])
            self.assertGreaterEqual(starts[i], round(voice.SCENE_START[scenes[i]] - voice.LEAD, 2))
        self.assertLessEqual(starts[-1] + lengths[-1], voice.LAST_END)

    def test_too_long_speeds_up_then_leaves_out_what_does_not_fit(self):
        kept, tempo, _ = voice.fit(["hook", "drive", "finance"], [11.0, 11.0, 11.0])
        self.assertEqual(tempo, 1.3)
        self.assertEqual(kept, 2)


class AddSoundTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "work"
        shutil.copytree(builder.TEMPLATE_DIR, self.project)

    def tags(self):
        return re.findall(r"<audio [^>]*>", (self.project / "index.html").read_text(encoding="utf-8"))

    def test_voice_and_music(self):
        renderer = FakeRenderer()
        result = voice.add_sound(self.project, FIELDS, "voice_music", renderer)
        tags = self.tags()
        self.assertEqual(len(tags), 8)                                  # music + seven lines
        self.assertIn(f'src="{voice.MUSIC_FILE}"', tags[0])
        self.assertIn(f'data-volume="{voice.MUSIC_UNDER_VOICE}"', tags[0])
        self.assertTrue((self.project / voice.MUSIC_FILE).is_file())   # the beat ships with the template
        self.assertEqual({v for _, v in renderer.said}, {voice.VOICE})
        self.assertEqual(result["lines"][0], voice.OPENER)
        for tag in tags[1:]:
            src = re.search(r'src="([^"]+)"', tag).group(1)
            self.assertTrue((self.project / src).is_file())

    def test_music_only_and_off(self):
        voice.add_sound(self.project, FIELDS, "music", FakeRenderer())
        self.assertEqual(len(self.tags()), 1)
        self.assertIn(f'data-volume="{voice.MUSIC_ALONE}"', self.tags()[0])
        voice.add_sound(self.project, FIELDS, "off", FakeRenderer())
        self.assertEqual(self.tags(), [])

    def test_long_script_drops_the_opener_before_a_fact(self):
        result = voice.add_sound(self.project, FIELDS, "voice_music", FakeRenderer(seconds_per_char=0.11))
        self.assertNotIn(voice.OPENER, result["lines"])
        self.assertTrue(result["lines"][-1].startswith("Text or call"))


class OwnerRenderer(FakeRenderer):
    """Has the owner's voice set up; `score` is what the transcript check gives every line."""

    def __init__(self, score=1.0, error=None):
        super().__init__()
        self.tools = SimpleNamespace(voice_python=Path("py.exe"), voice_sample=Path("me.wav"))
        self.score, self.error, self.owner_lines = score, error, []

    def owner_voice(self, texts, outs):
        if self.error:
            raise self.error
        self.owner_lines = list(texts)
        for text, out in zip(texts, outs):
            silent_wav(out, len(text) * self.seconds_per_char)
        return [{"out": str(o), "exact": self.score == 1.0, "score": self.score, "heard": ""} for o in outs]


class OwnerVoiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name) / "work"
        shutil.copytree(builder.TEMPLATE_DIR, self.project)

    def test_owner_voice_says_every_line_when_set_up(self):
        renderer = OwnerRenderer()
        result = voice.add_sound(self.project, FIELDS, "voice_music", renderer)
        self.assertEqual(result["voice"], "owner")
        self.assertEqual(renderer.owner_lines, [text for _, text in voice.script(FIELDS)])
        self.assertEqual(renderer.said, [])                       # Kokoro not used
        self.assertNotIn("voice_problem", result)

    def test_misread_line_falls_back_to_the_standard_voice(self):
        renderer = OwnerRenderer(score=0.6)
        result = voice.add_sound(self.project, FIELDS, "voice_music", renderer)
        self.assertEqual(result["voice"], "kokoro")
        self.assertEqual(len(renderer.said), len(voice.script(FIELDS)))
        self.assertIn("misread", result["voice_problem"])

    def test_failed_owner_voice_falls_back_to_the_standard_voice(self):
        renderer = OwnerRenderer(error=RenderError("no GPU"))
        result = voice.add_sound(self.project, FIELDS, "voice_music", renderer)
        self.assertEqual(result["voice"], "kokoro")
        self.assertIn("no GPU", result["voice_problem"])

    def test_without_setup_the_standard_voice_is_used(self):
        result = voice.add_sound(self.project, FIELDS, "voice_music", FakeRenderer())
        self.assertEqual(result["voice"], "kokoro")


if __name__ == "__main__":
    unittest.main()
