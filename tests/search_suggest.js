// What the search box suggests (#622), run by tests/test_typed_search.py: node search_suggest.js <suggest.js> <typed.json>
const assert = require("node:assert");
const fs = require("node:fs");

const fill = (s, v) => s.replace(/\{(\w+)\}/g, (m, k) => (v && k in v ? v[k] : m));
const tn = (one, many, n) => fill(n === 1 ? one : many, { n });
const S = new Function("t", "tn", `${fs.readFileSync(process.argv[2], "utf8")}; return SearchSuggest;`)(fill, tn);
const FIELDS = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));  // the built-in plugin's own

const TAGS = [
  { name: "Boys' Love", kind: "tag", count: 9 }, { name: "Love", kind: "tag", count: 1 },
  { name: "Slice of Life", kind: "tag", count: 4 }, { name: "Action", kind: "genre", count: 2 },
  { name: 'The "Best"', kind: "tag", count: 1 },
];
// "tag:mo|": | is the cursor
const typed = (s) => s.split("|").join("");
const at = (s) => S.spot(typed(s), s.indexOf("|"), FIELDS);
const offered = (s) => { const a = at(s); return a && S.choices(a, FIELDS, TAGS).map((c) => c.text); };
const picked = (s, i = 0) => {
  const a = at(s), r = S.put(typed(s), a,S.choices(a, FIELDS, TAGS)[i]);
  return `${r.text.slice(0, r.caret)}|${r.text.slice(r.caret)}`;
};

// the filters: in an empty box, after another filter and when their name is being typed
assert.equal(offered("|").length, FIELDS.length);
assert.equal(offered("-|").length, FIELDS.length);
assert.equal(offered("tag:love |").length, FIELDS.length);
assert.equal(offered('tag:"slice of life",action |').length, FIELDS.length);
assert.deepEqual(offered("ta|"), ["tag:"]);
assert.deepEqual(offered("one TA|"), ["tag:"]);
assert.deepEqual(offered("cat|"), ["genre:"]);  // category
assert.deepEqual(offered("berserk|"), []);
// not while a title is typed
for (const s of ["t|", "one |", "tag:love dragon |", "Re:|", "Re:Zero|", "be|rserk"]) assert.equal(at(s), null, s);

assert.equal(picked("|"), "tag:|");
assert.equal(picked("-ta|"), "-tag:|");
assert.equal(picked("tag:love ge| dragon"), "tag:love genre:| dragon");

// names: the ones starting with it first, then the most used; written in quotes, so exactly that one
assert.deepEqual(offered("tag:lo|"), ["Love", "Boys' Love"]);
assert.deepEqual(offered("TAG:LO|"), ["Love", "Boys' Love"]);
assert.deepEqual(offered("tag:|"), ["Boys' Love", "Slice of Life", "Action", "Love"]);
assert.deepEqual(offered("tag:action,sl|"), ["Slice of Life"]);
assert.deepEqual(offered('tag:"slice of|'), ["Slice of Life"]);
assert.deepEqual(offered("tag:“slice of|"), ["Slice of Life"]);
assert.deepEqual(offered("genre:|"), ["Action"]);
assert.deepEqual(offered("category:|"), ["Action"]);
assert.deepEqual(offered("tag:zzz|"), []);
assert.equal(picked("tag:lo|"), 'tag:"Love" |');
assert.equal(picked("year:>2015 -tag:sl| dragon"), 'year:>2015 -tag:"Slice of Life" |dragon');
assert.equal(picked("tag:action,sl|"), 'tag:action,"Slice of Life" |');
assert.equal(picked("tag:lo|,action"), 'tag:"Love"|,action');
assert.equal(picked("tag:l|ove dragon"), 'tag:"Love" |dragon');  // the cursor inside the value
assert.equal(picked('tag:"slice| of life" dragon'), 'tag:"Slice of Life" |dragon');
assert.equal(picked('tag:"slice| dragon'), 'tag:"Slice of Life" |dragon');  // no closing quote: the rest stays
// …nor is it another value's quote
assert.equal(picked('tag:"sl| author:"Mori Hana"'), 'tag:"Slice of Life" |author:"Mori Hana"');
assert.equal(picked('tag:"sl| -tag:x,"Mori Hana" y'), 'tag:"Slice of Life" |-tag:x,"Mori Hana" y');
assert.equal(picked('tag:"sl| dragon "x"'), 'tag:"Slice of Life" |dragon "x"');
assert.equal(picked('tag:"slice of life|",action'), 'tag:"Slice of Life"|,action');

// fixed values, by the value or its label
assert.deepEqual(offered("status:on|"), ["On hold"]);
assert.deepEqual(offered("status:unread,re|"), ["Reading"]);
assert.equal(picked("status:on|"), "status:onhold |");
assert.equal(picked("format:one-|"), "format:oneshot |");
assert.deepEqual(offered("fav:|"), ["Yes", "No"]);

// nothing to pick: a hint
const example = (s) => S.example(at(s).field);
assert.equal(example("year:|"), "For example year:2015   year:>2015   year:2010-2015");
assert.equal(example("jtitle:x|"), "");

assert.equal(S.spot("tag:", 4, []), null);  // another plugin's filters, with none to type
