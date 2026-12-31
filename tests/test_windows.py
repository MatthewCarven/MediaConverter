"""The windows, driven for real on a hidden desktop, so nothing shows on the screen or takes the keyboard.

Set MEDIA_CONVERTER_SHOTS to a folder to get pictures of them (needs Pillow).
"""

import ctypes
import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
import uuid
from ctypes import wintypes
from importlib.machinery import SourceFileLoader

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app
import converter as c

from test_converter import X264, frame_numbers, numbered

entry = SourceFileLoader("convert_entry", os.path.join(ROOT, "convert.pyw")).load_module()

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
user32.CreateDesktopW.restype = ctypes.c_void_p
user32.CreateDesktopW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                  wintypes.DWORD, ctypes.c_void_p]
user32.SetThreadDesktop.argtypes = user32.CloseDesktop.argtypes = [ctypes.c_void_p]


class StartupInfo(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("a", ctypes.c_wchar_p), ("desktop", ctypes.c_wchar_p),
                ("title", ctypes.c_wchar_p), ("n", wintypes.DWORD * 8), ("s", wintypes.WORD * 2),
                ("p", ctypes.c_void_p * 4)]


class ProcessInfo(ctypes.Structure):
    _fields_ = [("process", ctypes.c_void_p), ("thread", ctypes.c_void_p), ("pid", wintypes.DWORD),
                ("tid", wintypes.DWORD)]


kernel32.CreateProcessW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
                                    ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_wchar_p,
                                    ctypes.c_void_p, ctypes.c_void_p]
kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, wintypes.UINT]
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


def shoot(window, name):
    """A picture of one of our own windows, never of the screen."""
    folder = os.environ.get("MEDIA_CONVERTER_SHOTS")
    if not folder:
        return
    from PIL import Image
    window.update()
    for f, r in ((user32.GetParent, None), (user32.GetWindowDC, None), (gdi32.CreateCompatibleDC, None),
                 (gdi32.CreateCompatibleBitmap, None), (gdi32.SelectObject, None)):
        f.restype = ctypes.c_void_p
    hwnd = ctypes.c_void_p(user32.GetParent(ctypes.c_void_p(window.winfo_id())))
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    dc = ctypes.c_void_p(user32.GetWindowDC(hwnd))
    memory = ctypes.c_void_p(gdi32.CreateCompatibleDC(dc))
    bitmap = ctypes.c_void_p(gdi32.CreateCompatibleBitmap(dc, w, h))
    gdi32.SelectObject(memory, bitmap)
    user32.PrintWindow(hwnd, memory, 2)
    header = (ctypes.c_uint32 * 10)(40, w, (-h) & 0xFFFFFFFF, 1 | 32 << 16, 0, 0, 0, 0, 0, 0)
    pixels = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(memory, bitmap, 0, h, pixels, header, 0)
    Image.frombuffer("RGB", (w, h), pixels, "raw", "BGRX").save(os.path.join(folder, name + ".png"))
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(memory)
    user32.ReleaseDC(hwnd, dc)


def hidden(test):
    """Run a test on a thread whose windows all open on a desktop nobody is looking at."""
    def run(self):
        self.desktop = f"MediaConverterTest-{uuid.uuid4().hex[:8]}"
        desktop = user32.CreateDesktopW(self.desktop, None, None, 0, 0x10000000, None)
        self.assertTrue(desktop)
        failure = []

        def body():
            try:
                if not user32.SetThreadDesktop(desktop):
                    raise OSError("Not on the hidden desktop: stopping.")
                test(self)
            except BaseException:
                failure.append(traceback.format_exc())  # as text: the exception itself holds on to windows
            gc.collect()  # Tk has to be cleaned up on its own thread

        gc.disable()
        t = threading.Thread(target=body)
        t.start()
        t.join()
        user32.CloseDesktop(desktop)
        if failure:
            self.fail(failure[0])
    run.__name__ = test.__name__
    return run


