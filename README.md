# ReadAloud

Select text anywhere on Windows or Ubuntu, press **Ctrl+\`**, and hear it read in a natural
Microsoft neural voice, with a floating window that highlights each word as it's spoken.

It reads the way a chat app's read-aloud does: Markdown symbols aren't spoken, links are
read as "link to example.com", and code blocks are announced ("Code block in Python,
12 lines") instead of being read out symbol by symbol.

![Choosing a voice](docs/voice-page.png)

## Features

- **Describe the voice you want:** type "calm Indian woman" or "deep older Hindi man" on the Voice page, and ReadAloud picks the closest voice, sets its speed and pitch, and plays it. This is a word list on your computer: it shapes Microsoft's voices and doesn't clone or invent a speaker
- **Indian voices first:** Indian English (Neerja, Prabhat), Hindi, Tamil, Telugu, Bengali, Marathi, Gujarati, Kannada, Malayalam and Urdu, each previewed in its own language
- **Natural voices:** 300+ Microsoft Edge neural voices in many languages (Indian English, US, UK, Hindi and more)
- **Highlights the word right where you're reading:** a see-through yellow marker follows each spoken word inside the app you selected from (Word, Notepad, Edge, Chrome, Brave, the Claude app and most others). It's click-through and never changes your text. Turn it off on the Options page
- **Glass look (inspired by Apple's Liquid Glass):** the reading bar is a frosted-glass pill that blurs what's behind it, with Windows 11 icons. The settings window uses the Windows 11 theme in light or dark (following Windows) with a Mica title bar
- **▶ Start reading button:** with nothing playing, ▶ on the reading bar reads the text you've selected in any app. Pin the bar to keep it on screen (or use **Show reading bar** in the tray menu or on the Read page)
- **Reading window that stays out of the way:** by default a slim control bar at the bottom of the screen (play, stop, speed, pin) that doesn't steal focus or cover the text you selected. Switch **Window style** to *full* on the Options page to see the text with the current word and sentence highlighted
- **Live speed, 0.1× to 2×:** change speed while it's reading, by scrolling the mouse wheel over the reading bar, with its − / + buttons, by clicking the number for a scrolling list, the Faster / Slower hotkeys, or the speed buttons on the Voice page. It carries on from the current word, with a short pause while the new audio is fetched. 2× is the online voices' limit. They also stop at 0.5×, so ReadAloud stretches the sound itself for slower speeds; below about 0.3× it sounds drawn out
- **Pin to keep on top:** the pin on the reading bar keeps it open after reading ends, and the pin at the bottom of the settings window keeps that window above other windows
- **Reads like a chat assistant:** Markdown cleanup, plus code blocks announced, skipped or read
- **Global hotkeys** for read, pause, stop, next voice, faster and slower, all re-mappable
- **Settings window** to browse and preview voices, keep favorites, set speed, pitch and volume, record hotkeys, and choose reading options
- **Tray icon** in the taskbar's hidden icons (^): click it for Settings, or right-click to read the clipboard, pause, stop or quit
- Starts with Windows (optional) and uses very little memory

## Privacy

ReadAloud uses Microsoft's online Edge speech service. **The text you read aloud is sent
to Microsoft to generate the audio.** Don't use it on passwords or confidential text.
Nothing else is sent anywhere. The settings window talks to the background service only
over `127.0.0.1` (localhost).

## Download (easiest: no Python needed)

1. Download **`ReadAloud.exe`** from the [latest release](https://github.com/Yatin23614/readaloud/releases/latest).
2. Put it somewhere permanent (for example `Documents\ReadAloud\`) and double-click it.
3. On first run it adds **ReadAloud** and **ReadAloud Settings** to the Start Menu and opens the settings window.
   Then select text anywhere and press **Ctrl+\`**.

The exe isn't code-signed, so Windows SmartScreen may say *"Windows protected your PC"*.
Click **More info → Run anyway**. To verify the download, compare its SHA256 with the
`.sha256` file on the release page: `Get-FileHash .\ReadAloud.exe`.

The exe keeps its settings and log in `%APPDATA%\ReadAloud`. To start it with Windows,
tick *Start ReadAloud when I sign in* in Settings → Options.

## Install on Ubuntu

Needs Ubuntu 22.04 or newer and an internet connection.

```bash
git clone https://github.com/Yatin23614/readaloud.git
cd readaloud
./install.sh --start-at-login
```

Run it without `sudo`; it asks for your password only if system packages are missing. It adds
**ReadAloud** and **ReadAloud Settings** to your apps, and a `readaloud` command:

```bash
readaloud read_selection        # any hotkey action: pause_resume, stop, faster, next_voice...
readaloud say "Namaste"         # read some text
readaloud --help
```

Settings and the log are in `~/.config/readaloud`. Keep the folder where it is after
installing; the shortcuts point to it.

How it differs from Windows:

- It reads the text you've highlighted directly, so the clipboard isn't used.
- **Hotkeys:** on Xorg, ReadAloud listens for them itself. On Wayland (Ubuntu's default) it adds
  them to GNOME's custom shortcuts and removes them when it quits. On other Wayland desktops,
  add shortcuts yourself that run `readaloud read_selection` and so on.
- **Highlighting inside the app** works on Xorg, in apps that support Linux accessibility
  (gedit, GNOME Text Editor, LibreOffice, Firefox). On Wayland, set **Window style** to *full* to
  follow the words in ReadAloud's own window.
- The reading bar has a solid background instead of blurred glass.
- If your network needs a proxy, set `https_proxy` in `/etc/environment`.

## Install from source on Windows (Python)

Requirements:
- Windows 10 or 11
- [Python 3.10+](https://www.python.org/downloads/windows/) (tick **"Add python.exe to PATH"** when installing)
- An internet connection

1. Download this repository: **Code → Download ZIP**, then extract it somewhere permanent, for example `Documents\ReadAloud`.
   You can also use `git clone https://github.com/Yatin23614/readaloud.git`.
