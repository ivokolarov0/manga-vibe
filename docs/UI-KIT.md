# The UI kit

The pieces MangaVibe and its plugins share: buttons, fields, chips, tabs, menus, dialogs, toasts… Use them in
a plugin's markup and it looks and works like the rest of the app, and it follows the owner's theme and
`custom.css`. Plugin API 31 (issue #294); dialogs for the keyboard and screen readers, API 32; menus (`x-menu`), API 33; tabs and choices (`x-tabs`, `x-choice`), API 34; fields and setting rows (`x-field`), API 35; toasts with an action, tooltips (`x-tooltip`), API 36; the new look (warm darks, the accent's gradient,
Bricolage Grotesque and Plus Jakarta Sans, choices right in a setting row), API 38; our own confirm and prompt dialogs (`MangaVibe.confirm`, `MangaVibe.prompt`), API 39; the date picker
(`x-date`), API 40; a tooltip that shows on a tap too (`x-tooltip.tap`), API 96.

**See them all at `/kit`** (e.g. `http://localhost:8000/kit`): every piece in its variants, dark and light,
with your plugins' CSS and `custom.css` applied. On the [website](https://ivokolarov0.github.io/manga-vibe/docs/ui-kit/),
each piece below is also live under its heading (the same page, one piece at a time): click it, tab
through it, switch the site's theme.

Three promises:

- **Plain markup.** Each piece is HTML with a class (`<button class="btn primary">`) and, for the ones that
  do something, an Alpine directive (`x-dialog`). No shadow DOM, no build step, nothing to import.
- **You can restyle anything.** The kit's CSS is in the `kit` cascade layer; plugin CSS and `custom.css`
  come after every layer, so any rule of yours wins, without `!important`. Each piece also reads custom
  properties of its own (below), so a box of yours can change only the pieces inside it.
- **You can change what they do.** The behaviour of each interactive piece is a plain object in
  `MangaVibe.kit`: change an option on one element, change it for the whole app, or put a piece of your own
  in its place.

## Restyling

