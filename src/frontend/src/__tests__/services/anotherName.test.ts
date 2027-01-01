// Storing under a name that holds somebody else's file: the server's refusal is told in its own words,
// the user is asked for another name, and nothing that is not that refusal is asked about.
import assert from "node:assert/strict";
import {afterEach, describe, it} from "node:test";

const memory = new Map<string, string>();
const storage = {
    getItem: (k: string): string | null => memory.get(k) ?? null,
    setItem: (k: string, v: string): void => void memory.set(k, String(v)),
    removeItem: (k: string): void => void memory.delete(k),
};
(globalThis as unknown as {sessionStorage: unknown}).sessionStorage = storage;
(globalThis as unknown as {localStorage: unknown}).localStorage = storage;

const {answerError, isNotYours} = await import("@/services/api/client");
const {nextName, storeAskingName} = await import("@/services/anotherName");
const {setDialogHost} = await import("@/plugins/dialogs");
const {capabilities} = await import("@/services/capabilities");
const {uploadFile} = await import("@/utils/scene/handlers/upload_source_file");
const {convertViaPyodideFeaBake, currentBakeStored} = await import("@/services/conversion/pyodidePipeline");
const {viewerApi} = await import("@/services/viewerApi");
const {comms} = await import("@/utils/comms");
const {useConversionStore} = await import("@/state/conversionStore");
type PromptOptions = import("@/plugins/dialogs").PromptOptions;

const SENTENCE = "part.ifc is stored already. Store it under another name.";
const refused = () => answerError("putBlob(part.ifc)", 409, "Conflict", JSON.stringify({detail: SENTENCE, code: "file_not_yours"}));

/** Answers the question for a name with each of `answers` in turn, and keeps what was asked. */
function answering(...answers: (string | null)[]): PromptOptions[] {
    const asked: PromptOptions[] = [];
    setDialogHost({prompt: async (options) => (asked.push(options), answers.shift() ?? null)});
    return asked;
}

const undo: (() => void)[] = [];
function replace<T extends object, K extends keyof T>(on: T, name: K, value: unknown): void {
    const before = on[name];
    on[name] = value as T[K];
    undo.push(() => void (on[name] = before));
}

afterEach(() => {
    setDialogHost(null);
    while (undo.length) undo.pop()!();
});

describe("the refusal", () => {
    it("is told by its sentence alone, and by its code from the other conflicts", () => {
        assert.equal(refused().message, SENTENCE);
        assert.equal(isNotYours(refused()), true);
        const other = answerError("putBlob(part.ifc)", 409, "Conflict", JSON.stringify({detail: "changed meanwhile"}));
        assert.equal(other.message, "putBlob(part.ifc) failed: 409 Conflict — changed meanwhile");
        assert.equal(isNotYours(other), false);
        assert.equal(isNotYours(answerError("x", 409, "", "<html>")), false);
        assert.equal(isNotYours(answerError("x", 409, "", "null")), false);
        assert.equal(isNotYours(new Error("409")), false);
    });
});

describe("another name", () => {
    it("counts up before the extension", () => {
        assert.equal(nextName("part.ifc"), "part-2.ifc");
        assert.equal(nextName("part-2.ifc"), "part-3.ifc");
        assert.equal(nextName("Pipes"), "Pipes-2");
        assert.equal(nextName("v1.2"), "v1.2-2");
        assert.equal(nextName(".hidden"), ".hidden-2");
    });

    it("is asked for until one is free", async () => {
        const asked = answering("part-2.ifc", " mine.ifc ");
        const tried: string[] = [];
        const stored = await storeAskingName("part.ifc", async (name) => {
            tried.push(name);
            if (name !== "mine.ifc") throw refused();
            return name;
        });
        assert.equal(stored, "mine.ifc");
        assert.deepEqual(tried, ["part.ifc", "part-2.ifc", "mine.ifc"]);
        assert.deepEqual(asked.map((o) => [o.body, o.initial]), [[SENTENCE, "part-2.ifc"], [SENTENCE, "part-3.ifc"]]);
    });

    it("declined, or left empty, throws the refusal", async () => {
        for (const answer of [null, "  "]) {
            answering(answer);
            await assert.rejects(storeAskingName("part.ifc", async () => Promise.reject(refused())), {message: SENTENCE});
        }
    });

    it("is not asked for after another failure", async () => {
        const asked = answering("x");
        const failed = answerError("putBlob", 500, "", "");
        await assert.rejects(storeAskingName("part.ifc", async () => Promise.reject(failed)), (e) => e === failed);
        assert.equal(asked.length, 0);
    });
});

describe("an upload", () => {
    const file = (size: number) =>
        ({name: "part.glb", size, stream: () => new Blob(["glb"]).stream()}) as unknown as File;

    it("goes to the entered name beside the first, keeps the file's type, and says where it is", async () => {
        const put: string[] = [];
        replace(capabilities.files, "putBlob", async (_scope: string, key: string) => {
            put.push(key);
            if (put.length === 1) throw refused();
        });
        replace(comms, "sendCommand", () => undefined); // the file list is asked for again
        answering("mine");
        const key = await uploadFile(file(3), {scope: "shared", folder: "a/b", autoConvert: false});
        assert.equal(key, "a/b/mine.glb");
        assert.deepEqual(put, ["a/b/part.glb", "a/b/mine.glb"]);
    });

    it("of a large file is refused before any byte is sent", async () => {
        const sent: string[] = [];
        replace(capabilities.files, "requestUploadUrl", async () => Promise.reject(refused()));
        replace(capabilities.files, "completeUpload", async (_scope: string, key: string) => void sent.push(key));
        replace(globalThis, "fetch", async (url: string) => (sent.push(String(url)), new Response("")));
        answering(null);
        await assert.rejects(uploadFile(file(300 * 1024 * 1024), {scope: "shared"}), {message: SENTENCE});
        assert.deepEqual(sent, []);
    });
});

