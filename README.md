# Media Converter

Right-click a sound or video file (or a selection of them) and pick **Convert**:

| Menu item | What you get |
|---|---|
| **MP3** | LAME V0, the best variable bitrate (about 245 kb/s). Title, artist and cover art are kept. |
| **MP4** | H.264 at CRF 20 with AAC sound, 192 kb/s for stereo. Plays on practically anything. |
| **Custom...** | A window with format, codec, quality, size, frame rate, sound, trimming, folder and extra ffmpeg options. |

The result goes beside the original. Nothing is ever overwritten: a second `song.mp3` becomes `song (2).mp3`.
The window closes by itself once everything has worked, and stays if something failed or was skipped.

It needs ffmpeg and ffprobe on the PATH, and Python 3.12 or later with tkinter. Nothing else to install.

## Install and remove

```powershell
python install.py
```

```powershell
python install.py --remove
```

Run the first one again after moving this folder or changing Python. It writes only under
`HKEY_CURRENT_USER\Software\Classes`, so it needs no administrator. On a standard Windows 11 menu, Convert is under
"Show more options".

## What the defaults do

- **MP4 copies whatever already fits** (H.264 picture, AAC sound), so an MKV like that takes seconds and loses nothing.
- **MP3 from a file whose sound is already MP3** is copied too, not squeezed a second time.
- An MP3 sent to MP3, or an MP4 that's already standard, is skipped. Use Custom to re-encode one.
- Every sound track is kept, and text subtitles too. Picture subtitles (Blu-ray, DVD) only fit in MKV.
- HDR video is converted to ordinary colours for H.264, or it would look grey. H.265 and AV1 keep it as HDR.
- Videos convert one at a time and sound files four at a time, at low priority so the computer stays usable.
- Custom remembers the last choices, one set for sound files and one for videos, in `last-custom.json`. Trims aren't kept.

To change the defaults, edit `DEFAULTS` and `QUALITIES` at the top of `converter.py`.

`.ts` files don't get the menu, because it's also the ending for TypeScript. To have it anyway, add it to `VIDEO_EXTS` in
`converter.py` and run `install.py` again.

## The files

| File | Job |
|---|---|
| `converter.py` | Looks at a file, decides the ffmpeg command, runs it. No windows. |
| `app.py` | The list of conversions and the Custom window. |
| `convert.pyw` | What the menu starts. Explorer starts one per selected file, and they hand their files to the first. |
| `install.py` | Adds and removes the menu. |
| `tests/run.py` | All the tests, about a minute. The windows run on a hidden desktop. |
| `tests/MenuCheck.cs` | Asks Windows for the real right-click menu and clicks it. Needs the .NET 10 SDK. |

## License

MIT: see [LICENSE](LICENSE). Use it, change it, share it; just keep the copyright notice.
