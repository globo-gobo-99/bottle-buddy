// Pure, DOM-free brain-state engine shared by the Pi Roam side pane and (next) the TTY subscriber.
import type { ConversationKey } from "@earendil-works/pi-roam/v1/harness";
import type { ConversationInfo, RunState } from "@earendil-works/pi-roam/v1/sessions";

export const GOBLIN_MOODS = ["idle", "thinking", "tools", "compacting", "working", "failed", "stopped"] as const;

export type GoblinMood = (typeof GOBLIN_MOODS)[number];

export type GoblinSnapshot = {
	readonly mood: GoblinMood;
	readonly caption: string;
	readonly tools: readonly string[];
	readonly rounds: number;
	readonly startedAt: number | null;
	readonly modelLabel: string | null;
	readonly reason: string | null;
	readonly viewers: number;
};

export function moodFromRun(run: RunState | undefined): {
	mood: GoblinMood;
	caption: string;
	tools: readonly string[];
	rounds: number;
	startedAt: number | null;
	reason: string | null;
} {
	if (!run || run.kind === "idle") {
		return { mood: "idle", caption: "Chilling in the bottle", tools: [], rounds: 0, startedAt: null, reason: null };
	}
	if (run.kind === "failed") {
		return {
			mood: "failed",
			caption: "Magic smoke escaped",
			tools: [],
			rounds: 0,
			startedAt: null,
			reason: run.detail ?? run.reason,
		};
	}
	if (run.kind === "stopped") {
		return {
			mood: "stopped",
			caption: "Halted — holding position",
			tools: [],
			rounds: 0,
			startedAt: null,
			reason: run.reason ?? null,
		};
	}
	// run.kind === "busy"
	const work = run.work;
	const rounds = work?.rounds ?? 0;
	const startedAt = work?.startedAt ?? null;
	const step = work?.step;
	if (!step || step.kind === "working") {
		return { mood: "working", caption: "Tinkering…", tools: [], rounds, startedAt, reason: null };
	}
	if (step.kind === "thinking") {
		return { mood: "thinking", caption: "Gears turning…", tools: [], rounds, startedAt, reason: null };
	}
	if (step.kind === "compacting") {
		return { mood: "compacting", caption: "Cramming context into a box…", tools: [], rounds, startedAt, reason: null };
	}
	// step.kind === "tools"
	const names = step.names;
	const summary = names.length > 0 ? `Running ${names.slice(0, 2).join(", ")}` : "Wielding tools…";
	return { mood: "tools", caption: summary, tools: names, rounds, startedAt, reason: null };
}

export function deriveGoblinState(
	conversations: readonly ConversationInfo[],
	targetConversation: ConversationKey | null | undefined,
	viewers: number,
): GoblinSnapshot {
	const conv =
		(targetConversation !== null && targetConversation !== undefined
			? conversations.find((c) => c.conversation === targetConversation)
			: undefined) ?? conversations[0];

	const base = moodFromRun(conv?.run);
	// Pi Roam's provider field can be a provider UUID; keep the human-readable model id crisp.
	const modelLabel = conv?.model ? conv.model.model : null;
	const caption = base.mood === "idle" && viewers === 0 ? "Nobody watching — lounging" : base.caption;
	return {
		...base,
		caption,
		modelLabel,
		viewers,
	};
}

export function previewSnapshot(mood: GoblinMood, viewers: number): GoblinSnapshot {
	switch (mood) {
		case "idle":
			return {
				mood: "idle",
				caption: "Preview: Chilling in the bottle",
				tools: [],
				rounds: 0,
				startedAt: null,
				modelLabel: "preview",
				reason: null,
				viewers,
			};
		case "thinking":
			return {
				mood: "thinking",
				caption: "Preview: Gears turning…",
				tools: [],
				rounds: 2,
				startedAt: Date.now(),
				modelLabel: "preview",
				reason: null,
				viewers,
			};
		case "tools":
			return {
				mood: "tools",
				caption: "Preview: Running bash, read",
				tools: ["bash", "read"],
				rounds: 4,
				startedAt: Date.now(),
				modelLabel: "preview",
				reason: null,
				viewers,
			};
		case "compacting":
			return {
				mood: "compacting",
				caption: "Preview: Cramming context into a box…",
				tools: [],
				rounds: 7,
				startedAt: Date.now(),
				modelLabel: "preview",
				reason: null,
				viewers,
			};
		case "working":
			return {
				mood: "working",
				caption: "Preview: Tinkering…",
				tools: [],
				rounds: 1,
				startedAt: Date.now(),
				modelLabel: "preview",
				reason: null,
				viewers,
			};
		case "failed":
			return {
				mood: "failed",
				caption: "Preview: Magic smoke escaped",
				tools: [],
				rounds: 3,
				startedAt: null,
				modelLabel: "preview",
				reason: "Simulated fault injection",
				viewers,
			};
		case "stopped":
			return {
				mood: "stopped",
				caption: "Preview: Halted — holding position",
				tools: [],
				rounds: 1,
				startedAt: null,
				modelLabel: "preview",
				reason: "User pressed Stop",
				viewers,
			};
	}
}
