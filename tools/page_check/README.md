# Page checks

Scripts that drive the page in a real browser engine and report what happened. They need Node 22 or newer (for its
built-in WebSocket) and Microsoft Edge, and install nothing. From WSL:

1. Start the app's server on the library to check, without a window:
   `python.exe -m app serve --no-window --port 42872 --data-dir "<the demo library's data folder>"`
2. Start an invisible Edge with a throwaway profile and a debugging port:
   `msedge.exe --headless=new --remote-debugging-port=9333 --user-data-dir="C:\...\Temp\die-headless-edge" about:blank`
3. Run a script: `node tools/page_check/walk.mjs "http://127.0.0.1:42872/?dev=1" <folder for screenshots>`

| Script | On which library | What it reports |
|---|---|---|
| `walk.mjs` | the demo only: it takes screenshots | typing a query (time from the last key to the results), a superseded query, the large view, marking, scrolling to the end |
| `open_in_chat.mjs` | any | whether "Open in chat" ends on the message, and whether the export page can read the library (it must not) |
| `private_library.mjs` | any | every thumbnail and original loads, details are filled in, a query returns one result per image |
| `sidebar.mjs` | a demo of several chats only: it takes screenshots (`make_demo_library --chats 3`) | the sidebar lists the chats, each narrows the timeline and a search to its own images, the counts add up, and it folds and opens |

`open_in_chat.mjs` and `private_library.mjs` print counts, positions and yes/no answers only: no screenshot, no text and no
address, so they are safe to run on a private chat. `walk.mjs` is not.

The app's real window can be driven the same way: start it with the environment variable
`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9334` and attach to that port.
