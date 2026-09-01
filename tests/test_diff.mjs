// Line-diff rendering for tool cards. Run: node test_diff.mjs
import { lineDiff, counts, collapseContext, renderDiff, renderAdditions, splitLines }
  from "./static/js/diff.js";

const fails = [];
const check = (label, cond, detail = "") => {
  console.log(`  ${cond ? "PASS" : "FAIL"}  ${label}${detail ? " — " + detail : ""}`);
  if (!cond) fails.push(label);
};

console.log("\n[1] the actual complaint: a 468-line write is not 468 rendered lines");
const big = Array.from({ length: 468 }, (_, i) => `line ${i}`).join("\n");
const card = renderAdditions(big, { file: "main.py" });
const visible = card.split('<button class="dl-more"')[0];
const rendered = (visible.match(/class="dl add"/g) || []).length;
const total = (card.match(/class="dl add"/g) || []).length;
check("all 468 lines are counted", card.includes("+468"));
check("only a readable head is rendered up front", rendered <= 12,
  `${rendered} rows before the expander`);
check("the rest is behind an expander", card.includes("456 more lines"));
check("the filename leads the card", card.includes("main.py"));
check("even expanded, the DOM is capped", total <= 212, `${total} rows in the DOM`);
check("and it says what it left out", card.includes("not shown"));

console.log("\n[2] a small edit shows only what changed");
const before = "a\nb\nc\nd\ne\nf\ng\nh";
const after  = "a\nb\nCHANGED\nd\ne\nf\ng\nh";
const rows = lineDiff(before, after);
const c = counts(rows);
check("one line added", c.add === 1, JSON.stringify(c));
check("one line removed", c.del === 1);
check("the untouched lines are context, not churn",
  rows.filter(r => r.type === "ctx").length === 7);

const collapsed = collapseContext(rows, 2);
check("distant unchanged lines collapse to a gap",
  collapsed.some(r => r.type === "gap"), JSON.stringify(collapsed.map(r => r.type)));
check("but nearby context survives for orientation",
  collapsed.filter(r => r.type === "ctx").length >= 2);

console.log("\n[3] pure insert / pure delete");
const ins = lineDiff("a\nb", "a\nX\nY\nb");
check("an insert is all additions, no phantom deletes",
  counts(ins).add === 2 && counts(ins).del === 0, JSON.stringify(counts(ins)));
const del = lineDiff("a\nX\nY\nb", "a\nb");
check("a delete is all deletions", counts(del).del === 2 && counts(del).add === 0);
check("an unchanged file reports nothing changed",
  renderDiff("same\ntext", "same\ntext").includes("no changes"));

console.log("\n[4] the LCS guard — big blocks must not hang the tab");
const hugeA = Array.from({ length: 900 }, (_, i) => `A${i}`).join("\n");
const hugeB = Array.from({ length: 900 }, (_, i) => `B${i}`).join("\n");
const t0 = Date.now();
const huge = lineDiff(hugeA, hugeB);
const ms = Date.now() - t0;
check("a 900x900 rewrite still returns", huge.length > 0);
check("and returns fast (block-diff fallback)", ms < 250, `${ms}ms`);
check("nothing is lost in the fallback",
  counts(huge).add === 900 && counts(huge).del === 900);

const lcsA = Array.from({ length: 300 }, (_, i) => `L${i}`).join("\n");
const lcsB = lcsA.replace("L150", "L150-edited");
const t1 = Date.now();
const lcs = lineDiff(lcsA, lcsB);
check("under the guard it does a real LCS diff",
  counts(lcs).add === 1 && counts(lcs).del === 1, JSON.stringify(counts(lcs)));
check("and that is still fast", Date.now() - t1 < 250);

console.log("\n[5] escaping and edge cases");
const evil = renderDiff("old", '<img src=x onerror=alert(1)>');
check("html in a diff line is escaped", !evil.includes("<img src=x"));
check("empty input does not crash", splitLines("").length === 0);
check("a trailing newline is not a phantom line",
  splitLines("a\nb\n").length === 2);
check("CRLF is normalised", splitLines("a\r\nb").length === 2);
check("a blank line renders as a row, not a collapse",
  renderAdditions("a\n\nb").includes("&nbsp;"));

console.log("\n" + (fails.length ? `${fails.length} FAILED: ${fails}` : "ALL CHECKS PASSED"));
process.exit(fails.length ? 1 : 0);
