// "Show as user": the one role check (`@/state/role`) follows the toggle, the banner says it is on,
// and an admin with it on is offered exactly the regular user's Sources tab.
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { sourcesTabAccess } from "@/assets/sourcesTabAccess";
import { ViewAsUserBannerView, ViewAsUserToggleView } from "@/components/auth/ViewAsUser";
import { effectiveIsAdmin, useMeStore, VIEW_AS_USER_KEY } from "@/state/meStore";
import { isAdminNow } from "@/state/role";

const stored = new Map<string, string>();
(globalThis as { localStorage?: unknown }).localStorage = {
    getItem: (k: string) => stored.get(k) ?? null,
    setItem: (k: string, v: string) => void stored.set(k, v),
    removeItem: (k: string) => void stored.delete(k),
};

const ADMIN = { sub: "a", email: "a@example.invalid", displayName: "Admin", isAdmin: true };
const MEMBER = { ...ADMIN, sub: "m", isAdmin: false };

beforeEach(() => {
    stored.clear();
    useMeStore.getState().setViewAsUser(false);
    useMeStore.getState().clear();
});

test("the effective role is the real one unless an admin shows the UI as a user", () => {
    assert.equal(effectiveIsAdmin(true, false), true);
    assert.equal(effectiveIsAdmin(true, true), false);
    assert.equal(effectiveIsAdmin(false, false), false);
    assert.equal(effectiveIsAdmin(false, true), false);
});

test("the role every check reads follows the toggle; the real role is kept and the toggle remembered", () => {
    useMeStore.getState().set(ADMIN);
    assert.equal(isAdminNow(), true);
    assert.equal(useMeStore.getState().isAdmin, true);

    useMeStore.getState().setViewAsUser(true);
    assert.equal(isAdminNow(), false);
    assert.equal(useMeStore.getState().isAdmin, false);
    assert.equal(useMeStore.getState().realIsAdmin, true);
    assert.equal(stored.get(VIEW_AS_USER_KEY), "1");

    useMeStore.getState().setViewAsUser(false);
    assert.equal(isAdminNow(), true);
    assert.equal(stored.has(VIEW_AS_USER_KEY), false);
});

test("a remembered toggle applies when /api/me arrives; a member is a member either way", () => {
    useMeStore.getState().setViewAsUser(true);
    useMeStore.getState().set(ADMIN);
    assert.equal(isAdminNow(), false);
    useMeStore.getState().set(MEMBER);
    assert.equal(isAdminNow(), false);
});

test("the banner shows only while on, with its way out; the toggle only to an admin", () => {
    assert.equal(renderToStaticMarkup(<ViewAsUserBannerView on={false} onExit={() => {}} />), "");
    const banner = renderToStaticMarkup(<ViewAsUserBannerView on onExit={() => {}} />);
    assert.match(banner, /Viewing as user/);
    assert.match(banner, />exit</);
    assert.match(renderToStaticMarkup(<ViewAsUserToggleView on={false} available onChange={() => {}} />), /Show as user/);
    assert.equal(renderToStaticMarkup(<ViewAsUserToggleView on={false} available={false} onChange={() => {}} />), "");
});

test("an admin showing the UI as a user is offered exactly a regular user's Sources tab", () => {
    useMeStore.getState().set(MEMBER);
    const member = sourcesTabAccess(isAdminNow());
    useMeStore.getState().set(ADMIN);
    assert.notDeepEqual(sourcesTabAccess(isAdminNow()), member);
    useMeStore.getState().setViewAsUser(true);
    assert.deepEqual(sourcesTabAccess(isAdminNow()), member);
});
