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
