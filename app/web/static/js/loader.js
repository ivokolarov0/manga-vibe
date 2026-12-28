/* The shared page loader (issue #646): how a page asks the server for what it shows. The page's store has `loading`
   (a load is on its way) and `failed` (why the last one didn't come, else ""), which this keeps; its data stays
   as it is until a new answer is here, also when the load fails. `failed` stays too while it's tried again, so a
   Try again button isn't gone (and the focus with it) before there's something in its place.

     const loader = pageLoader();  // one per page, outside its store
     load() { return loader.load(this, (opts) => api("/api/…", opts), (answer) => { this.items = answer; }); }

   Only the newest load counts: an older one's answer or error that comes in after it is dropped. "Try again" is
   the page's own load() once more. Loaded after common.js: uses its LOAD_TIMEOUT. */
"use strict";

function pageLoader() {
  let newest = 0;  // the number of the newest load
  return {
    /* page: the store, as `this` in its methods (what is set on it is drawn). ask(opts): the request, or several in
       a Promise.all; give opts to each api() call, it has the timeout. show(answer): put it on the page, or return
       false when it's out of date and the page will load again: it's still loading until then. Whether the answer
       was shown */
    async load(page, ask, show) {
      const mine = ++newest;
      page.loading = true;
      let answer;
      try {
        answer = await ask({ timeout: LOAD_TIMEOUT });
      } catch (e) {
        if (mine === newest) Object.assign(page, { loading: false, failed: e?.message || String(e) });
        return false;
      }
      if (mine !== newest || show(answer) === false) return false;
      Object.assign(page, { loading: false, failed: "" });
      return true;
    },
  };
}
