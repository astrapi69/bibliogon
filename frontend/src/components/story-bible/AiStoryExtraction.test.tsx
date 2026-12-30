import {describe, it, expect, beforeEach, vi} from "vitest";
import {render, screen, fireEvent, waitFor, act} from "@testing-library/react";

import AiStoryExtraction from "./AiStoryExtraction";
import {FeatureTestProvider} from "../../features/FeatureTestProvider";
import {applyStoryBible, extractStoryBible, type StoryBibleExtraction} from "../../ai/storyExtraction";

vi.mock("../../hooks/useI18n", () => ({
    useI18n: () => ({
        t: (_key: string, fallback: string) => fallback,
    }),
}));

vi.mock("../../utils/platform/notify", () => ({
    notify: {error: vi.fn(), success: vi.fn(), info: vi.fn()},
}));

// The orchestrator is unit-tested separately; here it is stubbed so the
// component's gate + dialog + apply wiring is the subject under test.
vi.mock("../../ai/storyExtraction", () => ({
    extractStoryBible: vi.fn(),
    extractStoryboard: vi.fn(),
    applyStoryBible: vi.fn(),
    applyStoryboard: vi.fn(),
    StoryExtractionError: class StoryExtractionError extends Error {
        code: string;
        constructor(code: string) {
            super(code);
            this.code = code;
        }
    },
    AiClientError: class AiClientError extends Error {},
}));

const mockExtract = vi.mocked(extractStoryBible);
const mockApply = vi.mocked(applyStoryBible);

const sampleExtraction: StoryBibleExtraction = {
    kind: "story-bible",
    entities: [],
    relationships: [],
    existingByName: {},
    existingRelations: {},
    items: [
        {
            key: "e0",
            badgeKey: "ui.ai_extraction.badge.character",
            title: "Elias",
            detail: "Hauptfigur",
        },
    ],
    notes: [],
    tokens: 0,
};

beforeEach(() => {
    vi.clearAllMocks();
});

describe("AiStoryExtraction gate", () => {
    it("disables the trigger in dexie mode without an AI key (Reproduktion)", () => {
        render(
            <FeatureTestProvider mode="dexie" hasAiKey={false}>
                <AiStoryExtraction bookId="b1" target="story-bible" onApplied={vi.fn()} />
            </FeatureTestProvider>,
        );
        expect(screen.getByTestId("ai-story-extraction-trigger")).toBeDisabled();
    });

    it("enables the trigger when an AI key is configured", () => {
        render(
            <FeatureTestProvider mode="dexie" hasAiKey={true}>
                <AiStoryExtraction bookId="b1" target="story-bible" onApplied={vi.fn()} />
            </FeatureTestProvider>,
        );
        expect(screen.getByTestId("ai-story-extraction-trigger")).not.toBeDisabled();
    });
});

