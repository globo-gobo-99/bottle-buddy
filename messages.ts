// Bottle-Buddy UI strings.

import { goblinPlugin } from "./plugin.ts";

export const messages = goblinPlugin.messages({
	en: {
		title: "Bottle-Buddy",
		packBuiltin: "Built-in Buddy",
		modeLive: "Live",
		loading: "Waking your Bottle-Buddy…",
		noAccess: "This session's Bottle-Buddy is behind a closed door.",
	},
	de: {
		title: "Bottle-Buddy",
		packBuiltin: "Standard-Buddy",
		modeLive: "Live",
		loading: "Goblin wacht auf…",
		noAccess: "Der Goblin dieser Sitzung ist nicht erreichbar.",
	},
});
