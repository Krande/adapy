import React, {useEffect, useState} from "react";
import {AdminTab, AdminTabDeepLink} from "@/state/adminPanelStore";
import {auditFiltersForUser, useAuditFilterStore} from "@/state/auditFilterStore";
import {useViewerPanelStore} from "@/state/viewerPanelStore";
import ErrorBoundary from "@/components/common/ErrorBoundary";
import {disablePlugin, getAdminTabs, makePluginContextStandalone} from "@/plugins";
import {usePlacedElsewhereVersion} from "@/layout/usePlacedElsewhere";
import AuditTab from "./AuditTab";
import PerformanceTab from "./PerformanceTab";
import ProceduralTab from "./ProceduralTab";
import {auditHash, parseAdminHash, parseTabId, reportsHash, shownTab, supersededTabs} from "./adminTabs";
import IssueReportsTab from "./IssueReportsTab";
import type {AuditSubTab, PerformanceSubTab, ProceduralSubTab} from "./adminTabs";
import ConversionSettingsTab from "./ConversionSettingsTab";
import ExecutionPolicyTab from "./execution/ExecutionPolicyTab";
import IssueTargetTab from "./IssueTargetTab";
import PluginAccessTab from "./PluginAccessTab";
import ProjectsTab from "./ProjectsTab";
import ProvidersTab from "./ProvidersTab";
import RobotBundlesTab from "./RobotBundlesTab";
import StorageTab from "./adminStorage/StorageTab";
import DatabaseTab from "./database/DatabaseTab";
import CliTokensTab from "./tokens/CliTokensTab";
import UsersTab from "./users/UsersTab";
import WorkersTab from "./WorkersTab";
import { useIsAdmin } from "@/state/role";

// Path-mounted admin page (``/admin``) — full-screen on every
// viewport, with the active tab serialised into the URL hash so a
// browser refresh stays on the same panel. Previously a draggable
// modal overlay on the viewer; the page form survives refreshes
// (the modal mode didn't) and gives every tab room to lay out on
// mobile.
//
// Sub-tabs: ``/admin#audit/runs`` lands directly on the regression
// sweep panel; ``/admin`` with no hash uses ``audit`` as the
// default. Anchor links elsewhere in the SPA can deep-link to a
// specific tab without touching state, e.g. the conversion-toast
// info icon hard-codes ``/admin#audit``.
//
// The audit tab's hash may also carry a user filter —
// ``/admin#audit/log?user_sub=<sub>`` — which is what the Users tab's
// "Audit log" link points at. It is two-way like the tab itself: landing on it
// applies the filter, and clearing the filter's chip drops it from the URL, so
// the address bar never claims a filter the screen is not showing.