describe("a large upload that is refused at its end", () => {
    it("goes to its other name without being sent again", async () => {
        const large = {name: "part.glb", size: 300 * 1024 * 1024} as unknown as File;
        const [sent, ended]: [string[], unknown[]] = [[], []];
        replace(capabilities.files, "requestUploadUrl", async (_s: string, key: string) => ({url: `https://store/${key}`}));
        replace(capabilities.files, "completeUpload", async (_s: string, key: string, sentAs?: string) => {
            ended.push([key, sentAs]);
            if (ended.length < 3) throw refused();
        });
        replace(comms, "sendCommand", () => undefined);
        class Sent {
            status = 200;
            upload = {addEventListener() {}};
            private done = () => {};
            open = (_method: string, url: string) => void sent.push(url);
            addEventListener = (name: string, on: () => void) => void (name === "load" && (this.done = on));
            send = () => this.done();
        }
        replace(globalThis, "XMLHttpRequest", Sent);
        answering("b", "c");
        assert.equal(await uploadFile(large, {scope: "shared", autoConvert: false}), "c.glb");
        assert.deepEqual(sent, ["https://store/part.glb"]);
        assert.deepEqual(ended, [["part.glb", undefined], ["b.glb", "part.glb"], ["c.glb", "part.glb"]]);
    });
});

describe("a bake while another member stores one", () => {
    /** A worker that bakes at once; a streamed bake fails as its upload of an artefact does. */
    class Baking {
        private listeners: ((e: {data: unknown}) => void)[] = [];
        addEventListener = (name: string, on: (e: {data: unknown}) => void) => void (name === "message" && this.listeners.push(on));
        removeEventListener = (_name: string, on: unknown) => void (this.listeners = this.listeners.filter((l) => l !== on));
        terminate() {}
        private say(data: unknown) {
            setTimeout(() => [...this.listeners].forEach((l) => l({data})), 0);
        }
        postMessage(m: {type: string; reqId?: number; format?: string; uploadUrl?: string}) {
            if (m.type === "boot") this.say({type: "ready"});
            if (m.type !== "convert") return;
            const refusal = "Error: artefact upload 409 Conflict for fea.manifest.json";
            this.say(m.uploadUrl ? {type: "error", reqId: m.reqId, message: refusal} : {type: "result", reqId: m.reqId, bytes: new Uint8Array(4)});
        }
    }

    const bake = async (source: string, valid: boolean) => {
        const {__pyodideTesting} = await import("@/utils/pyodide/pyodide_converter");
        __pyodideTesting.reset();
        __pyodideTesting.setWorkerFactory(() => new Baking() as unknown as Worker);
        undo.push(() => (__pyodideTesting.reset(), __pyodideTesting.setWorkerFactory(null)));
        const audited: string[] = [];
        replace(viewerApi, "derivedStatus", async () => ({exists: valid, valid, source_etag: '"1"'}));
        replace(viewerApi, "getBlob", async () => new ArrayBuffer(8));
        replace(viewerApi, "requestDownloadUrl", async () => Promise.reject(new Error("503")));
        replace(viewerApi, "uploadFeaArtefacts", async () => Promise.reject(refused()));
        replace(viewerApi, "auditLocalCreate", async () => "row");
        replace(viewerApi, "auditLocalUpdate", async (_s: string, _id: string, body: {status: string}) => void audited.push(body.status));
        const ended = await convertViaPyodideFeaBake("shared", source).then(() => "done", (e: Error) => e.message);
        return {ended, row: useConversionStore.getState().jobs[`${source}::fea`], audited};
    };

    for (const source of ["r.rmed", "r.sin"]) {
        it(`${source}: ends as done with the stored one, and never as a failure`, async () => {
            const {ended, row, audited} = await bake(source, true);
            assert.equal(ended, "done");
            assert.deepEqual([row.status, row.error, row.derivedKey], ["done", null, `_derived/${source}.fea/fea.manifest.json`]);
            assert.deepEqual(audited, ["done"]);
        });

        it(`${source}: has failed where none is stored that can be used`, async () => {
            const {ended, row} = await bake(source, false);
            assert.notEqual(ended, "done");
            assert.equal(row.status, "error");
        });
    }
});

describe("a browser's bake that is refused", () => {
    const status = (valid: boolean) => replace(viewerApi, "derivedStatus", async () => ({exists: true, valid}));
    const workerError = new Error("artefact upload 409 Conflict for fea.manifest.json");

    it("is done where a current one is stored", async () => {
        status(true);
        assert.equal(await currentBakeStored("shared", "r.rmed", refused()), true);
        assert.equal(await currentBakeStored("shared", "r.rmed", workerError), true);
    });

    it("has failed otherwise", async () => {
        status(false);
        assert.equal(await currentBakeStored("shared", "r.rmed", workerError), false);
        status(true);
        assert.equal(await currentBakeStored("shared", "r.rmed", new Error("artefact upload 500 for x")), false);
    });
});
