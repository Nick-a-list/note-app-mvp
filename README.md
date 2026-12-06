# Notes

A secure, aesthetic note-taking web app with folders, todo lists, bookmarks, custom wallpapers, and automatic end-to-end encryption.

**Live demo:** https://note-app-mvp.vercel.app

Built for CS 4800 (Software Engineering with AI) by Nicholas Barkero.

## Features

- **Accounts:** sign up and log in with a username and password, so every person's notes are private to them and follow them across browsers and devices
- **Folders with types:** regular, todo, and quick-notes folders, plus smart views (All Notes, Quick Notes, Bookmarked, All Todo Lists, Top 20 Most Used, Recently Deleted)
- **Reorderable folders:** drag folders up or down in the sidebar to put them in the order you like. The order is saved to your account (mouse and trackpad; touch screens are not supported yet)
- **Wallpapers:** pick a wallpaper for a whole folder (or a built-in view like All Notes) and every note and todo list in it uses it. Give any single note its own wallpaper, or set it back to **Default** to follow whichever folder it is viewed in. Choose from the built-in presets or upload your own image (shrunk automatically; up to 12 per account)
- **Todo lists with rules:** an item limit that starts at 10 (click the counter to change it, 1 to 50, never below the number of items already there). Tap an item to arm it, then tap again within 3 seconds to clear it, so a stray click does not delete anything
- **Bookmarks:** color-coded bookmarks that pin notes to the top, with filtering by color
- **Global notes:** mark a note as global so it appears in every folder
- **Focus mode:** the two buttons at the top left slide the folders column and the notes column open or shut, independently, so you can show both, either one, or neither and see more of the wallpaper. With the notes column hidden, + Note and + Todo appear in the top bar. The choice is remembered
- **Picks up where you left off:** reopening the app returns to the folder (or smart view) and the note you were last on. Switching to a folder that doesn't contain the open note shows the "Select a note" message instead
- **Note actions:** the ⋯ menu (top right) moves, bookmarks or globals the open note; click the already-selected note (or its arrow) for the same actions in a menu that opens under it. Bookmark and Global show as small labels above the title; click one to remove it
- **Select several notes:** ⋯ → Select Notes, tick the notes, then Move, Bookmark, Global or Delete them all at once
- **Recently Deleted:** deleting a note is instant and shows an Undo bar for a few seconds, and moves it to Recently Deleted, where it stays for 30 days. Read-only there; Recover puts it back in its folder (and All Notes), Delete Permanently asks first. Recover All / Delete All work when nothing is ticked
- **Duplicate:** ⋯ menu, the menu under the selected note, or the bulk panel makes an independent copy ("Title copy") in the folder you are looking at. Bookmark and Global are not copied
- **Markdown formatting:** notes stay plain text; type Markdown (or use the formatting bar above the text) and press **Preview** to see it rendered. Supports headings, bold, italic, strikethrough, bullet and numbered lists, `- [ ]` checkboxes (tick them right in the preview), quotes, inline code, code blocks, rules and links (http, https and mailto only). Not supported: tables and nested lists. Anything that looks like HTML is shown as text, never run. Deleted notes can be previewed but not edited
- **Settings (gear icon):** the gear next to Log out opens Settings with five tabs: General (sort notes by Last edited, Date created, Last opened, Most opened or Title A–Z, optionally reversed; the same choice is also on the sort button next to the search box), Shortcuts, Guide (a short how-to covering folders, notes, Markdown, deleting, wallpapers, PDFs and the password warning), Backup and Account. Global and bookmarked notes always stay on top; Top 20 Most Used and Recently Deleted keep their own order. A note you have not opened yet counts from its creation date under Last opened. Sort and shortcut choices are saved in the browser, not the account
- **Keyboard shortcuts** (Settings → Shortcuts, can be switched off): Alt+N new note, Alt+Shift+N new todo list, Alt+K search, Alt+[ and Alt+] show or hide the folders and notes columns, Alt+P Edit/Preview, Alt+, Settings, Ctrl/Cmd+B, I and K for bold, italic and link while typing, Esc closes menus and dialogs. The Alt combinations were picked to avoid keys browsers reserve; they are tested in Chrome/Chromium only and cannot be remapped yet
- **Backup:** Settings → Backup. Choose All notes, one folder, or Recently Deleted, tick the notes you want (or Select all), then download them as Markdown files in a .zip or as one JSON file. Notes are decrypted in the browser, so nothing readable leaves it except the file you save
- **Tab and spacing:** Tab inserts a tab (Shift+Tab takes it back; with several lines selected, every line moves, and on a bullet line the whole line moves). Esc then Tab leaves the text box, so keyboard users are never trapped. Runs of spaces, tabs and extra blank lines are kept as typed in Preview and PDFs instead of being squashed, and bullets pushed in with a tab or spaces sit further in (real nested lists are still not supported). In paper format a Tab is a half-inch indent
- **Drawing boxes:** the Draw button adds a box to a normal or paper-format note (not todo lists). In Preview, click a box and draw in it with a mouse, finger or pen (Pointer Events), with pen/eraser/lasso, six colours, four pen sizes, Undo and Clear. The tool bar floats just above the selected box. Resizing the box (corner handle) only changes the room available: strokes are stored in the box's own pixels, so nothing is stretched, and lines outside a shrunken box are kept (clipped) until it is made bigger again. The Lasso tool selects lines to move, resize (corner handles; pen width scales too), recolour or delete. Left/Right make text wrap around the box, Center puts it on its own line; the arrow buttons move it a paragraph at a time (hold to keep moving) and the grip on its top-left corner drags it to a new place in the text, with the side you drop on setting Left, Center or Right. In Edit mode a box is a `[[drawing:id]]` line (move the line to move the box) and a hint says to switch to Preview to draw and see the wrap. Strokes are vector, simplified, and stored in a hidden block (version 2; version 1 notes are converted when opened) at the end of the note's own text, so they are encrypted with the note and need no server change; search, the list preview and Markdown export leave them out and the JSON backup keeps them. A note holds up to about 500 KB of strokes. PDFs print the boxes with the text wrapped round them
- **Highlight:** the highlighter button (or `==text==`) marks text in yellow in the preview and in PDFs
- **Download as PDF:** from a note's ⋯ menu, the PDF button when selecting several notes, or Settings → Backup. It uses the browser's own print window (choose Save as PDF), so text stays real, selectable text in any language. Several notes go into one PDF, each starting on a new page; the file is named after the note's title (or "Notes (3)"). The page margin is set to 0 and the 1-inch margins are made inside the page, so browsers print no date, web address or page numbers; a reminder before printing tells people what to do if their browser still shows them
- **Paper format:** the Page button in the formatting bar turns a note into a US Letter or A4 page with 1-inch margins, in Times New Roman or Arial, 10–14 pt, with single, 1.5 or double spacing. The editor shows the page, dashed lines show roughly where pages end, and the PDF matches. In paper format the note's title is used only as the file name and is not printed on the page, so the first line of the page can be your own heading. Normal notes print their title as a heading. Todo lists have no paper format
- **Change password:** Settings → Account → change password. All notes are re-encrypted in the browser with the new key and saved in one all-or-nothing request; other devices are signed out
- **Welcome message:** shown once, right after an account is created, pointing to the Guide. Got it, Esc or clicking outside dismisses it for good (the mark is kept in this browser; logging in later never shows it). The Guide has a link to show it again
- **No-reset warning:** the sign-up screen and the Guide both say plainly that there is no password reset and that forgotten passwords mean unrecoverable notes, and point to the backup option
- **Login protection:** repeated wrong passwords lock the login for 15 minutes (per address and account, plus a looser limit per address and per account)
- **Delete a folder:** hover a folder and click the trash icon; its notes go to Recently Deleted. The Quick Notes folder and your last folder can't be deleted
- **Note limit:** an account can hold up to 2,000 notes, Recently Deleted included (enforced on the server). Bulk actions on big selections are sent in batches, and duplicating more than 50 notes asks first
- **Search:** find notes by title or content (done in the browser, because the server only holds encrypted text)
- **Automatic end-to-end encryption:** note titles, text, and todo items are encrypted in the browser before they are saved. There is nothing to switch on, see [How encryption works](#how-encryption-works)
- **iPad home-screen app:** open the site in Safari, tap Share, then Add to Home Screen. It then opens full screen with no address or search bar, uses the Notes icon, respects the notch and home bar, and fits an iPad Air upright (820 wide) and sideways (1180 wide). Upright, the folders and notes lists slide over the note instead of squeezing it, touch targets are bigger, fields never trigger Safari's zoom, and the selected folder gets up/down buttons because there is no mouse to drag with
- **Apple Pencil palm rejection:** while the Pencil is on the screen, and for a moment after it lifts, touches by a resting hand are discarded before the app sees them, so a palm cannot scroll, select or press anything. After a Pencil has been used, fingers scroll instead of drawing in a drawing box (Settings, General lets you choose Automatic, Pencil only, or Pencil and finger)
- **Downloads on iPad:** backups and other files open a Share card (Save to Files), and the PDF hint explains the iPad print screen. Closing the home-screen app locks your notes again, so you type your password when you open it; there is no offline mode

## Tech Stack

| Layer | Technology |
|---|---|
| Backend | FastAPI, SQLAlchemy, Pydantic, PyJWT (session cookies) |
| Database | PostgreSQL on Neon (SQLite for local development) |
| Frontend | HTML, vanilla JavaScript, Tailwind CSS (CDN) |
| Hosting | Vercel (serverless Python) |
| CI | GitHub Actions (runs pytest on every push and pull request) |

## Project Structure

```
.
├── api/
│   ├── index.py        # FastAPI app and routes (Vercel entrypoint)
│   ├── auth.py         # Password hashing, session cookies, admin-token guard
│   ├── database.py     # Database engine and session setup
│   ├── models.py       # SQLAlchemy models (Folder, Note)
│   ├── schemas.py      # Pydantic request/response schemas
│   └── test_api.py     # API tests
├── static/
│   ├── index.html      # Frontend (login screen + notes app)
│   ├── admin.html      # Owner-only metrics page (/admin)
│   └── icons/          # Notes app icon (home screen, favicon, manifest)
├── .github/workflows/
│   └── ci.yml          # Continuous integration
├── requirements.txt
└── vercel.json         # Vercel routing config
```

## Known weaknesses

- The page loads Tailwind CSS from a CDN. A compromised CDN script could read the in-memory encryption key, which weakens the end-to-end guarantee. Compiling the CSS at build time and serving it from the same origin (plus a strict Content-Security-Policy) would remove that risk. For the same reason Markdown is rendered by a small renderer inside the page rather than a CDN library.

## Run Locally

```bash
# 1. Clone and enter the repo
git clone <your-repo-url>
cd note-app-mvp

# 2. Create a virtual environment and install dependencies
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 3. Start the server
uvicorn api.index:app --reload
```

Open http://localhost:8000. With no configuration, the app uses a local SQLite file (`notes.db`), and three default folders are created on first launch.

To use PostgreSQL instead, set the `DATABASE_URL` environment variable to your connection string before starting the server.

## Run the Tests

```bash
pytest api/test_api.py -v
```

Tests use an in-memory SQLite database, so they don't touch any real data. They include the home-screen manifest and icon routes.

## API Overview

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/health` | Health check |
| POST | `/api/auth/register` | Create an account (also logs you in) |
| POST | `/api/auth/login` | Log in (429 after too many failed attempts) |
| POST | `/api/auth/logout` | Log out |
| POST | `/api/auth/change-password` | Change the password: sends the new login secret and every note re-encrypted, applied together or not at all (409 if any note changed meanwhile). Signs out other devices |
| POST | `/api/auth/upgrade` | One-time switch of an older account to the current login method |
| GET | `/api/auth/me` | Current user (401 if not logged in) |
| GET | `/api/admin/stats` | Owner-only usage totals (needs the `X-Admin-Token` header) |
| GET, POST | `/api/folders` | List or create folders |
| PUT | `/api/folders/order` | Save the sidebar order of your folders (send every folder id, in order) |
| PATCH, DELETE | `/api/folders/{id}` | Update or delete a folder (its notes move to Recently Deleted; Quick Notes and the last folder can't be deleted) |
| GET, POST | `/api/notes` | List (with filters and search; `smart_folder=deleted` lists Recently Deleted) or create notes |
| GET, PUT, DELETE | `/api/notes/{id}` | Read, update, or delete a note (`PUT ...?touch=false` saves without counting as an edit). `DELETE` moves the note to Recently Deleted; `DELETE ...?permanent=true` removes a note that is already there. Notes in Recently Deleted can't be edited |
| POST | `/api/notes/bulk` | Apply one action to many notes: `move` (with `folder_id`), `bookmark`, `unbookmark`, `global`, `unglobal`, `delete`, `recover`, `purge`. None of these reorder the list |
| POST | `/api/notes/{id}/todos` | Add a todo item (enforces the item cap) |
| DELETE | `/api/notes/{id}/todos/{index}` | Complete a todo item (it disappears) |
| GET, POST | `/api/wallpapers` | List your uploaded wallpapers, or upload one (JPEG body) |
| GET, DELETE | `/api/wallpapers/{id}` | Fetch or delete an uploaded wallpaper (anything using it resets to default) |
| GET | `/api/view-wallpapers` | Wallpapers set on the built-in views |
| PUT | `/api/view-wallpapers/{view}` | Set the wallpaper of a built-in view (`all`, `quick`, `bookmarks`, `todos`, `most_used`, `deleted`) |

All folder and note endpoints require a logged-in session and only ever return the current user's own data.

Interactive API docs are available at `/docs` when running locally.

## How encryption works

Encryption is always on and needs no setup.

1. When you log in or sign up, your browser stretches your password (PBKDF2) into two separate values. One is a **login secret** that is sent to the server. The other is an **encryption key** that never leaves your browser.
2. Note titles, note text, and todo items are encrypted with that key (AES-GCM) before they are sent. The server and database only ever hold scrambled text.
3. The key lives only in the open tab. A new tab or a restarted browser asks for your password again to unlock your notes.
4. Changing your password makes a new key, so the browser re-encrypts every note with it before saving. Download a backup from Settings → Backup first if your notes matter to you; if you forget your password they cannot be recovered.

What this means in practice:

- **Forgetting your password means your notes cannot be recovered.** There is no reset, because nobody else has the key.
- The server can still see things that are not note text: each note's type, folder, bookmark and global flags, todo counts, timestamps, and any wallpapers you upload (these are stored as ordinary images).
- Accounts and notes made before this was added upgrade automatically the next time you log in.

## Configuration

| Environment variable | Required | Purpose |
|---|---|---|
| `DATABASE_URL` (or `POSTGRES_URL`) | Production | PostgreSQL connection string. A pooled string is recommended for serverless. Defaults to local SQLite. |
| `SECRET_KEY` | Production | Signs login session cookies. The app refuses to start on Vercel without it. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `ADMIN_TOKEN` | Optional | Turns on the owner-only metrics page. Without it, `/admin` and `/api/admin/stats` are disabled. |

## Owner Metrics

Visit `/admin` on the deployed site and enter your `ADMIN_TOKEN` to see total users, new and active users over the last 7 days, total notes, and a 30-day sign-up chart. Only aggregate numbers are shown, never usernames or note contents.

## Deployment

The app deploys automatically to Vercel on every push to `main`. Set the environment variables above in the Vercel project settings (Settings, then Environment Variables), then redeploy so they take effect.

## Planned Features

- Reminders for notes
- Phone-friendly layout
- Throttling for sign-ups (login attempts are already limited)
- Additional note types, such as grocery lists
- Password reset (would need a recovery key, since a reset cannot restore encrypted notes)
