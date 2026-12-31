"""The conversion engine: look at a file, decide the ffmpeg command, run it. No windows in here.

The two right-click presets are just Options("mp3") and Options("mp4"): every default below is
what they use. To change what "sensible" means, change DEFAULTS.
"""

import bisect
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import threading
from collections import namedtuple
from dataclasses import dataclass, replace

# --- What the presets do -------------------------------------------------------------------------

DEFAULTS = {
    "mp3": ["-q:a", "0"],  # LAME V0: variable bitrate, about 245 kb/s, as good as MP3 usefully gets
    "aac_per_channel": 96,  # kb/s, so stereo is 192k and 5.1 is 576k (capped below)
    "opus_per_channel": 80,
    "bitrate_cap": 512,
    "quality": "High",
}

# Constant-quality settings, lower is better. Each codec has its own scale, so one row is
# meant to look about the same whichever codec is picked.
QUALITIES = {
    #              x264 x265 svtav1 vp9 nvenc-h264 nvenc-hevc
    "Best":       (16,  18,  20,    20, 18,        20),
    "High":       (20,  22,  28,    28, 22,        25),
    "Medium":     (23,  26,  34,    33, 26,        29),
    "Small":      (28,  30,  42,    40, 31,        34),
}
_QUALITY_COLUMN = {"h264": 0, "hevc": 1, "av1": 2, "vp9": 3, "h264_gpu": 4, "hevc_gpu": 5}

# --- Formats -------------------------------------------------------------------------------------

Format = namedtuple("Format", "label ext muxer video audio subs keep_video keep_audio")

# video: codecs that can be encoded for it, first one is the default (empty = sound only).
# keep_*: codecs already fine in this container, so "auto" copies them untouched.
FORMATS = {
    "mp4": Format("MP4", ".mp4", "mp4", ("h264", "hevc", "av1"), "aac", "mov_text", {"h264"}, {"aac"}),
    "mkv": Format("MKV", ".mkv", "matroska", ("h264", "hevc", "av1", "vp9"), "aac", "srt",
                  {"h264", "hevc", "av1", "vp9", "vp8"},
                  {"aac", "mp3", "opus", "vorbis", "flac", "ac3", "eac3", "dts", "truehd"}),
    "webm": Format("WebM", ".webm", "webm", ("vp9", "av1"), "opus", "webvtt",
                   {"vp8", "vp9", "av1"}, {"opus", "vorbis"}),
    "mp3": Format("MP3", ".mp3", "mp3", (), "mp3", None, set(), {"mp3"}),
    "m4a": Format("M4A (AAC)", ".m4a", "ipod", (), "aac", None, set(), {"aac"}),
    "opus": Format("Opus", ".opus", "opus", (), "opus", None, set(), {"opus"}),
    "flac": Format("FLAC (lossless)", ".flac", "flac", (), "flac", None, set(), {"flac"}),
    "wav": Format("WAV (uncompressed)", ".wav", "wav", (), "wav", None, set(), set()),
}
LOSSLESS = {"flac", "wav"}
TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}
COVER_FORMATS = {"mp3", "m4a", "flac"}
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
HDR_TO_ORDINARY = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                   "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv")
# These can start reading right at a keyframe. The rest only get somewhere near it.
SEEK_WELL = ("mov,mp4", "matroska")
# Left to itself ffmpeg evens out the pace, which can drop or repeat frames.
EVERY_FRAME = ["-fps_mode", "passthrough", "-enc_time_base", "filter"]
# Badly made files can have two frames for the same moment. Only one is ever seen, so it counts as one.
ONE_PER_MOMENT = "select='isnan(prev_pts)+gt(pts,prev_pts)'"

# The files the right-click menu appears on. ".ts" is left out on purpose: it's also TypeScript.
VIDEO_EXTS = """.mp4 .m4v .mkv .webm .mov .avi .wmv .asf .flv .f4v .mpg .mpeg .m2ts .mts .3gp .3g2
                .ogv .vob .divx""".split()
AUDIO_EXTS = """.mp3 .m4a .m4b .aac .wav .flac .ogg .oga .opus .wma .aif .aiff .ape .wv .ac3 .eac3
                .dts .mka .amr .caf .mp2 .au""".split()


