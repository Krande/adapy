import React, {useState} from "react";
import {RowKebabMenu} from "@/components/common/RowKebabMenu";
import InlineNameInput from "@/components/common/InlineNameInput";
import type {KebabMenuItem} from "@/components/common/PositionedMenu";
import ViewIcon from "../../icons/ViewIcon";
import FolderClosedIcon from "../../icons/FolderClosedIcon";
import FolderOpenIcon from "../../icons/FolderOpenIcon";
import ChevronRightIcon from "../../icons/ChevronRightIcon";
import {FOLDER_MIME, KEYS_MIME, ServerFolderNode} from "./helpers";

// One folder of the regular-files tree: chevron + glyph, inline rename,
// loaded-count marker, kebab, and the drop target for in-panel moves and
// OS-file uploads.

export interface FolderRowProps {
    folder: ServerFolderNode;
    depth: number;
    expanded: boolean;
    fileCount: number;
    /** Client-side pending folder (no server keys under it yet). */
    isPending?: boolean;
    /** Loaded-in-scene models anywhere under this folder — propagates
     * the row-level eye marker up the tree so collapsed folders still
     * show where the loaded models live. */
    loadedCount?: number;
    /** Models under this folder that aren't in the scene: with any, the row has a "Load all". */
    loadAllCount?: number;
    onLoadAll?: () => void;
    onToggle: () => void;
    /** Shared with the right-click context menu — built once by the
     * parent so kebab and context menu never diverge. Empty array
     * hides the kebab. */
    menuItems: KebabMenuItem[] | (() => KebabMenuItem[]);
    onOpenContextMenu?: (e: React.MouseEvent) => void;
    /** Drop handler for in-panel moves + OS-file uploads into this
     * folder. Hover highlight is local state. */
    onDropInto?: (e: React.DragEvent) => void;
    /** In-panel drag source (move the whole folder). */
    draggable?: boolean;
    onDragStartRow?: (e: React.DragEvent) => void;
    onDragEndRow?: () => void;
    renaming?: boolean;
    onRenameCommit?: (newName: string) => void;
    onRenameCancel?: () => void;
    /** Keyboard-navigation identity + highlight. */
    rowKey?: string;
    focused?: boolean;
}

const FolderRow: React.FC<FolderRowProps> = ({
    folder,
    depth,
    expanded,
    fileCount,
    isPending,
    loadedCount,
    loadAllCount,
    onLoadAll,
    onToggle,
    menuItems,
    onOpenContextMenu,
    onDropInto,
    draggable,
    onDragStartRow,
    onDragEndRow,
    renaming,
    onRenameCommit,
    onRenameCancel,
    rowKey,
    focused,
}) => {
    const indentPx = depth * 12;
    // dragenter/dragleave fire per child element; a counter survives
    // the churn where a plain boolean would flicker.
    const [dragHover, setDragHover] = useState(0);
    const acceptsDrop = (e: React.DragEvent) =>
        e.dataTransfer.types.includes(KEYS_MIME) ||
        e.dataTransfer.types.includes(FOLDER_MIME) ||
        e.dataTransfer.types.includes("Files");
    return (
        <li
            data-rowkey={rowKey}
            className={
                "flex items-center gap-1.5 px-2 py-1 rounded cursor-pointer select-none " +
                "hover:bg-gray-800/80 " +
                (dragHover > 0 ? "ring-1 ring-blue-400 bg-blue-900/30 " : "") +
                (focused && dragHover === 0 ? "ring-1 ring-blue-400/70 " : "") +
                (isPending ? "opacity-80 " : "")
            }
            style={{paddingLeft: 8 + indentPx}}
            draggable={draggable || undefined}
            onDragStart={draggable && onDragStartRow ? onDragStartRow : undefined}
            onDragEnd={onDragEndRow}
            onClick={onToggle}
            onContextMenu={onOpenContextMenu}
            role="button"
            aria-expanded={expanded}
            aria-label={`${expanded ? "Collapse" : "Expand"} folder ${folder.name}`}
            onDragEnter={onDropInto ? (e) => {
                if (acceptsDrop(e)) setDragHover((c) => c + 1);
            } : undefined}
            onDragLeave={onDropInto ? () => setDragHover((c) => Math.max(0, c - 1)) : undefined}
            onDragOver={onDropInto ? (e) => {
                if (!acceptsDrop(e)) return;
                e.preventDefault();
                e.stopPropagation();
                e.dataTransfer.dropEffect = "move";
            } : undefined}
            onDrop={onDropInto ? (e) => {
                e.preventDefault();
                e.stopPropagation();
                setDragHover(0);
                onDropInto(e);
            } : undefined}
        >
            {/* Chevron — single right-pointing icon rotated 90° on
                expand. */}
            <ChevronRightIcon
                className={
                    "shrink-0 text-blue-400 transition-transform duration-150 " +
                    (expanded ? "rotate-90" : "")
                }
            />
            {/* Folder glyph swaps closed↔open with the expand state.
                Same blue tone so eye + chevron read as one
                composite control. */}
            {expanded ? (
                <FolderOpenIcon className="shrink-0 text-blue-400"/>
            ) : (
                <FolderClosedIcon className="shrink-0 text-blue-400"/>
            )}
            {renaming && onRenameCommit && onRenameCancel ? (
                <InlineNameInput
                    initial={folder.name}
                    onCommit={onRenameCommit}
                    onCancel={onRenameCancel}
                />
            ) : (
                <span className="text-xs flex-1 min-w-0 truncate font-semibold">
                    {folder.name}/
                </span>
            )}
            {(loadedCount ?? 0) > 0 && (
                <span
                    className="shrink-0 inline-flex items-center gap-0.5 text-blue-400"
                    title={`${loadedCount} loaded model${loadedCount === 1 ? "" : "s"} inside`}
                >
                    <ViewIcon width="14px" height="14px"/>
                    {(loadedCount ?? 0) > 1 && (
                        <span className="text-[10px] tabular-nums">{loadedCount}</span>
                    )}
                </span>
            )}
            {(loadAllCount ?? 0) > 0 && onLoadAll && !renaming && (
                <button
                    type="button"
                    className="shrink-0 text-white text-xs px-2 py-1 rounded-sm min-h-[36px] sm:min-h-0 cursor-pointer bg-blue-700 hover:bg-blue-600 active:bg-blue-800"
                    title={`Load the ${loadAllCount} model${loadAllCount === 1 ? "" : "s"} under this folder that ${loadAllCount === 1 ? "isn't" : "aren't"} in the scene`}
                    aria-label={`Load all ${loadAllCount} models in folder ${folder.name}`}
                    onClick={(e) => {
                        e.stopPropagation();
                        onLoadAll();
                    }}
                >
                    Load all
                </button>
            )}
            <span className="text-[10px] text-gray-400 shrink-0">
                {isPending ? "empty" : fileCount}
            </span>
            {(typeof menuItems === "function" || menuItems.length > 0) && (
                <span
                    className="shrink-0"
                    onClick={(e) => e.stopPropagation()}
                >
                    <RowKebabMenu
                        ariaLabel={`Organize folder ${folder.path}`}
                        buttonClassName="h-6 w-6 text-gray-300 hover:bg-gray-700"
                        header={<span className="font-mono">{folder.path}/</span>}
                        items={menuItems}
                    />
                </span>
            )}
        </li>
    );
};

export default FolderRow;
