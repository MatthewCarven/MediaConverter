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
X264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast", "-bf", "3"]


def numbered(count, rate=25, then=""):
    """Frames that can be told apart: each has its number on it, from 0, as ten black or white bars."""
    bars = "geq=lum='if(bitand(floor(N/pow(2,floor(X/32))),1),235,16)':cb=128:cr=128"
    return ["-f", "lavfi", "-i", f"color=s=320x64:r={rate},trim=end_frame={count},{bars}{then}"]


def read_bars(grey):
    return [sum((grey[i + bit] > 125) << bit for bit in range(10)) for i in range(0, len(grey), 10)]


def frame_numbers(path):
    """The number on every frame of a file, in the order they're shown."""
    return read_bars(subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-vf",
         "scale=10:1:flags=area,format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout)


def frame_times(path):
    said = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                           "-of", "csv=p=0", path], capture_output=True, check=True, text=True).stdout
    return sorted(float(line.strip(",")) for line in said.split())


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

    # --- Slices

    def frames(self, path):
        frames = c.Frames(path)
        frames.read()
        return frames

    def slices(self, path, *wanted, options=("mp4",), **more):
        """Cut each (first, last) and check that exactly those frames come out, at the same pace."""
        frames = self.frames(path)
        there = frame_numbers(path)
        self.assertEqual(len(frames), len(there))
        out = None
        for first, last in wanted:
            with self.subTest(os.path.basename(path), first=first, last=last):
                cut = frames.cut(first, last)
                out = self.convert(path, *options, cut=cut, **more)
                self.assertEqual(frame_numbers(out.path), there[first - 1:last])
                begin = frames.times[first - 1]
                for got, want in zip(frame_times(out.path), frames.times[first - 1:last], strict=True):
                    self.assertAlmostEqual(got, want - begin, delta=0.0015)
        return out

    def test_slice_b_frames(self):
        # Copying would fit here, and would be wrong: the only keyframes are 1, 101 and 201.
        src = self.make("clip.mp4", *numbered(240), *X264, "-g", "100", "-sc_threshold", "0")
        self.slices(src, (1, 1), (1, 7), (2, 2), (100, 102), (101, 101), (150, 163), (240, 240), (236, 240), (1, 240))

    def test_slice_uneven_pace(self):
        # Gaps of 55, 55 and 10 ms, and a pause of nearly a second after every 50 frames.
        pace = ",settb=1/90000,setpts='(N*40+15*mod(N,3)+floor(N/50)*900)/1000/TB'"
        for name, clock in (("phone.mp4", "1/90000"), ("screen.mkv", "1/1000")):
            src = self.make(name, *numbered(120, then=pace), *X264, "-fps_mode", "passthrough", "-enc_time_base", clock)
            self.slices(src, (1, 4), (49, 52), (50, 50), (75, 101), (118, 120))

    def test_slice_film_rate(self):
        for name in ("film.mkv", "film.mp4"):  # 23.976 a second never lands on a whole millisecond
            src = self.make(name, *numbered(100, "24000/1001"), *X264, "-g", "30")
            self.slices(src, (2, 2), (31, 31), (44, 77), (100, 100))

    def test_slice_clock_not_from_zero(self):
        shifted = ["-filter_complex", "[0:v]setpts=PTS+0.72/TB[v]", "-map", "[v]", "-map", "1:a"]
        for name in ("late.mp4", "late.mkv"):  # the sound begins at 0 and the picture at 0.72
            src = self.make(name, *numbered(60), "-f", "lavfi", "-i", "sine=d=3.1", *shifted, *X264, "-c:a", "aac")
            self.assertAlmostEqual(self.frames(src).times[0], 0.72, delta=0.001)
            self.slices(src, (1, 1), (1, 5), (30, 41), (60, 60))
        src = self.make("tv.ts", *numbered(300), "-f", "lavfi", "-i", "sine=d=12", *X264, "-g", "100",
                        "-x264-params", "open-gop=1", "-c:a", "aac")
        self.assertGreater(self.frames(src).times[0], 1)
        self.slices(src, (1, 1), (99, 103), (251, 260), (300, 300))
        self.slices(src, (150, 155), audio="none")  # ffmpeg would move the clock if only the picture were read

    def test_slice_recording_that_starts_midway(self):
        whole = self.make("whole.ts", *numbered(300), *X264, "-g", "100", "-sc_threshold", "0")
        with open(whole, "rb") as f:
            data = f.read()
        src = os.path.join(os.path.dirname(whole), "midway.ts")
        with open(src, "wb") as f:
            f.write(data[len(data) // 188 // 6 * 188:])
        self.assertEqual(frame_numbers(src)[0], 100)  # nothing before the first keyframe can be shown
        self.slices(src, (1, 3), (99, 104), (200, 200))

    def test_slice_files_that_leave_out_times(self):
        for name, codec in (("divx.avi", ["-c:v", "mpeg4", "-q:v", "3", "-bf", "2"]), ("h264.avi", X264),
                            ("dvd.mpg", ["-c:v", "mpeg2video", "-q:v", "3", "-bf", "2"])):
            src = self.make(name, *numbered(250), *codec, "-g", "60")
            self.slices(src, (1, 2), (59, 63), (200, 200), (248, 250))

    def test_slice_every_codec(self):
        pace = ",settb=1/90000,setpts='(N*40+15*mod(N,3))/1000/TB'"
        src = self.make("clip.mp4", *numbered(60, then=pace), *X264, "-fps_mode", "passthrough", "-enc_time_base", "1/90000")
        for key, fmt in c.FORMATS.items():
            for codec in fmt.video:
                self.slices(src, (33, 50), options=(key,), video=codec)

    def test_slice_cuts_the_sound_to_match(self):
        beep = "aevalsrc='if(between(t,2,2.1),0.5*sin(2*PI*1000*t),0)':s=48000:d=4"
        for name in ("clip.mp4", "clip.mkv", "clip.ts"):
            src = self.make(name, *numbered(100), "-f", "lavfi", "-i", beep, *X264, "-g", "30", "-c:a", "aac")
            out = self.slices(src, (46, 65))  # 1.8 to 2.6 seconds, so the beep should be at 0.2
            with self.subTest(name):
                sound = subprocess.run(["ffmpeg", "-v", "error", "-i", out.path, "-f", "s16le", "-ac", "1", "-ar",
                                        "48000", "-"], capture_output=True, check=True).stdout
                sound = memoryview(sound).cast("h")
                self.assertAlmostEqual(len(sound) / 48000, 0.8, delta=0.025)
                self.assertAlmostEqual(next(i for i, s in enumerate(sound) if abs(s) > 3000) / 48000, 0.2, delta=0.01)
                self.assertAlmostEqual(out.duration, 0.8, delta=0.025)

    def test_slice_where_the_sound_has_ended(self):
        src = self.make("clip.mkv", *numbered(100), "-f", "lavfi", "-i", "sine=d=2", *X264, "-c:a", "aac")
        for key in ("mp4", "mkv", "webm"):
            self.slices(src, (90, 95), options=(key,))

    def test_slice_without_sound(self):
        src = self.make("clip.mkv", *numbered(50), *X264)
        self.assertEqual(self.slices(src, (10, 20)).audio, [])

    def test_slice_moves_and_trims_subtitles(self):
        subs = os.path.join(self.dir, "slice.srt")
        with open(subs, "w") as f:
            f.write("1\n00:00:00,200 --> 00:00:00,400\nbefore\n\n2\n00:00:02,000 --> 00:00:03,900\ninside\n")
        src = self.make("film.mkv", *numbered(100), "-i", subs, "-map", "0", "-map", "1", *X264)
        for key in ("mkv", "mp4", "webm"):
            out = self.slices(src, (46, 65), options=(key,))  # 1.8 to 2.6
            text = subprocess.run(["ffmpeg", "-v", "error", "-i", out.path, "-map", "0:s", "-f", "srt", "-"],
                                  capture_output=True, check=True, text=True).stdout
            self.assertIn("00:00:00,200 --> 00:00:00,800", text)
            self.assertNotIn("before", text)
            self.assertAlmostEqual(out.duration, 0.8, delta=0.01)

    def test_slice_names(self):
        src = self.make("clip.mp4", *numbered(9), *X264)
        cut = self.frames(src).cut(3, 5)
        self.assertEqual([os.path.basename(self.convert(src, "mp4", cut=cut).path) for _ in range(2)],
                         ["clip frames 3-5.mp4", "clip frames 3-5 (2).mp4"])

    def test_slice_with_the_wrong_count_is_not_kept(self):
        src = self.make("clip.mp4", *numbered(50), *X264)
        cut = self.frames(src).cut(3, 5)
        with self.assertRaisesRegex(c.ConvertError, "should have 4 frames but came out with 3"):
            self.convert(src, "mp4", cut=cut._replace(last=6))
        self.assertEqual(os.listdir(os.path.dirname(src)), ["clip.mp4"])

    def test_slice_reads_from_the_beginning_if_seeking_goes_wrong(self):
        src = self.make("clip.mp4", *numbered(150), *X264, "-g", "50", "-sc_threshold", "0")
        cut = self.frames(src).cut(80, 90)._replace(seek=4.1)  # lands on frame 101, past the slice
        self.assertEqual(frame_numbers(self.convert(src, "mp4", cut=cut).path), list(range(79, 90)))

    def test_slice_pictures(self):
        pace = ",settb=1/90000,setpts='(N*40+15*mod(N,3))/1000/TB'"
        for name in ("clip.mkv", "clip.ts", "clip.avi"):
            steady = name.endswith("avi")
            src = self.make(name, *numbered(120, then="" if steady else pace), *X264, "-g", "50",
                            *([] if steady else ["-fps_mode", "passthrough", "-enc_time_base", "1/1000"]))
            frames = self.frames(src)
            for number in (1, 2, 50, 51, 77, 120):
                with self.subTest(name, number=number):
                    ppm = frames.picture(number, 100, 100)
                    head, size, _, pixels = ppm.split(b"\n", 3)
                    self.assertEqual((head, size), (b"P6", b"100 20"))
                    row = pixels[10 * 300:11 * 300:3]  # the red of the middle row
                    self.assertEqual(read_bars(row[5::10]), [number - 1])

    def test_slice_two_frames_at_the_same_moment(self):
        # Every tenth frame is given the time of the one before it, so it's never seen.
        src = self.make("odd.mkv", *numbered(100, then=",setpts='N-eq(mod(N,10),9)'"), *X264, "-fps_mode", "passthrough")
        self.assertEqual(len(frame_times(src)), 100)
        frames = self.frames(src)
        self.assertEqual(len(frames), 90)
        out = self.convert(src, "mp4", cut=frames.cut(8, 11))
        self.assertEqual(frame_numbers(out.path), [7, 8, 10, 11])
        self.assertAlmostEqual(out.duration, 0.2, delta=0.001)  # frame 9's place is on show for twice as long
        for number in (8, 9, 10):
            self.assertTrue(frames.picture(number, 50, 50))

    def test_frames_jump_by_time(self):
        frames = c.Frames("")
        frames.times = [0, 0.5, 1, 1.5, 5, 5.5]
        self.assertEqual([frames.jump(n, 1) for n in (1, 2, 4, 5, 6)], [3, 4, 5, 6, 6])
        self.assertEqual([frames.jump(n, -1) for n in (6, 5, 4, 3, 1)], [4, 4, 2, 1, 1])

    def test_frames_of_a_sound_file(self):
        with self.assertRaisesRegex(c.ConvertError, "no video"):
            self.frames(self.make("song.wav", *TONE))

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
