// Copyright (C) CVAT.ai Corporation
//
// SPDX-License-Identifier: MIT

export type PluginSlotPrefix = 'components' | 'callbacks' | 'overridableComponents';

export const SIDEBAR_TAB_SELECT_EVENT = 'cvat-ext:select-sidebar-tab';

export interface SidebarTabSelectDetail {
    tab: 'objects' | 'labels' | 'issues';
    open?: boolean;
}

/**
 * Pure guard that checks whether a CVAT plugins reducer container path exists in the current
 * core app state before calling `addUIComponent` / `updateUIComponent` / `removeUIComponent`.
 * Prevents uncaught crashes when `cvat-di-ext` is loaded via `CLIENT_PLUGINS` on unpatched
 * stock `cvat-base` builds.
 */
export function hasPluginPath(
    pluginsState: Record<string, any> | null | undefined,
    prefix: PluginSlotPrefix,
    dotPath: string,
): boolean {
    if (!pluginsState || typeof pluginsState !== 'object' || !dotPath) {
        return false;
    }
    let cursor: any = pluginsState[prefix];
    if (!cursor || typeof cursor !== 'object') {
        return false;
    }
    const segments = dotPath.split('.').filter(Boolean);
    if (segments.length === 0) {
        return false;
    }
    for (const seg of segments) {
        if (!cursor || typeof cursor !== 'object' || !Object.prototype.hasOwnProperty.call(cursor, seg)) {
            return false;
        }
        cursor = cursor[seg];
    }
    return Array.isArray(cursor);
}

/**
 * Returns true when both native 3D review seams (`reviewWorkspace3D` and `issuesList`) are
 * registered in CVAT's `overridableComponents` plugin state.
 */
export function hasNative3dReviewSeams(
    pluginsState: Record<string, any> | null | undefined,
): boolean {
    const overridable = pluginsState?.overridableComponents?.annotationPage;
    if (!overridable || typeof overridable !== 'object') {
        return false;
    }
    return (
        Array.isArray(overridable.reviewWorkspace3D) &&
        overridable.reviewWorkspace3D.length > 0 &&
        Array.isArray(overridable.issuesList) &&
        overridable.issuesList.length > 0
    );
}

/**
 * Dispatches the pure DI sidebar tab-selection event listened to by `objects-side-bar.tsx`
 * (when seams are present) and `Review3dDiHost` (in standalone mode).
 */
export function dispatchSelectSidebarTab(
    tab: SidebarTabSelectDetail['tab'],
    open = true,
    target: Pick<Window, 'dispatchEvent'> | null = typeof window !== 'undefined' ? window : null,
): void {
    if (!target || typeof target.dispatchEvent !== 'function') {
        return;
    }
    const evt = typeof CustomEvent === 'function' ?
        new CustomEvent<SidebarTabSelectDetail>(SIDEBAR_TAB_SELECT_EVENT, {
            detail: { tab, open },
        }) :
        ({ type: SIDEBAR_TAB_SELECT_EVENT, detail: { tab, open } } as unknown as Event);
    target.dispatchEvent(evt);
}
