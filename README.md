<p align="center">
  <img src="docs/media/readme/hero.svg" width="100%" alt="A manga page. MangaVibe, a walking orange book, waves: “Oh, hi! Come on in.” Below, three panels: a piece drops out of a jigsaw (“Don't like a part?”), an orange piece named “Yours!” clicks into its place (“Swap it.”), and the book reads under the moon (“Now just read.”).">
</p>

<h1 align="center">Welcome to MangaVibe</h1>

<p align="center">
  A manga server for your own collection, made of plugins.<br>
  Swap the parts you don't like, add the ones you miss, or write your own.
</p>

<p align="center">
  <a href="https://ivokolarov0.github.io/manga-vibe/"><img src="docs/media/readme/button-demo.svg" width="200" alt="Try the demo"></a>
  <a href="#install"><img src="docs/media/readme/button-install.svg" width="200" alt="Install it"></a>
  <a href="https://ivokolarov0.github.io/manga-vibe/docs/"><img src="docs/media/readme/button-docs.svg" width="200" alt="Read the docs"></a>
</p>

<p align="center">
  <img src="docs/media/desktop.webp" width="74%" alt="MangaVibe on a computer: Home with the series you're reading big at the top, the library grid and list view with its filter bar, a series page with its books as covers, Settings in cards, and the light theme">
  &nbsp;
  <img src="docs/media/mobile.webp" width="23%" alt="MangaVibe on a phone: Home, a series page with its cover behind it, reading a webtoon in vertical mode, and the floating bar at the bottom">
</p>
<p align="center"><sub>The series and art shown are made up for the demo.</sub></p>

## The big idea: it's a jigsaw

<p align="center">
  <img src="docs/media/readme/plugins.svg" width="100%" alt="MangaVibe as a jigsaw of plugins: Home, Library, Series page, Reader, Filters, Cards, Sidebar and File names. The Cards piece falls out and an orange piece named “Yours!” clicks into its place. Then more plugins snap on below: AniList, Translate, Stats and Read aloud. The orange book waves: “Go on, change me!”">
</p>

