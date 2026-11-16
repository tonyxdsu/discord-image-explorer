# Discord Image Explorer

Browse and search the images in your own Discord chats, on your own PC. Type what you remember
("the damage meter screenshot", a phrase that was on screen) and every image in the chat is
re-sorted with the best match first.

It reads folders written by [DiscordChatExporter](https://github.com/Tyrrrz/DiscordChatExporter).
It never contacts Discord, and nothing it reads or writes leaves your machine.

**Status: v0.1.** It runs from a Python environment on Windows with an NVIDIA GPU. There is no
download for other people yet.

## Set up, once

Python 3.11 with a CUDA build of PyTorch, then, in this folder: `pip install -e .`

## 1. Export a chat with DiscordChatExporter

Export each chat **twice, into the same folder**, both times with **"Download assets" on**:

| Format | Needed? | What it is for |
|---|---|---|
| JSON | required | The only thing the app imports from. |
| HTML | optional | What "Open in chat" shows. Without it, that button is hidden for the chat. |

Without "Download assets" an export only holds links, which expire within a day, and its images
are skipped. Each export gets its own `..._Files` folder, so images are stored twice on disk.
Sharing one assets folder between the two formats is untested; keep them separate for now.

## 2. Put the exports in one folder

All files go **directly in the folder**, for example `D:\Discord\exports\`. Subfolders
are not searched. Several chats can share the folder. An HTML export is matched to its chat by
the channel id that ends its file name, so leave the names as DiscordChatExporter wrote them.

## 3. Index the folder

Nothing is picked up automatically. After adding or updating exports, run:

```
python -m app index "D:\Discord\exports" --data-dir "D:\Discord\library"
```

This imports every JSON export in the folder, makes thumbnails, and then indexes each image
twice: once for what it looks like and once for the text in it.

- **Only new work is done.** Chats and images already indexed are skipped, so a second run
  takes a moment.
- **It can be interrupted.** Ctrl+C keeps what is finished, and the same command continues.
- **Expect about half a second per image**, nearly all of it reading text: roughly 15 minutes
  for 2,000 images. The first run on a machine also downloads the search model (2.6 GB).
- **Restart the app afterwards** to see the new images.

The last lines it prints say how many messages and images each chat added, and whether any
image was skipped because it was not downloaded or would not open.

### From WSL

The app runs on the Windows Python, which WSL can start directly: call the environment's
`python.exe` (or `discord-image-explorer.exe`) by its `/mnt/c/...` path. Give it Windows-style
paths in single quotes, because it cannot open `/mnt/...` paths:

```bash
/mnt/c/path/to/environment/Scripts/python.exe -m app index 'D:\Discord\exports' --data-dir 'D:\Discord\library'
```

## Open the app

Double-click `Scripts\discord-image-explorer.exe` inside the Python environment, or a shortcut
to it. It opens in a window of its own, with no console.

- With an empty search box you see every image, newest first.
- Type to search. Results follow about a quarter of a second after you stop typing.
- Click an image to see it large, with who posted it, when, and the message it came with.
  The arrow keys step through the results, and Esc closes.
- "Open in chat" shows the conversation around the image, in a second window.

Search needs a few seconds after start-up to load its model. The timeline works in the meantime.

## Where the library is kept

In one data folder, outside this repository: the database, the index, thumbnails and a log.
It is the folder named by `--data-dir`, else by the `DISCORD_IMAGE_EXPLORER_DATA` environment
variable, else `%LOCALAPPDATA%\DiscordImageExplorer`. Both commands take `--data-dir`, and so
does the launcher, so a shortcut can carry it:

```
discord-image-explorer.exe --data-dir "D:\Discord\library"
```

## For development

- `--dev` (on `serve`, the launcher or a shortcut) adds a "This is the one I wanted" button to
  the large view. It appends the search and the image's rank to `search_log.jsonl` in the data
  folder, so real searches can become test cases.
- `python -m app serve --browser` opens the page in a browser tab instead of the app's window.
- `python -m pytest` runs the tests, all on generated exports. `tests/test_recipe.py` compares
  the app's ranking with the benchmark's and needs the benchmark's files.
- `python -m tools.make_demo_library <folder>` builds a demo export from the benchmark's
  public screenshots, for checking search and the page without opening a private chat.
- `eval/` holds the benchmark that the search recipe comes from; see `eval/README.md`.
