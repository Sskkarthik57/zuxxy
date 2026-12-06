# Zuxxy 🤖: your local file-organizer robot

Zuxxy is a small robot that lives as an icon at the bottom-right of your screen. Click it and chat in plain English,
and it will find, sort, rename, move, copy and delete files for you. Everything runs **on your laptop**. No internet or cloud AI is used.

## Using it
| Do this | What happens |
|---|---|
| Double-click **Zuxxy** on the Desktop (or in the Start menu) | Starts Zuxxy and opens the chat |
| Click the **robot icon** at the bottom-right of the screen | Opens the chat |
| **Esc** or the ✕ in the chat | Closes the chat. Zuxxy shrinks back into its little icon |
| **Win + O** (backup: **Ctrl + Alt + Space**) | Press once: Zuxxy appears with the chat open. Press again: it disappears completely |
| Click the Zuxxy icon in the **taskbar tray** (by the clock, maybe under the **^** arrow) | Opens / closes the chat |
| Click the **🎤 mic** next to the send button (or **Ctrl + M**) | Talk instead of typing. Stop talking and Zuxxy sends it; click **■** to stop early |
| Drag the robot | Moves it (it remembers the spot) |
| Right-click the robot or the tray icon | New chat · Minimize to icon · Hide to tray · **Quit** |

When Zuxxy disappears (Win + O, or "Hide to tray"), it keeps running quietly in the tray, and **Win + O** brings it straight back.
If the internet drops while it downloads its brain the first time, Zuxxy waits and resumes the download by itself.

Things you can say:
- "sort my Downloads by type" / "organize my desktop by date"
- "find my resume pdf from last month" · "find all videos bigger than 500 MB"
- "find big files" · "find duplicates in Pictures and delete the extra copies"
- "rename all jpgs in Desktop\Trip to Goa_{n}" · "rename report.pdf to final report"
- "cut these into a new folder called Sem 3" · "copy budget.xlsx to D:\Backup"
- "create a folder Projects\2026 in Documents" · "open my Downloads"
- **"undo"** reverses the last thing Zuxxy did, including restoring deleted files from the Recycle Bin.

## Safety
- Before deleting, moving or renaming anything, Zuxxy shows a confirm card first. "Yes to all" approves the rest of that one request.
- Deleted files go to the **Recycle Bin**. USB and network drives have no Recycle Bin, so for those Zuxxy warns you that deletion is permanent.
- Zuxxy can read the whole computer, but it will never change Windows, Program Files, ProgramData, AppData or its own files.
  It also won't move or delete special folders like Desktop, Downloads or a drive's root (it can still work *inside* them).
- Duplicate checks skip OneDrive's online-only files, so nothing gets downloaded.

## Resources
- AI model: `qwen3:4b-instruct` through Ollama. It uses about 3.9 GB of RAM while loaded and unloads after 15 idle minutes.
  Opening Zuxxy (Win + O) starts loading it right away, so it's usually ready by the time you've typed your request.
- **Instant open/find:** "open ram monitor", "where is my resume pdf", "open my downloads" skip the AI entirely and answer
  in under a second (even while the brain is still loading), using a file-name index rebuilt every 10 minutes
  (`tidy/quick.py`). Programs and scripts are highlighted in Explorer with a "▶ Run it" button instead of running by themselves.
- Simple one-step requests ("sort my Downloads", "rename X to Y") are answered straight from the result, so they need
  only one AI step and come back in about 10–25 s on this laptop's CPU.
- Voice input uses faster-whisper `base.en` offline (~150 MB RAM while used, freed after 10 idle minutes; about 1 s per sentence).
  Windows must allow desktop apps to use the microphone (Settings > Privacy & security > Microphone).
- The model is shared with the Speaking Agent and Weather Agent. All three use `num_ctx` 8192: if one app used a different
  size, Ollama would unload and reload the model every time you switched apps (that was a 4-5 minute "Warming up" wait).
- The app itself uses about 100 MB. When you quit Zuxxy, it also stops the Ollama server if Zuxxy started it.
- The first reply after launch takes ~20–40 s while the brain warms up. After that, replies take a few seconds each on CPU.

## Files
- Code: `tidy/` (start with `tidy/app.py`; the tools live in `tidy/tools.py`)
- Settings: `tidy/config.py` (model, RAM/context size, idle unload time)
- Python environment, undo history, log: `%LOCALAPPDATA%\TidyBot\` (`tidy.log` is useful when something goes wrong)
- Reinstall / repair: `powershell -ExecutionPolicy Bypass -File setup_tidy.ps1`
