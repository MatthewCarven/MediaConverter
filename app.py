"""The windows: the list of conversions under way, the Custom options, and Slice."""

import ctypes
import gc
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
import winreg
from dataclasses import asdict, fields
from tkinter import filedialog, messagebox, ttk

import converter as c

TITLE = "Media Converter"
ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.ico")
SOUND_JOBS_AT_ONCE = 4  # a video uses every core by itself, so those go one at a time
CLOSE_AFTER = 3.0  # seconds the window stays up once everything has worked
SLICES_AT_ONCE = 3  # windows; any more files wait for one to close

LIGHT = dict(bg="#f5f5f7", panel="#ffffff", text="#1b1b1f", dim="#62626b", line="#d3d3da",
             accent="#2f6fde", on_accent="#ffffff", bad="#b3261e", good="#1f7a3d", off="#a3a3ab")
DARK = dict(bg="#1f1f23", panel="#2a2a30", text="#ececf1", dim="#a5a5b0", line="#43434c",
            accent="#5b93f5", on_accent="#0d1220", bad="#ff8a80", good="#7fd79a", off="#6c6c77")


def dark_mode():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def clock(seconds):
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def fine_clock(seconds):
    """With thousandths, which is enough to tell any two frames apart."""
    whole, thousandths = divmod(round(max(0.0, seconds) * 1000), 1000)
    return f"{clock(whole)}.{thousandths:03}"


def short(name):
    return name if len(name) <= 48 else name[:30] + "…" + name[-17:]