The pages, the cards, the filters, the reader: nearly every part you see is a plugin. Take one out, put
another in its place, and the rest keeps working. If the new one fails, the built-in one steps back in.
More in [Make it yours](#plugins).

And the rest of the short version:

- **It lives at your place.** On your computer as a normal app, or on a NAS or home server with
  Docker. Your manga isn't uploaded anywhere.
- **It leaves your files alone.** They are never renamed or changed unless you ask.
- **It's free, all of it.** No subscriptions, no paid plugins, no locked features.

Not ready to install anything? **[The demo](https://ivokolarov0.github.io/manga-vibe/)** is the real
interface with a made-up library, right in your browser. Nothing is saved, and there's no server behind
it, so a few things are only acted out.

**Jump to:** [Plugins](#plugins) · [Install](#install) · [Features](#features) ·
[Organizing your manga](#organizing) · [Updating](#updating) · [Help and more](#more)

> [!WARNING]
> **The "Vibe" is for vibe coded.** Every line was written by an AI assistant (Claude), guided by
> conversation rather than written or reviewed line by line by a human developer. It has automated
> tests and has been checked in a browser, but it has not had a professional security audit.
> Use it at your own risk, keep it on your home network, and keep backups of anything you care about.
>
> <details><summary>What can change my files?</summary>
>
> Only three things: **Delete** removes a series' folder or a single chapter or volume, and two plugins,
> both off until you switch them on: **Optimize** replaces books with smaller versions, and **Zip folders**
> makes folders of images `.cbz` files. They do it when you ask; Zip folders can also do it by itself, if
> you turn that on. Mount the manga folder read-only (`:ro`) if you never want any of them.
> </details>

<a name="install"></a>

## Chapter 1: Moving in

On Windows, Mac and a Linux desktop, MangaVibe is a **normal app**: download it, install it, done. On
a NAS or server it runs in **Docker**: you set it up once (about 10 minutes). Either way it updates
itself after that.

| Your system | How |
|---|---|
| 🪟 **[Windows](docs/install/windows.md)** | The MangaVibe app: download `MangaVibe-<version>-setup.exe` from the [latest release](https://github.com/ivokolarov0/manga-vibe/releases/latest) and run it. Or Docker Desktop. |
| 🍎 **[Mac](docs/install/mac.md)** | The MangaVibe app: download `MangaVibe-<version>-mac-arm64.dmg` (Apple Silicon) or `-mac-intel.dmg` from the [latest release](https://github.com/ivokolarov0/manga-vibe/releases/latest) and drag it to Applications ([no Apple Silicon file there?](docs/install/mac.md#1-download)). Or Docker Desktop. |
| 🐧 **[Linux](docs/install/linux.md)** | Docker and one command. Or, on a desktop, the MangaVibe app: `MangaVibe-<version>-x86_64.AppImage` (`-aarch64` for a Raspberry Pi) from the [latest release](https://github.com/ivokolarov0/manga-vibe/releases/latest), or the `.tar.gz` with its `install.sh`. |
| 🗄️ **[Synology NAS](docs/install/synology.md)** | Container Manager, step by step with clicks |
| 🐳 **[Other servers](docs/install/docker.md)** | Unraid, Portainer, Docker Compose, environment variables |

Moved in? Now grab your phone and get comfy: **[Phone and Android app](docs/phone.md)**.

> [!CAUTION]
> **Never make MangaVibe reachable from the internet.** Its login is off unless you switch on
> Accounts, and even then it isn't built to face the internet. To read away from home, use a VPN:
> see [Reading away from home](docs/away-from-home.md).

<a name="features"></a>

## Chapter 2: What it can do

Folders become series, books line up in the right order, and covers and details turn up by themselves.
Then you read, in pages or as one long webtoon strip, and your place is saved on every page.

Open a drawer to see what's inside:

<details>
<summary><b>📚 Your library, sorted out</b></summary>

- **Each folder is a series**, and the books in it are put in order even with messy file names:
  `Vol 3`, `ch03v2`, `c10-18`, `15a`, Japanese titles and duplicates. Extras
  aren't guessed from names; mark them yourself.
- **Reads** `.cbz/.zip`, `.cbr/.rar`, `.cb7/.7z`, image `.epub`, `.pdf` and folders of images, without
  unpacking them. Pages can be JPEG, PNG, WebP, GIF, AVIF, JPEG XL, BMP or TIFF. Archives inside
  archives and files with the wrong extension work too. **Light novels** (text `.epub`) are found
  too, and read with the [Light novel reader](https://github.com/ivokolarov0/manga-vibe-light-novel)
  plugin.
- **Several library folders**, each scanned every few hours and on start. New files show up by
  themselves; a removed file disappears.
- **Separate libraries**, e.g. Manga and Comics, as tabs on the home screen. A whole folder goes in
  one, and a single series can be moved to another without moving its files. Each library has its own
  reading mode, picture, colour and icon, the metadata sources it's looked up in (comics don't need the
  manga ones) with its own main source and fallbacks, the plugins that work with it, and an optional password that hides it until it's unlocked.
- **Accounts** (optional, Settings → Plugins): everyone logs in and has their own progress, favorites,
  Continue reading, saved searches and reader settings. Admins manage the app and pick which libraries
  each account sees (e.g. the kids only get Comics).
- **Covers and details** (titles in three languages, description, genres, tags, authors, status,
  score, links) from **AniList**, **MangaUpdates** and **MangaBaka**, matched automatically with a match score.
  One source is the main one; the others add their tags, links and authors, and fill in what it doesn't have.
  If it picked the wrong series, **Fix match** lets you search or paste a link, and add or remove a source.
- **Edit anything by hand**, upload your own poster, and your edits are kept when the details are
  refreshed.

</details>

<details>
<summary><b>🔍 Finding something to read</b></summary>

- **Search** titles, alternative names and authors, or type filters into the search box and combine them:
  `tag:isekai -tag:harem status:unread year:>2015`. [All of them](docs/search.md).
- **Filter** by genre and tag (include or exclude), reading status, format, favorites, first
  letter, length (e.g. under 10 volumes, at least 100 chapters), and complete or incomplete
  collections (finished series with volumes missing), or by the metadata source a series is still missing
  (e.g. everything without MangaBaka's); **sort** by title, date added, last updated,
  last read, score, year or unread count, or shuffle them.
- **Your own rows on Home**: turn any filter and sort into a row, e.g. "Unread horror" (⋯ → Add to Home).
- **Your own menu**: put its entries in your order, hide or rename them, add links (e.g. to Jellyfin) and pick the page
  MangaVibe opens on (Settings → Display → Menu).
- **Continue**: everything you're in the middle of, to pick up where you left off.
- **Reading status** worked out from your progress (reading, completed, …), or set by hand, plus
  favorites. Mark a book read or unread, or everything before it.

With a plugin, one press away in **Settings → Plugins → Get more**:

- **Saved searches**: keep filters under a name (e.g. only Isekai) and pick them again, in any library.
- **Collections and reading lists**: group series by hand ("Monogatari", "Summer picks") and see one
  like the library, or line up books from any series in the order to read them; the reader goes on to
  the list's next book. Yours, or shared with everyone.
- **Recommendations**: "If you liked this" and "Readers also like" at the end of a series page, from
  AniList and MangaBaka, with covers; the ones you already have open here.
- **Want to read**: a list of series you don't have yet.
- **New books** and the **Release calendar**: what turned up in your library, and the next chapters of
  the series you follow, estimated from how often they came out lately on MangaUpdates.
- **Reading stats**: time read, pages, chapters and volumes, a calendar of the last year, streaks,
  your most read, and a year in review.
- **Random manga**, for when you can't decide, and **Import reading** from Komga, Kavita or Mihon.

</details>

<details>
<summary><b>📱 A reader made for phones</b></summary>

- **Pages or vertical** (webtoons). Pages turn like every digital reader: the next one is on the
  right (→, a tap on the right, a swipe to the left). Set per series or per library.
- **Swipe or tap** to turn pages (or the volume buttons, in the Android app). Tap zones can be
  one-handed, and the buttons move to your reading hand; pinch and double-tap to zoom, with a lock
  to keep the page fitted.
- **Fit** to screen, width or height, or original size. Pages are resized for your screen and the
  next ones preloaded, so turning is instant.
- **Crop borders:** cuts wide white or black scan borders off the pages, so the art fills more of a
  phone's screen (only the sides in vertical mode).
- **Wide pages:** a double page scanned as one picture can be split into its two halves (the right
  one first, as manga is read; Split order switches to the left one, or to each series' page
  order) or turned to fill an upright
  phone, one page at a time.
- **Your own keyboard shortcuts** (Settings → Reader → Keyboard): pick the keys for turning pages,
  scrolling, bookmarks and the rest, also for a remote or a game pad that sends keys.
- **Progress saved on every page**, and the next book offered at the end.
- **Bookmarks** inside a book, with a note: the button by the options (or B) marks the page, the
  reading options list them, and the series page shows them all.
- **Offline reading:** save books to your phone or tablet (Save for offline on a series page) and
  read them with no connection, e.g. on a flight; what you read is sent when you're back online.
  Settings → Downloads lists them. Works in the Android app; a browser needs MangaVibe opened over
  HTTPS (a built-in plugin you can switch off).
- **On a computer:** the wheel scrolls a tall page and turns the page at its end; click the sides
  or use the arrow keys, Page Up/Down and Space; Ctrl + wheel zooms and F goes fullscreen. Move the
  mouse to bring up the controls.

</details>

<details>
<summary><b>👁️ Easy on the eyes, and for readers who can't see the page</b></summary>

- **Page look:** brightness, contrast, and inverted (white lines on black) or warm colours.
- **Read aloud:** with a plugin that has text for the page (like Manga Accessibility or Manga
  Translate), MangaVibe reads it with your device's voice. Pick the speed and voice, and let it turn
  the pages by itself to listen to a whole chapter.
- **Screen readers** (TalkBack, NVDA, VoiceOver) get the same text.

</details>

<details>
<summary><b>🧰 Looking after your collection</b></summary>

- **Needs attention** in Settings lists what to fix: series that couldn't be matched, series
  matched to the same entry, files that can't be read (with what's inside them), duplicates side
  by side, and missing chapters, for all your libraries or one at a time. A series you don't want can be deleted right there, and one that's split over
  several folders can be put in one, named "[author] title" unless you type another name, with its reading progress kept. After turning on another metadata source, one button searches again
  for every series without a match, or adds what the sources you tick have to the matched series that miss it, and another
  stops the search if something was set wrong. Names the sites don't know can be put right for the search only, with
  replacements of your own (plain text or regular expressions); no file is renamed.
- **Fix a book's place by hand** (Files tab): its volume, chapter, a chapter range, or mark it as an
  extra or hidden. Or drag the files into the order you want, and put one or all of them back later.
  Only MangaVibe's database changes, never the file.

</details>

<details>
<summary><b>🎨 Your way</b></summary>

- **Dark or light theme**, card size, endless scrolling or numbered pages, and the title language.
- **A look of your own**: pure black, warm paper or high contrast, any accent colour, square or round corners and an
  easier to read font. Each account has its own, and it can be saved as a file to share.
- **Cards with as much or as little as you like**: only the covers, or the title, the author, year or score, how much is
  unread, and more (Settings → Display).
- **Your own name, logo and browser icon** instead of MangaVibe's (Settings → Display), and with Accounts on, your own
  background and message on the login page (Settings → Accounts).
- **An Android app**: fullscreen, the screen kept on, volume buttons and the phone's voice. See
  [Phone and Android app](docs/phone.md).
- **Make books smaller** (Optimize, in Settings → Plugins): converts PNG and JPEG pages to JPEG XL (or
  AVIF, WebP), for one series, one library or all of them, and tells you when it's done. Often half the size or less. It replaces your files.
- **Remote control** (MCP, a plugin): an assistant like Claude can search, read, turn pages, change
  settings and press any button for you, and say what is on the screen. The base for voice control.
  See [manga-vibe-mcp](https://github.com/ivokolarov0/manga-vibe-mcp).
- **Your own styles** in `custom.css` in the data folder (created on first start, with examples).
- **In your language**: English, or Bulgarian, German and Japanese with the
  [Languages](https://github.com/ivokolarov0/manga-vibe-ext-languages) plugin, or a translation of your own in
  the data folder (a new language, or your own words for one it has). See [Translating MangaVibe](docs/translating.md).
- **Updates itself** (see [Updating](#updating)).

</details>

<a name="plugins"></a>

## Chapter 3: Make it yours

MangaVibe is a small core (scanning, the database, the plugin manager), and almost everything around
it is a plugin.

**Add something new.** Sync with AniList or MyAnimeList, put a translation over the speech bubbles, have
pages described aloud for blind readers, read light novels, or let an assistant turn the pages for you.
They're one button away in **Settings → Plugins → Get more**.

**Replace a part you don't like.** Each part (a page, the cards, the filters, the reader, the file name
parser…) is a *job* done by a built-in plugin. Switch on another plugin for that job and the built-in
one steps aside. If the new one fails, the built-in one takes over again.

**Write your own.** It's Python, with HTML, CSS and JavaScript for the page, and vibe coding one with an
AI assistant works well. The built-in plugins use only the public plugin API, so yours can do anything
they do. Start with the **[plugin reference](https://ivokolarov0.github.io/manga-vibe/plugins/)**
([also on GitHub](docs/PLUGIN-REFERENCE.md)): every part of a plugin, each with a minimal sample.

👉 [Plugins](docs/using-plugins.md) to install, swap and update them · [The full guide](docs/PLUGINS.md) for every detail and job contract

> [!IMPORTANT]
> **Free, all of it.** No part of MangaVibe may need a payment, and no paid plugins are allowed: no
> subscriptions, no paywalled features, no paid service that works through it. Money brings
> responsibilities: I'd have to keep the app compatible with paid plugins and stop making big changes
> so they don't break for paying customers, and I don't want that. This is a personal project, made
> for myself to see how much can be done with AI as hands-free as possible.
> [Why, in full](docs/qa.md#no-payments-no-paid-plugins).

<a name="organizing"></a>

## Chapter 4: Your shelves

One rule: each folder directly inside your library is one series. Files inside it can be named almost
any way you like:

```
/manga
├── One Piece/
│   ├── One Piece v01.cbz
│   ├── One Piece v02.cbz
│   └── One Piece ch1050-1060.cbz
├── Berserk/
│   └── Berserk Vol.01/          ← a folder of images is one book
└── Solo Leveling/
    └── Solo Leveling c001.epub
```

One-shots that aren't in a folder can be series too: switch on **Files in the main folder are series** for
the folder in **Settings → Library folders**. Each book file next to the folders is then a series of its
own, named after the file. It's off by default, and those files are ignored.

<a name="updating"></a>

## Chapter 5: New versions

MangaVibe looks for a new version once a day and tells you. Tap **Update now**, and it installs it and
restarts. If the new version fails to start three times in a row, it goes back to the previous one by
itself.

<details>
<summary><b>🔄 Going back, new images and installers, backups</b></summary>

| If… | Then |
|---|---|
| A new version is out | A message shows once a day. Tap **Update now**; you don't have to touch Docker or the installer. |
| It starts but has a problem | **Settings → Updates → Go back to an earlier version** and pick one. The version you left isn't offered again until a newer one is out. |
| The newer version changed the database | MangaVibe asks first: put back the copy of the database it made before that update (changes since then are lost), or keep the newer one. |
| A version needs a new Docker image | The message tells you so. Your library, progress and settings are kept. Steps: [Windows](docs/install/windows.md#when-a-version-needs-a-new-image) · [Mac](docs/install/mac.md#when-a-version-needs-a-new-image) · [Linux](docs/install/linux.md#when-a-version-needs-a-new-image) · [Synology](docs/install/synology.md#when-a-version-needs-a-new-image) · [Docker Compose and others](docs/install/docker.md#when-a-version-needs-a-new-image) |
| A version needs a new installer (the Windows app) | The message tells you so and links the download: run the new `setup.exe` over the old one. Your library, progress and settings are kept. [Steps](docs/install/windows.md#when-a-version-needs-a-new-installer) |
| A version needs a new download (the Mac app) | The message tells you so and links the download: drag MangaVibe from the new `.dmg` onto Applications again. Your library, progress and settings are kept. [Steps](docs/install/mac.md#when-a-version-needs-a-new-download-of-the-app) |
| A version needs a new download (the Linux app) | The message tells you so and links the download: replace the AppImage with the new one, or run the new tarball's `install.sh`. Your library, progress and settings are kept. [Steps](docs/install/linux.md#when-a-version-needs-a-new-download-of-the-app) |
| You want a backup, or to move to another server | **Settings → Backup → Export** downloads one file with the library's metadata and edits, everyone's progress, the accounts, the posters and all settings (not the manga files). **Import** on the other server puts it all back. It keeps a copy of the database it replaces in `/data/backups`. |
| You want backups without thinking of them | **Settings → Backup → Automatic backups**: every day, week or month, or on a cron schedule. They're saved in `/data/backups`, and old ones can be deleted by age or number. That's the same disk as the rest of `/data`, so copy them somewhere else now and then. |

</details>

<a name="more"></a>

## Bonus pages

The **[website](https://ivokolarov0.github.io/manga-vibe/docs/)** has the install guides, the phone
app and help on one page, and a section for developers.

| | |
|---|---|
| 🌍 **[Reading away from home](docs/away-from-home.md)** | Why not to open a port, and how to use a VPN instead |
| 🔍 **[Searching with filters](docs/search.md)** | Every filter you can type into the search box, and how to combine them |
| 🧩 **[Plugins](docs/using-plugins.md)** | The available plugins, installing, updating and removing them, and replacing a part of the app |
| 🛠️ **[Troubleshooting](docs/troubleshooting.md)** | Logs, permissions, more library folders |
| ❓ **[Q&A](docs/qa.md)** | Why it's built the way it is, and the requests that are declined |
| 👩‍💻 **[For developers](docs/developers.md)** | Running it from source, tests, releases, the code layout, and writing a plugin: the [reference](https://ivokolarov0.github.io/manga-vibe/plugins/) and [the full guide](docs/PLUGINS.md) |

## The small print

MangaVibe is a reader for manga **you own**, on your own server. It doesn't include, download or
share any manga: it only shows the files you put in your library, to you. Covers and details come
from AniList, MangaUpdates and MangaBaka, the way any tracker app shows them.

- Don't use it to share or publish manga or translated pages.
- Please support the creators: buy the manga you read.

Plugins are made by others and run their own code; [Plugins](docs/using-plugins.md) says what to
watch for. This project is provided as is, without any warranty.

**Licence:** [AGPL-3.0](LICENSE). In short: you may use, change and share MangaVibe; if you share a
changed version, or run one for other people, you must share its source code under the same licence.

<p align="center">
  <img src="docs/media/readme/ending.svg" width="100%" alt="The orange book waves goodbye under a big moon: “Enjoy your manga!” To be continued...">
</p>

<p align="center">
  <a href="https://github.com/ivokolarov0/manga-vibe/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/ivokolarov0/manga-vibe?label=latest%20chapter&color=ff7a45&labelColor=17110e"></a>
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-ff7a45?labelColor=17110e"></a>
</p>
