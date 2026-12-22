import React, {useCallback, useEffect, useMemo, useState} from "react";

import {
    OPEN_ORDER_KEY,
    addToOrder,
    moveInOrder,
    parseOpenOrder,
    removeFromOrder,
    serialiseOpenOrder,
} from "@/assets/openProject";
import {providerIdTitle} from "@/assets/providerNames";
import {viewerApi} from "@/services/viewerApi";
import {compareProjects} from "@/utils/sortProjects";

import AdminSection from "./AdminSection";

// Admin → Providers → Open order: the providers "Load project models" (`core:open-project`) tries,
// in order. It loads the first one with geometry in the collection being opened and falls back to
// the next provider of that collection when one has none there; providers left off the list come after the listed ones, by name. The
// order is `public.assets.open_order` (`@/assets/openProject`), saved on every change.

export interface OpenOrderProvider {
    id: string;
    /** The provider's own label, when it declares one. */
    label?: string | null;
}

const BTN = "text-xs px-1.5 py-0.5 rounded-sm border border-gray-700 hover:bg-gray-800 disabled:opacity-40";

const ProviderOpenOrderSection: React.FC<{providers: readonly OpenOrderProvider[]}> = ({providers}) => {
    const [order, setOrder] = useState<string[]>([]);
    const [loading, setLoading] = useState(true);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        let live = true;
        viewerApi
            .getPublicSetting(OPEN_ORDER_KEY)
            .then((raw) => live && setOrder(parseOpenOrder(raw)))
            .catch((e) => live && setError(e instanceof Error ? e.message : String(e)))
            .finally(() => live && setLoading(false));
        return () => {
            live = false;
        };
    }, []);

    const labels = useMemo(() => new Map(providers.map((p) => [p.id, p.label ?? null])), [providers]);
    const nameOf = (id: string) => labels.get(id) || id;
    const unlisted = useMemo(
        () =>
            providers
                .map((p) => p.id)
                .filter((id) => !order.includes(id))
                .sort((a, b) => compareProjects(labels.get(a) || a, labels.get(b) || b)),
        [providers, order, labels],
    );

    const save = useCallback(async (next: string[]) => {
        setBusy(true);
        setError(null);
        try {
            await viewerApi.adminSetSetting(OPEN_ORDER_KEY, serialiseOpenOrder(next));
            setOrder(next);
        } catch (e) {
            setError(e instanceof Error ? e.message : String(e));
        } finally {
            setBusy(false);
        }
    }, []);

    return (
        <AdminSection
            kind="Setting"
            title="Open order"
            storageKey="ada.admin.providers.open-order"
            subtitle="Which provider's geometry “Load project models” loads: the first in this order with geometry in the collection being opened, else the next."
            actions={
                order.length > 0 && (
                    <button type="button" className={BTN} disabled={busy} onClick={() => void save([])}>
                        Clear order
                    </button>
                )
            }
        >
            <div className="px-3 py-2 space-y-2 text-xs">
                {error && <div className="text-red-300">{error}</div>}
                {loading ? (
                    <div className="text-gray-500">Loading…</div>
                ) : (
                    <>
                        {order.length === 0 ? (
                            <p className="text-gray-400">
                                No order is set: providers are tried by display name. Add one to put it first.
                            </p>
                        ) : (
                            <ol className="space-y-1" aria-label="Provider open order">
                                {order.map((id, i) => (
                                    <li key={id} className="flex items-center gap-2">
                                        <span className="w-5 text-right text-gray-500">{i + 1}.</span>
                                        <span className="flex-1 min-w-0 truncate" title={providerIdTitle(id)}>
                                            <code>{id}</code>
                                            {labels.get(id) && <span className="ml-2 text-gray-400">“{labels.get(id)}”</span>}
                                            {!labels.has(id) && <span className="ml-2 text-gray-500">not declared right now</span>}
                                        </span>
                                        <button type="button" className={BTN} disabled={busy || i === 0} aria-label={`Move ${id} up`} onClick={() => void save(moveInOrder(order, id, -1))}>
                                            ↑
                                        </button>
                                        <button
                                            type="button"
                                            className={BTN}
                                            disabled={busy || i === order.length - 1}
                                            aria-label={`Move ${id} down`}
                                            onClick={() => void save(moveInOrder(order, id, 1))}
                                        >
                                            ↓
                                        </button>
                                        <button type="button" className={BTN} disabled={busy} aria-label={`Remove ${id} from the order`} onClick={() => void save(removeFromOrder(order, id))}>
                                            Remove
                                        </button>
                                    </li>
                                ))}
                            </ol>
                        )}
                        {unlisted.length > 0 && (
                            <div className="space-y-1">
                                <div className="text-gray-400">
                                    {order.length ? "Not listed -- tried after the listed ones, by display name:" : "Providers:"}
                                </div>
                                <div className="flex flex-wrap gap-1.5">
                                    {unlisted.map((id) => (
                                        <button
                                            key={id}
                                            type="button"
                                            className={BTN}
                                            disabled={busy}
                                            title={`Add ${nameOf(id)} to the end of the order\n${providerIdTitle(id)}`}
                                            onClick={() => void save(addToOrder(order, id))}
                                        >
                                            + {nameOf(id)}
                                        </button>
                                    ))}
                                </div>
                            </div>
                        )}
                    </>
                )}
            </div>
        </AdminSection>
    );
};

export default ProviderOpenOrderSection;
