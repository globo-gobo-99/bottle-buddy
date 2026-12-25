import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { ConversationKey } from "@earendil-works/pi-roam/v1/harness";
import type { ConversationInfo } from "@earendil-works/pi-roam/v1/sessions";
import { deriveGoblinState, moodFromRun } from "../state.ts";

const MAIN = "main" as ConversationKey;

describe("desk.goblin state engine", () => {
	it("maps RunState variants to goblin moods", () => {
		assert.equal(moodFromRun({ kind: "idle" }).mood, "idle");
		assert.equal(moodFromRun({ kind: "failed", reason: "boom" }).mood, "failed");
		assert.equal(moodFromRun({ kind: "stopped", reason: "user" }).mood, "stopped");
		assert.equal(
			moodFromRun({ kind: "busy", work: { startedAt: 1, rounds: 2, step: { kind: "thinking" } } }).mood,
			"thinking",
		);
		const tools = moodFromRun({
			kind: "busy",
			work: { startedAt: 1, rounds: 3, step: { kind: "tools", names: ["bash", "read"] } },
		});
		assert.equal(tools.mood, "tools");
		assert.deepEqual(tools.tools, ["bash", "read"]);
		assert.equal(
			moodFromRun({ kind: "busy", work: { startedAt: 1, rounds: 4, step: { kind: "compacting" } } }).mood,
			"compacting",
		);
	});

	it("picks the bound conversation and reflects viewer presence", () => {
		const convs: ConversationInfo[] = [
			{
				conversation: MAIN,
				name: "Main",
				model: { provider: "google-ai-ultra", model: "gemini-4-neon" },
				location: null,
				run: { kind: "idle" },
				lastActivityAt: 0 as ConversationInfo["lastActivityAt"],
			},
		];
		const alone = deriveGoblinState(convs, MAIN, 0);
		assert.equal(alone.mood, "idle");
		assert.match(alone.caption, /Nobody watching/);
		assert.equal(alone.modelLabel, "gemini-4-neon");
	});
});
