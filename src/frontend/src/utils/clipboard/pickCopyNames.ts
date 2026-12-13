/** Choose which selection names Shift+C copies: tree row names take priority, then resolved
 *  viewport object names, falling back to Partition mode's Input/Adjusted solid selection when
 *  multi-pane WebGPU viewports sit in front of the main Studio viewport. Pure, node-testable. */
export function pickCopyNames(
    treeNames: readonly string[] | null,
    viewportNames: readonly string[],
    partitionInputNames: readonly string[],
): string[] {
    if (treeNames) return [...treeNames];
    if (viewportNames.length > 0) return [...viewportNames];
    return [...partitionInputNames];
}
