// Loaded into every node process by run_capped.py: tells it which test of a `node --test` file runs.
import {appendFileSync} from "node:fs";
import {join} from "node:path";

const folder = process.env.ADA_RUN_CAPPED_EVENTS;
const file = process.argv[1] ?? "";

// Only the process of a test file: node's test runner sets NODE_TEST_CONTEXT for it (and what it starts inherits it).
if (folder && process.env.NODE_TEST_CONTEXT && /\.test\.[cm]?[jt]sx?$/.test(file)) {
    const started = performance.now();
    const write = (event) =>
        appendFileSync(join(folder, `${process.pid}.jsonl`), JSON.stringify({pid: process.pid, ...event}) + "\n");
    write({event: "start", test: file});
    const {beforeEach} = await import("node:test");
    beforeEach((t) => write({event: "start", test: `${file} > ${t.fullName ?? t.name}`}));
    process.on("exit", () =>
        write({
            event: "end",
            test: file,
            mb: Math.round(process.resourceUsage().maxRSS / 1024),
            seconds: (performance.now() - started) / 1000,
        }),
    );
}