2. In that folder, right-click `install.ps1` and choose **Run with PowerShell**, or run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1 -StartAtLogin
   ```

The installer installs the Python packages, adds **ReadAloud** and **ReadAloud Settings**
to the Start Menu, optionally starts ReadAloud when you sign in (`-StartAtLogin`), and
starts it now.

## Use

Select text in any app, then press:

| Hotkey | Action |
|---|---|
| **Ctrl+\`** | Read selected text |
| Ctrl+Alt+Shift+R | Read the clipboard |
| Ctrl+Alt+P | Pause / resume |
| Ctrl+Alt+S | Stop |
| Ctrl+Alt+V | Next favorite voice |
| Ctrl+Alt+PgUp / PgDn | Faster / slower |
| Ctrl+Alt+O | Open settings |
| Ctrl+Alt+Shift+Q | Quit |

Every hotkey can be changed in **ReadAloud Settings → Hotkeys** (click *Record*, press the keys).

## Settings

Open **ReadAloud Settings** from the Start Menu, by clicking the ReadAloud icon in the
taskbar's hidden icons (^), or by pressing Ctrl+Alt+O.

- **Read:** read typed or pasted text, and show the reading bar
- **Voice:** describe a voice, browse and preview all voices, manage favorites, and set speed, pitch and volume
- **Hotkeys:** record new key combinations
- **Options:** start at sign-in, clipboard restore, Markdown cleanup, code-block mode
  (`announce`, `skip` or `read`), the highlight window, highlight style, and font size

Settings are stored in `config.json`, next to the program on Windows and in `~/.config/readaloud` on Ubuntu.

From the command line:

```powershell
python readaloud.py --voices en-IN     # list voices matching "en-IN"
python readaloud.py --say "Hello"      # test the current voice
```

## Known limitations

- Windows and Ubuntu (other Linux desktops may work).
- Highlighting inside the app needs an app that exposes its text to accessibility tools.
- Each voice reads its own language: an English voice can't read Hindi script.
- On Windows, hotkeys don't fire while an app running **as administrator** has focus, unless ReadAloud also runs as administrator.
- On Windows, reading a selection briefly uses the clipboard. Text on the clipboard is restored; images are not.

## Uninstall

**Ubuntu:** run `./uninstall.sh` (add `--purge` to delete your settings too), then delete the folder.

**Source install:** run the uninstaller, then delete the folder. It stops ReadAloud and removes its shortcuts.

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
```

**Exe:**
1. Quit ReadAloud (right-click its tray icon → Quit ReadAloud, or press Ctrl+Alt+Shift+Q).
2. Delete `ReadAloud.exe`.
3. Delete the **ReadAloud** and **ReadAloud Settings** shortcuts in the Start Menu folder (`Win+R` → `shell:programs`).
4. Delete any ReadAloud shortcut in `shell:startup`.
5. Delete the `%APPDATA%\ReadAloud` folder.

## Build the exe yourself

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1   # -> dist\ReadAloud.exe
```

## Tests

```bash
python -m pytest tests
```

## Credits

Speech is generated by Microsoft's Edge online text-to-speech service through the
[edge-tts](https://github.com/rany2/edge-tts) library. Audio playback uses [pygame](https://www.pygame.org/).
Hotkeys use [keyboard](https://github.com/boppreh/keyboard) on Windows and
[python-xlib](https://github.com/python-xlib/python-xlib) on Linux.

## License

[MIT](LICENSE)