def run(inbox, settings_path):
    for call in (lambda: ctypes.windll.shcore.SetProcessDpiAwareness(1),
                 lambda: ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MediaConverter")):
        try:
            call()
        except (OSError, AttributeError):
            pass
    # Tk objects may only be cleaned up on the thread that made them, and Python's collector runs on
    # whichever thread it likes. So keep it off, and tidy up here once the window is gone. For the same
    # reason the workers below are given a queue to answer on, and never a window.
    gc.disable()
    App(inbox, settings_path).root.mainloop()
    gc.collect()


def work(job, events):
    """Thread: one conversion."""
    try:
        job.run(lambda fraction, speed: events.put((job, "running", fraction, speed)))
        events.put((job, "done", 1.0, ""))
    except c.Skip as e:
        events.put((job, "skipped", 1.0, str(e)))
    except c.Cancelled:
        events.put((job, "cancelled", 0.0, ""))
    except c.ConvertError as e:
        events.put((job, "failed", 0.0, str(e)))
    except Exception:
        events.put((job, "failed", 0.0, traceback.format_exc()))


def describe(path, found):
    """Thread: a line about the file for the top of the Custom and Slice windows."""
    try:
        info = c.probe(path)
    except c.ConvertError as e:
        return found.put(("about", path, str(e).splitlines()[0]))
    words = [clock(info.duration)] if info.duration else []
    if info.video:
        v = info.video
        words.append(f"{v.get('width')}×{v.get('height')} {v.get('codec_name', '').upper()}")
    if info.main_audio:
        a = info.main_audio
        layout = {1: "mono", 2: "stereo"}.get(a.get("channels"), f"{a.get('channels')} channels")
        words.append(f"{a.get('codec_name', '').upper()} {layout}")
    found.put(("about", path, "  ·  ".join(words)))


def look_for_nvidia(found):
    """Thread: takes about a second, so the Custom window doesn't wait for it."""
    found.put(("nvidia", c.has_nvidia()))


def count_frames(frames, found):
    """Thread: takes seconds for a film, and minutes for some old kinds of file."""
    try:
        frames.read(lambda fraction: found.put(("counting", fraction)))
        found.put(("counted",))
    except c.Cancelled:
        pass
    except c.ConvertError as e:
        found.put(("failed", str(e)))
    except Exception:
        found.put(("failed", traceback.format_exc()[-600:]))


def look(frames, side, number, size, found):
    """Thread: one frame as a picture."""
    try:
        data = frames.picture(number, *size)
    except (c.ConvertError, OSError):
        data = b""
    found.put(("picture", side, number, data))


class App:
    """The list window. It stays hidden while there's only a Custom or Slice window to show."""

    def __init__(self, inbox, settings_path):
        self.inbox = inbox
        self.settings_path = settings_path
        self.jobs = []
        self.state = {}  # job -> waiting, running, done, skipped, failed, cancelled
        self.progress = {}
        self.began = {}
        self.events = queue.Queue()
        self.custom = None
        self.slices = []  # their windows
        self.to_slice = []  # files waiting for one
        self.closing = False
        self.asking = False
        self.finished_at = None
        self.pointer = None

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = self._crashed
        self.colours = DARK if dark_mode() else LIGHT
        self.scale = self.root.winfo_fpixels("1i") / 96
        self._style()
        self._build()
        self.tick()

    def px(self, n):
        return round(n * self.scale)

    # --- Looks

    def _style(self):
        p = self.colours
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", background=p["bg"], foreground=p["text"], bordercolor=p["line"], darkcolor=p["bg"],
                    lightcolor=p["bg"], troughcolor=p["line"], fieldbackground=p["panel"], focuscolor=p["accent"],
                    insertcolor=p["text"], selectbackground=p["accent"], selectforeground=p["on_accent"])
        s.map(".", foreground=[("disabled", p["off"])])
        s.configure("Dim.TLabel", foreground=p["dim"])
        s.configure("Bad.TLabel", foreground=p["bad"])
        s.configure("Head.TLabel", font=("Segoe UI Semibold", 12))
        s.configure("Section.TLabel", font=("Segoe UI Semibold", 9), foreground=p["dim"])
        s.configure("TButton", background=p["panel"], padding=(self.px(14), self.px(5)), relief="flat")
        s.map("TButton", background=[("active", p["line"]), ("disabled", p["bg"])])
        s.configure("Main.TButton", background=p["accent"], foreground=p["on_accent"], bordercolor=p["accent"])
        s.map("Main.TButton", background=[("active", p["accent"]), ("disabled", p["line"])])
        for w in ("TCombobox", "TEntry", "TSpinbox"):
            s.configure(w, padding=self.px(4), arrowcolor=p["text"], background=p["panel"])
            s.map(w, fieldbackground=[("disabled", p["bg"]), ("readonly", p["panel"])],
                  foreground=[("disabled", p["off"])], arrowcolor=[("disabled", p["off"])],
                  background=[("disabled", p["bg"])], bordercolor=[("focus", p["accent"])],
                  selectbackground=[("readonly", p["panel"])], selectforeground=[("readonly", p["text"])])
        s.configure("TSpinbox", arrowsize=self.px(13))
        s.configure("TCheckbutton", indicatorbackground=p["panel"], indicatorforeground=p["on_accent"],
                    indicatorsize=self.px(13))
        s.map("TCheckbutton", background=[("active", p["bg"])],
              indicatorbackground=[("disabled", p["bg"]), ("selected", p["accent"])])
        s.configure("Treeview", background=p["panel"], fieldbackground=p["panel"], rowheight=self.px(26),
                    borderwidth=0)
        s.map("Treeview", background=[("selected", p["line"])], foreground=[("selected", p["text"])])
        s.configure("Horizontal.TProgressbar", background=p["accent"], bordercolor=p["line"],
                    lightcolor=p["accent"], darkcolor=p["accent"], thickness=self.px(8))
        s.configure("Vertical.TScrollbar", background=p["line"], arrowcolor=p["dim"], troughcolor=p["bg"],
                    gripcount=0, bordercolor=p["panel"], lightcolor=p["line"], darkcolor=p["line"])
        s.map("Vertical.TScrollbar", background=[("active", p["dim"])])
        self.root.configure(bg=p["bg"])
        for name, colour in (("background", p["panel"]), ("foreground", p["text"]),
                             ("selectBackground", p["accent"]), ("selectForeground", p["on_accent"])):
            self.root.option_add(f"*TCombobox*Listbox.{name}", colour)

    def dress(self, window, shift=0):
        """Icon, dark title bar, middle of the screen. Call once its contents are in place."""
        if os.path.exists(ICON):
            window.iconbitmap(ICON)
        window.update_idletasks()
        w, h = max(window.winfo_reqwidth(), window.winfo_width()), window.winfo_reqheight()
        x, y = (window.winfo_screenwidth() - w) // 2, (window.winfo_screenheight() - h) // 3
        window.geometry(f"+{x + shift}+{y + shift}")
        if self.colours is DARK:
            on = ctypes.c_int(1)
            handle = ctypes.c_void_p(ctypes.windll.user32.GetParent(ctypes.c_void_p(window.winfo_id())))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 20, ctypes.byref(on), 4)

    # --- The list window

    def _build(self):
        root, px = self.root, self.px
        root.title(TITLE)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda e: self.close())
        frame = ttk.Frame(root, padding=px(16))
        frame.pack(fill="both", expand=True)
        self.head = ttk.Label(frame, style="Head.TLabel")
        self.head.pack(anchor="w")
        self.bar = ttk.Progressbar(frame, maximum=1.0)
        self.bar.pack(fill="x", pady=(px(10), px(12)))

        # Packed from the bottom up, so a small window loses list rows and not the buttons.
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x", pady=(px(12), 0))
        self.show_button = ttk.Button(buttons, text="Show in folder", command=self.show_in_folder)
        self.show_button.pack(side="left")
        self.close_button = ttk.Button(buttons, command=self.close)
        self.close_button.pack(side="right")
        self.detail = tk.Text(frame, height=4, wrap="word", relief="flat", font="TkDefaultFont", padx=px(8),
                              pady=px(6), bg=self.colours["panel"], fg=self.colours["bad"], state="disabled")

        middle = ttk.Frame(frame)
        middle.pack(fill="both", expand=True)
        self.list = ttk.Treeview(middle, columns=("status",), height=6, selectmode="browse", show="tree")
        self.list.column("#0", width=px(360), minwidth=px(150), stretch=True)
        self.list.column("status", width=px(210), minwidth=px(150), stretch=False, anchor="e")
        scroll = ttk.Scrollbar(middle, command=self.list.yview)

        def scrolled(first, last):
            if float(first) <= 0 and float(last) >= 1:
                scroll.pack_forget()
            else:
                scroll.pack(side="right", fill="y", before=self.list)
            scroll.set(first, last)

        self.list.configure(yscrollcommand=scrolled)
        self.list.pack(side="left", fill="both", expand=True)
        self.list.tag_configure("failed", foreground=self.colours["bad"])
        self.list.tag_configure("done", foreground=self.colours["good"])
        for tag in ("skipped", "cancelled", "waiting"):
            self.list.tag_configure(tag, foreground=self.colours["dim"])
        self.list.bind("<<TreeviewSelect>>", lambda e: self._show_detail())
        self.list.bind("<Double-1>", lambda e: self.show_in_folder())
        root.minsize(px(420), px(260))

    def add(self, path, opts):
        job = c.Job(path, opts)
        self.jobs.append(job)
        self.state[job] = "waiting"
        self.progress[job] = 0.0
        name = os.path.basename(path)
        if opts.cut:
            name += f", frames {opts.cut.first} to {opts.cut.last}"
        name += f"  →  {c.FORMATS[opts.format].label.split(' (')[0]}"
        self.list.insert("", "end", iid=str(len(self.jobs) - 1), text=name, values=("Waiting",), tags=("waiting",))
        if self.root.state() == "withdrawn":
            self.dress(self.root)
            self.root.deiconify()
            self.root.lift()

    def tick(self):
        """Ten times a second. If this ever breaks the window is no use, so say why and go."""
        try:
            finished = self._step()
        except Exception:
            self._crashed(*sys.exc_info())
            for job in self.jobs:
                job.cancel()
            finished = True
        if finished:
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            self.root.destroy()
        else:
            self.root.after(100, self.tick)

    def _step(self):
        """New files, news from the workers, next jobs. True when it's time to close."""
        customs = []
        for mode, path in self.inbox.take():
            if mode == "custom":
                customs.append(path)
            elif mode == "slice":
                self.to_slice.append(path)
            else:
                self.add(path, c.Options(mode, preset=True))
        if customs:
            if self.custom:
                self.custom.add_files(customs)
            else:
                self.custom = Custom(self, customs)
        while self.to_slice and len(self.slices) < SLICES_AT_ONCE:
            self.slices.append(Slice(self, self.to_slice.pop(0)))

        while True:
            try:
                self._news(*self.events.get_nowait())
            except queue.Empty:
                break
        if not self.closing:
            self._start_some()
        self._refresh()
        return self._should_quit()

    def _count(self, *states):
        return sum(s in states for s in self.state.values())

    def _start_some(self):
        for job in self.jobs:
            if self.state[job] != "waiting":
                continue
            same = sum(s == "running" and j.heavy == job.heavy for j, s in self.state.items())
            if same < (1 if job.heavy else SOUND_JOBS_AT_ONCE):
                self.state[job] = "running"
                self.began[job] = time.time()
                self._set(job, "Starting")
                # Keep the laptop from going to sleep halfway (undone when the window closes).
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
                threading.Thread(target=work, args=(job, self.events), daemon=True).start()

    def _set(self, job, text):
        self.list.item(str(self.jobs.index(job)), values=(text,), tags=(self.state[job],))

    def _news(self, job, state, fraction, text):
        self.state[job] = state
        self.progress[job] = fraction or 0.0
        if state == "running":
            if not fraction:
                words = ["Working"]
            else:
                spent = time.time() - self.began[job]
                words = [f"{fraction:.0%}"]
                if spent > 2:
                    words.append(f"{clock(spent / fraction - spent)} left")
            if text and text != "N/A":
                words.append(text.replace("x", "×"))
            self._set(job, "  ·  ".join(words))
            return
        job.note = text
        self._set(job, {"done": f"Done in {clock(time.time() - self.began[job])}", "skipped": "Skipped",
                        "cancelled": "Cancelled", "failed": "Failed"}[state])
        if self._selected() is job:
            self._show_detail()
        elif state in ("failed", "skipped") and not self.list.selection():
            self.list.selection_set(str(self.jobs.index(job)))
            self.list.see(str(self.jobs.index(job)))

    def _refresh(self):
        if not self.jobs:
            return
        busy = self._count("waiting", "running")
        total, failed = len(self.jobs), self._count("failed")
        files = "1 file" if total == 1 else f"{total} files"
        if busy:
            head = f"Converting {files}"
            if self._count("done"):
                head += f", {self._count('done')} done"
            self.finished_at = None
        else:
            head = f"{failed} of {files} failed" if failed else "Cancelled" if self._count("cancelled") else \
                "Nothing to do" if self._count("skipped") == total else "All done"
            self.finished_at = self.finished_at or time.time()
        if failed and busy:
            head += f", {failed} failed"
        self.head.configure(text=head)
        overall = sum(1.0 if self.state[j] not in ("waiting", "running") else self.progress[j] for j in self.jobs) / total
        self.bar.configure(value=overall)
        self.root.title(f"{overall:.0%} - {TITLE}" if busy else f"{head} - {TITLE}")
        self.close_button.configure(text="Cancel" if busy else "Close")
        self.show_button.state(["!disabled" if self._count("done") else "disabled"])

    def _selected(self):
        chosen = self.list.selection()
        return self.jobs[int(chosen[0])] if chosen else None

    def _show_detail(self):
        job = self._selected()
        if job and job.note:
            self.detail.configure(state="normal", fg=self.colours["bad" if self.state[job] == "failed" else "text"])
            self.detail.delete("1.0", "end")
            self.detail.insert("1.0", job.note)
            self.detail.configure(state="disabled")
            self.detail.pack(side="bottom", fill="x", pady=(self.px(10), 0))
        else:
            self.detail.pack_forget()

    def show_in_folder(self):
        job = self._selected()
        if not (job and job.output):
            job = next((j for j in reversed(self.jobs) if j.output), None)
        if job:
            subprocess.Popen(f'explorer /select,"{job.output}"')

    def close(self):
        if self._count("waiting", "running"):
            if self.asking:
                return
            self.asking = True  # so the window can't finish and vanish behind the question
            stop = messagebox.askyesno(TITLE, "Stop converting? Finished files are kept.", parent=self.root)
            self.asking = False
            if not stop:
                return
            for job in self.jobs:
                if self.state[job] == "waiting":
                    self.state[job] = "cancelled"
                job.cancel()
        self.closing = True

    def _should_quit(self):
        if self.custom or self.slices or self.asking or self._count("running"):
            return False
        if self.closing or not self.jobs:
            return True
        if self._count("waiting") or self._count("done") < len(self.jobs):
            return False  # leave a failure or a skipped file on show until it's been read
        if self._being_used():
            self.finished_at = time.time()
        return time.time() - self.finished_at > CLOSE_AFTER

    def _being_used(self):
        """Whether the pointer is moving about on the window. One lying still doesn't count: the window
        opens where the right-click was, so it's often under the pointer already."""
        before, self.pointer = self.pointer, self.root.winfo_pointerxy()
        return before not in (None, self.pointer) and self.root.winfo_containing(*self.pointer) is not None

    # --- Remembering the last choices: one set for sound files, one for videos, one for slices

    def saved(self):
        try:
            with open(self.settings_path, encoding="utf-8") as f:
                saved = json.load(f)
            return saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, kind, choices):
        saved = self.saved() | {kind: choices}
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(saved, f, indent=2)
        except OSError:
            pass  # not worth stopping for

    def _crashed(self, *exc):
        messagebox.showerror(TITLE, "".join(traceback.format_exception(*exc))[-1500:])