function readTabFromHash(extra: ReadonlySet<string>): {tab: string; sub?: string; userSub?: string; reportId?: string} {
    return parseAdminHash((window.location.hash || "").replace(/^#/, "").trim(), extra);
}

function applyAuditUser(userSub: string | undefined): void {
    if (!userSub) return;
    const store = useAuditFilterStore.getState();
    if (store.filters.user_sub !== userSub) store.set(auditFiltersForUser(userSub));
}

interface AdminPanelProps {
    /** Mounted inside the viewer's floating panel host rather than the
     * full-page ``/admin`` route. Embedded mode keeps the URL alone
     * (no ``#audit`` hash scribbling from a draggable overlay) and
     * hides the "← viewer" link — the host's close button already
     * covers leaving the panel. */
    embedded?: boolean;
    /** Tab to open on in embedded mode (no URL hash to read from). Defaults to
     * "audit". Accepts the retired ids too — they resolve to the matching
     * audit sub-tab. */
    initialTab?: AdminTabDeepLink;
}

const AdminPanel: React.FC<AdminPanelProps> = ({embedded = false, initialTab}) => {
    const syncHash = !embedded;
    const isAdmin = useIsAdmin();
    // Plugin-contributed tabs. Recomputed each render (like PluginPanelRegion)
    // so a plugin whose activation predicate flips shows/hides its tab live.
    // A tab the layout shows in a group or window of its own leaves the strip.
    usePlacedElsewhereVersion();
    const pluginTabs = getAdminTabs(makePluginContextStandalone(""));
    const pluginTabIds = new Set(pluginTabs.map((t) => t.panel.id));
    // One parser for both entry points, so a retired id like "audit_runs"
    // resolves the same whether it arrives in the URL hash or from an in-app
    // trigger (the audit-sweep toast passes exactly that).
    const initial: {tab: string; sub?: string; userSub?: string; reportId?: string} = syncHash
        ? readTabFromHash(pluginTabIds)
        : parseTabId(initialTab ?? "audit", pluginTabIds);
    const [tab, setTab] = useState<string>(() => {
        // A user filter in the landing URL goes into the store BEFORE the
        // first render subscribes to it, so the audit panels' first fetch is
        // already the filtered one rather than a 24h-of-everything query
        // followed by a second, narrowed one.
        applyAuditUser(initial.userSub);
        return initial.tab;
    });
    // Sub-tab is only read FROM the hash (a legacy deep link, or #audit/runs)
    // or set by an in-app jump (the Users tab's audit link). AuditTab owns it
    // thereafter; re-serialising every sub-tab click into the URL would mean
    // this component re-rendered the whole panel on each one.
    const [initialSub, setInitialSub] = useState<string | undefined>(initial.sub);
    // The report a deep link (``#reports?id=<id>``, what a tracker issue carries) opens on.
    const [reportId, setReportId] = useState<string | undefined>(initial.reportId);
    const auditUserSub = useAuditFilterStore((s) => s.filters.user_sub);
    // A plugin tab may take the place of one of core's (`asTab.supersedes`, plugin API 1.46.0): core's
    // is left out of the strip, and the core tab's id -- a deep link, a bookmark -- shows the plugin's.
    const superseded = supersededTabs(pluginTabs);
    const shown = shownTab(tab, superseded);
    const activePlugin = pluginTabs.find((t) => t.panel.id === shown) ?? null;

    /** Jump to the audit log narrowed to one user. Works embedded too — it
     * never goes through the hash, it only ends up reflected in it. */
    const openAuditForUser = (userSub: string) => {
        useAuditFilterStore.getState().set(auditFiltersForUser(userSub));
        setInitialSub("log");
        setTab("audit");
    };

    // Two-way bind ``tab`` to ``window.location.hash`` so reloads stay
    // on the selected tab AND back/forward navigation works inside
    // the page. setTab writes; popstate / hashchange reads back.
    useEffect(() => {
        if (!syncHash) return;
        const onChange = () => {
            const next = readTabFromHash(pluginTabIds);
            applyAuditUser(next.userSub);
            setInitialSub(next.sub);
            setReportId(next.reportId);
            setTab(next.tab);
        };
        window.addEventListener("hashchange", onChange);
        return () => window.removeEventListener("hashchange", onChange);
    }, [syncHash]);

    useEffect(() => {
        if (!syncHash) return;
        const desired =
            tab === "audit" ? `#${auditHash(auditUserSub)}` : tab === "reports" ? `#${reportsHash(reportId)}` : `#${tab}`;
        if (window.location.hash !== desired) {
            // ``replaceState`` so each tab switch doesn't pollute the
            // back-button history with a long chain of admin tabs.
            window.history.replaceState(null, "", desired);
        }
    }, [syncHash, tab, auditUserSub, reportId]);

    if (!isAdmin) {
        // Non-admin landed on /admin directly (or auth dropped them
        // mid-session). Render a clear refusal rather than a blank
        // screen so a confused user knows what's going on.
        return (
            <div className="min-h-screen w-full flex items-center justify-center bg-gray-900 text-white">
                <div className="max-w-sm text-center space-y-3 px-6">
                    <h1 className="text-lg font-semibold">Admin only</h1>
                    <p className="text-sm text-gray-400">
                        Your account isn't a member of the admin group on
                        this deployment.
                    </p>
                    <a
                        href="/"
                        className="inline-block text-sm text-blue-400 hover:text-blue-300"
                    >
                        ← back to viewer
                    </a>
                </div>
            </div>
        );
    }

    return (
        // ``h-full`` so the panel adapts to whatever container it's
        // mounted into. The full-page route wraps this in a
        // ``h-[100dvh]`` shell (true page mode); the in-viewer
        // window (``ViewerWindow``) mounts it inside a draggable window
        // whose explicit height drives the same flex chain. Either
        // way the nested ``flex-1 overflow-auto`` columns inside
        // each tab have a definite parent height to clamp against.
        <div className="h-full flex flex-col bg-gray-900 text-white overflow-hidden">
            <header className="flex items-center gap-2 border-b border-gray-800 px-3 py-2 sm:px-4 shrink-0">
                <div className="flex-1 min-w-0 overflow-x-auto flex gap-1 text-sm">
                    {CORE_TABS.filter(({id}) => !superseded.has(id)).map(({id, label}) => (
                        <TabButton key={id} active={shown === id} onClick={() => setTab(id)}>
                            {label}
                        </TabButton>
                    ))}
                    {pluginTabs.map(({panel, label}) => (
                        <TabButton
                            key={panel.id}
                            active={shown === panel.id}
                            onClick={() => setTab(panel.id)}
                        >
                            {label}
                        </TabButton>
                    ))}
                </div>
                <div className="flex items-center gap-2 shrink-0">
                    {!embedded && (
                        <a
                            href="/"
                            className="text-sm text-blue-400 hover:text-blue-300 px-2 py-1"
                            title="Back to viewer"
                        >
                            ← viewer
                        </a>
                    )}
                </div>
            </header>
            <main className="flex-1 min-h-0 overflow-hidden">
                {shown === "audit" && <AuditTab initialSubTab={initialSub as AuditSubTab | undefined}/>}
                {shown === "issues" && <IssueTargetTab/>}
                {shown === "reports" && <IssueReportsTab initialReportId={reportId} embedded={embedded}/>}
                {shown === "performance" && (
                    <PerformanceTab initialSubTab={initialSub as PerformanceSubTab | undefined}/>
                )}
                {shown === "projects" && <ProjectsTab/>}
                {shown === "users" && <UsersTab onOpenAudit={openAuditForUser}/>}
                {shown === "tokens" && <CliTokensTab/>}
                {shown === "providers" && <ProvidersTab/>}
                {shown === "plugins" && <PluginAccessTab/>}
                {shown === "robots" && <RobotBundlesTab/>}
                {shown === "storage" && <StorageTab/>}
                {shown === "database" && <DatabaseTab/>}
                {shown === "workers" && <WorkersTab/>}
                {shown === "conversion" && <ConversionSettingsTab/>}
                {shown === "execution" && <ExecutionPolicyTab/>}
                {shown === "procedural" && (
                    <ProceduralTab initialSubTab={initialSub as ProceduralSubTab | undefined}/>
                )}
                {activePlugin && (
                    // Same containment contract as every other plugin slot host:
                    // a crashing panel disables its plugin for the session rather
                    // than white-screening the admin page.
                    <ErrorBoundary
                        key={activePlugin.panel.id}
                        label={`Plugin ${activePlugin.pluginId}`}
                        fallback={(error, reset) => {
                            disablePlugin(
                                activePlugin.pluginId,
                                `admin panel render threw: ${error.message}`,
                            );
                            return (
                                <div className="p-4 text-sm">
                                    <div className="font-semibold text-red-300">
                                        Plugin “{activePlugin.pluginId}” hit an error
                                    </div>
                                    <div className="mt-1 mb-2 break-words text-gray-400 text-xs">
                                        {error.message}
                                    </div>
                                    <button
                                        type="button"
                                        onClick={reset}
                                        className="rounded-sm bg-gray-700 px-2 py-1 text-white hover:bg-gray-600"
                                    >
                                        Retry
                                    </button>
                                </div>
                            );
                        }}
                    >
                        <div className="h-full overflow-y-auto">
                            {activePlugin.panel.render(
                                makePluginContextStandalone(activePlugin.pluginId),
                            )}
                        </div>
                    </ErrorBoundary>
                )}
            </main>
        </div>
    );
};

/** Core's own tabs, in the strip's order. */
const CORE_TABS: readonly {id: string; label: string}[] = [
    {id: "audit", label: "Audit"},
    {id: "issues", label: "Issues"},
    {id: "reports", label: "Reports"},
    {id: "performance", label: "Performance"},
    {id: "projects", label: "Projects"},
    {id: "users", label: "Users"},
    {id: "tokens", label: "CLI Tokens"},
    {id: "providers", label: "Providers"},
    {id: "plugins", label: "Plugins"},
    {id: "robots", label: "Robot bundles"},
    {id: "storage", label: "Storage"},
    {id: "database", label: "Database"},
    {id: "workers", label: "Workers"},
    {id: "conversion", label: "Conversion"},
    {id: "execution", label: "Execution"},
    {id: "procedural", label: "Procedural Engine"},
];

const TabButton: React.FC<{
    active: boolean;
    onClick: () => void;
    children: React.ReactNode;
}> = ({active, onClick, children}) => (
    <button
        className={
            "px-3 py-2 rounded-sm text-sm whitespace-nowrap " +
            (active ? "bg-gray-700 text-white" : "text-gray-300 hover:bg-gray-800")
        }
        onClick={onClick}
    >
        {children}
    </button>
);

/** The admin panel as the in-viewer window's body: embedded, on the tab the viewer-panel store asks for. */
export const AdminWindowBody: React.FC = () => {
    const adminTab = useViewerPanelStore((s) => s.adminTab);
    return <AdminPanel embedded initialTab={adminTab ?? undefined}/>;
};

export default AdminPanel;
