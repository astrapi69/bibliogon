/**
 * useAiChapterReview - a failed review job must reach the user (#1211).
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { Editor as TiptapEditor } from "@tiptap/react";

vi.mock("../useI18n", () => ({
    useI18n: () => ({
        t: (_key: string, fallback: string) => fallback,
        lang: "en",
        setLang: vi.fn(),
    }),
}));

vi.mock("../../storage/useStorageMode", () => ({
    useStorageMode: () => ({ mode: "backend" }),
}));

vi.mock("../../utils/platform/notify", () => ({
    notify: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock("../../api/client", async (importOriginal) => {
    const actual = await importOriginal<typeof import("../../api/client")>();
    return {
        ...actual,
        api: {
            ...actual.api,
            ai: {
                ...actual.api.ai,
                estimateReview: vi.fn().mockResolvedValue({}),
                reviewAsync: vi.fn(),
                getJob: vi.fn(),
            },
        },
    };
});

import { api } from "../../api/client";
import { notify } from "../../utils/platform/notify";
import { useAiChapterReview } from "./useAiChapterReview";

const reviewAsync = vi.mocked(api.ai.reviewAsync);
const getJob = vi.mocked(api.ai.getJob);
const notifyError = vi.mocked(notify.error);

class FakeEventSource {
    static instances: FakeEventSource[] = [];
    onmessage: ((ev: { data: string }) => void) | null = null;
    onerror: (() => void) | null = null;
    close = vi.fn();
    constructor(public url: string) {
        FakeEventSource.instances.push(this);
    }
}

const editorStub = {
    state: { doc: { textBetween: () => "Chapter text.", content: { size: 10 } } },
} as unknown as TiptapEditor;

function setup() {
    const setAiReview = vi.fn();
    const setAiLoading = vi.fn();
    const hook = renderHook(() =>
        useAiChapterReview({
            editor: editorStub,
            showAiPanel: true,
            aiPromptType: "review",
            chapterId: "c1",
            chapterTitle: "Chapter 1",
            chapterType: "chapter",
            bookId: "b1",
            bookContext: { title: "Book", genre: "novel" },
            bookLanguage: "en",
            setShowAiPanel: vi.fn(),
            setAiLoading,
            setAiReview,
            setAiSuggestion: vi.fn(),
        }),
    );
    return { hook, setAiReview, setAiLoading };
}

async function startReview(hook: ReturnType<typeof setup>["hook"]) {
    await act(async () => {
        await hook.result.current.runReview();
    });
    return FakeEventSource.instances[FakeEventSource.instances.length - 1];
}

function emit(es: FakeEventSource, type: string, data: Record<string, unknown> = {}) {
    act(() => {
        es.onmessage?.({ data: JSON.stringify({ type, data }) });
    });
}

beforeEach(() => {
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
    reviewAsync.mockReset().mockResolvedValue({ job_id: "job1" });
    getJob.mockReset();
    notifyError.mockReset();
});

afterEach(() => {
    vi.unstubAllGlobals();
});

describe("useAiChapterReview failed jobs (#1211)", () => {
    it("shows the review_error message when the job fails", async () => {
        getJob.mockResolvedValue({ status: "failed", error: "The model returned no text." });
        const { hook, setAiReview, setAiLoading } = setup();
        const es = await startReview(hook);

        emit(es, "review_error", { error: "The model returned no text." });
        emit(es, "stream_end");

        await waitFor(() => expect(notifyError).toHaveBeenCalled());
        expect(notifyError.mock.calls[0][0]).toBe("The model returned no text.");
        expect(setAiReview).not.toHaveBeenCalledWith(expect.stringMatching(/\S/));
        expect(setAiLoading).toHaveBeenLastCalledWith(false);
    });

    it("falls back to the error text of the failed job when no event carried it", async () => {
        getJob.mockResolvedValue({ status: "failed", error: "LLM did not respond in time." });
        const { hook } = setup();
        const es = await startReview(hook);

        emit(es, "stream_end");

        await waitFor(() => expect(notifyError).toHaveBeenCalled());
        expect(notifyError.mock.calls[0][0]).toBe("LLM did not respond in time.");
    });

    it("still reports a failed job that carries no message at all", async () => {
        getJob.mockResolvedValue({ status: "failed" });
        const { hook } = setup();
        const es = await startReview(hook);

        emit(es, "stream_end");

        await waitFor(() => expect(notifyError).toHaveBeenCalledTimes(1));
        expect(notifyError.mock.calls[0][0]).toBe("AI nicht erreichbar");
    });

    it("sets the review and raises no error when the job succeeds", async () => {
        getJob.mockResolvedValue({ status: "completed", result: { review: "## Summary" } });
        const { hook, setAiReview } = setup();
        const es = await startReview(hook);

        emit(es, "review_done", { download_url: null });
        emit(es, "stream_end");

        await waitFor(() => expect(setAiReview).toHaveBeenCalledWith("## Summary"));
        expect(notifyError).not.toHaveBeenCalled();
    });
});
