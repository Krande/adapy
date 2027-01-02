// AssetFiles source rows only offer the delete-source button when the server says the user may
// delete that source (or for admins when talking to an older server without `can_delete`).
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { renderToStaticMarkup } = await import("react-dom/server");

const { default: AssetFiles, canDeleteSource, SourceRow } = await import("@/components/asset_browser/AssetFiles");
const { assetSourcesApi } = await import("@/services/api/assets");
const { useMeStore } = await import("@/state/meStore");

type WireAssetSource = import("@/services/api/assets").WireAssetSource;

const SOURCE: WireAssetSource = {
    collection: "alpha",
    revision: "20260921T143001Z",
    provider: "mesh-provider",
    label: "part.ifc",
    subjects: 2,
    size: 1024,
    derived_files: 4,
    derived_size: 2048,
    last_modified: "2026-09-21T14:30:01Z",
};

beforeEach(() => {
    useMeStore.setState({ isAdmin: false, realIsAdmin: false } as never);
});

test("canDeleteSource trusts server can_delete when present and falls back to admin role", () => {
    assert.equal(canDeleteSource({ can_delete: true }, false), true);
    assert.equal(canDeleteSource({ can_delete: false }, true), false);
    assert.equal(canDeleteSource({ can_delete: false }, false), false);
    assert.equal(canDeleteSource({}, true), true);
    assert.equal(canDeleteSource({}, false), false);
});

test("SourceRow renders the delete button only when canDelete is true", () => {
    const allowed = renderToStaticMarkup(
        <SourceRow
            scope="shared"
            source={{ ...SOURCE, can_delete: true }}
            canDelete={true}
            busy={false}
            disabled={false}
            onDelete={() => {}}
        />,
    );
    assert.match(allowed, /aria-label="Delete this source and everything derived from it"/);

    const denied = renderToStaticMarkup(
        <SourceRow
            scope="shared"
            source={{ ...SOURCE, can_delete: false }}
            canDelete={false}
            busy={false}
            disabled={false}
            onDelete={() => {}}
        />,
    );
    assert.doesNotMatch(denied, /aria-label="Delete this source and everything derived from it"/);
});

test("AssetFiles offers delete buttons only on deletable sources and hides orphan delete from non-admins", async () => {
    const origList = assetSourcesApi.list;
    assetSourcesApi.list = async () => ({
        sources: [
            { ...SOURCE, collection: "own", label: "own.ifc", can_delete: true },
            { ...SOURCE, collection: "other", label: "other.ifc", can_delete: false },
        ],
        orphans: [{ key: "_derived/assets/p/gone/s/r/all/fp/model.glb", size: 64 }],
    });
    const host = dom.container();
    const root = createRoot(host as unknown as Element);
    try {
        await act(async () => {
            root.render(React.createElement(AssetFiles, { scope: "shared", onChanged: () => {} }));
        });
        const refresh = host.querySelectorAll('[type="button"]').find((b) => b.textContent.trim() === "Refresh");
        assert.ok(refresh, "Refresh button should be present");
        const propsKey = Object.keys(refresh).find((k) => k.startsWith("__reactProps$"))!;
        const props = (refresh as unknown as Record<string, { onClick?: () => void }>)[propsKey];
        await act(async () => {
            props.onClick?.();
        });
        const srcBtns = host.querySelectorAll('[aria-label="Delete this source and everything derived from it"]');
        assert.equal(srcBtns.length, 1, "only the deletable source renders a delete button");
        const orphanBtns = host.querySelectorAll('[aria-label="Delete this orphaned file"]');
        assert.equal(orphanBtns.length, 0, "non-admins are not offered the admin-only orphan delete button");

        // As admin, orphan delete button appears too, while a source with can_delete: false stays hidden.
        await act(async () => {
            useMeStore.setState({ isAdmin: true, realIsAdmin: true } as never);
        });
        const adminOrphanBtns = host.querySelectorAll('[aria-label="Delete this orphaned file"]');
        assert.equal(adminOrphanBtns.length, 1);
    } finally {
        assetSourcesApi.list = origList;
        await act(async () => root.unmount());
    }
});