The tokens in `app/web/static/css/tokens.css` (`--accent`, `--surface`, `--radius`…) change everything at
once (see [Styling](PLUGINS.md#styling-plugins-and-your-own-customcss)). The ones the pieces use most:

| | |
|---|---|
| `--bg`, `--surface`, `--surface2`, `--surface3` | the page, cards, things on a card, things on those (warm darks; light in the light theme) |
| `--text`, `--muted`, `--faint` | text, quieter text, counts and labels over lists |
| `--border` | hairlines (a see-through warm white in the dark theme) |
| `--accent`, `--accent-2`, `--accent-gradient`, `--accent-soft`, `--accent-text` | the orange, the other end of its gradient (made from `--accent`), the gradient (primary buttons, progress, switches), a soft tint of it, text on it |
| `--radius`, `--radius-panel`, `--radius-cover`, `--radius-pill` | buttons and fields, cards, covers, pills |
| `--round` | how round all of those are, from Settings → Display → Corners: 0, 1 or 1.5 |
| `--ok`, `--warn`, `--danger`, with `--ok-text`, `--warn-text`, `--danger-text` | the colours of a state, and text on them |
| `--shadow-sm`, `--shadow`, `--shadow-lg`, `--shadow-cover` | shadows, and the one under a cover |
| `--font-ui`, `--font-display` | Plus Jakarta Sans for everything, Bricolage Grotesque for titles (`h1`, `h2`, a dialog's title); both are served by MangaVibe (`static/fonts/`), so they work offline |

To change one piece, set its custom properties, on `:root` for the whole app or on a box for the pieces
inside it:

```css
/* every button in my plugin's panel: green and round */
.my-panel {
  --btn-bg: color-mix(in srgb, var(--ok) 18%, var(--surface2));
  --btn-border: var(--ok);
  --btn-radius: 999px;
}

/* wider dialogs everywhere */
:root { --dialog-width: 900px; }
```

A custom property that isn't set falls back to the token, so the piece keeps following the theme. Any other
change is a normal CSS rule: `.my-panel .btn { font-weight: 700 }` wins over the kit's own.

## Changing the behaviour: `MangaVibe.kit`

An interactive piece (`dialog`, `menu`, `tabs`, `choice`, `field`, `tooltip`, `date`) is an object
`{ options, setup(ctx) }`. Its directive (`x-dialog`, `x-menu`, `x-tabs`, `x-choice`, `x-field`, `x-date`,
`x-tooltip`) asks `MangaVibe.kit` for it each time an element starts, so the changes below reach every use.
(`toast` and `ask` are pieces without a directive: `MangaVibe.toast` calls the toast's `show()`, `MangaVibe.confirm` and `MangaVibe.prompt` the ask's `confirm()` and `prompt()`.)

| | |
|---|---|
| `data-kit-options="{ backdrop: false }"` | on one element: its options (an Alpine expression, so it can use the component's data) |
| `MangaVibe.kit.extend(pluginId, name, fn)` | for the whole app: `fn(piece)` gets the piece so far and returns the new one |
| `MangaVibe.kit.define(pluginId, name, piece)` | for the whole app: a piece of your own in its place |
| `MangaVibe.kit.get(name)` | the piece as it is now (with every switched-on plugin's changes) |
| `MangaVibe.kit.names()` | the names of the pieces |

`extend` and `define` count only while your plugin is switched on, and reach the elements that start after
the call: call them in your script's first lines (before Alpine starts, when the page loads), not in a
`start` handler. Several plugins' changes apply in the order their scripts ran.

```js
// every dialog: a click on the backdrop no longer closes it (Escape still does)
MangaVibe.kit.extend("my-plugin", "dialog", (base) => ({ ...base, options: { ...base.options, backdrop: false } }));

// and say something when one closes
MangaVibe.kit.extend("my-plugin", "dialog", (base) => ({
  ...base,
  setup(ctx) {
    const undo = base.setup(ctx);
    ctx.el.addEventListener("kit-close", (e) => console.log("closed by", e.detail.reason));
    return undo;
  },
}));
```

`setup(ctx)` runs when an element with the directive starts and may return a function that undoes what it
did (it runs when the element goes). `ctx` has:

| | |
|---|---|
| `el` | the element |
| `options` | the piece's `options`, then the element's `data-kit-options` |
| `run()` | runs the directive's expression (`x-dialog="open = false"`) |
| `expression`, `get()`, `set(value)` | the directive's expression as text, and as a value to read and set (`x-menu="open"`) |
| `effect(fn)` | runs `fn` again whenever what it read changes (Alpine's `effect`, gone with the element) |
| `emit(event, detail)` | sends `kit-<event>` from the element (it bubbles); `false` when a listener called `preventDefault()` |
| `modifiers`, `value`, `name` | the directive's modifiers (`x-dialog.foo`), value (`x-dialog:foo`) and the piece's name |

**Events.** The pieces send `kit-…` events that bubble, so you can react without changing anything:
`@kit-close="…"` in markup, or `addEventListener("kit-close", …)`. A listener that calls `preventDefault()`
stops what the piece was about to do (a dialog stays open).

## The pieces

### Buttons

```html
<button class="btn">Button</button>
<button class="btn primary">Save</button>
<button class="btn small danger">Delete</button>
<button class="iconbtn" aria-label="Filter"><svg class="ic" aria-hidden="true"><use href="#i-filter"/></svg></button>
<div class="btn-row">…</div>
```

- `.btn`: `.small`, `.primary` (the accent's gradient, `--accent-gradient`, with a soft light under it),
  `.danger` (red words; with `.primary` filled red, for the button that deletes in a confirm), `.on` (switched on), `.busy` (a spinner before the label; disable the button too), `.disabled`
  or `disabled`.
- `.iconbtn`: a square button with an icon, the height of a `.btn`; a `<span class="count">` on it is a
  number in its corner. `.icon-btn`: a small round one. `.link-btn`: looks like a link.
- `.btn-row`: a row of buttons that wraps.
- Give a button that only has an icon an `aria-label` (and a `title`).
- Custom properties: `--btn-bg`, `--btn-border`, `--btn-radius`, `--btn-height` (all buttons), `--btn-primary-bg`
  (a colour or a gradient), `--btn-primary-text`, `--btn-primary-glow` (the light under it: set it with a
  `--btn-primary-bg` of another colour), `--btn-danger`.

### Fields

```html
<div class="field" x-field>
  <label>Year</label> <small class="hint">four digits</small>
  <input x-model="year">
  <p class="error" x-show="bad" x-text="t('A year has four digits')"></p>
</div>

<input type="text" placeholder="Name" aria-label="Name">
<label class="row"><input type="checkbox" class="switch" role="switch"> Show spoilers</label>
```

- Text fields, `select` and `textarea` are styled as they are, no class needed. A checkbox is a rounded box;
  with `.switch` (or right in a `.setting-row`) it's a switch.
- **`.field` with `x-field`**: a field with its name. A `<label>` (the name), an optional `.hint`, the
  control, an optional `.error`. The name and the hint sit on one line, the control under them, so
  fields side by side line up (the Edit dialog's form). `x-field`:
  - ties the name to the control (`for`/`id`), so a click on it focuses the control and a screen reader
    reads it as the control's name;
  - describes the control with the hint and, while it shows, the error (`aria-describedby`), so the hint
    isn't read as part of the name;
  - gives the error `role="alert"`, so it's read out when it appears, and the control
    `aria-invalid="true"` (a red border) while it shows;
  - makes a switch checkbox `role="switch"`;
  - looks again when something inside changes (an error appears, an `x-if` adds the control);
  - leaves alone the fields inside a `[data-own-fields]` part of it (Plugin API 50), e.g. a panel a
    setting row opens, whose controls have labels of their own.
- A field without a `.field` still needs a name: a `<label>` around it or `aria-label`. A form-wide error
  (not one field's): `<p class="err" role="alert">`.
- A plugin can change one part only: the methods are `control(el)`, `name(el)`, `hint(el)`, `error(el)`
  and `wire(el)`.
- Custom properties: `--field-bg`, `--field-border`, `--field-radius`, `--field-height`, `--field-focus`,
  `--check-on`, `--switch-off`, `--switch-on`.

### Date

```html
<div class="field" x-field><label>Started</label>
  <input x-date="started" :placeholder="t('Pick a day')"></div>

<!-- a from/to pair -->
<div class="date-range">
  <input x-date="from" :aria-label="t('Added, from')"> <span class="date-to" aria-hidden="true">–</span>
  <input x-date="to" :aria-label="t('Added, to')">
</div>
```

- **`x-date="day"` on an `<input>`** (Plugin API 40): a field for one day, with a calendar of our own under
  it. Not the browser's `<input type="date">`, which looks different in every browser and doesn't follow
  the theme. The expression holds the day as `"2026-11-27"`, or `""` for none; the field shows it in the
  page's language (“27 Nov 2026”, “Nov 27, 2026”, “2026年11月27日”).
- **Typing works too**: on Enter or leaving the field, what's typed is read in the language's order
  (`27.11.2026`, `11/27/2026`, `2026/11/27`), as `2026-11-27`, or with a month's name (`27 Nov`,
  `November 27, 2026`); no year is this year. Something that isn't a day marks the field
  `aria-invalid` (a red border) and changes nothing. While you type, the open calendar follows.
- **A from/to pair**: two `x-date` fields in a `.date-range`. The calendar shows the days between them, a
  pick that would put them the wrong way round swaps them, and it has quick picks: Last 7 days, Last 30
  days, This year (each sets *from* and leaves *to* empty, “since”).
- **The calendar**: a click on the field, or Down, opens it; the month and year to move through (‹ ›
  and two selects), a grid of days (the week starts on Monday or Sunday as the language does it; today
  ringed, the picked day filled), Today and Clear. Keys in the grid: the arrows move by day and week,
  Page Up / Page Down by month (with Shift by a year), Home / End to the week's first and last day, Enter
  or Space picks, Escape closes (a dialog around it stays open), Tab goes round inside it. A click
  outside closes it.
- **For screen readers**: the field is a `combobox` with `aria-haspopup="dialog"` and `aria-expanded`;
  the calendar a `dialog` named after the field's `aria-label`; the days a `grid` with week-day column
  headers, each day named in full (“Friday, 27 November 2026”), today `aria-current="date"`, the picked
  one `aria-selected`. The month is read out when it changes.
- **On a phone** (narrower than 700 px) it opens as a bottom sheet with days big enough to tap, and a tap
  doesn't bring up the phone's keyboard.
- It goes in the dialog the field is in (so that dialog's focus and Escape work around it).
- Options (`data-kit-options`): `min`, `max` (days outside can't be picked), `quick` (the pair's quick
  picks; `true`), `sheetBelow` (700).
- Events: `kit-change` with `detail.value` after a pick, `kit-open`, `kit-closed`.
- The piece is `date` in `MangaVibe.kit`; its methods are `locale()`, `firstDay()`, `today()`,
  `format(day, options)` (`Intl.DateTimeFormat` options), `short(day)` (no year when it's this year: a
  filter's pill), `parse(text)` (a day, `""` or `null`), `move(day, key, { shift, first })` and `quick()`,
  so a plugin can change one alone, or use them: `MangaVibe.kit.get("date").short("2026-10-01")`.
- Custom properties: `--date-bg`, `--date-radius`, `--date-day` (a day's size), `--date-picked`,
  `--date-between`.

### Setting rows

```html
<section class="settings-card">
  <label x-field class="setting-row">
    <span class="label"><span>Find metadata automatically</span><small>For new series after each scan</small></span>
    <input type="checkbox">
  </label>
  <div x-field class="setting-row">
    <div class="label"><span>Scan for new files</span><small>Runs by itself every 6 hours.</small></div>
    <div class="row-buttons"><button class="btn small">Rescan all</button></div>
  </div>
</section>
```

- A setting per row: a `.label` with its name (**in an element of its own**, a `<span>`) and an optional
  `<small>` hint, then its control: a checkbox (drawn as a switch), a select, a `.segmented` with
  `x-choice` (two or three short choices right in the row, beside the name when there's room and under it
  on a phone), a field, or buttons in a `.row-buttons`. `.sub`: a follow-up to the row above, indented.
- On a narrow screen (under 600 px) a select or a typed-in field goes under the name and its hint, both as
  wide as the row; so does a field with its buttons in a `.btn-row` (the buttons go
  under the field when there's no room beside it). Switches and buttons stay beside the name.
- A row with a `.segmented` is a `<div>`, not a `<label>`: a click on a label presses the first button in it.
  On/off is a switch, two or three choices a `.segmented`, a longer list a select.
- Settings' own rows come from `SETTING_ROWS` (settings-parts.js) through the `setting_rows` macro: `check: true` for a
  switch, `inline: true` for a `.segmented`, else a select. `group: "Title"` starts a titled card, drawn by
  the `setting_groups` macro in a `<section class="settings-groups">` (a page of cards, not one card).
- `x-field` as for Fields: the control is named by the name alone and described by the hint, and the
  checkbox is a switch for screen readers.
- `.settings-card`: the card they sit in. Settings' pages (`section` in the settings content, a plugin's
  page included) are cards by themselves.
- The dividers go **between** rows: a line on top of each row that has a shown row before it. Never a
  `border-bottom` taken off the last row with `:last-child` (it came back whenever something followed the
  last row, #126, #245); `tests/test_web_parts.py` checks.
- Plugins' settings (`settings` on a plugin) are drawn as setting rows on the plugin's page.
- A folder card's options (`.lib-option` with a `.lib-option-text`, the `folder-row` slot) are rows of the
  same shape: give them `x-field` too.
- Custom properties: `--card-bg`, `--card-border`, `--card-radius`, `--card-padding`, `--row-height`,
  `--row-divider`.

### Cover rows

```html
<ul class="cover-list">
  <li class="cover-row">
    <a class="cover-link" href="#/series/1">
      <img src="…" alt="" loading="lazy">
      <span><b>One Piece</b><small>2 new books</small></span>
    </a>
    <a class="btn small" href="#/read/9">Read</a>
  </li>
</ul>
```

- A list of series or books with something to say about each (New books, Releases): a small cover, the title
  and a quieter line, and a button or a tag at the end. Plugin API 93.
- The title goes in a `<b>` (underlined under the mouse). `.cover-link` also works alone, in a row of your own
  (Collections' reading lists).
- Custom properties: `--cover-row-bg`, `--cover-row-padding`.

### Chips

```html
<div class="chips"><span class="chip">Isekai</span><span class="chip tag" @click="…">Action</span></div>
```

- `.chip`: `.tag` (one to click), `.warn`, `.required`, `.spoiler`. `.chips`: a row of them that wraps.
- Custom property: `--chip-bg`.

### Tabs

```html
<div class="tabs" x-tabs aria-label="Series">
  <button data-tab="books" :class="{ active: tab === 'books' }" @click="tab = 'books'">Books <span class="count">12</span></button>
  <button data-tab="files" :class="{ active: tab === 'files' }" @click="tab = 'files'">Files</button>
</div>
<div data-tab-panel="books" x-show="tab === 'books'">…</div>
<div data-tab-panel="files" x-show="tab === 'files'">…</div>
```

- The active tab has `.active`, and your `@click` picks one, as always. `x-tabs` adds the rest:
  `role="tablist"` and `role="tab"` with `aria-selected`; one stop for Tab (the active tab); Left and
  Right move between the tabs (round), Home and End to the ends, and pick the one they land on by clicking
  it, so your `@click` runs.
- `data-tab` on a tab and `data-tab-panel` with the same value on what it shows (inside the tabs'
  parent) tie them together for screen readers: `aria-controls`, `role="tabpanel"`, `aria-labelledby`.
- Option `manual` (`data-kit-options="{ manual: true }"`): the arrows only move, Enter or Space picks.
  For tabs whose picking does more than show something (Fix match's sources search, a locked library
  asks for its password).
- A button in the row that isn't a tab (the libraries' +) gets `data-kit-skip`.
- `.tabs.small`: tighter; `.tabs.scroll`: scrolls sideways when it doesn't fit.
- A plugin can change one part only: the methods are `items(el)`, `isPicked(item)` and `link(el, tab)`.
- Custom properties: `--tabs-accent`, `--tabs-border`.

### Segmented

```html
<div class="segmented" x-choice aria-label="Order">
  <button :class="{ on: asc }" @click="asc = true">Ascending</button>
  <button :class="{ on: !asc }" @click="asc = false">Descending</button>
</div>
```

- Two or three choices side by side; the chosen one has `.on` (a raised tile), and your `@click` picks.
  `.segmented.accent`: the chosen one in the accent's gradient. In a setting row: see Setting rows.
- `x-choice` makes it a radio group for screen readers (`role="radiogroup"`, `role="radio"` with
  `aria-checked`; give the group an `aria-label`), with one stop for Tab and the arrow keys (all four, round,
  plus Home and End) moving and picking. Option `manual`, `data-kit-skip`, the methods: as for tabs.
- Custom properties: `--choice-on`, `--choice-on-text`, `--segmented-bg`, `--segmented-min` (a button's
  least width).

### Options

```html
<div class="options" x-choice aria-label="Reading direction">
  <button :class="{ on: dir === 'rtl' }" @click="dir = 'rtl'">
    <span class="radio" aria-hidden="true"></span><span class="text">Right to left<small>Manga</small></span></button>
  …
</div>
```

- One choice per row, like radio buttons (the sort sheet, reading direction); the chosen one has `.on`.
- `x-choice` as for Segmented. When picking one also closes something (the sort sheet, the reading mode
  dialog), use `data-kit-options="{ manual: true }"`, so the arrows don't pick on the way.
- A list of buttons that each *do* something (Move to library) is `.options` without `x-choice`.
- Custom property: `--choice-on`.

### Panel

```html
<section class="panel"><h2>Notes</h2>…</section>
```

- A titled card: its `h2` is a small uppercase title, `h3` a subtitle.
- Custom properties: `--panel-bg`, `--panel-border`, `--panel-radius`, `--panel-padding`, `--panel-shadow`.

### Menu

```html
<div class="menu" x-menu="open">
  <button class="icon-btn" aria-label="More">…</button>
  <div class="menu-pop" x-show="open" x-transition.opacity x-cloak>
    <button @click="rescan()"><svg class="ic" aria-hidden="true"><use href="#i-refresh"/></svg>Rescan</button>
    <button class="danger" @click="openDelete()">…Delete</button>
  </div>
</div>
```

- A button that opens a list of actions, from its top right corner. A menu item can have a `<small>` second
  line and `.danger`.
- `x-menu` opens and closes it: **don't put an `@click` on its button**, nor `@click.outside` or
  `@keydown.escape` on the menu. `x-menu="open"` keeps open or closed in your own data (markup can still
  say `open = false`); a plain `x-menu` keeps it itself, through the pop-up's `hidden`, so the pop-up
  needs no `x-show`.
- For screen readers: the button gets `aria-haspopup="menu"`, `aria-expanded` and `aria-controls`; the
  pop-up `role="menu"`, named after the button; its buttons and links `role="menuitem"`. Give a button
  that only has an icon an `aria-label`.
- Keys: Enter, Space or Down on the button opens the menu on its first item, Up on its last; Up, Down,
  Home and End move (round); a letter goes to the next item that starts with it; Escape closes it and puts
  the focus back on the button (a dialog around the menu stays open, and so does the library's
  selection); Tab closes it. A click on an item or outside closes it; with the mouse the focus stays where
  it was.
- It stays on the screen: from the button's left edge when its right one is too close to the screen's
  left side, above the button when there's no room below.
- Options: `keepOpen` (a click on an item leaves it open, e.g. for switches), `popover` (not a list of
  actions but anything, e.g. a small form: no menu roles or arrow keys, Tab moves through it, and leaving
  it closes it; `aria-haspopup="dialog"`). Since Plugin API 87 its pop-up gets `data-kit-popover`, so its buttons
  and links keep their own look, not a menu item's (e.g. the notifications panel's `.btn`s); before, they looked
  like menu items. A popover of yours with plain `<button>`s: give them a class of the kit's (`.btn`, `.link-btn`)
  or style them yourself.
- Events: `kit-open`; `kit-select` with `detail.item` before a picked item closes it (`preventDefault()`
  keeps it open); `kit-closed`.
- A plugin can change one part only: the methods are `button(el)`, `pop(el)`, `items(pop)` and
  `place(pop, el)`.
- Items in a plugin slot (`series-menu`, `select-menu`) are menu items too, nothing to change.
- Custom properties: `--menu-bg`, `--menu-width`, `--menu-radius`.

### Dialog

```html
<div class="modal" x-show="$store.notes.open" x-cloak x-dialog="$store.notes.open = false">
  <div>
    <div class="sheet-head"><b>Notes</b><div class="btn-row"><button class="btn small primary">Save</button></div></div>
    …
  </div>
</div>
```

- `.modal` or `.sheet` is the backdrop, its `div` the box: a sheet from the bottom on phones, a centred
  dialog on wider screens. `.sheet-head`: a title and buttons that stay at the top while it scrolls.
- `x-dialog="<how to close it>"`: a click on the backdrop, Escape and the Android app's back button run it.
  When several dialogs show (one opened from another), only the top one closes.
- Show and hide it as you like (`x-show`, `x-if`): the kit sees it. While it shows:
  - the box is a dialog for screen readers (`role="dialog"`, `aria-modal="true"`), named after its title:
    an element with `data-kit-label`, else the `.sheet-head`'s `<b>`, else its first heading. A title that
    comes a moment later (an `x-if` waiting for data) still names it. Set `aria-label` on the box yourself
    if it has no title;
  - the focus moves into it: to an element with `autofocus`, else to the box itself, so a phone doesn't
    open its keyboard (option `focus: "field"`: the first field). If your script already put the focus
    in it (a password field), it stays there;
  - Tab and Shift+Tab go round inside it; the rest of the page is `inert` (no clicks, no Tab, not read
    out; the toast still is) and doesn't scroll.
- When it hides, the focus goes back to what opened it (or, if that was an item of a menu that closed,
  to the menu's button).
- Options: `backdrop` (a click on it closes; `true`), `escape` (`true`), `modal` (`false`: the page
  behind stays usable and the focus isn't kept in; `true`), `focus` (`"box"` or `"field"`), `restoreFocus`
  (`true`).
- Events: `kit-open` once it shows; `kit-close` with `detail.reason` `"backdrop"` or `"escape"`, before
  it closes, where `preventDefault()` keeps it open (e.g. to ask about unsaved changes); `kit-closed` once
  it's hidden.
- A plugin can change one part only, e.g. what the dialog is named after: its methods are `box(el)`,
  `label(box)` (returns `true` once named), `focusIn(box, options)` and `opener(element)`.

  ```js
  MangaVibe.kit.extend("my-plugin", "dialog", (base) => ({
    ...base,
    label: (box) => base.label(box) || (box.setAttribute("aria-label", "Dialog"), true),
  }));
  ```
- Custom properties: `--dialog-width`, `--dialog-bg`, `--dialog-radius`, `--dialog-backdrop`.

### Confirm and prompt

```js
if (!await MangaVibe.confirm({ title: t("Delete the library “{name}”?", { name }), danger: true,
                               text: t("No series or files are deleted."), confirm: t("Delete library") })) return;

const name = await MangaVibe.prompt({ title: t("New library"), label: t("Name"), placeholder: t("e.g. Comics"),
                                      confirm: t("Add library") });  // null: cancelled

const db = await MangaVibe.ask({ title: t("Which database?"), text,
  buttons: [{ label: t("Keep the newer one"), value: "keep" }, { label: t("Put back the copy"), value: "restore" }] });
```

- The app's own dialog in place of the browser's `confirm()` and `prompt()` (Plugin API 39), which look
  out of place, can't be styled and look broken on phones. **Don't use the browser's**: a test fails on a
  `confirm(`, `prompt(` or `alert(` in the app's and the built-in plugins' scripts.
- Each returns a Promise: `await` it, so the function that asks is `async`.
  - `confirm(o)` → `true` or `false`.
  - `prompt(o)` → what was typed, or `null` when cancelled.
  - `ask(o)` → the `value` of the button picked (its `label` without one), or `null` when cancelled.
    Your `buttons` come after Cancel; the last is the main one (Enter).
- What `o` can have:

  | | |
  |---|---|
  | `title` | the question, big (names the dialog for screen readers) |
  | `text` | more about it, under the title (a blank line starts a new paragraph) |
  | `list`, `note` | points in a list under the text (a plugin's permissions), and a paragraph after them |
  | `confirm`, `cancel` | the buttons' words: say what it does ("Delete library", "Install"), not "OK" |
  | `danger` | the main button is red (`.btn.primary.danger`) and Cancel has the focus first: for what deletes or replaces something |
  | `label`, `value`, `placeholder`, `type` | a prompt's field: its name, what's in it already (picked, so typing replaces it), a hint inside it, `"password"` |
  | `required` | a prompt's button waits until something is typed (`true`); `false` lets it be empty |
  | `check(value)` | a prompt: returns a message when what's typed won't do (`"At least 4 characters"`), shown under the field (`role="alert"`, `aria-invalid`) instead of closing; it's checked again as you type |
  | `backdrop` | a click on the backdrop cancels (`true`) |

  `confirm("Sure?")` and `prompt("Name")` with a plain text work too.
- A native `<dialog>` opened with `showModal()`: the rest of the page can't be reached (not even the Tab
  key), Escape, a click on the backdrop and the Android app's back button cancel, and the focus goes back to
  what opened it. It's a sheet from the bottom on phones (buttons as wide as the sheet) and a small box in
  the middle on wider screens. A confirm is an `alertdialog`, described by its text. Opened from an
  `x-dialog`, it's on top of it and only it closes. Asked twice at once, the second waits for the first.
- A plugin button with a `confirm` text (`Action("reset", "Reset", confirm="Forget everything?")`) asks in
  it: the button's label is the title and the word on the button.
- The piece is `ask` in `MangaVibe.kit`: `confirm()`, `prompt()` and `ask()`, and `build(o)` (makes the
  `<dialog>`; returns `{ dialog, form, field, input, error, buttons }`), `focusIn(parts, o)` and `open(o)`, so
  a plugin can change one part only.
- Custom properties: `--ask-width`, and the dialog's `--dialog-bg`, `--dialog-radius`, `--dialog-backdrop`.

### Toast

```js
MangaVibe.toast(t("Saved"));
MangaVibe.toast(e.message, 6000, "error");
MangaVibe.toast(t("Marked 3 series as read"), 3000, "", { label: t("Undo"), run: () => undo() });
```

- `MangaVibe.toast(text, ms, kind, action)`: a short message at the bottom; `kind = "error"` for a red one.
- **Read out**: the text also goes to a hidden live region, `role="status"` (read when the screen reader is
  free) or, for an error, `role="alert"` (read at once). The same message twice is read twice.
- **An action** (`{ label, run }`, Plugin API 36) adds a button, e.g. Undo. The toast then stays at least 6
  seconds, and it waits while the mouse or the focus is on it.
- The piece is `toast` in `MangaVibe.kit`: `show()`, `say()`, `hide()`, `pause()` and `resume()`, and
  `options.ms` (3000) and `options.actionMs` (6000), so a plugin can change how long toasts stay.
- Custom properties: `--toast-bg`, `--toast-text` (the tooltip uses them too).

### Progress

```html
<b id="matching">Matching metadata: 4 of 10 series</b>
<div class="progress" role="progressbar" aria-labelledby="matching" aria-valuenow="4" aria-valuemin="0"
     aria-valuemax="10" aria-valuetext="40%"><i style="width: 40%"></i></div>
```

- A bar: its `<i>` is the filled part. Give it a name (`aria-labelledby` or `aria-label`) and its value
  (`aria-valuenow`, and `aria-valuetext` to say it the way it shows).
- A `role="progressbar"` without `aria-valuenow` is busy with no known end: a piece of the bar slides
  across (slowly with "reduce motion").
- A bar that only repeats what the text next to it says (a card's reading progress) is `aria-hidden`, with
  no `role`: it stays still and just shows its `<i>`'s width.
- Custom properties: `--progress-color`, `--progress-track`.

### Badges

```html
<span class="count">12</span>
<span class="badge done" role="img" aria-label="Completed" title="Completed"><svg class="ic" aria-hidden="true">…</svg></span>
<span class="dot" role="img" aria-label="needs attention"></span>
```

- `.count`: a number in a tab or on an icon button; a series card's `.badge`s sit in the poster's corner.
- A badge that's only an icon, a number or a dot needs words for screen readers: `role="img"` with an
  `aria-label` (an `aria-label` on a plain `<span>` isn't read). A number that's already in the button's
  name (the filter count) is `aria-hidden`.

### Empty

```html
<div class="empty">
  <svg class="ic" aria-hidden="true"><use href="#i-books"/></svg>
  <span>Nothing in progress. Start a series and it shows up here.</span>
  <a class="btn small primary" href="#/library">Open the Library</a>
</div>
```

- Nothing to show: a quiet icon, a sentence that says why, and what to do about it (a button), the same on
  every page (Home, the library, Continue reading, Needs attention, the saved searches).
- Custom properties: `--empty-gap`, `--empty-padding` (tighter in a sheet).

### Loading

```html
<div class="loading-line">Loading…</div>

<div class="grid">
  <template x-for="i in (items === null ? 12 : 0)" :key="i">
    <div class="skeleton-card" aria-hidden="true"><div class="poster-shape"></div><div class="line"></div><div class="line"></div></div>
  </template>
</div>
<p class="sr-only" role="status" x-show="items === null">Loading…</p>
```

- `.loading-line`: “Loading…” with a spinner before it (more cards at the end of a list), with `role="status"`.
  Every list, page or dialog that waits for the server shows one (or skeletons) until its first answer
  comes, never a blank space or an empty-state text that isn't true yet (#531). Data already on screen
  stays while it loads again. `.loading-line.small`: inline, in a settings row or a dialog's line.
- `.load-failed`: in the loading line's place when the first load failed: the error and a **Try again**
  button (`<p class="load-failed" role="alert"><span x-text="failed"></span> <button class="btn small">…`).
  Never a spinner that never ends, nor the empty state ("Nothing here yet") after an error.
- A button whose action runs (a request the person waits for): `.busy` and `disabled` (see Buttons).
- `.skeleton-card`: a grey card (a poster and two lines) where cards are on their way, in the grid they'll
  fill; `.skeleton` for any other shape. The library, Continue reading and Home show them on their first
  load. They're `aria-hidden`: say “Loading…” in a `.sr-only` `role="status"` instead.
- `.sr-only`: there for screen readers, not on the screen.
- Custom property: `--skeleton`.

### Tooltip

```html
<button class="iconbtn" x-tooltip="t('Add to favorites')"><svg class="ic" aria-hidden="true">…</svg></button>
<button class="icon-btn" aria-label="More" title="More" x-tooltip>…</button>
```

- `x-tooltip="text"`: a small bubble above the button while the mouse is on it or it has the keyboard's
  focus (not after a tap), placed below it when there's no room above. Escape hides it.
- It's the button's name when it has none (an icon-only button: `aria-label`), so you write the words once.
- Plain `x-tooltip` takes the button's `title` (and removes it, so the browser's own tooltip doesn't show
  too).
- `x-tooltip.tap` (Plugin API 96): for an icon that does nothing but say something, e.g. the person icon beside
  each account's own settings. A tap, a click or Enter shows the text at once, and it stays (also when
  the mouse leaves) until a tap elsewhere, Escape, the focus moving on or another page. Phones have no hover, so without `.tap` they never show the text.
- The piece is `tooltip` in `MangaVibe.kit`: `bubble()`, `place()`, and `options.delay` (400 ms).

## Working on the kit

- The CSS is in `app/web/static/css/kit/`, one file per piece, imported by `main.css` in the `kit` layer
  (after `base`, before `layout` and the pages). The behaviour is in `app/web/static/js/kit.js`.
- A new piece gets: its CSS file (custom properties that fall back to the tokens), a `### Name` section
  here, and a `data-piece="name"` section on the kit page (`app/web/kit/kit.html`).
  `tests/test_ui_kit.py` checks the last two match.
- Settings cards keep no divider under their last row: dividers go *between* rows (see `CLAUDE.md`).
- The built-in plugins use the kit as any plugin would: their CSS changes a kit piece only through its
  custom properties (a rule on `.btn`, `.chip`, `.modal`… may set `--btn-bg` but not `background`), and
  their icons come from the sprite. `tests/test_ui_kit.py` checks both. The reader's own controls (the bar,
  the options drawer and its panels over the page) are a design of their own, not copies of kit pieces.
