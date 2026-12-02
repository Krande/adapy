// The viewer's settings, one entry per section: what the Settings window draws as tabs and what the
// Options panel draws as collapsible sections when a shell picks them (`OptionsBody`'s `sections`).
// One list, so the two can never disagree about what a section holds.

import React from "react";

import {runtime} from "@/runtime/config";
import AppearanceOptions from "@/components/options/AppearanceOptions";
import CameraControlsOptions from "@/components/options/CameraControlsOptions";
import ControlsProfileOptions, {SettingsProfileOptions} from "@/components/options/ControlsProfileOptions";
import ComputeOptions from "@/components/options/ComputeOptions";
import DisplayOptions from "@/components/options/DisplayOptions";
import ExecutionEngineOptions from "@/components/options/ExecutionEngineOptions";
import ExternalControlsOptions from "@/components/options/ExternalControlsOptions";
import LayoutOptions from "@/components/options/LayoutOptions";
import LocalJobsOptions from "@/components/options/LocalJobsOptions";
import PerformanceOptions from "@/components/options/PerformanceOptions";
import PointSizeOptions from "@/components/options/PointSizeOptions";
import SceneRestoreOptions from "@/components/options/SceneRestoreOptions";
import SpaceMouseOptions from "@/components/options/SpaceMouseOptions";
import ThemeOptions from "@/components/options/ThemeOptions";
import ToolbarButtonsOptions from "@/components/options/ToolbarButtonsOptions";
import {GridSnappingOptions} from "@/components/viewer/cellbuilder/panel/GridSnappingOptions";

/** The settings sections, by id. The same ids as `OptionsSectionId`'s settings sections. */
export type SettingsSectionId =
    | "scene"
    | "appearance"
    | "session"
    | "theme"
    | "performance"
    | "compute"
    | "camera"
    | "settings-profiles"
    | "spacemouse"
    | "grid"
    | "conversion"
    | "jobs"
    | "external-controls";

export interface SettingsSection {
    id: SettingsSectionId;
    title: string;
    /** False where the section does not apply (REST-only settings in the desktop/websocket viewer). */
    available: () => boolean;
    render: () => React.ReactNode;
}

const always = () => true;
const restOnly = () => runtime.isRestMode();

/** Every settings section, in the classic order. */
export const SETTINGS_SECTIONS: readonly SettingsSection[] = [
    {
        id: "scene",
        title: "Scene config",
        available: always,
        render: () => (
            <div className="space-y-4">
                <PointSizeOptions/>
                <DisplayOptions/>
            </div>
        ),
    },
    // Lights, colours and the background, the same on every renderer.
    {id: "appearance", title: "Appearance", available: always, render: () => <AppearanceOptions/>},
    {id: "session", title: "Session restore", available: restOnly, render: () => <SceneRestoreOptions/>},
    {
        id: "theme",
        title: "Theme",
        available: always,
        render: () => (
            <>
                <ThemeOptions/>
                {/* The UI shell switcher is the Options panel's own ("interface"), not a setting. */}
                <LayoutOptions className="mt-3"/>
                <ToolbarButtonsOptions className="mt-3"/>
            </>
        ),
    },
    {id: "performance", title: "Performance", available: always, render: () => <PerformanceOptions/>},
    {id: "compute", title: "Calculations", available: always, render: () => <ComputeOptions/>},
    // The controls profile (a named camera mapping, with or without keys) and the mapping it holds.
    {
        id: "camera",
        title: "Controls",
        available: always,
        render: () => (
            <div className="space-y-4">
                <ControlsProfileOptions/>
                <CameraControlsOptions/>
            </div>
        ),
    },
    // Named profiles of settings (the controls + shortcuts profile above, plus the grid step /
    // snap distance and whatever else registers a section, `utils/settings/settingsProfile.ts`):
    // make one, export/import it, choose or update it. Its own page -- separate from "Controls"
    // above, which edits the controls-and-shortcuts profile itself -- because it reaches across
    // every section above it rather than belonging to one.
    {id: "settings-profiles", title: "Settings profiles", available: always, render: () => <SettingsProfileOptions/>},
    {id: "spacemouse", title: "3D mouse", available: always, render: () => <SpaceMouseOptions/>},
    // The cell builder's grid step, snap distance, select mode and its move / resize options: the
    // Builder panel links here (`core:builder-grid-settings`).
    {id: "grid", title: "Grid & snapping", available: always, render: () => <GridSnappingOptions/>},
    // Which engine runs each operation (within the admin's execution policy) only
    // makes sense for the hosted REST viewer. The id stays "conversion" for links.
    {id: "conversion", title: "Execution engine", available: restOnly, render: () => <ExecutionEngineOptions/>},
    // A server with no job queue runs every job itself: how many at once, and the CPU they share.
    {id: "jobs", title: "Local jobs", available: () => runtime.localJobs(), render: () => <LocalJobsOptions/>},
    // Letting an agent drive this tab: on a hosted viewer only where the server allows it (ADA_VIEWER_CONTROL);
    // on the desktop viewer always (a local script, through its own websocket server).
    {
        id: "external-controls",
        title: "External controls",
        available: () => !runtime.isRestMode() || runtime.viewerControl(),
        render: () => <ExternalControlsOptions/>,
    },
];

/** The sections that apply in this viewer. */
export function availableSettingsSections(): SettingsSection[] {
    return SETTINGS_SECTIONS.filter((s) => s.available());
}