class Windows(unittest.TestCase):
    real_being_used = staticmethod(app.App._being_used)

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mediaconverter-test-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.inbox = entry.Inbox(os.path.join(self.dir, "state", "MediaConverter-inbox"))
        self.settings = os.path.join(self.dir, "state", "last-custom.json")
        # Matthew's real mouse is no part of this: say where the pointer is instead.
        self.addCleanup(setattr, app.App, "_being_used", app.App._being_used)
        app.App._being_used = lambda a: False
        self.asked = []
        for name, answer in (("askyesno", True), ("showerror", None)):
            self.addCleanup(setattr, app.messagebox, name, getattr(app.messagebox, name))
            setattr(app.messagebox, name, lambda *a, answer=answer, **k: (self.asked.append(a), answer)[1])

    def make(self, name, *args):
        path = os.path.join(self.dir, name)
        subprocess.run(["ffmpeg", "-v", "error", "-y", *(args or ("-f", "lavfi", "-i", "sine=d=1")), path], check=True)
        return path

    def until(self, a, condition, seconds=40):
        """Run the window's own loop until something is true, or it has closed."""
        end = time.time() + seconds
        while time.time() < end:
            try:
                a.root.update()
                a.root.winfo_exists()  # update() alone doesn't mind that the window is gone
            except app.tk.TclError:
                return condition is None
            if condition and condition():
                return True
            time.sleep(0.01)
        return False

    def closed(self, a, seconds=15):
        return self.until(a, None, seconds)

    def states(self, a):
        return [a.state[j] for j in a.jobs]

    @hidden
    def test_list_with_a_failure_stays_open(self):
        good = [self.make(f"song {n}.wav") for n in range(3)]
        bad = os.path.join(self.dir, "broken.mp4")
        with open(bad, "w") as f:
            f.write("nope")
        already = self.make("already.mp3")
        self.inbox.post("mp3", good + [bad, already])
        a = app.App(self.inbox, self.settings)
        self.assertEqual(a.root.state(), "normal")
        self.assertTrue(self.until(a, lambda: a.jobs and not a._count("waiting", "running")))
        self.assertEqual(sorted(self.states(a)), ["done", "done", "done", "failed", "skipped"])
        self.assertFalse(self.until(a, lambda: False, app.CLOSE_AFTER + 1))
        self.assertTrue(a.root.winfo_exists())
        self.assertIn("1 of 5 files failed", a.head["text"])
        a.list.selection_set(str(self.states(a).index("failed")))
        a.root.update()
        self.assertIn("can't read this file", a.detail.get("1.0", "end"))
        shoot(a.root, "list-failure")
        a.close()
        self.assertTrue(self.closed(a))
        self.assertEqual(self.asked, [])

    @hidden
    def test_closes_itself_when_all_is_well(self):
        self.inbox.post("mp3", [self.make("song.wav")])
        a = app.App(self.inbox, self.settings)
        self.assertTrue(self.closed(a))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "song.mp3")))

    @hidden
    def test_a_moving_pointer_keeps_it_open(self):
        app.App._being_used = self.real_being_used
        self.inbox.post("mp3", [self.make("song.wav")])
        a = app.App(self.inbox, self.settings)
        self.until(a, lambda: a._count("done") == 1)
        x, y = a.root.winfo_rootx() + 30, a.root.winfo_rooty() + 30
        a.root.winfo_pointerxy = lambda: (x + int(time.time() * 20) % 50, y)
        self.assertFalse(self.closed(a, app.CLOSE_AFTER + 2))
        a.root.winfo_pointerxy = lambda: (x, y)  # still on the window, but at rest
        self.assertTrue(self.closed(a, app.CLOSE_AFTER + 2))

    @hidden
    def test_a_bug_does_not_leave_a_stuck_window(self):
        self.inbox.post("mp3", [self.make("song.wav")])
        a = app.App(self.inbox, self.settings)
        a._refresh = lambda: 1 / 0
        self.assertTrue(self.closed(a))
        self.assertIn("ZeroDivisionError", self.asked[0][1])

    @hidden
    def test_late_files_join_the_same_window(self):
        first, second = self.make("a.wav"), self.make("b.wav")
        self.inbox.post("mp3", [first])
        a = app.App(self.inbox, self.settings)
        self.until(a, lambda: a._count("done") == 1)
        self.inbox.post("mp3", [second])
        self.assertTrue(self.until(a, lambda: a._count("done") == 2))
        self.assertTrue(self.closed(a))

    @hidden
    def test_cancel(self):
        video = self.make("long.avi", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=25:d=60", "-c:v", "mpeg4")
        other = shutil.copy(video, os.path.join(self.dir, "other.avi"))
        self.inbox.post("mp4", [video, other])
        a = app.App(self.inbox, self.settings)
        self.assertTrue(self.until(a, lambda: a.progress and max(a.progress.values()) > 0.05))
        self.assertEqual(self.states(a), ["running", "waiting"])  # videos go one at a time
        shoot(a.root, "list-running")
        a.close()
        self.assertTrue(self.closed(a))
        self.assertEqual(len(self.asked), 1)
        self.assertEqual([f for f in os.listdir(self.dir) if f != "state"], ["long.avi", "other.avi"])

    @hidden
    def test_custom_sound(self):
        self.inbox.post("custom", [self.make("a.wav"), self.make("b.wav")])
        a = app.App(self.inbox, self.settings)
        self.assertEqual(a.root.state(), "withdrawn")
        w = a.custom
        self.assertNotIn("mp4", w.format.options)
        w.start.set("abc")
        w.convert()
        self.assertIn("isn't a time", w.error["text"])
        w.start.set("0.25")
        w.audio.value = "128"
        w.folder.set(os.path.join(self.dir, "out"))
        w.convert()
        self.assertEqual(a.root.state(), "normal")
        self.assertTrue(self.closed(a))
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir, "out"))), ["a.mp3", "b.mp3"])
        info = c.probe(os.path.join(self.dir, "out", "a.mp3"))
        self.assertAlmostEqual(info.duration, 0.75, delta=0.08)
        self.assertAlmostEqual(int(info.main_audio["bit_rate"]), 128000, delta=1000)

        # Next time it starts from the same choices, but not the same trim.
        self.inbox.post("custom", [self.make("c.wav")])
        a = app.App(self.inbox, self.settings)
        self.assertEqual((a.custom.audio.value, a.custom.start.get()), ("128", ""))
        a.custom.cancel()
        self.assertTrue(self.closed(a))

    @hidden
    def test_custom_video(self):
        clip = self.make("clip.mkv", "-f", "lavfi", "-i", "testsrc2=s=640x480:d=1", "-f", "lavfi", "-i", "sine=d=1",
                         "-c:v", "libx264", "-c:a", "aac")
        self.inbox.post("custom", [clip])
        a = app.App(self.inbox, self.settings)
        w = a.custom
        self.until(a, lambda: "640" in w.about["text"])
        self.assertIn("640×480 H264", w.about["text"])
        shoot(w.window, "custom-video")

        def enabled(box):
            return not box.instate(["disabled"])

        w.video.value = "copy"
        w._adjust()
        self.assertFalse(enabled(w.quality) or enabled(w.height) or enabled(w.gpu_box))
        w.format.value = "webm"
        w._adjust()
        self.assertEqual(list(w.video.options), ["auto", "vp9", "av1", "copy"])
        self.assertFalse(enabled(w.rate))
        w.format.value = "flac"
        w._adjust()
        self.assertFalse(enabled(w.video) or enabled(w.audio))
        shoot(w.window, "custom-flac")
        w.format.value = "mp4"
        w._adjust()
        w.video.value = "hevc"
        w.height.value = 360
        w.quality.value = "Small"
        w.audio.value = "none"
        w._adjust()
        w.convert()
        self.assertTrue(self.closed(a, 30))
        out = c.probe(os.path.join(self.dir, "clip.mp4"))
        self.assertEqual((out.video["codec_name"], out.video["height"], out.audio), ("hevc", 360, []))
        with open(self.settings, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["video"]["quality"], "Small")

    def slice_window(self, *files):
        self.inbox.post("slice", list(files))
        a = app.App(self.inbox, self.settings)
        self.assertEqual(a.root.state(), "withdrawn")
        return a, a.slices[0]

    def pictured(self, w):
        return w.counted and all(side.shown and side.shown == side.number for side in (w.first, w.last))

    @hidden
    def test_slice(self):
        clip = self.make("clip.mkv", *numbered(100), "-f", "lavfi", "-i", "sine=d=4", *X264, "-c:a", "aac")
        a, w = self.slice_window(clip)
        self.assertTrue(w.button.instate(["disabled"]) and w.first.box.instate(["disabled"]))
        w.convert()  # Return, before the frames are counted: nothing happens
        self.assertTrue(self.until(a, lambda: self.pictured(w) and "320" in w.about["text"]))
        self.assertEqual((w.first.number, w.last.number), (1, 100))
        self.assertEqual(w.summary["text"], "100 frames, 0:04.000 long")
        self.assertEqual(w.first.picture["text"] + w.last.picture["text"], "")

        for text in ("0", "101", "", "abc", "-3", "1.5"):
            w.first.text.set(text)
            self.assertEqual(w.summary["text"], "The frames go from 1 to 100.")
            self.assertTrue(w.button.instate(["disabled"]))
        w.first.text.set("50")
        w.last.text.set("49")
        self.assertIn("before the first", w.summary["text"])
        self.assertTrue(w.button.instate(["disabled"]))
        w.convert()
        self.assertEqual((a.jobs, len(a.slices)), ([], 1))

        w.last.box.event_generate("<<Increment>>")  # what Up, the arrow and the wheel do
        self.assertEqual((w.last.number, w.summary["text"]), (50, "1 frame, 0:00.040 long"))
        w._jump(w.last, 1)
        self.assertEqual((w.last.number, w.last.time["text"]), (75, "at 0:02.960"))
        w.last.box.event_generate("<<Decrement>>")
        self.assertEqual((w.last.number, w.summary["text"]), (74, "25 frames, 0:01.000 long"))
        self.assertTrue(self.until(a, lambda: self.pictured(w)))
        # The picture is the frame the box says: read the bars off it.
        for side in (w.first, w.last):
            image = side.image
            bars = [image.get(round((bit + 0.5) * image.width() / 10), image.height() // 2)[0] > 125 for bit in range(10)]
            self.assertEqual(sum(on << bit for bit, on in enumerate(bars)), side.number - 1)
        shoot(w.window, "slice-bars")

        w.quality.value = "Small"
        w.convert()
        self.assertEqual((a.slices, a.root.state()), ([], "normal"))
        self.assertIn("clip.mkv, frames 50 to 74", a.list.item("0")["text"])
        self.assertTrue(self.closed(a, 30))
        self.assertEqual(frame_numbers(os.path.join(self.dir, "clip frames 50-74.mp4")), list(range(49, 74)))
        with open(self.settings, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"slice": {"format": "mp4", "quality": "Small"}})

        a, w = self.slice_window(clip)
        self.assertEqual((w.format.value, w.quality.value), ("mp4", "Small"))
        w.cancel()
        self.assertTrue(self.closed(a))

    @hidden
    def test_slice_pictures_keep_up_with_fast_stepping(self):
        a, w = self.slice_window(self.make("clip.mkv", *numbered(100), *X264))
        self.assertTrue(self.until(a, lambda: self.pictured(w)))
        real, asked = c.Frames.picture, []
        self.addCleanup(setattr, c.Frames, "picture", real)
        c.Frames.picture = lambda frames, number, *size: (asked.append(number), real(frames, number, *size))[1]
        for _ in range(40):  # Up held down
            w.first.box.event_generate("<<Increment>>")
            a.root.update()
        self.assertTrue(self.until(a, lambda: self.pictured(w)))
        self.assertEqual((w.first.shown, asked[-1]), (41, 41))
        self.assertLess(len(asked), 20)
        w.cancel()
        self.assertTrue(self.closed(a))

    @hidden
    def test_slice_of_something_that_is_no_video(self):
        a, w = self.slice_window(self.make("song.mp4", "-f", "lavfi", "-i", "sine=d=1"))
        self.assertTrue(self.until(a, lambda: "no video" in w.summary["text"]))
        self.assertTrue(w.button.instate(["disabled"]))
        w.convert()
        w.cancel()
        self.assertTrue(self.closed(a))

    @hidden
    def test_slices_of_several_files(self):
        clip = self.make("0.mkv", *numbered(5), *X264)
        files = [clip] + [shutil.copy(clip, os.path.join(self.dir, f"{n}.mkv")) for n in range(1, 5)]
        a, _ = self.slice_window(*files)
        self.assertEqual([os.path.basename(w.path) for w in a.slices], ["0.mkv", "1.mkv", "2.mkv"])
        a.slices[1].cancel()
        self.assertTrue(self.until(a, lambda: len(a.slices) == 3))
        self.assertTrue(self.until(a, lambda: all(w.counted for w in a.slices)))
        for w in list(a.slices):
            w.convert()
        self.assertEqual(a.root.state(), "normal")
        self.assertTrue(self.until(a, lambda: a.slices))
        self.assertEqual([os.path.basename(w.path) for w in a.slices], ["4.mkv"])
        self.until(a, lambda: a._count("done") == 3)
        self.assertFalse(self.closed(a, app.CLOSE_AFTER + 1))  # not while there's still one to choose
        a.slices[0].cancel()
        self.assertTrue(self.closed(a))
        self.assertEqual(sorted(f for f in os.listdir(self.dir) if f.endswith(".mp4")),
                         ["0 frames 1-5.mp4", "2 frames 1-5.mp4", "3 frames 1-5.mp4"])

    @hidden
    def test_slice_closed_while_counting(self):
        """The listing of a big file has to stop with the window, not carry on unseen."""
        clip = self.make("clip.mkv", *numbered(5), *X264)
        real = c.Frames._lines
        self.addCleanup(setattr, c.Frames, "_lines", real)
        # Something that would go on for a minute, in place of ffprobe.
        c.Frames._lines = lambda frames, *a: real(frames, "ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i",
                                                 "sine=d=60", "-f", "null", "-")
        a, w = self.slice_window(clip)
        self.assertTrue(self.until(a, lambda: w.frames._process))
        self.until(a, lambda: False, 0.5)  # the window goes on working meanwhile
        self.assertIsNone(w.frames._process.poll())
        shoot(w.window, "slice-counting")
        process = w.frames._process
        w.cancel()
        process.wait(5)
        self.assertTrue(self.closed(a))

    def test_slice_threads_may_outlive_the_window(self):
        """Like the one below, a failure here ends the whole test process."""
        slow = threading.Event()
        threads = []
        real = c.Frames.picture
        self.addCleanup(setattr, c.Frames, "picture", real)

        def late(frames, *_):
            threads.append(threading.current_thread())
            slow.wait(20)
            return b""

        c.Frames.picture = late

        @hidden
        def session(self):
            a, w = self.slice_window(self.make("clip.mkv", *numbered(5), *X264))
            self.assertTrue(self.until(a, lambda: len(threads) == 2))
            w.cancel()
            self.assertTrue(self.closed(a))

        session(self)
        slow.set()
        for t in threads:
            t.join(10)

    def test_background_checks_may_outlive_the_window(self):
        """A failure here isn't a failed assertion: Tk ends the whole test process."""
        slow = threading.Event()
        threads = []
        real = c.has_nvidia
        self.addCleanup(setattr, c, "has_nvidia", real)

        def late():
            threads.append(threading.current_thread())
            slow.wait(20)
            return False

        c.has_nvidia = late

        @hidden
        def session(self):
            self.inbox.post("custom", [self.make("a.wav")])
            a = app.App(self.inbox, self.settings)
            self.until(a, lambda: threads)
            a.custom.cancel()
            self.assertTrue(self.closed(a))

        session(self)
        slow.set()
        threads[0].join(10)

    @hidden
    def test_dark(self):
        self.addCleanup(setattr, app, "dark_mode", app.dark_mode)
        for dark in (True, False):
            app.dark_mode = lambda: dark
            self.inbox.post("custom", [self.make("a.mkv", "-f", "lavfi", "-i", "testsrc2=d=0.2")])
            a = app.App(self.inbox, self.settings)
            self.until(a, lambda: a.custom.nvidia, 5)
            shoot(a.custom.window, "custom-" + ("dark" if dark else "light"))
            a.custom.cancel()
            self.assertTrue(self.closed(a))
            clips = {"wide": "1280x720", "upright": "404x720"} if dark else {"wide": "1280x720"}
            for shape, size in clips.items():
                clip = self.make(shape + ".mp4", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d=4", "-f", "lavfi", "-i", "sine=d=4",
                                 *X264, "-c:a", "aac")
                a, w = self.slice_window(clip)
                self.until(a, lambda: self.pictured(w) and "720" in w.about["text"], 10)
                shoot(w.window, f"slice-{shape}-" + ("dark" if dark else "light"))
                w.last.text.set("0")
                shoot(w.window, f"slice-{shape}-wrong-" + ("dark" if dark else "light"))
                w.cancel()
                self.assertTrue(self.closed(a))

    def test_every_menu_item_is_understood(self):
        import install
        self.addCleanup(setattr, sys, "argv", sys.argv)
        self.addCleanup(setattr, app, "run", app.run)
        self.addCleanup(os.chdir, os.getcwd())
        os.environ["MEDIA_CONVERTER_STATE"] = os.path.join(self.dir, "state")
        self.addCleanup(os.environ.pop, "MEDIA_CONVERTER_STATE")
        got = []
        app.run = lambda inbox, settings: got.extend(inbox.take())
        modes = [mode for _, _, mode, _, _ in install.MENUS["MediaConverter.Video"][1]]
        for mode in modes:
            sys.argv = ["convert.pyw", mode, "C:\\x.mp4"]
            entry.main()
        self.assertEqual(got, [(mode, "C:\\x.mp4") for mode in ("mp3", "mp4", "custom", "slice")])
        sys.argv = ["convert.pyw", "nonsense", "C:\\x.mp4"]
        with self.assertRaises(SystemExit):
            entry.main()

    @hidden
    def test_the_way_explorer_does_it(self):
        """Twenty selected files: twenty copies of the program at once, one window, twenty MP3s."""
        made = self.make("seed.wav")
        folder = os.path.join(self.dir, "Mus%ic & ünï")
        os.makedirs(folder)
        files = [shutil.copy(made, os.path.join(folder, f"track {n:02}.wav")) for n in range(20)]
        # A program planted beside the music must not be run in place of ffmpeg.
        shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "where.exe"), os.path.join(folder, "ffmpeg.exe"))
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        env = dict(os.environ, MEDIA_CONVERTER_STATE=os.path.join(self.dir, "state"), PYTHONDONTWRITEBYTECODE="1")
        block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in env.items()) + "\0")
        running = []
        for path in files:
            si, pi = StartupInfo(), ProcessInfo()
            si.cb, si.desktop = ctypes.sizeof(si), "WinSta0\\" + self.desktop
            command = f'"{pythonw}" "{os.path.join(ROOT, "convert.pyw")}" mp3 "{path}"'
            self.assertTrue(kernel32.CreateProcessW(pythonw, command, None, None, False, 0x400, block, folder,
                                                    ctypes.byref(si), ctypes.byref(pi)))
            running.append(pi)
        end = time.time() + 60
        late = 0
        for pi in running:
            if kernel32.WaitForSingleObject(pi.process, int(max(0, end - time.time()) * 1000)):
                late += 1
                kernel32.TerminateProcess(pi.process, 99)
            kernel32.CloseHandle(pi.process)
            kernel32.CloseHandle(pi.thread)
        self.assertEqual(late, 0, "copies that never finished")
        self.assertEqual(sorted(f for f in os.listdir(folder) if f.endswith(".mp3")),
                         [f"track {n:02}.mp3" for n in range(20)])
        self.assertTrue(self.inbox.empty())


if __name__ == "__main__":
    unittest.main()
