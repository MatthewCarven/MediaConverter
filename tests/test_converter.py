"""Real conversions of small made-up files. Run from the project folder: python -m unittest discover tests"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import converter as c

TONE = ["-f", "lavfi", "-i", "sine=440:d=2:r=44100"]
PICTURE = ["-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=2"]


class Conversions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="mediaconverter-test-")
        cls.addClassCleanup(shutil.rmtree, cls.dir, ignore_errors=True)

    def make(self, name, *args):
        path = os.path.join(self.dir, self._testMethodName, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        done = subprocess.run(["ffmpeg", "-v", "error", "-y", *args, path], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return path

    def convert(self, path, *args, **options):
        """The output's Info. Always checks nothing half-made is left and the original is untouched."""
        before = os.stat(path)
        out = c.Job(path, c.Options(*args, **options)).run()
        after = os.stat(path)
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))
        self.assertNoPartials(path)
        return c.probe(out)

    def assertNoPartials(self, path):
        left = [f for f in os.listdir(os.path.dirname(path)) if f.endswith(".partial")]
        self.assertEqual(left, [])

    # --- MP3 preset

    def test_mp3_from_video(self):
        src = self.make("clip.mp4", *PICTURE, *TONE, "-c:v", "libx264", "-c:a", "aac", "-shortest")
        out = self.convert(src, "mp3", preset=True)
        self.assertEqual(os.path.basename(out.path), "clip.mp3")
        self.assertEqual(out.main_audio["codec_name"], "mp3")
        self.assertIsNone(out.video)
        self.assertAlmostEqual(out.duration, 2, delta=0.1)

    def test_mp3_keeps_tags_and_cover(self):
        cover = self.make("cover.png", "-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1")
        src = self.make("song.flac", *TONE, "-i", cover, "-map", "0", "-map", "1", "-c:v", "copy",
                        "-disposition:v", "attached_pic", "-metadata", "title=Björk — ☃", "-metadata", "artist=Me")
        out = self.convert(src, "mp3", preset=True)
        self.assertEqual(out.tags["title"], "Björk — ☃")
        self.assertEqual(out.tags["artist"], "Me")
        self.assertIsNotNone(out.cover)

    def test_mp3_keeps_ogg_style_tags(self):
        src = self.make("song.opus", *TONE, "-c:a", "libopus", "-metadata", "title=Hello")
        self.assertNotIn("title", c.probe(src).tags)  # the case being tested is really there
        self.assertEqual(self.convert(src, "mp3", preset=True).tags["title"], "Hello")

    def test_mp3_from_surround_and_96k(self):
        src = self.make("film.wav", "-f", "lavfi", "-i", "sine=440:d=1:r=96000", "-ac", "6")
        out = self.convert(src, "mp3", preset=True).main_audio
        self.assertEqual((out["channels"], out["sample_rate"]), (2, "48000"))

    def test_mp3_already(self):
        src = self.make("song.mp3", *TONE)
        with self.assertRaises(c.Skip):
            self.convert(src, "mp3", preset=True)
        self.assertEqual(os.listdir(os.path.dirname(src)), ["song.mp3"])

    def test_mp3_custom_reencodes_an_mp3(self):
        src = self.make("song.mp3", *TONE)
        out = self.convert(src, "mp3", audio="128")
        self.assertEqual(os.path.basename(out.path), "song (2).mp3")
        self.assertAlmostEqual(int(out.main_audio["bit_rate"]), 128000, delta=1000)

    # --- MP4 preset

    def test_mp4_from_old_avi(self):
        src = self.make("old.avi", *PICTURE, *TONE, "-c:v", "mpeg4", "-c:a", "libmp3lame", "-shortest")
        out = self.convert(src, "mp4", preset=True)
        self.assertEqual((out.video["codec_name"], out.video["pix_fmt"]), ("h264", "yuv420p"))
        self.assertEqual(out.main_audio["codec_name"], "aac")

    def test_mp4_copies_what_already_fits(self):
        src = self.make("show.mkv", *PICTURE, *TONE, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest")
        info = c.probe(src)
        first = c.attempts(info, c.Options("mp4", preset=True))[0]
        self.assertEqual(first[first.index("-c:v") + 1], "copy")
        self.assertEqual(first[first.index("-c:a:0") + 1], "copy")
        self.assertEqual(self.convert(src, "mp4", preset=True).video["codec_name"], "h264")

    def test_mp4_reencodes_10_bit_h264(self):
        src = self.make("anime.mkv", *PICTURE, "-c:v", "libx264", "-pix_fmt", "yuv420p10le")
        self.assertEqual(self.convert(src, "mp4", preset=True).video["pix_fmt"], "yuv420p")

    def test_mp4_already(self):
        src = self.make("clip.mp4", *PICTURE, *TONE, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest")
        with self.assertRaises(c.Skip):
            self.convert(src, "mp4", preset=True)

    def test_mp4_odd_size(self):
        src = self.make("odd.mkv", "-f", "lavfi", "-i", "testsrc2=s=321x243:d=1", "-c:v", "ffv1")
        v = self.convert(src, "mp4", preset=True).video
        self.assertEqual((v["width"], v["height"]), (320, 242))

    def test_mp4_hdr_becomes_ordinary(self):
        src = self.make("hdr.mkv", *PICTURE, "-vf", "format=yuv420p10le", "-c:v", "libx265", "-x265-params",
                        "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc")
        self.assertIn(c.probe(src).video.get("color_transfer"), c.HDR_TRANSFERS)
        v = self.convert(src, "mp4", preset=True).video
        self.assertEqual((v["pix_fmt"], v["color_transfer"]), ("yuv420p", "bt709"))

    def test_mp4_keeps_every_track_and_text_subtitles(self):
        subs = os.path.join(self.dir, "subs.srt")
        with open(subs, "w") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nHello\n")
        src = self.make("film.mkv", *PICTURE, *TONE, *TONE, "-i", subs, "-map", "0", "-map", "1", "-map", "2",
                        "-map", "3", "-c:v", "libx264", "-c:a:0", "ac3", "-ac:a:0", "6", "-c:a:1", "aac")
        out = self.convert(src, "mp4", preset=True)
        self.assertEqual([(s["codec_name"], s["channels"]) for s in out.audio], [("aac", 6), ("aac", 1)])
        self.assertEqual([s["codec_name"] for s in out.subs], ["mov_text"])

    def test_mp4_falls_back_when_copying_fails(self):
        src = self.make("clip.mkv", *PICTURE, "-c:v", "libx264", "-pix_fmt", "yuv420p")
        real = c.attempts
        c.attempts = lambda i, o: [["-i", i.path, "-c:v", "nonsense", "-f", "mp4"]] + real(i, o)[1:]
        self.addCleanup(setattr, c, "attempts", real)
        self.assertEqual(self.convert(src, "mp4", preset=True).video["codec_name"], "h264")

    def test_mp4_from_sound_only(self):
        src = self.make("song.wav", *TONE)
        with self.assertRaisesRegex(c.ConvertError, "no video"):
            self.convert(src, "mp4", preset=True)

    # --- Custom

    def test_every_sound_format(self):
        src = self.make("film.mkv", *PICTURE, "-f", "lavfi", "-i", "sine=440:d=1:r=44100", "-ac", "6", "-c:a", "ac3")
        for key, fmt in c.FORMATS.items():
            if not fmt.video:
                with self.subTest(key):
                    self.assertTrue(self.convert(src, key).main_audio)

    def test_every_video_format_and_codec(self):
        src = self.make("clip.avi", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=0.4", *TONE, "-c:v", "mpeg4", "-shortest")
        for key, fmt in c.FORMATS.items():
            for codec in fmt.video:
                with self.subTest(f"{key} {codec}"):
                    out = self.convert(src, key, video=codec)
                    self.assertEqual(out.video["codec_name"], codec)
                    self.assertTrue(out.main_audio)

    def test_nvidia(self):
        if not c.has_nvidia():
            self.skipTest("no NVIDIA encoder here")
        src = self.make("clip.avi", *PICTURE, "-c:v", "mpeg4")
        for codec in ("h264", "hevc"):
            out = self.convert(src, "mp4", video=codec, gpu=True)
            self.assertEqual(out.video["codec_name"], codec)

    def test_flac_stays_16_bit(self):
        src = self.make("song.mp3", *TONE)
        self.assertEqual(self.convert(src, "flac").main_audio["sample_fmt"], "s16")

    def test_24_bit_stays_24_bit(self):
        src = self.make("song.wav", *TONE, "-c:a", "pcm_s24le")
        self.assertEqual(c.bit_depth(self.convert(src, "flac").main_audio), 24)

    def test_shrinks_by_the_short_side(self):
        for size, want in (("1280x720", (426, 240)), ("720x1280", (240, 426)), ("160x120", (160, 120))):
            with self.subTest(size):
                src = self.make(f"{size}.mkv", "-f", "lavfi", "-i", f"testsrc2=s={size}:d=0.2", "-c:v", "libx264")
                v = self.convert(src, "mp4", height=240).video
                self.assertEqual((v["width"], v["height"]), want)

    def test_trim_frame_rate_and_sound_options(self):
        src = self.make("clip.mkv", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=50:d=4", "-f", "lavfi", "-i",
                        "sine=d=4:r=48000", "-ac", "2", "-c:v", "libx264", "-c:a", "aac")
        out = self.convert(src, "mp4", start=1, end=2.5, fps=25, channels=1, rate=44100, audio="96")
        self.assertAlmostEqual(out.duration, 1.5, delta=0.1)
        self.assertEqual(out.video["avg_frame_rate"], "25/1")
        self.assertEqual((out.main_audio["channels"], out.main_audio["sample_rate"]), (1, "44100"))

    def test_no_sound(self):
        src = self.make("clip.avi", *PICTURE, *TONE, "-c:v", "mpeg4", "-shortest")
        self.assertEqual(self.convert(src, "mp4", audio="none").audio, [])

    def test_extra_options(self):
        src = self.make("song.wav", *TONE)
        self.assertEqual(self.convert(src, "mp3", extra='-metadata title="Two words"').tags["title"], "Two words")
        with self.assertRaisesRegex(c.ConvertError, "unclosed quote"):
            self.convert(src, "mp3", extra='-metadata title="oops')

    # --- Files and failures

    def test_never_overwrites(self):
        src = self.make("song.wav", *TONE)
        names = {os.path.basename(self.convert(src, "mp3").path) for _ in range(3)}
        self.assertEqual(names, {"song.mp3", "song (2).mp3", "song (3).mp3"})

    def test_awkward_names(self):
        for name in ("100% real & 'loud' [x] ^!.wav", "日本語 ñ.wav", "-dash.wav", "a.b.c.wav"):
            with self.subTest(name):
                src = shutil.copy(self.make("plain.wav", *TONE), os.path.join(self.dir, self._testMethodName, name))
                self.assertEqual(os.path.basename(self.convert(src, "mp3").path), name[:-4] + ".mp3")

    def test_not_media(self):
        path = os.path.join(self.dir, "fake.mp4")
        with open(path, "w") as f:
            f.write("this is not a video")
        with self.assertRaisesRegex(c.ConvertError, "can't read"):
            self.convert(path, "mp3")

    def test_ffmpeg_failure_says_why_and_cleans_up(self):
        src = self.make("song.wav", *TONE)
        with self.assertRaisesRegex(c.ConvertError, "nosuchfilter"):
            c.Job(src, c.Options("mp3", extra="-af nosuchfilter")).run()
        self.assertNoPartials(src)

    def test_cancel_and_progress(self):
        src = self.make("long.wav", "-f", "lavfi", "-i", "sine=d=3600:r=44100")
        job = c.Job(src, c.Options("mp3"))
        seen, result = [], []

        def run():
            try:
                job.run(lambda fraction, speed: seen.append(fraction))
            except Exception as e:
                result.append(type(e))

        t = threading.Thread(target=run)
        t.start()
        deadline = time.time() + 20
        while len([s for s in seen if s]) < 2 and time.time() < deadline:
            time.sleep(0.02)
        job.cancel()
        t.join(10)
        self.assertEqual(result, [c.Cancelled])
        self.assertEqual(seen, sorted(seen))
        self.assertTrue(0 < seen[-1] < 1, seen[-1])
        self.assertEqual(os.listdir(os.path.dirname(src)), ["long.wav"])

    def test_times(self):
        for text, want in (("", 0), ("90", 90), ("1:30", 90), ("1:00:00.5", 3600.5)):
            self.assertEqual(c.parse_time(text), want)
        for text in ("abc", "1:2:3:4", "-5", "1:-5"):
            with self.assertRaises(c.ConvertError):
                c.parse_time(text)


if __name__ == "__main__":
    unittest.main()
