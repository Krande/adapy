// A tab remembers its open scope across a reload, also when the sign-in has run out. The page must not
// ask for anything in that scope before the user is signed in, and must not start another sign-in on the
// page that completes one: together those two sent the browser round and round to the identity provider.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

const ISSUER = "https://idp.example.test";
const PLUGIN_ACCESS = /plugin-access$/;

function fakeStorage(seed: Record<string, string> = {}): Storage {
    const m = new Map<string, string>(Object.entries(seed));
    return {
        getItem: (k: string) => m.get(k) ?? null,
        setItem: (k: string, v: string) => void m.set(k, String(v)),
        removeItem: (k: string) => void m.delete(k),
        clear: () => m.clear(),
        key: (i: number) => [...m.keys()][i] ?? null,
        get length() {
            return m.size;
        },
    } as Storage;
}

const mine = {kind: "user", id: "me", name: "My files"} as const;
const g = globalThis as unknown as Record<string, unknown>;
const location = {origin: "https://app.example.test", protocol: "https:", pathname: "/", search: "", href: "", assign: (url: string) => void visited.push(url)};
const visited: string[] = [];
const asked: string[] = [];
let answer = 200;

g.sessionStorage = fakeStorage({"ada-scope": JSON.stringify({state: {current: mine}, version: 0})});
g.localStorage = fakeStorage();
g.window = {...((g.window as object | undefined) ?? {}), location, AUTH_ENABLED: true, AUTH_ISSUER: ISSUER, AUTH_CLIENT_ID: "app"};
g.fetch = async (url: string) => {
    if (String(url).startsWith(ISSUER)) return Response.json({authorization_endpoint: `${ISSUER}/authorize`, token_endpoint: `${ISSUER}/token`});
    asked.push(String(url));
    return answer === 200 ? Response.json({scope: "user:me", enforced: true, enabled: ["gated"]}) : new Response("", {status: answer});
};

const {useScopeStore} = await import("@/state/scopeStore");
const A = await import("@/plugins/pluginAccess");
const {startPluginAccessSync} = await import("@/plugins/pluginAccessSync");
const {authedFetch} = await import("@/services/api/client");

const settled = () => new Promise((done) => setTimeout(done, 20));

beforeEach(() => {
    visited.length = asked.length = 0;
    location.pathname = "/";
    answer = 200;
});

test("a remembered scope asks for its plugins only once the user is signed in", async () => {
    answer = 401;
    assert.equal(useScopeStore.getState().current?.kind, "user", "the tab remembers its scope");
    startPluginAccessSync();
    A.noteGatedRegistration();
    await settled();
    assert.deepEqual([asked, visited], [[], []], "nothing is asked, and nobody is sent to sign in");

    answer = 200;
    useScopeStore.getState().setAvailable([{...mine}]); // what /api/me brings
    await settled();
    assert.equal(asked.filter((u) => PLUGIN_ACCESS.test(u)).length, 1, "asked once, though the scope is the same");
    assert.equal(A.isGateOpen("gated"), true);

    useScopeStore.getState().setAvailable([{...mine}]);
    await settled();
    assert.equal(asked.length, 1, "the same list again asks nothing");
    useScopeStore.getState().setCurrent({kind: "shared", id: null, name: "Shared"});
    await settled();
    assert.equal(asked.length, 2, "a scope switch asks as before");
});

test("a request that is refused starts a sign-in, but not on the page that completes one", async () => {
    answer = 401;
    location.pathname = "/auth/callback";
    assert.equal((await authedFetch("/api/anything")).status, 401);
    assert.deepEqual(visited, [], "the code in the address can still be exchanged");

    location.pathname = "/admin";
    await authedFetch("/api/anything");
    assert.equal(visited.length, 1);
    assert.match(visited[0], /^https:\/\/idp\.example\.test\/authorize\?/);
});
