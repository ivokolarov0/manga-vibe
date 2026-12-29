# Searching with filters

The search box finds titles, alternative names and authors. You can also type filters into it, as many as
you like:

```
tag:isekai -tag:harem status:unread year:>2015 dragon
```

This finds unread isekai series from after 2015 without the Harem tag, with "dragon" in the name. Everything
you type has to match.

You don't have to remember them: click into the empty search box and it lists the filters. Pick one, and it
suggests your own tags, authors or the possible values as you type. With the keyboard: the arrow keys to move,
Enter or Tab to pick, Esc to close the list.

## The filters

| Type | To find |
|---|---|
| `title:berserk` | a title (also alternative ones), without looking at authors |
| `jtitle:` | the original-language title |
| `file:"one piece v01"` | the name of a file or of the series' folder, e.g. to find a series that got the wrong match; `filename:` is the same |
| `tag:isekai` | a genre or tag |
| `genre:action` | a genre; `category:` is the same |
| `author:urasawa` | someone who made it |
| `artist:urasawa` | someone who drew it |
| `status:reading` | your reading status: `unread`, `reading`, `completed`, `onhold`, `dropped`, `plantoread` |
| `pub:finished` | publication: `releasing`, `finished`, `hiatus`, `cancelled`, `notyetreleased`, `unknown` |
| `format:manhwa` | `manga`, `manhwa`, `manhua`, `oneshot`, `novel` |
| `rating:safe` | content rating: `safe`, `suggestive`, `mature`, `unrated` |
| `fav:yes` | your favorites; `fav:no` for the others |
| `year:2015` | the year it started |
| `score:>80` | the score, out of 100 |
| `chapters:<50`, `volumes:5-10` | how many are published, as in the Filter window's Length |
| `pages:>500` | the pages of all its books in your library, added up |
| `added:7d` | added in the last 7 days |

## Combining and narrowing

| Type | Meaning |
|---|---|
| `tag:isekai tag:comedy` | both |
| `tag:isekai,comedy` | either one |
| `-tag:harem` | not this one |
| `title:"one piece"` | quotes, for a value with spaces |
| `tag:"Love"` | around a tag, genre or person, quotes also mean the whole name: this doesn't find "Boys' Love", `tag:love` does |
| `year:>2015`, `>=`, `<`, `<=` | more or less than a number |
| `year:2010-2015` | from one number to another |
| `added:<2w`, `added:>3m` | in the last 2 weeks, more than 3 months ago (`d`, `w`, `m` or `y`) |
| `added:>2026-10-01` | after a day; also `>=`, `<`, `<=`, or just the day |

Part of a name or an option is enough (`tag:isek`, `status:comp`), in upper or lower case.

## Good to know

- A title with a colon works as before: only the words above are filters, and only right before their value.
  `Re:Zero` and `Artist: A Story` are plain searches.
- A value that makes no sense (`year:soon`) finds nothing.
- The filters work together with those of the Filter window, and stay in saved searches, links and your own
  rows on Home.

## Turning it off

In **Settings → Plugins → Library search, filters and sorting**, **Search box** says how it works, for everyone:

- **Suggest filters**: as above.
- **No suggestions**: the same filters work, but there is no list under the box.
- **Plain search**: only looks for the words in titles, authors and folder names. `tag:isekai` is then text like
  any other, so saved searches and rows on Home that use typed filters find nothing until you change it back.
