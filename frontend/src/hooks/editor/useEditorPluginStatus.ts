import {useCallback, useEffect, useRef, useState} from "react";
import {getStorage} from "../../storage";

export interface PluginStatus {
    available: boolean;
    reason: string | null;
    message?: string;
}

export type EditorPluginStatusMap = Record<string, PluginStatus>;

const POLL_INTERVAL = 5 * 60_000;
const MIN_REFETCH_GAP = 30_000;
const DEFAULT_STATUS: EditorPluginStatusMap = {};

/**
 * Periodically fetches the editor plugin availability status.
 *
 * Returns a map of plugin name -> {available, reason, message}.
 * Fetches on mount and every five minutes while the tab is visible. A
 * hidden tab is never polled. Regaining focus or visibility refetches
 * only when the last fetch is older than 30 seconds, which is the backend
 * cache lifetime, so the AI server is not probed more often than that.
 */
export function useEditorPluginStatus(): {
    status: EditorPluginStatusMap;
    loading: boolean;
    refresh: () => void;
} {
    const [status, setStatus] = useState<EditorPluginStatusMap>(DEFAULT_STATUS);
    const [loading, setLoading] = useState(true);
    const timer = useRef<number | null>(null);
    const lastFetch = useRef(0);

    const fetch_ = useCallback(async () => {
        lastFetch.current = Date.now();
        try {
            const data = await getStorage().editorPluginStatus.get();
            setStatus(data);
        } catch {
            // Endpoint missing or server down — treat everything as unavailable
        }
        setLoading(false);
    }, []);

    useEffect(() => {
        fetch_();
        timer.current = window.setInterval(() => {
            if (!document.hidden) fetch_();
        }, POLL_INTERVAL);

        const refetchIfStale = () => {
            if (document.hidden) return;
            if (Date.now() - lastFetch.current < MIN_REFETCH_GAP) return;
            fetch_();
        };
        window.addEventListener("focus", refetchIfStale);
        document.addEventListener("visibilitychange", refetchIfStale);

        return () => {
            if (timer.current !== null) clearInterval(timer.current);
            window.removeEventListener("focus", refetchIfStale);
            document.removeEventListener("visibilitychange", refetchIfStale);
        };
    }, [fetch_]);

    return {status, loading, refresh: fetch_};
}

/** Convenience: check if a specific plugin is available. */
export function isPluginAvailable(
    status: EditorPluginStatusMap,
    name: string,
): boolean {
    return status[name]?.available ?? false;
}

/** Get the disabled tooltip message for a plugin. */
export function pluginDisabledMessage(
    status: EditorPluginStatusMap,
    name: string,
): string {
    return status[name]?.message || "Plugin nicht verfügbar";
}
