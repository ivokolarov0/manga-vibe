/* The one signal for "this changed" (issue #646): whoever changes something says what, and each page says what it
   shows depends on. Nobody has to know which pages there are.

     dataChanged("series")                      // after a match, an edit, a delete, books marked read...
     onDataChanged(["series", "progress"], fn)  // fn() after either changed

   The kinds:
     series    the series or their books: added, deleted, matched, edited, marked read
     progress  reading went on: the reader closed and its saves are answered, or the page was away for a while
     lists     the same lists show other series now, or other plugins' parts (e.g. a library was unlocked)
     settings  the app's settings (loadSettings() says it by itself), or a library's

   They're counters in $store.app.changes, so a load's key can have them in it. Several changes in one go call
   fn once. Loaded before app.js, which makes the store. Plugins: MangaVibe.changed(kind). */
"use strict";

const DATA_KINDS = ["series", "progress", "lists", "settings"];

function dataChanged(kind) {
  if (!DATA_KINDS.includes(kind)) throw new Error(`Unknown change "${kind}": one of ${DATA_KINDS.join(", ")}`);
  Alpine.store("app").changes[kind]++;
}

function onDataChanged(kinds, fn) {
  watchValue(() => kinds.map((k) => Alpine.store("app").changes[k]).join(), () => fn());
}

/* Watch a reactive value outside a component: fn(new, old) after it changes (not at first). */
function watchValue(get, fn) {
  let first = true, old;
  Alpine.effect(() => {
    const v = get();
    if (first) { first = false; old = v; return; }
    if (v === old) return;
    const was = old;
    old = v;
    queueMicrotask(() => fn(v, was));  // outside the effect: what fn reads isn't tracked
  });
}