describe("AiStoryExtraction happy path", () => {
    it("runs extraction, shows the preview, applies the selection (Happy-Path)", async () => {
        mockExtract.mockImplementation(async (_bookId: string, opts: {onProgress?: (c: number, t: number) => void}) => {
            opts?.onProgress?.(1, 1);
            return sampleExtraction;
        });
        mockApply.mockResolvedValue(1);
        const onApplied = vi.fn();

        render(
            <FeatureTestProvider mode="api" hasAiKey={true}>
                <AiStoryExtraction bookId="b1" target="story-bible" onApplied={onApplied} />
            </FeatureTestProvider>,
        );

        fireEvent.click(screen.getByTestId("ai-story-extraction-trigger"));

        // Preview dialog + the proposed item appear.
        await screen.findByTestId("ai-story-extraction-dialog");
        await screen.findByTestId("ai-story-extraction-item-e0");
        expect(mockExtract).toHaveBeenCalledWith("b1", expect.anything());

        // The finished state renders the (full) progress bar + a live item count.
        const bar = await screen.findByTestId("ai-story-extraction-progress-bar");
        expect(bar).toHaveAttribute("aria-valuenow", "100");
        expect(screen.getByTestId("ai-story-extraction-items-count")).toHaveTextContent("1");

        // The non-existing item is pre-selected, so "Apply selected" is enabled.
        fireEvent.click(screen.getByTestId("ai-story-extraction-apply"));

        await waitFor(() => {
            expect(mockApply).toHaveBeenCalledTimes(1);
            expect(onApplied).toHaveBeenCalledTimes(1);
        });
        // The selected set carried the pre-checked item.
        const passedSelection = mockApply.mock.calls[0][2] as ReadonlySet<string>;
        expect(passedSelection.has("e0")).toBe(true);
    });

    it("renders batches live as they complete", async () => {
        mockExtract.mockImplementation(async (_bookId: string, opts: {onBatch?: (snapshot: StoryBibleExtraction) => void}) => {
            // First batch resolves, then the (single-batch) run finishes.
            opts?.onBatch?.({
                kind: "story-bible",
                entities: [],
                relationships: [],
                existingByName: {},
                existingRelations: {},
                items: [{key: "e0", badgeKey: "ui.ai_extraction.badge.character", title: "Elias", detail: "Hauptfigur"}],
                notes: [],
                tokens: 0,
            });
            return sampleExtraction;
        });

        render(
            <FeatureTestProvider mode="api" hasAiKey={true}>
                <AiStoryExtraction bookId="b1" target="story-bible" onApplied={vi.fn()} />
            </FeatureTestProvider>,
        );

        fireEvent.click(screen.getByTestId("ai-story-extraction-trigger"));

        // The batch-emitted item shows up (the happy-path dialog flow).
        await screen.findByTestId("ai-story-extraction-item-e0");
        // and `onBatch` was actually wired into the extraction call.
        const opts = mockExtract.mock.calls[0][1] as {onBatch?: unknown};
        expect(typeof opts?.onBatch).toBe("function");
    });

    it("keeps partial results reviewable + applicable after a mid-run failure", async () => {
        const {notify} = await import("../../utils/platform/notify");
        mockExtract.mockImplementation(async (_bookId: string, opts: {
            onProgress?: (current: number, total: number) => void;
            onBatch?: (snapshot: StoryBibleExtraction) => void;
        }) => {
            // Batch 1 succeeds, batch 2 blows up.
            opts?.onProgress?.(1, 2);
            opts?.onBatch?.({
                kind: "story-bible",
                entities: [],
                relationships: [],
                existingByName: {},
                existingRelations: {},
                items: [{key: "e0", badgeKey: "ui.ai_extraction.badge.character", title: "Elias", detail: "Hauptfigur"}],
                notes: [],
                tokens: 0,
            });
            throw new Error("backend 502");
        });
        const onApplied = vi.fn();

        render(
            <FeatureTestProvider mode="api" hasAiKey={true}>
                <AiStoryExtraction bookId="b1" target="story-bible" onApplied={onApplied} />
            </FeatureTestProvider>,
        );

        fireEvent.click(screen.getByTestId("ai-story-extraction-trigger"));

        // Error toast shown, but the dialog stays open with the partial item.
        await waitFor(() => {
            expect(notify.error).toHaveBeenCalled();
        });
        await screen.findByTestId("ai-story-extraction-partial");
        expect(screen.getByTestId("ai-story-extraction-item-e0")).toBeInTheDocument();

        // Finished state: the bar shows the completed batch (1 of 2) after the failure.
        const bar = screen.getByTestId("ai-story-extraction-progress-bar");
        expect(bar).toHaveAttribute("aria-valuenow", "50");

        // The partial result is applicable.
        mockApply.mockResolvedValue(1);
        fireEvent.click(screen.getByTestId("ai-story-extraction-apply"));
        await waitFor(() => {
            expect(mockApply).toHaveBeenCalledTimes(1);
            expect(onApplied).toHaveBeenCalledTimes(1);
        });
    });

    it("shows a live progress bar + item count while batches complete", async () => {
        mockExtract.mockImplementation(async (_bookId: string, opts: {
            onProgress?: (current: number, total: number) => void;
            onBatch?: (snapshot: StoryBibleExtraction) => void;
        }) => {
            opts?.onProgress?.(1, 2);
            act(() => {
                opts?.onBatch?.({
                    kind: "story-bible",
                    entities: [],
                    relationships: [],
                    existingByName: {},
                    existingRelations: {},
                    items: [{key: "e0", badgeKey: "ui.ai_extraction.badge.character", title: "Elias", detail: "Hauptfigur"}],
                    notes: [],
                    tokens: 0,
                });
            });
            opts?.onProgress?.(2, 2);
            act(() => {
                opts?.onBatch?.({
                    ...sampleExtraction,
                    items: [...sampleExtraction.items, {key: "e1", badgeKey: "ui.ai_extraction.badge.character", title: "Lena", detail: "Nebenfigur"}],
                });
            });
            return {
                ...sampleExtraction,
                items: [...sampleExtraction.items, {key: "e1", badgeKey: "ui.ai_extraction.badge.character", title: "Lena", detail: "Nebenfigur"}],
            };
        });

        render(
            <FeatureTestProvider mode="api" hasAiKey={true}>
                <AiStoryExtraction bookId="b1" target="story-bible" onApplied={vi.fn()} />
            </FeatureTestProvider>,
        );

        fireEvent.click(screen.getByTestId("ai-story-extraction-trigger"));

        await screen.findByTestId("ai-story-extraction-item-e1");

        // Finished state: bar is at 100% and the count reflects both batches.
        expect(screen.getByTestId("ai-story-extraction-progress-bar")).toHaveAttribute("aria-valuenow", "100");
        expect(screen.getByTestId("ai-story-extraction-items-count")).toHaveTextContent("2");
    });
});