# A slice of a video: frames first to last, both included, counted from 1. Frames.cut() makes these.
# start (by the file's own clock) and length say exactly what to keep, and seek is where to start reading.
Cut = namedtuple("Cut", "first last seek start length")


@dataclass
class Options:
    format: str = "mp4"
    preset: bool = False  # one of the one-click menu items: skip files that need nothing done
    video: str = "auto"  # auto, copy, or a codec from the format's list
    quality: str = DEFAULTS["quality"]
    height: int = 0  # shrink the short side to this (0 = keep). Never enlarges.
    fps: int = 0
    gpu: bool = False
    audio: str = "auto"  # auto, none, vbr (MP3 only), or a bitrate in kb/s as text
    channels: int = 0
    rate: int = 0
    start: float = 0.0
    end: float = 0.0
    folder: str = ""  # empty = beside the original
    extra: str = ""
    cut: Cut = None


class ConvertError(Exception):
    """Something the user should be told, in words meant for them."""


class Skip(ConvertError):
    """Nothing needs doing."""


class Cancelled(Exception):
    pass


# --- Looking at a file ---------------------------------------------------------------------------

_NO_WINDOW = subprocess.CREATE_NO_WINDOW


def tool(name):
    path = shutil.which(name)
    if not path:
        raise ConvertError(f"{name} isn't on your PATH.")
    return path


def _number(text):
    """ffprobe writes N/A, or nothing at all, for what it doesn't know."""
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


class Info:
    """What ffprobe says about a file, boiled down."""

    def __init__(self, path, data):
        self.path = path
        fmt = data.get("format", {})
        streams = data.get("streams", [])
        self.tags = {k.lower(): v for k, v in fmt.get("tags", {}).items()}
        try:
            self.duration = float(fmt.get("duration", 0))
        except ValueError:
            self.duration = 0.0
        self.start = _number(fmt.get("start_time")) or 0.0  # the clock in some files doesn't begin at 0
        self.container = fmt.get("format_name", "")

        def kind(name):
            return [s for s in streams if s.get("codec_type") == name]

        def is_cover(s):
            return bool(s.get("disposition", {}).get("attached_pic"))

        self.audio = kind("audio")
        self.subs = kind("subtitle")
        self.video = next((s for s in kind("video") if not is_cover(s)), None)
        self.cover = next((s for s in kind("video") if is_cover(s)
                           and s.get("codec_name") in ("mjpeg", "png")), None)

    @property
    def main_audio(self):
        for s in self.audio:
            if s.get("disposition", {}).get("default"):
                return s
        return self.audio[0] if self.audio else None