# --- Custom --------------------------------------------------------------------------------------

VIDEO_CODECS = {"auto": "Automatic (copies it if it fits)", "h264": "H.264 (plays everywhere)",
                "hevc": "H.265 (smaller, slower)", "av1": "AV1 (smallest, needs a newer player)",
                "vp9": "VP9", "copy": "Copy as it is (instant)"}
HEIGHTS = {0: "Same as the original", 2160: "Up to 2160p (4K)", 1440: "Up to 1440p", 1080: "Up to 1080p",
           720: "Up to 720p", 480: "Up to 480p", 360: "Up to 360p"}
FRAME_RATES = {0: "Same as the original", 60: "60", 50: "50", 30: "30", 25: "25", 24: "24", 15: "15"}
CHANNELS = {0: "Same as the original", 2: "Stereo", 1: "Mono"}
SAMPLE_RATES = {0: "Same as the original", 48000: "48 kHz", 44100: "44.1 kHz", 22050: "22 kHz"}
BITRATES = (320, 256, 192, 160, 128, 96, 64)
AUTO_SOUND = {"mp3": "Best variable rate (about 245 kb/s)", "aac": "Automatic (copy, or 192 kb/s stereo)",
              "opus": "Automatic (copy, or 160 kb/s stereo)", "flac": "Lossless", "wav": "Lossless"}


