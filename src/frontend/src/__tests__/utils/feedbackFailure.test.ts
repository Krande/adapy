// The one place with the words for a failed Feedback request, and which server answers mean "off".

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { failureSentence, requestFailure } = await import("@/utils/feedback/sendFailure");
const { feedbackApi } = await import("@/services/api/feedback");
const { useFeedbackConfig } = await import("@/utils/feedback/draftStore");

const answer = (status: number, body: string, type = "application/json") => {
  globalThis.fetch = (async () => new Response(body, { status, headers: { "Content-Type": type } })) as typeof fetch;
};
const said = async (status: number, body: string, perHour?: number) => {
  answer(status, body);
  const err = await feedbackApi.file({} as never).then(() => assert.fail("sent"), (e) => e);
  return failureSentence(requestFailure(err), perHour);
};

test("each kind of failure has its own sentence, never the server's JSON", async () => {
  globalThis.fetch = (async () => {
    throw new TypeError("Failed to fetch");
  }) as typeof fetch;
  const offline = await feedbackApi.file({} as never).catch((e) => failureSentence(requestFailure(e)));
  assert.equal(offline, "There is no connection to the server.");
  assert.match(await said(429, '{"detail":"at most 10 feedback items an hour: try again later"}', 10), /sent 10 in the last hour.*try again later/);
  assert.match(await said(429, ""), /too many in the last hour/);
  assert.match(await said(413, "<html>too large</html>"), /too large for this server/);
  assert.equal(await said(422, '{"detail":"the report is missing: steps","missing":["steps"]}'), "The report is missing: steps.");
  assert.equal(await said(422, "<html></html>"), "The server says some information is missing.");
  assert.equal(await said(422, '{"detail":[{"msg":"Field required"}]}'), "Field required.");
  assert.equal(await said(500, '{"detail":"Traceback: x"}'), "The server answered with an error (500).");
  assert.equal(failureSentence(requestFailure(new Error("x"))), "Something went wrong in this browser.");
  // The fields a refusal names come along.
  answer(422, '{"detail":"d","missing":["steps"]}');
  assert.deepEqual(await feedbackApi.file({} as never).catch((e) => requestFailure(e).fields), ["steps"]);
});

test("off only when the server says so or has no such route; a failed read throws", async () => {
  answer(200, '{"enabled":false}');
  assert.equal((await feedbackApi.config()).enabled, false);
  answer(404, '{"detail":"Not Found"}');
  assert.equal((await feedbackApi.config()).enabled, false);
  answer(200, "<!doctype html>", "text/html");
  assert.equal((await feedbackApi.config()).enabled, false);
  for (const status of [500, 502, 403]) {
    answer(status, "");
    await assert.rejects(feedbackApi.config());
  }
});

test("a failed read of the settings is not remembered", async () => {
  (globalThis.window as unknown as { COMMS_MODE?: string }).COMMS_MODE = "rest";
  answer(500, "");
  assert.equal((await useFeedbackConfig.getState().load()).enabled, false);
  assert.deepEqual([useFeedbackConfig.getState().config, useFeedbackConfig.getState().failed], [null, true]);
  answer(200, '{"enabled":true}');
  await useFeedbackConfig.getState().load();
  assert.deepEqual([useFeedbackConfig.getState().config, useFeedbackConfig.getState().failed], [{ enabled: true }, false]);
});
