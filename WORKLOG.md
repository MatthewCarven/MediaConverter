# Worklog

## 2026-12-30: first version

Matthew asked for a right-click Convert menu using the ffmpeg on the PATH, with sensible MP3 and MP4 defaults and a custom
selection.

**Decisions**
- Python and tkinter, nothing to install or build. `pythonw` shows no console.
- Explorer starts one program per selected file. Each leaves a note in `%TEMP%\MediaConverter-inbox`, and whoever gets a
  named lock shows the one window and works through them. `MultiSelectModel=Player` lifts Explorer's 15-file limit.
- The menu is registered per file ending, for this user only. Sound files get MP3 and Custom, without MP4.
- `.ts` is left out (Windows has it as text here: TypeScript).
- MP4 uses the processor (x264), not the NVIDIA card: better quality for the size. The card is a tick box in Custom.
- Results are written as `converting-*.partial` and renamed when finished, so a half-made file never has a real name.
- The program leaves the file's folder at once. Windows looks for programs in the current folder first, so an `ffmpeg.exe`
  in Downloads would otherwise have been run.

**Found on the way**
- The window opens where the mouse often already is, so "stay open while the pointer is over it" could have kept it open for
  good. Only a moving pointer counts now.
- Tk ends the whole program if its objects are cleaned up on another thread. Two ways that could happen: Python's garbage
  collector running on a worker (it's off while a window is up), and a worker outliving a window it held on to (workers now
  get a queue and never a window). `test_background_checks_may_outlive_the_window` kills the old code.

**Checked**
- `tests/run.py`: real conversions to every format and codec, NVIDIA included, and the windows on a hidden desktop.
- `tests/MenuCheck.cs`, against the installed menu: MP4 on an AVI, and MP3 on 20 selected files.
- Uninstalling and installing again.
- Not yet used by hand. See TODO.

Matthew ran `git init`; this version is the first commit. On GitHub, public, as `MatthewCarven/MediaConverter`. Matthew is
thinking about a better name.

## 2026-12-31: licence

MIT, at Matthew's request. The same text as Unnamed Menu's.

## 2026-12-31: Slice

Matthew asked for "a basic video slicer that measures in frames (if easy else easier path please)", to slice and convert in
one go. Exact frames turned out easy enough, so there's no approximate path. Written on a branch of its own.

**How the frames stay exact**
- `Frames` lists when every frame is shown, from the packets (about 4 s for two hours of 720p). A frame's number is its place
  in that list, so an uneven frame rate doesn't matter.
- AVI and MPG leave some of those times out, and other files could mislead. So the first 50 packets are decoded and
  compared, and if they don't agree the whole video is decoded for its times.
- The slice starts reading at a keyframe a second or more earlier, drops everything before the exact moment, and is always
  encoded. Pictures in the window are cut the same way, so they show where the cut lands.
- `Job` compares the number of frames ffmpeg wrote with the number wanted. If it's wrong it reads again from the very
  beginning, and if it's still wrong it says so and keeps nothing.

**Found on the way (ffmpeg 8.1.1)**
- For TS and MPG ffmpeg moves the clock depending on which streams are read. `-copyts` with a negative `-itsoffset` avoids that.
- `-ss` as an output option doesn't shift subtitles. Shifting the input does.
- Left to itself ffmpeg evens out the frame rate and drops frames that come close together: `-fps_mode passthrough
  -enc_time_base filter`.
- A TS file's seek can land past the keyframe asked for, so those start two seconds earlier.

**Checked**
- `tests/run.py`, 68 tests. The clips have the frame number drawn on every frame as bars, which are read back from the result:
  B-frames, uneven rates, 23.976, a picture that begins after the sound, open GOPs, recordings that start midway, AVI and MPG,
  every codec, and where a beep lands in the sound.
- Twelve deliberate faults in `converter.py`: the tests catch eleven. The twelfth (no early start for TS) only makes it slower,
  because the second try puts it right.
- Pictures of the window, dark and light.
- Not checked: real videos, and a true field-coded interlaced one.

Merged and installed the same day, at Matthew's word. `MenuCheck.cs` on the real menu: Slice... is there for a video and not
for a sound file. It's there for two videos as well, and not greyed: `MultiSelectModel=Single` doesn't hide an item inside a
submenu. Nobody has clicked it on the real menu yet.
