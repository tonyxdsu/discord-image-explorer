# Discord Image Explorer

Find an image in your Discord chats by describing it. Type what you remember, and every image
is re-sorted with the best match first. It runs on your own PC, and nothing it reads or writes
leaves it.

![The app with an empty search box: every chat in the sidebar and every image in a grid, newest first](screenshots/all-chats.png)

**No search** · With the box empty, it is a browser: every image from every chat, newest first
and grouped by month. The sidebar narrows it to one chat.

![The app after typing "cat meme": the window fills with cat memes](screenshots/cat-memes.png)

**Search**: **"`cat meme`"** · Nothing here was tagged or named by hand. A search model has looked at every
image, so a description is enough.

| | |
|---|---|
| ![The app after typing "dancing mad": screenshots with those words on screen fill the window](screenshots/words-in-image.png) | ![The app after typing "kefka clear": group photos after the Kefka fight fill the window](screenshots/game-moment.png) |
| **Search**: **"`dancing mad`"** · Text that appears inside an image finds it. | **Search**: **"`kefka clear`"** · So does gamer shorthand: a boss's name and "clear". |

## How the search works

1. **Every image is described once.** An image-text model (PE-Core L/14, 671M parameters,
   Apache-2.0) turns an image into a 1024-d vector, placed so that an image and the words that
   describe it land close together in 1024-d space. This takes about 10 ms per image on a GPU.
   Each image keeps its vector (2 KB), a thumbnail and a database row, about 35–55 KB in all,
   so 10,000 images take about 350–550 MB beside the exported images themselves.
2. **A search is described the same way.** Your search becomes a 1024-d vector too, and every
   image is sorted by its cosine similarity to it.
3. **Text inside an image can lift it, within a limit.** A text reader (OCR) also reads every
   image. An image whose text holds at least 60% of the words you typed gets a second vote,
   and only the 10 best text matches get one; the two rankings are merged by rank. Left to
   vote freely, the text reader cost a fifth of the ranking quality.

A search over 100,000 images takes about 360 ms, most of it spent matching words in step 3.

That recipe was chosen by a benchmark, in [`eval/`](eval/): 408 game screenshots, 190 searches
in seven categories, and 13 models.

| | A correct image in the top 5 | Mean average precision |
|---|---|---|
| This app's recipe | 94% of searches | 0.72 |
| CLIP ViT-B/32, a common baseline | 73% | 0.50 |

It is strongest at words inside an image (0.97) and at finding one remembered image (0.95),
and weakest at slang (0.45) and names (0.58). A single LLM annotator (Claude Opus 5.5) wrote both
the labels and the searches, so read the numbers as optimistic and just as a way to pick a model
for the prototype. The [notebook](eval/screenshot_search_eval.ipynb) has every comparison,
with what did not help: prompt templates, and captions written by a vision-language model.

## Status

A working prototype, version 0.2. It runs from source on Windows with an NVIDIA GPU. There is
no installer.

- **Nothing updates by itself.** A chat is brought in by hand, and again for newer images.
- **Getting images out of Discord is the hard part.** Discord has no API for reading a
  personal account's chats, so the app reads what
  [DiscordChatExporter](https://github.com/Tyrrrz/DiscordChatExporter) exports. Reading an
  export never contacts Discord.
- **Still images only.** Image attachments, with a GIF indexed by its first frame. Video and
  the images inside link previews are left out.

## Run it

You need Windows, an NVIDIA GPU, and Python 3.11 with a CUDA build of PyTorch.

1. **Install.** In this folder: `pip install -e .`
2. **Export a chat** with [DiscordChatExporter](https://github.com/Tyrrrz/DiscordChatExporter), as **JSON** with **"Download assets" on**, into
   a folder such as `D:\Discord\exports`. Several chats can share the folder.
3. **Index the folder.** The first run downloads the search model (2.6 GB); after that, expect
   about half a second per image.
   ```
   python -m app index "D:\Discord\exports" --data-dir "D:\Discord\library"
   ```
4. **Open the app.** It opens in a window of its own.
   ```
   discord-image-explorer.exe --data-dir "D:\Discord\library"
   ```
5. **Search.** With an empty box you see every image, newest first. Type, and the results
   follow about a quarter of a second after you stop. Click an image to see it large, with who
   posted it, when, and the message it came with. The sidebar narrows everything to one chat.

Good to know:

- **Newer images:** export again into the same folder, run step 3, and restart the app. Only
  new images are worked on, and Ctrl+C keeps what is finished.
- **"Open in chat"** shows the conversation around an image, in a second window. It needs an
  HTML export of the same chat in the same folder, also with "Download assets" on.
- **Keep the exporter's file names,** and put the files directly in the folder: subfolders are
  not searched, and an HTML export is matched to its chat by the id that ends its name.
- **The library** (database, index, thumbnails, a log) lives in the folder `--data-dir` names,
  outside this repository. Without it, `%LOCALAPPDATA%\DiscordImageExplorer` is used.