class Choice(ttk.Combobox):
    """A drop-down that shows words and gives back values."""

    def __init__(self, parent, changed=None, **options):
        super().__init__(parent, state="readonly", **options)
        self.options = {}
        self.bind("<<ComboboxSelected>>", lambda e: (self.selection_clear(), changed and changed()))

    def offer(self, options, value=None):
        value = self.value if value is None else value
        self.options = options
        self["values"] = list(options.values())
        self.value = value if value in options else next(iter(options))

    @property
    def value(self):
        return next((k for k, words in self.options.items() if words == self.get()), None)

    @value.setter
    def value(self, value):
        self.set(self.options[value])

    def enable(self, on):
        self.configure(state="readonly" if on else "disabled")


class Custom:
    def __init__(self, app, files):
        self.app = app
        self.files = []
        self.found = queue.Queue()  # answers from the background checks
        self.nvidia = False
        self.window = tk.Toplevel(app.root, bg=app.colours["bg"])
        self.window.withdraw()
        self._build()
        self.add_files(files)
        self._load()
        self.window.resizable(False, False)
        app.dress(self.window)
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()
        self.format.focus_set()
        threading.Thread(target=look_for_nvidia, args=(self.found,), daemon=True).start()
        self._listen()

    # --- Layout

    def _build(self):
        w, px = self.window, self.app.px
        w.title(f"Custom - {TITLE}")
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        w.bind("<Escape>", lambda e: self.cancel())
        w.bind("<Return>", lambda e: self.convert())
        f = ttk.Frame(w, padding=px(18))
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        self.row = 0

        self.head = ttk.Label(f, style="Head.TLabel")
        self.head.grid(row=0, column=0, columnspan=2, sticky="w")
        self.about = ttk.Label(f, style="Dim.TLabel")
        self.about.grid(row=1, column=0, columnspan=2, sticky="w", pady=(px(2), px(8)))
        self.row = 2

        def line(label, widget):
            ttk.Label(f, text=label).grid(row=self.row, column=0, sticky="w", padx=(0, px(16)), pady=px(3))
            widget.grid(row=self.row, column=1, sticky="ew", pady=px(3))
            self.row += 1
            return widget

        def section(text):
            ttk.Label(f, text=text, style="Section.TLabel").grid(
                row=self.row, column=0, columnspan=2, sticky="w", pady=(px(12), px(2)))
            self.row += 1

        def choice(label, options=None):
            box = line(label, Choice(f, self._adjust, width=38))
            if options:
                box.offer(options)
            return box

        self.format = choice("Convert to")
        section("Video")
        self.video = choice("Codec")
        self.quality = choice("Quality", {q: q for q in c.QUALITIES})
        self.height = choice("Size", HEIGHTS)
        self.fps = choice("Frames per second", FRAME_RATES)
        self.gpu = tk.BooleanVar(w)
        self.gpu_box = line("", ttk.Checkbutton(f, variable=self.gpu, text="Use the NVIDIA card (much faster)"))
        section("Sound")
        self.audio = choice("Quality")
        self.channels = choice("Channels", CHANNELS)
        self.rate = choice("Sample rate", SAMPLE_RATES)

        section("Only part of it")
        trim = ttk.Frame(f)
        self.start, self.end = tk.StringVar(w), tk.StringVar(w)
        ttk.Entry(trim, textvariable=self.start, width=10).pack(side="left")
        ttk.Label(trim, text="to").pack(side="left", padx=px(8))
        ttk.Entry(trim, textvariable=self.end, width=10).pack(side="left")
        ttk.Label(trim, text="like 1:30, empty for all", style="Dim.TLabel").pack(side="left", padx=px(10))
        line("From", trim)

        section("Output")
        where = ttk.Frame(f)
        self.folder = tk.StringVar(w)
        ttk.Entry(where, textvariable=self.folder).pack(side="left", fill="x", expand=True)
        ttk.Button(where, text="Browse", command=self._browse).pack(side="left", padx=(px(6), 0))
        line("Folder", where)
        ttk.Label(f, text="Empty means beside the original.", style="Dim.TLabel").grid(
            row=self.row, column=1, sticky="w")
        self.row += 1
        self.extra = tk.StringVar(w)
        line("Extra ffmpeg options", ttk.Entry(f, textvariable=self.extra))

        self.error = ttk.Label(f, style="Bad.TLabel", wraplength=px(420))
        self.error.grid(row=self.row, column=0, columnspan=2, sticky="w", pady=(px(8), 0))
        buttons = ttk.Frame(f)
        buttons.grid(row=self.row + 1, column=0, columnspan=2, sticky="e", pady=(px(10), 0))
        ttk.Button(buttons, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(buttons, text="Convert", style="Main.TButton", command=self.convert).pack(
            side="right", padx=(0, px(8)))

    # --- The files

    @property
    def kind(self):
        sound = all(os.path.splitext(p)[1].lower() in c.AUDIO_EXTS for p in self.files)
        return "sound" if sound else "video"

    def add_files(self, files):
        self.files += [p for p in files if p not in self.files]
        many = len(self.files) > 1
        name = short(os.path.basename(self.files[0]))
        self.head.configure(text=f"{len(self.files)} files" if many else name)
        if many:
            self.about.configure(text=f"{name} and {len(self.files) - 1} more")
        else:
            self.about.configure(text="Looking at it…")
            threading.Thread(target=describe, args=(self.files[0], self.found), daemon=True).start()
        kind = self.kind
        self.format.offer({k: f.label for k, f in c.FORMATS.items() if kind == "video" or not f.video})
        self._adjust()

    def _listen(self):
        while not self.found.empty():
            what, *rest = self.found.get()
            if what == "nvidia":
                self.nvidia = rest[0]
                self._adjust()
            elif self.files == [rest[0]]:
                self.about.configure(text=rest[1])
        self._timer = self.window.after(100, self._listen)

    # --- Keeping the choices sensible together

    def _adjust(self):
        fmt = c.FORMATS[self.format.value]
        if fmt.video:
            self.video.offer({k: VIDEO_CODECS[k] for k in ("auto", *fmt.video, "copy")})
        encoding = bool(fmt.video) and self.video.value != "copy"
        self.video.enable(fmt.video)
        for box in (self.quality, self.height, self.fps):
            box.enable(encoding)
        codec = fmt.video[0] if fmt.video and self.video.value == "auto" else self.video.value
        self.gpu_box.state(["!disabled" if self.nvidia and encoding and codec in ("h264", "hevc") else "disabled"])

        sounds = {"auto": AUTO_SOUND[fmt.audio]}
        if self.format.value not in c.LOSSLESS:
            sounds.update({str(b): f"{b} kb/s" for b in BITRATES})
        if fmt.video:
            sounds["none"] = "No sound"
        self.audio.offer(sounds)
        self.audio.enable(len(sounds) > 1)
        self.channels.enable(self.audio.value != "none")
        self.rate.enable(self.audio.value != "none" and fmt.audio != "opus")

    def _browse(self):
        first = self.folder.get() or os.path.dirname(self.files[0])
        chosen = filedialog.askdirectory(parent=self.window, initialdir=first)
        if chosen:
            self.folder.set(os.path.normpath(chosen))

    # --- The choices themselves

    def _load(self):
        known = {f.name for f in fields(c.Options)}
        saved = self.app.saved().get(self.kind)
        saved = {k: v for k, v in saved.items() if k in known} if isinstance(saved, dict) else {}
        opts = c.Options(**({"format": "mp3" if self.kind == "sound" else "mp4"} | saved))
        for name in ("format", "video", "quality", "height", "fps", "audio", "channels", "rate"):
            box, value = getattr(self, name), getattr(opts, name)
            if value in box.options:
                box.value = value
            self._adjust()  # the format decides what the later boxes offer
        self.gpu.set(bool(opts.gpu))
        self.folder.set(opts.folder)
        self.extra.set(opts.extra)

    def options(self):
        fmt = c.FORMATS[self.format.value]
        return c.Options(
            format=self.format.value, video=self.video.value if fmt.video else "auto",
            quality=self.quality.value, height=self.height.value, fps=self.fps.value,
            gpu=self.gpu.get() and not self.gpu_box.instate(["disabled"]),
            audio=self.audio.value, channels=self.channels.value, rate=self.rate.value,
            start=c.parse_time(self.start.get()), end=c.parse_time(self.end.get()),
            folder=self.folder.get().strip().strip('"'), extra=self.extra.get().strip())

    def convert(self):
        try:
            opts = self.options()
            if opts.end and opts.end <= opts.start:
                raise c.ConvertError("The end time has to be after the start time.")
            if opts.folder and not os.path.isabs(opts.folder):
                raise c.ConvertError("The folder needs its full path, like D:\\Music.")
            c._extra(opts)
        except c.ConvertError as e:
            self.error.configure(text=str(e))
            return
        self.app.save(self.kind, {k: v for k, v in asdict(opts).items() if k not in ("start", "end", "cut", "preset")})
        self._gone()
        for path in self.files:
            self.app.add(path, opts)

    def cancel(self):
        self._gone()

    def _gone(self):
        self.window.after_cancel(self._timer)
        self.window.destroy()
        self.app.custom = None


# --- Slice ---------------------------------------------------------------------------------------

class FramePicker:
    """A picture of one frame, with the box under it that says which one."""

    SIZE = (352, 198)

    def __init__(self, app, parent, title, changed):
        px, colours = app.px, app.colours
        self.size = [px(n) for n in self.SIZE]
        self.shown = None  # the number of the frame in the picture
        self.busy = False  # one is being fetched
        self.frame = ttk.Frame(parent)
        space = tk.Frame(self.frame, width=self.size[0], height=self.size[1], bg=colours["panel"])
        space.pack()
        space.pack_propagate(False)
        self.picture = tk.Label(space, bg=colours["panel"], fg=colours["dim"], bd=0)
        self.picture.pack(expand=True)
        row = ttk.Frame(self.frame)
        row.pack(fill="x", pady=(px(8), 0))
        ttk.Label(row, text=title).pack(side="left")
        self.text = tk.StringVar(parent)
        self.box = ttk.Spinbox(row, textvariable=self.text, from_=1, to=1, increment=1, width=9, state="disabled")
        self.box.pack(side="left", padx=px(8))
        self.time = ttk.Label(row, style="Dim.TLabel")
        self.time.pack(side="right")
        self.text.trace_add("write", lambda *_: changed())

    @property
    def number(self):
        """What's in the box, or None if that isn't a frame."""
        text = self.text.get().strip()
        number = int(text) if text.isascii() and text.isdigit() else 0
        return number if 1 <= number <= self.box["to"] else None

    def show(self, number, data):
        self.shown = number
        self.image = tk.PhotoImage(master=self.picture, data=data) if data else ""
        self.picture.configure(image=self.image, text="" if data else "No picture of this frame")


class Slice:
    def __init__(self, app, path):
        self.app = app
        self.path = path
        self.frames = c.Frames(path)
        self.counted = False
        self.found = queue.Queue()  # answers from the threads
        self.window = tk.Toplevel(app.root, bg=app.colours["bg"])
        self.window.withdraw()
        self._build()
        self.window.resizable(False, False)
        app.dress(self.window, shift=app.px(32) * len(app.slices))
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()
        threading.Thread(target=describe, args=(path, self.found), daemon=True).start()
        threading.Thread(target=count_frames, args=(self.frames, self.found), daemon=True).start()
        self._listen()

    def _build(self):
        w, px = self.window, self.app.px
        w.title(f"Slice - {TITLE}")
        w.protocol("WM_DELETE_WINDOW", self.cancel)
        w.bind("<Escape>", lambda e: self.cancel())
        w.bind("<Return>", lambda e: self.convert())
        f = ttk.Frame(w, padding=px(18))
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=short(os.path.basename(self.path)), style="Head.TLabel").pack(anchor="w")
        self.about = ttk.Label(f, text="Looking at it…", style="Dim.TLabel")
        self.about.pack(anchor="w", pady=(px(2), px(12)))

        pair = ttk.Frame(f)
        pair.pack()
        self.first = FramePicker(self.app, pair, "First frame", self._adjust)
        self.last = FramePicker(self.app, pair, "Last frame", self._adjust)
        self.first.frame.pack(side="left", padx=(0, px(16)))
        self.last.frame.pack(side="left")
        for side in (self.first, self.last):
            side.box.bind("<Prior>", lambda e, side=side: self._jump(side, 1))
            side.box.bind("<Next>", lambda e, side=side: self._jump(side, -1))

        self.summary = ttk.Label(f, text="Counting the frames…", style="Head.TLabel", wraplength=px(700))
        self.summary.pack(anchor="w", pady=(px(14), 0))
        ttk.Label(f, text="Up and Down step one frame, Page Up and Page Down one second. Both frames are included.",
                  style="Dim.TLabel").pack(anchor="w", pady=(px(2), px(14)))

        bottom = ttk.Frame(f)
        bottom.pack(fill="x")
        saved = self.app.saved().get("slice")
        saved = saved if isinstance(saved, dict) else {}
        self.format, self.quality = Choice(bottom, width=8), Choice(bottom, width=10)
        self.format.offer({k: fmt.label for k, fmt in c.FORMATS.items() if fmt.video}, saved.get("format", "mp4"))
        self.quality.offer({q: q for q in c.QUALITIES}, saved.get("quality", c.DEFAULTS["quality"]))
        for label, box in (("Convert to", self.format), ("Quality", self.quality)):
            ttk.Label(bottom, text=label).pack(side="left", padx=(0, px(8)))
            box.pack(side="left", padx=(0, px(20)))
        ttk.Button(bottom, text="Cancel", command=self.cancel).pack(side="right")
        self.button = ttk.Button(bottom, text="Slice", style="Main.TButton", command=self.convert, state="disabled")
        self.button.pack(side="right", padx=(0, px(8)))

    def _listen(self):
        while not self.found.empty():
            what, *rest = self.found.get()
            if what == "about":
                self.about.configure(text=rest[1])
            elif what == "counting":
                self.summary.configure(text=f"Counting the frames… {rest[0]:.0%}")
            elif what == "failed":
                self.summary.configure(text=rest[0], foreground=self.app.colours["bad"])
            elif what == "counted":
                self._counted()
            else:
                side, number, data = rest
                side = getattr(self, side)
                side.busy = False
                side.show(number, data)
                self._look()
        self._timer = self.window.after(50, self._listen)

    def _counted(self):
        for side in (self.first, self.last):
            side.box.configure(to=len(self.frames), state="normal")
        self.counted = True
        self.first.text.set("1")
        self.last.text.set(str(len(self.frames)))
        self.first.box.focus_set()
        self.first.box.selection_range(0, "end")

    def _adjust(self):
        """Whenever a number changes: the times, how long it all is, and the pictures."""
        if not self.counted:
            return
        for side in (self.first, self.last):
            time = self.frames.times[side.number - 1] - self.frames.info.start if side.number else None
            side.time.configure(text=f"at {fine_clock(time)}" if side.number else "")
        problem = self._problem()
        if not problem:
            first, last = self.first.number, self.last.number
            count = last - first + 1
            words = f"{count} frame{'s' * (count > 1)}, {fine_clock(self.frames.seconds(first, last))} long"
        self.summary.configure(text=problem or words, foreground=self.app.colours["bad" if problem else "text"])
        self.button.state(["disabled" if problem else "!disabled"])
        self._look()

    def _problem(self):
        if not (self.first.number and self.last.number):
            return f"The frames go from 1 to {len(self.frames)}."
        if self.last.number < self.first.number:
            return "The last frame comes before the first."

    def _look(self):
        """Fetch pictures that are out of date, one at a time for each side however fast the numbers change."""
        for name in ("first", "last"):
            side = getattr(self, name)
            if side.number and side.number != side.shown and not side.busy:
                side.busy = True
                threading.Thread(target=look, args=(self.frames, name, side.number, side.size, self.found),
                                 daemon=True).start()

    def _jump(self, side, seconds):
        if side.number:
            side.text.set(str(self.frames.jump(side.number, seconds)))
        return "break"

    def convert(self):
        if not self.counted or self._problem():
            return
        opts = c.Options(self.format.value, quality=self.quality.value,
                         cut=self.frames.cut(self.first.number, self.last.number))
        self.app.save("slice", {"format": opts.format, "quality": opts.quality})
        self._gone()
        self.app.add(self.path, opts)

    def cancel(self):
        self._gone()

    def _gone(self):
        self.frames.cancel()
        self.window.after_cancel(self._timer)
        self.window.destroy()
        self.app.slices.remove(self)
