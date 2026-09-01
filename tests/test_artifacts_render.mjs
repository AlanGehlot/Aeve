import { renderArtifact, statusChip } from "./static/js/artifacts.js";

const fails = [];
const check = (label, cond, detail = "") => {
  console.log(`  ${cond ? "PASS" : "FAIL"}  ${label}${detail ? " — " + detail : ""}`);
  if (!cond) fails.push(label);
};

const doc = `# Implementation plan

> [!NOTE]
> Approve, reject, or write a correction below.

## Task

Add 3 retries to the uploader, timeout 30 seconds.

## Changes

- [MODIFY] thinking/executor.py — add retry wrapper
- [NEW] thinking/retry.py — backoff helper
- [DELETE] old_retry.py — superseded

## Verification

| step | command | expect |
|---|---|---|
| 1 | pytest tests/ | 42 passed |

\`\`\`mermaid
graph TD; A-->B;
\`\`\`

See [executor.py](file:///D:/Aeve/thinking/executor.py) for context.

> [!WARNING]
> This drops the legacy table.
`;

const html = renderArtifact(doc);

console.log("\n[1] callouts");
check("NOTE renders as an alert", html.includes('art-alert note'));
check("WARNING renders as an alert", html.includes('art-alert warning'));
check("alert body is rendered, not escaped away",
  html.includes("Approve, reject"));
check("alerts are not left as blockquotes",
  !html.includes("<blockquote>Approve"));

console.log("\n[2] the sentinel bug that bit me");
check("literal numbers in prose survive", html.includes("30 seconds"),
  "a bare-digit placeholder would have eaten these");
check("the '3 retries' text is intact", html.includes("3 retries"));
check("table numbers survive", html.includes("42 passed"));
check("no stray sentinel chars leak into the DOM",
  !/[\uE000-\uF8FF]/.test(html));

console.log("\n[3] change tags");
check("MODIFY is tagged", html.includes('class="chg modify"'));
check("NEW is tagged", html.includes('class="chg new"'));
check("DELETE is tagged", html.includes('class="chg delete"'));
check("the tag chip is present", html.includes('chg-tag">MODIFY'));

console.log("\n[4] file links + diagrams + tables");
check("local file link is clickable",
  html.includes('class="file-link"') && html.includes('file:///D:/Aeve/thinking/executor.py'));
check("diagram block rendered", html.includes('art-diagram'));
check("diagram source preserved", html.includes("graph TD"));
check("table survives", html.includes("<table>") && html.includes("<th>command</th>"));

console.log("\n[5] escaping still holds");
const evil = renderArtifact('# T\n\n<img src=x onerror=alert(1)>\n\n> [!TIP]\n> <script>bad()</script>\n');
check("raw html in body is escaped", !evil.includes("<img src=x"));
check("script in an alert is escaped", !evil.includes("<script>bad()"));

console.log("\n[6] status chips");
check("pending chip", statusChip("pending").includes("Awaiting"));
check("approved chip", statusChip("approved").includes("Approved"));
check("unknown status falls back", statusChip("nonsense").includes("Awaiting"));

console.log("\n" + (fails.length ? `${fails.length} FAILED: ${fails}` : "ALL CHECKS PASSED"));
process.exit(fails.length ? 1 : 0);
