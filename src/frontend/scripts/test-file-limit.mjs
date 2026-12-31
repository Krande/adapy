// Ends the process of a unit test file that is still running long after any file is done. Imported by the
// package's test script into the runner, which hands it on to each file's process.
//
// `--test-timeout` fails a test that never settles, but with Node 24 the file's process then goes on for
// as long as something in it does (a loop that polls), and the run with it. `--test-force-exit` is no way
// out: with Node 22 and 24 it loses the results of whole files, and the run still passes.
// A loop that never gives way to the event loop is not ended by this.

const LIMIT_MS = 6 * 60_000;

// The runner's own process has as many files to run as there are, and no limit.
if (process.env.NODE_TEST_CONTEXT) {
  setTimeout(() => {
    console.error(`${process.argv[1]}: still running after ${LIMIT_MS / 1000} s, ended`);
    process.exit(1);
  }, LIMIT_MS).unref();
}
