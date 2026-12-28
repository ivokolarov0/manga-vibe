/* The shared page loader (issue #646): how a page asks the server for what it shows. The page's store has `loading`
   (a load is on its way) and `failed` (why the last one didn't come, else ""), which this keeps; its data stays
   as it is until a new answer is here, also when the load fails.

     const loader = pageLoader();  // one per page, outside its store
     load() { return loader.load(this, (opts) => api("/api/…", opts), (answer) => { this.items = answer; }); }

   Only the newest load counts: an older one's answer or error that comes in after it is dropped. "Try again" is
   the page's own load() once more. Loaded after common.js: uses its LOAD_TIMEOUT. */
"use strict";

function pageLoader() {
  let newest = 0;  // the number of the newest load
  return {
    /* page: the store, as `this` in its methods (what is set on it is drawn). ask(opts): the request, or several in
       a Promise.all; give opts to each api() call, it has the timeout. show(answer): put it on the page. Whether
       the answer was shown */
    async load(page, ask, show) {
      const mine = ++newest;
      Object.assign(page, { loading: true, failed: "" });
      let answer, failed = "";
      try {
        answer = await ask({ timeout: LOAD_TIMEOUT });
      } catch (e) { failed = e?.message || String(e); }
      if (mine !== newest) return false;
      Object.assign(page, { loading: false, failed });
      if (failed) return false;
      show(answer);
      return true;
    },
  };
}
