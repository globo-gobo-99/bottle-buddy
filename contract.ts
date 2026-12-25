// Bottle-Buddy remote contracts:
// 1. GoblinPacks: discovers optional local sprite packs & PiP props (`~/.config/goblin-packs/`)
// 2. GoblinEmotes: live per-session agent emote, speech bubble, and PiP prop state (reactive signal)
import { arr, bool, int, method, nul, obj, opt, PersonId, Server, SessionId, str, union } from "@earendil-works/pi-roam/v1";
import { goblinPlugin } from "./plugin.ts";

export const PackSummary = obj({
	id: str(),
	name: str(),
	moods: arr(str()),
	props: arr(str()),
});

export const SpriteResult = union([
	obj({
		dataUrl: str(),
		label: opt(str()),
	}),
	nul(),
]);

export const GoblinEmote = obj({
	mood: opt(str()),
	bubble: opt(str({ max: 140 })),
	pip: opt(str({ max: 64 })),
	speaker: opt(str({ max: 64 })),
	pack: opt(str({ max: 64 })),
	outfit: opt(str({ max: 64 })),
	bit: opt(str({ max: 64 })),
	expiresAt: int(),
});

export const GoblinEmoteOrNull = union([GoblinEmote, nul()]);

export const GoblinPacks = goblinPlugin.remote("packs", {
	version: 1,
	params: {},
	hostAddress: () => Server(),
	admission: obj({ person: PersonId }),
	state: { ok: bool() },
	methods: {
		listPacks: method(obj({}), obj({ packs: arr(PackSummary) })),
		getSprite: method(obj({ pack: str(), mood: str() }), SpriteResult),
		getProp: method(obj({ pack: str(), prop: str() }), SpriteResult),
	},
});

export const GoblinEmotes = goblinPlugin.remote("emotes", {
	version: 1,
	params: { session: SessionId },
	hostAddress: () => Server(),
	admission: obj({ role: str() }),
	state: { emote: GoblinEmoteOrNull },
	methods: {
		setEmote: method(
			obj({
				mood: opt(str()),
				bubble: opt(str({ max: 140 })),
				pip: opt(str({ max: 64 })),
				speaker: opt(str({ max: 64 })),
				pack: opt(str({ max: 64 })),
				outfit: opt(str({ max: 64 })),
				bit: opt(str({ max: 64 })),
				ttlSeconds: opt(int({ min: 1, max: 300 })),
			}),
			GoblinEmote,
		),
		clearEmote: method(obj({}), nul()),
	},
});
