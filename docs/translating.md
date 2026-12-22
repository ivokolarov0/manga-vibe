# Translating MangaVibe

MangaVibe is in English. **Bulgarian, German and Japanese** come with the
[Languages](https://github.com/ivokolarov0/manga-vibe-ext-languages) plugin: install it in **Settings → Plugins →
Get more**, then pick yours in **Settings → Display → Language**.

You can also add a language of your own, or change a word you don't like in one MangaVibe has, on your own
server, without touching the app. Your files are kept across updates and go along in a backup (Settings →
Backup). The rest of this page is about that.

## 1. Get a template

In **Settings → Display → Translations** (an admin's Settings):

- **Blank template** downloads `messages.pot`: every text MangaVibe shows, in English, none translated.
  Start a new language from it.
- **Deutsch to edit** (the language the page is in) downloads that language's `.po` with every text and
  MangaVibe's translations filled in, and your own over them if you have a file already. Use it to change a
  few words, or to bring your file up to date after an update added new texts.

## 2. Translate it

Open it in [Poedit](https://poedit.net/) (or Weblate, or any text editor) and fill in the translations
(`msgstr`). A text you leave empty is shown in MangaVibe's words (English, for a new language), so a
half-done file already works.

- **Keep the words in curly brackets** as they are: `{n} series` must keep `{n}`, `Scanning {done} of {total}`
  must keep `{done}` and `{total}`. They are filled in with numbers and names. You can move them around.
- **A new language** needs its plural rule, the `Plural-Forms` line at the top. Poedit sets it when you pick
  the language (Catalog → Properties); the gettext manual lists them all. For a language MangaVibe has, its
  own rule is used, so plurals with a different number of forms than MangaVibe's are left out. The line
  must still be a valid rule (or leave it out): a file whose rule can't be read is left out entirely.

## 3. Put it in the data folder

Save it as `<language code>.po` (`fr.po`, `pt-BR.po`, `de.po`) in a `translations` folder in MangaVibe's
data folder:

| Install | Folder |
| --- | --- |
| Docker | `translations/` in the folder mounted as `/data` (e.g. `docker/mangavibe/translations`) |
| Windows app | `%LOCALAPPDATA%\MangaVibe\translations` |
| Mac app | `~/Library/Application Support/MangaVibe/translations` |
| Linux app | `~/.local/share/mangavibe/translations` |

It's picked up within a second, no restart needed: reload the page.

- **A new language** shows up in **Settings → Display → Language**, and for everyone whose browser asks for
  it.
- **A language MangaVibe has**: your translations take the place of MangaVibe's; texts you leave empty (or
  leave out) keep MangaVibe's. So a file with just the few words you want changed is enough.
- **English** can be changed too: an `en.po` whose translations are the words you'd rather see.

A file that can't be read (a typo in its quotes, say) is left out, and the log says which line: MangaVibe
keeps working in its own words.

## 4. Share it (if you like)

A translation everyone could use is welcome in the Languages plugin: send the `.po` file as a pull request to
[manga-vibe-ext-languages](https://github.com/ivokolarov0/manga-vibe-ext-languages), or attach it to an issue.
See [Languages](developers.md#languages) for how its files are made.