def probe(path):
    if not os.path.isfile(path):
        raise ConvertError("The file isn't there any more.")
    done = subprocess.run(
        [tool("ffprobe"), "-v", "error", "-of", "json", "-show_format", "-show_streams", path],
        capture_output=True, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    try:
        data = json.loads(done.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        data = {}
    if done.returncode or not data.get("streams"):
        why = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ConvertError("ffmpeg can't read this file." + (f"\n{why[-1]}" if why else ""))
    return Info(path, data)


class Frames:
    """When each frame of a video is shown, so frames can be counted, looked at and cut between.

    Going by the real times rather than frame / fps is what makes it exact: phones and screen
    recorders don't keep an even pace. read() blocks, so call it on a thread; cancel() works from
    any other.
    """

    HAIR = 0.000005  # seconds to cut early, so rounding can't put a frame on the wrong side
    SAMPLE = 50

    def __init__(self, path):
        self.path = path
        self.info = None
        self.times = []  # by the file's own clock, which may not begin at 0
        self.end = 0.0  # when the last frame is over
        self._keys = []  # the frames that can be decoded without any earlier one
        self._process = None
        self._cancelled = False
        self._lock = threading.Lock()

    def __len__(self):
        return len(self.times)

    def cancel(self):
        with self._lock:
            self._cancelled = True
            if self._process and self._process.poll() is None:
                self._process.kill()

    def read(self, progress=lambda fraction: None):
        self.info = info = probe(self.path)
        if not info.video:
            raise ConvertError("There's no video in this file.")

        def report(time):
            if info.duration and len(times) % 500 == 0:
                progress(min(max(0.0, time - info.start) / info.duration, 1.0))

        # The packets say when their frames are shown, and listing them takes seconds even for a film.
        times, lasts, untimed = [], {}, False
        for shown, decoded, length, flags in self._ffprobe("packet=pts_time,dts_time,duration_time,flags"):
            time = _number(shown)
            if "K" in flags:
                self._keys.append(_number(decoded) if time is None else time)
            if time is None:
                untimed = True
            elif "D" not in flags:  # D: there for others to build on, not to be shown
                times.append(time)
                lasts[time] = _number(length)
                report(time)
        self._keys = sorted(k for k in self._keys if k is not None)
        times = sorted(set(times))

        # That's no use if this kind of file leaves times out (AVI, MPG) or doesn't keep one frame to a
        # packet. So decode the start and compare, and if it's wrong decode the lot.
        sample, seen = set(), set()
        for kind, time, *flags in self._ffprobe("packet=pts_time,flags:frame=best_effort_timestamp_time",
                                                "-read_intervals", f"%+#{self.SAMPLE}", names=1):
            if kind == "frame":
                seen.add(_number(time))
            elif "D" not in flags[0]:
                sample.add(_number(time))
        if untimed or None in sample or None in seen or not seen or seen != {t for t in sample if t >= min(seen)}:
            times.clear()
            for line in self._lines("ffmpeg", "-nostdin", "-v", "quiet", "-copyts", "-i", self.path, "-map",
                                    f"0:{info.video['index']}", *EVERY_FRAME, "-stats_enc_pre", "pipe:1",
                                    "-stats_enc_pre_fmt", "{pts} {tb}", "-f", "null", "-"):
                ticks, _, tick = line.partition(" ")
                over, _, under = tick.partition("/")
                times.append(int(ticks) * int(over) / int(under))
                report(times[-1])
            times = sorted(set(times))
        else:  # a recording that starts midway has frames that can't be decoded before its first good one
            times = times[bisect.bisect_left(times, min(seen)):]
        if not times:
            raise ConvertError("ffmpeg can't find any frames in this video.")
        self.times = times
        usual = times[-1] - times[-2] if len(times) > 1 else 0.04
        self.end = times[-1] + (lasts.get(times[-1]) or usual)

    def _ffprobe(self, entries, *args, names=0):
        for line in self._lines("ffprobe", "-v", "quiet", "-select_streams", str(self.info.video["index"]), *args,
                                "-show_entries", entries, "-of", f"csv=p={names}", self.path):
            if line:
                yield line.split(",")[:4]

    def _lines(self, program, *args):
        with self._lock:
            if self._cancelled:
                raise Cancelled
            self._process = subprocess.Popen(
                [tool(program), *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        with self._process.stdout as lines:
            for raw in lines:
                yield raw.decode("ascii", "replace").strip()
        self._process.wait()
        if self._cancelled:
            raise Cancelled

    def seconds(self, first, last):
        """How long these frames are on show, up to the moment the next one appears."""
        return (self.times[last] if last < len(self.times) else self.end) - self.times[first - 1]

    def jump(self, number, seconds):
        """The frame that many seconds on, or back, but always at least one frame away."""
        there = bisect.bisect_right(self.times, self.times[number - 1] + seconds + self.HAIR)
        there = max(there, number + 1) if seconds > 0 else min(there, number - 1)
        return min(max(there, 1), len(self.times))

    def cut(self, first, last):
        start = self.times[first - 1]
        # From a keyframe at least a second before, because the sound may be stored a bit apart.
        key = bisect.bisect_right(self._keys, start - 1) - 1
        near = 0.001 if self.info.container.startswith(SEEK_WELL) else -2
        seek = max(0.0, self._keys[key] - self.info.start + near) if key > 0 else 0.0
        return Cut(first, last, seek, start - self.HAIR, self.seconds(first, last) - self.HAIR)

    def picture(self, number, width, height):
        """One frame, shrunk to fit, as a PPM file. Cut the same way as a slice, so it shows the truth."""
        filters = [ONE_PER_MOMENT,
                   f"scale=w='max(1,trunc(min({width},{height}*dar)))':h='max(1,trunc(min({height},{width}/dar)))'"]
        if self.info.video.get("color_transfer") in HDR_TRANSFERS:
            filters.append(HDR_TO_ORDINARY)
        cut = self.cut(number, number)
        for cut in (cut, cut._replace(seek=0.0)) if cut.seek else (cut,):
            made = subprocess.run(
                [tool("ffmpeg"), "-nostdin", "-v", "quiet", *_input(self.info, Options(cut=cut)),
                 "-map", f"0:{self.info.video['index']}", "-frames:v", "1", *EVERY_FRAME, "-vf", ",".join(filters),
                 "-c:v", "ppm", "-f", "image2pipe", "-"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
            if made.stdout:
                break
        return made.stdout


def bit_depth(stream):
    for key in ("bits_per_raw_sample", "bits_per_sample"):
        try:
            if int(stream.get(key) or 0):
                return int(stream[key])
        except ValueError:
            pass
    pix = stream.get("pix_fmt", "")
    return 10 if "10" in pix else 12 if "12" in pix else 8


# --- Deciding the command ------------------------------------------------------------------------

def attempts(info, opts):
    """The ffmpeg arguments to try, best first, without the program name or the output file.

    More than one only when the first is a shortcut that can fail on odd files: copying a stream
    as it is, or using the graphics card.
    """
    fmt = FORMATS[opts.format]
    if fmt.video and not info.video:
        raise ConvertError("There's no video in this file.")
    if not fmt.video and not info.audio:
        raise ConvertError("There's no sound in this file.")
    if opts.end and opts.end <= opts.start:
        raise ConvertError("The end time has to be after the start time.")
    if info.duration and opts.start >= info.duration:
        raise ConvertError("The start time is past the end of this file.")

    if not fmt.video:
        return [_audio_only(info, opts, fmt)]

    # Copying can only cut at a keyframe, so a slice is always encoded.
    copy_video = not opts.cut and (
        opts.video == "copy" or (opts.video == "auto" and _can_keep_video(info, opts, fmt)))
    first = _video(info, opts, fmt, copy_video, opts.gpu)
    if opts.preset and copy_video and _same_type(info, fmt) and _all_copied(info, opts, fmt):
        raise Skip(f"Already a standard {fmt.label}, nothing to do.")
    tries = [first]
    if copy_video and opts.video == "auto":
        tries.append(_video(info, opts, fmt, False, opts.gpu))
    if opts.gpu and opts.video != "copy":
        tries.append(_video(info, opts, fmt, False, False))
    if opts.cut and opts.cut.seek:  # slower but surer: read from the very beginning
        tries.append(_video(info, replace(opts, cut=opts.cut._replace(seek=0.0)), fmt, False, False))
    return [t for i, t in enumerate(tries) if t not in tries[:i]]


def _same_type(info, fmt):
    return os.path.splitext(info.path)[1].lower() == fmt.ext


def _input(info, opts):
    if opts.cut:
        # Go by the file's own clock (-copyts), as Frames does, but shifted so that the slice begins at 0.
        # Then drop everything before 0. The error rate is for recordings that start midway: ffmpeg
        # would give up on them, but Job counts the frames, which is the better check.
        seek = ["-ss", f"{opts.cut.seek:.6f}"] if opts.cut.seek else []
        return ["-copyts", "-max_error_rate", "1", "-itsoffset", f"{-opts.cut.start:.6f}", "-noaccurate_seek", *seek,
                "-i", info.path, "-ss", "0", "-t", f"{opts.cut.length:.6f}"]
    args = []
    if opts.start:
        args += ["-ss", f"{opts.start:.3f}"]
    args += ["-i", info.path]
    if opts.end:
        args += ["-t", f"{opts.end - opts.start:.3f}"]
    return args


def _extra(opts):
    """Split like a command line, but leave backslashes alone (they're Windows paths)."""
    lex = shlex.shlex(opts.extra, posix=True)
    lex.whitespace_split = True
    lex.escape = lex.commenters = ""
    try:
        return list(lex)
    except ValueError:
        raise ConvertError("The extra ffmpeg options have an unclosed quote.") from None


def _tags(info):
    """Ogg and Opus files keep title and artist on the sound itself rather than on the file."""
    main = info.main_audio
    if main and "title" not in info.tags and "artist" not in info.tags:
        if {"title", "artist"} & {k.lower() for k in main.get("tags", {})}:
            return ["-map_metadata", f"0:s:{main['index']}"]
    return ["-map_metadata", "0"]


def _can_keep_audio(stream, opts, fmt):
    return (opts.audio == "auto" and not (opts.channels or opts.rate or opts.start or opts.end or opts.cut)
            and stream.get("codec_name") in fmt.keep_audio)


def _audio_codec(stream, opts, fmt, spec):
    """Arguments for one sound track; spec is "" or ":0" to say which one they're for."""
    if _can_keep_audio(stream, opts, fmt):
        return [f"-c:a{spec}", "copy"]
    codec = fmt.audio
    channels = opts.channels or int(stream.get("channels") or 2)
    kbps = opts.audio if opts.audio.isdigit() else None
    if codec == "mp3":
        args = [f"-c:a{spec}", "libmp3lame"]
        args += [f"-b:a{spec}", f"{kbps}k"] if kbps else DEFAULTS["mp3"]
    elif codec in ("aac", "opus"):
        rate = kbps or min(DEFAULTS[f"{codec}_per_channel"] * channels, DEFAULTS["bitrate_cap"])
        args = [f"-c:a{spec}", "libopus" if codec == "opus" else "aac", f"-b:a{spec}", f"{rate}k"]
        if codec == "opus":  # libopus refuses the "side" kind of 5.1 most films use
            args += [f"-filter:a{spec}", "aformat=channel_layouts=7.1|5.1|stereo|mono"]
    else:
        deep = bit_depth(stream) > 16
        if codec == "flac":  # without this, 16-bit and MP3 sources become bloated 24-bit files
            args = [f"-c:a{spec}", "flac", "-sample_fmt", "s32" if deep else "s16"]
        else:
            args = [f"-c:a{spec}", "pcm_s24le" if deep else "pcm_s16le"]
    if opts.channels:
        args += [f"-ac{spec and ':a' + spec}", str(opts.channels)]
    if opts.rate and codec != "opus":  # Opus is always 48 kHz inside
        args += [f"-ar{spec and ':a' + spec}", str(opts.rate)]
    return args


def _audio_only(info, opts, fmt):
    main = info.main_audio
    if opts.preset and _same_type(info, fmt) and _can_keep_audio(main, opts, fmt):
        raise Skip(f"Already an {fmt.label}, nothing to do.")
    args = _input(info, opts) + ["-map", f"0:{main['index']}"]
    if info.cover and opts.format in COVER_FORMATS:
        args += ["-map", f"0:{info.cover['index']}", "-c:v", "copy", "-disposition:v", "attached_pic",
                 "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
    args += _audio_codec(main, opts, fmt, "") + _tags(info)
    if opts.format == "mp3":
        args += ["-id3v2_version", "3"]  # the version Explorer can read
    return args + _extra(opts) + ["-f", fmt.muxer]


def _can_keep_video(info, opts, fmt):
    v = info.video
    if opts.height or opts.fps or opts.start or opts.end or v.get("codec_name") not in fmt.keep_video:
        return False
    # Plenty of players can't show 10-bit or 4:4:4 H.264, so MP4 only keeps the ordinary kind.
    return opts.format != "mp4" or v.get("pix_fmt") in ("yuv420p", "yuvj420p")


def _all_copied(info, opts, fmt):
    return all(_can_keep_audio(s, opts, fmt) for s in info.audio)


def _video(info, opts, fmt, copy, gpu):
    v = info.video
    args = _input(info, opts) + ["-map", f"0:{v['index']}"]
    if opts.audio != "none":
        for n, stream in enumerate(info.audio):
            args += ["-map", f"0:{stream['index']}"] + _audio_codec(stream, opts, fmt, f":{n}")
    kept = 0
    for stream in info.subs:
        if stream.get("codec_name") in TEXT_SUBS:
            args += ["-map", f"0:{stream['index']}", f"-c:s:{kept}", fmt.subs]
        elif opts.format == "mkv":  # picture subtitles (Blu-ray, DVD) only fit in MKV
            args += ["-map", f"0:{stream['index']}", f"-c:s:{kept}", "copy"]
        else:
            continue
        kept += 1

    codec = v.get("codec_name") if copy else fmt.video[0] if opts.video in ("auto", "copy") else opts.video
    args += ["-c:v", "copy"] if copy else _video_codec(info, opts, codec, gpu and codec in ("h264", "hevc"))
    if opts.cut:
        args += EVERY_FRAME
        if kept:  # a subtitle that stays up past the end would make the file longer than its picture
            args += ["-bsf:s", f"setts=duration=min(DURATION\\,{opts.cut.length:.6f}/TB-PTS)"]
    if opts.format == "mp4":
        args += ["-movflags", "+faststart"]  # starts playing before it's all downloaded
        if codec == "hevc":
            args += ["-tag:v", "hvc1"]  # the name Apple players look for
    return args + _tags(info) + _extra(opts) + ["-f", fmt.muxer]


def _video_codec(info, opts, codec, gpu):
    v = info.video
    deep = bit_depth(v) > 8 and codec != "h264"
    hdr = v.get("color_transfer") in HDR_TRANSFERS

    filters = [ONE_PER_MOMENT] if opts.cut else []
    if opts.fps:
        filters.append(f"fps={opts.fps}")
    if opts.height:
        # The short side, so "720p" means the same for a phone video held upright.
        short = f"trunc(min({{}},{opts.height})/2)*2"
        filters.append(f"scale=w='if(gt(iw,ih),-2,{short.format('iw')})':"
                       f"h='if(gt(iw,ih),{short.format('ih')},-2)':flags=lanczos")
    else:
        filters.append("crop=trunc(iw/2)*2:trunc(ih/2)*2:0:0")  # these codecs need even sizes
    if hdr and not deep:  # squeeze HDR into the ordinary range, or it comes out grey and flat
        filters.append(HDR_TO_ORDINARY)
    pix = ("p010le" if gpu else "yuv420p10le") if deep else "yuv420p"
    filters.append(f"format={pix}")

    q = str(QUALITIES[opts.quality][_QUALITY_COLUMN[codec + ("_gpu" if gpu else "")]])
    if gpu:
        encoder = [f"{codec}_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr", "-cq", q, "-b:v", "0"]
    elif codec == "h264":
        encoder = ["libx264", "-preset", "medium", "-crf", q]
    elif codec == "hevc":
        encoder = ["libx265", "-preset", "medium", "-crf", q, "-x265-params", "log-level=error"]
    elif codec == "av1":
        encoder = ["libsvtav1", "-preset", "7", "-crf", q]
    else:
        encoder = ["libvpx-vp9", "-crf", q, "-b:v", "0", "-row-mt", "1", "-cpu-used", "3"]
    return ["-vf", ",".join(filters), "-c:v"] + encoder


# --- Running it ----------------------------------------------------------------------------------

def output_path(source, opts, taken=os.path.exists):
    """Where the result goes: never on top of anything, the original included."""
    folder = opts.folder or os.path.dirname(source)
    stem = os.path.splitext(os.path.basename(source))[0]
    if opts.cut:
        stem += f" frames {opts.cut.first}-{opts.cut.last}"
    ext = FORMATS[opts.format].ext
    path = os.path.join(folder, stem + ext)
    n = 1
    while taken(path):
        n += 1
        path = os.path.join(folder, f"{stem} ({n}){ext}")
    return path


class Job:
    """One file to convert. run() blocks, so call it on a thread; cancel() works from any other."""

    def __init__(self, source, opts):
        self.source = source
        self.opts = opts
        self.output = None
        self.note = ""
        self._frames = 0  # how many ffmpeg says it wrote
        self._process = None
        self._cancelled = False
        self._lock = threading.Lock()

    @property
    def heavy(self):
        return bool(FORMATS[self.opts.format].video)

    def cancel(self):
        with self._lock:
            self._cancelled = True
            if self._process and self._process.poll() is None:
                self._process.kill()

    def run(self, progress=lambda fraction, speed: None):
        info = probe(self.source)
        tries = attempts(info, self.opts)
        total = max(0.0, (self.opts.end or info.duration) - self.opts.start)
        if info.duration:
            total = min(total, info.duration - self.opts.start)
        cut = self.opts.cut
        if cut:
            total = cut.length

        folder = self.opts.folder or os.path.dirname(self.source)
        try:
            os.makedirs(folder, exist_ok=True)
            handle, partial = tempfile.mkstemp(".partial", "converting-", folder)
            os.close(handle)
        except OSError as e:
            raise ConvertError(f"Can't write to {folder}\n{e.strerror}") from None
        try:
            for n, args in enumerate(tries):
                error = self._ffmpeg(args, partial, total, progress)
                if error is None and cut and self._frames != cut.last - cut.first + 1:
                    error = (f"This slice should have {cut.last - cut.first + 1} frames but came out with "
                             f"{self._frames}, so it wasn't kept. The video may be damaged there.\n"
                             "Custom can still cut it by time.")
                if error is None:
                    break
                if n == len(tries) - 1:
                    raise ConvertError(error)
            self.output = self._put_in_place(partial)
        finally:
            if os.path.exists(partial):
                try:
                    os.remove(partial)
                except OSError:
                    pass
        return self.output

    def _put_in_place(self, partial):
        while True:
            target = output_path(self.source, self.opts)
            try:
                os.rename(partial, target)  # on Windows this refuses to replace a file
                return target
            except FileExistsError:
                continue  # another job took the name a moment ago
            except OSError as e:
                raise ConvertError(f"Couldn't save {target}\n{e.strerror}") from None

    def _ffmpeg(self, args, partial, total, progress):
        """None if it worked, otherwise what ffmpeg said."""
        command = [tool("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-v", "error",
                   "-progress", "pipe:1", "-stats_period", "0.25"] + args + [partial]
        with tempfile.TemporaryFile() as errors:
            with self._lock:
                if self._cancelled:
                    raise Cancelled
                # Below normal, so the machine stays usable during a long video.
                self._process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                    creationflags=_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
            seconds, speed, self._frames = 0.0, "", 0
            with self._process.stdout as lines:
                for raw in lines:
                    key, _, value = raw.decode("ascii", "replace").strip().partition("=")
                    if key == "out_time_us" and value.lstrip("-").isdigit():
                        seconds = max(0.0, int(value) / 1e6)
                    elif key == "frame" and value.isdigit():
                        self._frames = int(value)
                    elif key == "speed":
                        speed = value.strip()
                    elif key == "progress":
                        progress(min(seconds / total, 1.0) if total else None, speed)
            code = self._process.wait()
            if self._cancelled:
                raise Cancelled
            errors.seek(0)
            said = errors.read().decode("utf-8", "replace").strip()
        if code:
            return "\n".join(said.splitlines()[-12:]) or f"ffmpeg stopped with code {code}."
        return None


def has_nvidia():
    """Whether NVIDIA encoding really works here, by encoding a few frames of nothing."""
    try:
        return subprocess.run(
            [tool("ffmpeg"), "-nostdin", "-v", "quiet", "-f", "lavfi", "-i", "color=s=256x256:d=0.1",
             "-c:v", "h264_nvenc", "-f", "null", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW, timeout=20).returncode == 0
    except (ConvertError, OSError, subprocess.TimeoutExpired):
        return False


def parse_time(text):
    """"90", "1:30", "0:01:30.5" to seconds. Empty is 0."""
    text = text.strip()
    if not text:
        return 0.0
    parts = text.split(":")
    try:
        if len(parts) > 3 or any(float(p) < 0 for p in parts):
            raise ValueError
        seconds = 0.0
        for p in parts:
            seconds = seconds * 60 + float(p)
    except ValueError:
        raise ConvertError(f"“{text}” isn't a time. Use seconds, or 1:30, or 0:01:30.") from None
    return seconds
