/* New reading progress on the pages behind the reader, before the server has it (issue #643): what the places
   the reader hands over when it closes (Reader.close(), placeRead() in js/reader.js) change in a series page's,
   Home's and Continue reading's data. The reload after the save replaces all of it with what the server says.

   A place: { series_id, book_id, label, page, page_count, completed, done (1: finished just now, -1: unread
   again, else 0), hidden (not one of the series' books: it counts nowhere), after (where Continue goes once the
   book is finished: { book_id, page, label, page_count }, or null; undefined when it isn't known, e.g. from a copy
   saved for offline reading), key (a number of its own, readerClosed() in js/app.js) } */
"use strict";

const ReadPlaces = (() => {
  /* where Continue goes from a place: as GET /api/series/<id>'s `continue`, or null when all is read */
  function next(p) {
    return p.completed ? p.after : { book_id: p.book_id, page: p.page, label: p.label, page_count: p.page_count };
  }

  /* the series' places that count, in the order they were read */
  const of = (places, id) => places.filter((p) => p.series_id === id && !p.hidden);

  /* a series card's counts. Its status only from Unread, which is never the person's own choice */
  function card(s, places) {
    const mine = of(places, s.id);
    if (!mine.length) return s;
    const done = mine.reduce((n, p) => n + p.done, 0), total = s.book_count;
    const unread = Math.min(total, Math.max(0, s.unread_count - done));
    return { ...s, unread_count: unread, progress: total ? Math.round((total - unread) / total * 1000) / 1000 : 0,
             reading_status: s.reading_status !== "unread" ? s.reading_status : unread ? "reading" : "completed" };
  }

  /* Continue reading's cards: each goes on where reading got to, the last read first; one with nothing left to
     read goes. A series that isn't among them yet comes with the reload */
  function cards(items, places) {
    let out = items.map((s) => card(s, places));
    const newestFirst = new Set(places.filter((p) => !p.hidden).map((p) => p.series_id).reverse());
    for (const id of [...newestFirst].reverse()) {  // each to the front, so the one read last goes last
      const s = out.find((x) => x.id === id), last = of(places, id).at(-1);
      const to = last && next(last);
      if (!s || to === undefined) continue;
      out = out.filter((x) => x !== s);
      if (to) out.unshift({ ...s, continue: to });
    }
    return out;
  }

  /* Home's rows; Continue reading's goes when it's empty, as the server leaves it out */
  function sections(rows, places) {
    if (!places.length) return rows;
    return rows.map((r) => (r.kind !== "series" ? r
      : { ...r, items: r.layout === "continue" ? cards(r.items, places) : r.items.map((s) => card(s, places)) }))
      .filter((r) => r.layout !== "continue" || r.items.length);
  }

  /* the series page's series and books, changed in place: a view may hold on to them */
  function series(s, books, places) {
    for (const p of places.filter((x) => x.series_id === s.id)) {
      const b = books.find((x) => x.id === p.book_id);
      if (b) {
        // by what the list says: an answer loaded meanwhile may count it already
        if (!p.hidden) s.unread_count = Math.max(0, s.unread_count - (p.completed - b.completed));
        Object.assign(b, { page: p.page, completed: p.completed });
      }
      let to = p.hidden ? undefined : next(p);
      if (to === undefined && b && !p.hidden) {  // not known: the next unread one in the list, as the server does
        const n = books.slice(books.indexOf(b) + 1).find((x) => !x.completed && !x.hidden && !x.error);
        to = n ? { book_id: n.id, page: n.page, label: n.label, page_count: n.page_count } : null;
      }
      if (to !== undefined) s.continue = to && { ...to, started: true };
      if (!p.hidden && !s.manual_reading_status) {
        const main = books.filter((x) => !x.hidden && !(x.override?.extra ?? x.extra));
        s.reading_status = main.length && main.every((x) => x.completed) ? "completed" : "reading";
      }
    }
  }

  /* The places for a new answer of cards (now), loaded while they're being saved: a book it counts as read (or
     unread) already isn't counted again. How many it has: what a series' unread count moved by since the
     answer before (was). A series that wasn't in that one: can't tell, so none is counted */
  function uncounted(places, was, now) {
    const count = (items, id) => items?.find((s) => s.id === id)?.unread_count;
    const have = new Map();
    for (const { series_id: id } of places) have.set(id, count(was, id) - count(now, id));
    return places.map((p) => {
      const n = have.get(p.series_id);
      if (!p.done || !Number.isNaN(n) && Math.sign(n) !== Math.sign(p.done)) return p;
      if (n) have.set(p.series_id, n - p.done);
      return { ...p, done: 0 };
    });
  }

  /* The places shown on top of the server's last answer, for Home and Continue reading. They stay until a new
     answer comes, so reading done offline isn't forgotten when the reader closes the next time. draw(answer,
     places) is what to show, flat(answer) all its series cards. Each call gives what to show now (null: there's
     no answer yet) */
  function layer(draw, flat) {
    let got = null, on = [];
    const shown = () => got && draw(got, on);
    return {
      loaded(answer, unsaved) {
        on = uncounted(unsaved, got && flat(got), flat(answer));
        got = answer;
        return shown();
      },
      add(places) { if (got) on = [...on, ...places]; return shown(); },
      drop(lost) {  // by key: the ones here may be copies
        const keys = new Set(lost.map((p) => p.key));
        on = on.filter((p) => !keys.has(p.key));
        return shown();
      },
    };
  }

  /* Where a Continue link goes (#644), by what the server says of its book (GET /api/books/<id>): the page the
     link is on may be out of date, and another device have read on since. how: the link's continue=, "book" to go
     on in that book (a volume's Continue; finished meanwhile: the one after it), else in the series. { book_id,
     page }, null when nothing is left to read, or undefined when it isn't known (a copy saved for offline reading) */
  function goesOn(book, how) {
    if (book.continue === undefined || how !== "book") return book.continue;
    return book.completed ? book.after : { book_id: book.id, page: book.page };
  }

  return { cards, sections, series, layer, goesOn };
})();
