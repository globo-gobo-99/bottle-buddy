// Bottle-Buddy worker facet: exposes `bottle__buddy__emote` so any session agent can
// deliberately override its Bottle-Buddy pose or show a short speech bubble in both
// the Pi Roam side pane and any subscribed TTY goblin.
import { bool, contribute, defineFacet, int, nul, obj, opt, str, union } from "@earendil-works/pi-roam/v1";
import { chord, defineExtension, WorkerRuntime } from "@earendil-works/pi-roam/v1/worker";
import { answered, defineTool, HarnessPlugins } from "@earendil-works/pi-roam/v1/worker/harness";
import { GoblinEmotes } from "./contract.ts";
import { goblinPlugin } from "./plugin.ts";

export default defineFacet((host) => {
	contribute(host, goblinPlugin.id("worker-tools"), (part) => {
		const runtime = part.registry(WorkerRuntime);
		const emoteTool = defineTool({
			name: "bottle__buddy__emote",
			description:
				"Set an optional temporary mood pose (idle, thinking, tools, compacting, working, failed, stopped), " +
				"short speech bubble (<=140 chars), and/or PiP prop key from the active sprite pack's `props` map " +
				"on the session's Bottle-Buddy companion.",
			parameters: obj({
				mood: opt(str({ max: 32 })),
				bubble: opt(str({ max: 140 })),
				pip: opt(str({ max: 64 })),
				ttlSeconds: opt(int({ min: 1, max: 300 })),
			}),
			structuredOutputSchema: obj({
				ok: bool(),
				mood: str(),
				bubble: union([str(), nul()]),
				pip: union([str(), nul()]),
			}),
			execute: async (args, _api, context) => {
				const session = runtime.value?.session;
				if (!session) {
					return answered({ ok: false, mood: "idle", bubble: "No active session runtime.", pip: null });
				}
				const result = await chord(
					async (ctx) => (await ctx.get(GoblinEmotes, { session })).setEmote(args, ctx),
					context,
				);
				return answered({
					ok: true,
					mood: result.mood ?? "auto",
					bubble: result.bubble ?? null,
					pip: result.pip ?? null,
				});
			},
		});

		part.contribute(HarnessPlugins, [
			defineExtension({
				name: goblinPlugin.id("emote"),
				tools: [emoteTool],
			}),
		]);
	});
});
