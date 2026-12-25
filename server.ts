// Bottle-Buddy server facet:
// 1. Serves optional local sprite packs from ~/.config/goblin-packs/ (or BOTTLE_PACKS_DIR).
// 2. Serves live per-session agent emotes & speech bubbles (GoblinEmotes).
// 3. Exposes a loopback-gated JSON brain-state feed at GET /bottle/state (and POST /bottle/emote)
//    for standalone TTY goblin subscribers without waking any idle workers.
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { extname, join, resolve } from "node:path";
import {
	allow,
	constant,
	contribute,
	defineFacet,
	deny,
	type FacetHost,
	idOf,
	PI_WORKSPACE,
	type PiRoamPrincipal,
	SelectionList,
	type SessionId,
	sessionOf,
	ThingsList,
	type WorkspaceId,
} from "@earendil-works/pi-roam/v1";
import {
	Http,
	type HttpRequest,
	type HttpResponse,
	ServerRuntime,
	serveSelections,
} from "@earendil-works/pi-roam/v1/server";
import { AgentKind, SessionPresence, SessionWorkspace } from "@earendil-works/pi-roam/v1/sessions";
import { GoblinEmotes, GoblinPacks } from "./contract.ts";
import { goblinPlugin } from "./plugin.ts";
import { deriveGoblinState, GOBLIN_MOODS, type GoblinMood, type GoblinSnapshot } from "./state.ts";

const NOT_PERSON = deny("bottle.buddy: only a signed-in person may read goblin packs");
const NOT_ALLOWED = deny("bottle.buddy: sign-in or session worker required");
const MAX_SPRITE_BYTES = 4 * 1024 * 1024;
const SAFE_PACK_ID = /^[a-zA-Z0-9._-]+$/;

type PackManifest = {
	name?: string;
	sprites?: Record<string, string>;
	props?: Record<string, string>;
};

type EmoteRecord = {
	readonly mood?: string;
	readonly bubble?: string;
	readonly pip?: string;
	readonly speaker?: string;
	readonly pack?: string;
	readonly outfit?: string;
	readonly bit?: string;
	readonly expiresAt: number;
};

const LiveSessions = goblinPlugin.selection("live-sessions", {
	kinds: [SessionWorkspace],
	depth: "everything",
	sort: [],
});

const GOBLIN_FEED_SCREEN = goblinPlugin.id("tty-feed");

const MOOD_PRIORITY: Record<GoblinMood, number> = {
	tools: 6,
	thinking: 5,
	compacting: 4,
	working: 3,
	failed: 2,
	stopped: 1,
	idle: 0,
};

type SessionGoblinEntry = GoblinSnapshot & {
	readonly session: string;
	readonly name: string;
	readonly lastActivityAt: number;
	readonly thinking: string | null;
	readonly subagentTier: "heavy" | "mid" | "fast" | null;
	readonly bubble: string | null;
	readonly pip: string | null;
	readonly speaker: string | null;
	readonly pack: string | null;
	readonly outfit: string | null;
	readonly bit: string | null;
};

function classifyModelTier(modelName: string | null | undefined): "heavy" | "mid" | "fast" {
	const m = (modelName ?? "").toLowerCase();
	if (/\b(carbon|opus|pro|o1|o3|r1|max|ultra|405b|large)\b/.test(m)) return "heavy";
	if (/\b(flash|lite|mini|haiku|nano|hydrogen|small|tiny|fast|7b|8b)\b/.test(m)) return "fast";
	return "mid";
}

// In-memory ephemeral emote store (keyed by session id, automatic TTL expiry + reactive subscribers)
const emoteRecords = new Map<string, EmoteRecord>();
const emoteTimers = new Map<string, ReturnType<typeof setTimeout>>();
const emoteListeners = new Map<string, Set<(val: EmoteRecord | null) => void>>();
let lastActiveSessionId: string | null = null;
let focusedSessionId: string | null = null;

function notifyEmote(session: string, value: EmoteRecord | null): void {
	for (const fn of emoteListeners.get(session) ?? []) {
		fn(value);
	}
}

function readActiveEmote(session: string): EmoteRecord | null {
	const val = emoteRecords.get(session) ?? null;
	if (!val) return null;
	if (val.expiresAt <= Date.now()) {
		emoteRecords.delete(session);
		notifyEmote(session, null);
		return null;
	}
	return val;
}

function writeEmote(
	session: string,
	mood: string | undefined,
	bubble: string | undefined,
	pip: string | undefined,
	ttlSeconds = 45,
	speaker?: string,
	pack?: string,
	outfit?: string,
	bit?: string,
): EmoteRecord {
	const validMood = mood && (GOBLIN_MOODS as readonly string[]).includes(mood) ? mood : undefined;
	const cleanBubble = bubble?.trim().slice(0, 140) || undefined;
	const cleanPip = pip?.trim().slice(0, 64) || undefined;
	const cleanSpeaker = speaker?.trim().slice(0, 64) || undefined;
	const cleanPack = pack?.trim().slice(0, 64) || undefined;
	const cleanOutfit = outfit?.trim().slice(0, 64) || undefined;
	const cleanBit = bit?.trim().slice(0, 64) || undefined;
	const ttlMs = Math.max(1, Math.min(300, ttlSeconds)) * 1000;
	const record: EmoteRecord = {
		...(validMood ? { mood: validMood } : {}),
		...(cleanBubble ? { bubble: cleanBubble } : {}),
		...(cleanPip ? { pip: cleanPip } : {}),
		...(cleanSpeaker ? { speaker: cleanSpeaker } : {}),
		...(cleanPack && SAFE_PACK_ID.test(cleanPack) ? { pack: cleanPack } : {}),
		...(cleanOutfit && SAFE_PACK_ID.test(cleanOutfit) ? { outfit: cleanOutfit } : {}),
		...(cleanBit && SAFE_PACK_ID.test(cleanBit) ? { bit: cleanBit } : {}),
		expiresAt: Date.now() + ttlMs,
	};
	emoteRecords.set(session, record);
	notifyEmote(session, record);
	const prevTimer = emoteTimers.get(session);
	if (prevTimer) clearTimeout(prevTimer);
	emoteTimers.set(
		session,
		setTimeout(() => {
			if (emoteRecords.get(session)?.expiresAt === record.expiresAt) {
				emoteRecords.delete(session);
				notifyEmote(session, null);
			}
			emoteTimers.delete(session);
		}, ttlMs),
	);
	return record;
}

function clearEmote(session: string): void {
	const prevTimer = emoteTimers.get(session);
	if (prevTimer) {
		clearTimeout(prevTimer);
		emoteTimers.delete(session);
	}
	emoteRecords.delete(session);
	notifyEmote(session, null);
}

function packsRoot(): string {
	const envDir = process.env.BOTTLE_PACKS_DIR ?? process.env.GOBLIN_PACKS_DIR;
	if (envDir) return resolve(envDir);
	const unifiedDir = join(homedir(), ".config", "bottle", "packs");
	if (existsSync(unifiedDir)) return unifiedDir;
	const bottleDir = join(homedir(), ".config", "bottle-packs");
	if (existsSync(bottleDir)) return bottleDir;
	return join(homedir(), ".config", "goblin-packs");
}

function mimeForExt(ext: string): string | null {
	switch (ext.toLowerCase()) {
		case ".png":
			return "image/png";
		case ".webp":
			return "image/webp";
		case ".gif":
			return "image/gif";
		case ".jpg":
		case ".jpeg":
			return "image/jpeg";
		case ".svg":
			return "image/svg+xml";
		default:
			return null;
	}
}

function readPackManifest(packDir: string): PackManifest | null {
	const manifestPath = join(packDir, "pack.json");
	if (!existsSync(manifestPath)) return null;
	try {
		const parsed = JSON.parse(readFileSync(manifestPath, "utf8")) as PackManifest;
		if (!parsed || typeof parsed !== "object") return null;
		return parsed;
	} catch {
		return null;
	}
}

function listLocalPacks(): { id: string; name: string; moods: string[]; props: string[] }[] {
	const root = packsRoot();
	if (!existsSync(root)) return [];
	const out: { id: string; name: string; moods: string[]; props: string[] }[] = [];
	for (const entry of readdirSync(root)) {
		if (!SAFE_PACK_ID.test(entry)) continue;
		const dir = join(root, entry);
		try {
			if (!statSync(dir).isDirectory()) continue;
		} catch {
			continue;
		}
		const manifest = readPackManifest(dir);
		if (!manifest?.sprites) continue;
		const moods = Object.keys(manifest.sprites).filter((k) => typeof manifest.sprites?.[k] === "string");
		if (moods.length === 0) continue;
		const props = manifest.props
			? Object.keys(manifest.props).filter((k) => typeof manifest.props?.[k] === "string")
			: [];
		out.push({ id: entry, name: manifest.name?.trim() || entry, moods, props });
	}
	return out.sort((a, b) => a.name.localeCompare(b.name));
}

function resolveSpriteFile(packDir: string, relOrAbs: string): string | null {
	const candidate = resolve(packDir, relOrAbs);
	if (!existsSync(candidate)) return null;
	try {
		const st = statSync(candidate);
		if (!st.isFile() || st.size > MAX_SPRITE_BYTES) return null;
	} catch {
		return null;
	}
	return candidate;
}

function isLoopbackAddress(addr: string): boolean {
	return addr === "127.0.0.1" || addr === "::1" || addr === "::ffff:127.0.0.1" || addr.startsWith("127.");
}

function authorizeFeedRequest(request: HttpRequest): boolean {
	const configuredToken = process.env.BOTTLE_STREAM_TOKEN?.trim();
	const authHeader = request.headers.get("authorization") ?? "";
	if (configuredToken && authHeader === `Bearer ${configuredToken}`) {
		return true;
	}
	// Default security posture: direct loopback-only (never forwarded through a proxy).
	if (request.headers.get("x-forwarded-for")) return false;
	const remote = request.remoteAddress ?? "";
	return remote !== "" && isLoopbackAddress(remote);
}

function pickActiveSession(entries: readonly SessionGoblinEntry[], askedSession: string | null): SessionGoblinEntry | null {
	if (entries.length === 0) return null;
	if (askedSession) {
		const exact = entries.find((e) => e.session === askedSession || e.name === askedSession);
		if (exact) return exact;
	}
	if (focusedSessionId) {
		const focused = entries.find((e) => e.session === focusedSessionId);
		if (focused) return focused;
	}
	const sorted = [...entries].sort((a, b) => {
		const mp = MOOD_PRIORITY[b.mood] - MOOD_PRIORITY[a.mood];
		if (mp !== 0) return mp;
		if (Boolean(b.bubble) !== Boolean(a.bubble)) return b.bubble ? 1 : -1;
		if (b.viewers !== a.viewers) return b.viewers - a.viewers;
		return b.lastActivityAt - a.lastActivityAt;
	});
	return sorted[0] ?? null;
}

function serveGoblinHttp(host: FacetHost<PiRoamPrincipal>): void {
	serveSelections(host, [LiveSessions]);
	contribute(host, goblinPlugin.id("http-feed"), (self) => {
		const runtime = self.registry(ServerRuntime);
		self.contribute(Http, {
			routes: {
				"GET /bottle/state": {
					public: true,
					handler: async (request, ctx): Promise<HttpResponse> => {
						if (!authorizeFeedRequest(request)) {
							return { kind: "error", status: 403, message: "bottle.buddy: loopback or bearer token required" };
						}
						const askedSession = request.query.get("session");
						const serverHost = runtime.value?.host;
						if (!serverHost) {
							return { kind: "json", value: { ok: true, ts: Date.now(), active: null, sessions: [] } };
						}
						const sessions: SessionGoblinEntry[] = [];
						await serverHost.root(async (root) => {
							const listObj = await root.get(SelectionList, {
								screen: GOBLIN_FEED_SCREEN,
								selection: LiveSessions.name,
								workspace: PI_WORKSPACE,
							});
							const watched = await listObj.list.watch(ctx);
							watched.start(async () => {});
							try {
								const rows = watched.value.rows;
								for (const row of rows) {
									const session = sessionOf(row.row as WorkspaceId);
									try {
										const things = await root.get(ThingsList, { workspace: session, kind: AgentKind.name, from: "" });
										const tWatch = await things.list.watch(ctx);
										tWatch.start(async () => {});
										const own = tWatch.value.rows.find((r) => r.from === null);
										await tWatch.stop();
										if (!own) continue;

										const thing = idOf(AgentKind, own);
										const agent = await root.get(AgentKind.contract, { workspace: session, thing });
										const convWatch = await agent.conversations.watch(ctx);
										convWatch.start(async () => {});
										let viewers = 0;
										try {
											const pres = await root.get(SessionPresence, { session });
											const presWatch = await pres.count.watch(ctx);
											presWatch.start(async () => {});
											viewers = presWatch.value;
											await presWatch.stop();
										} catch {
											viewers = 0;
										}
										const convs = convWatch.value.rows;
										const mainKey = agent.main.value;
										let subagentTier: "heavy" | "mid" | "fast" | null = null;
										try {
											const subWatch = await agent.subagents.watch(ctx);
											subWatch.start(async () => {});
											const busySub = subWatch.value.rows.find((s) => s.run.kind === "busy");
											if (busySub) subagentTier = classifyModelTier(busySub.model?.model);
											await subWatch.stop();
										} catch {
											subagentTier = null;
										}
										const snap = deriveGoblinState(convs, mainKey, viewers);
										const primary = convs.find((c) => c.conversation === mainKey) ?? convs[0];
										const emote = readActiveEmote(session);
										const effectiveMood =
											emote?.mood && (GOBLIN_MOODS as readonly string[]).includes(emote.mood)
												? (emote.mood as GoblinMood)
												: snap.mood;
										sessions.push({
											...snap,
											mood: effectiveMood,
											thinking: primary?.model?.thinking ?? null,
											subagentTier,
											bubble: emote?.bubble ?? null,
											pip: emote?.pip ?? null,
											speaker: emote?.speaker ?? null,
											pack: emote?.pack ?? null,
											outfit: emote?.outfit ?? null,
											bit: emote?.bit ?? null,
											session,
											name: row.name || primary?.name || session.slice(0, 8),
											lastActivityAt: primary?.lastActivityAt ?? 0,
										});
										await convWatch.stop();
									} catch {
										// Skip unreadable or archived sessions cleanly
									}
								}
							} finally {
								await watched.stop();
							}
						}, ctx);

						const active = pickActiveSession(sessions, askedSession);
						if (active) lastActiveSessionId = active.session;
						return {
							kind: "json",
							headers: { "cache-control": "no-store" },
							value: {
								ok: true,
								ts: Date.now(),
								active,
								sessions,
							},
						};
					},
				},
				"POST /bottle/focus": {
					public: true,
					handler: async (request): Promise<HttpResponse> => {
						if (!authorizeFeedRequest(request)) {
							return { kind: "error", status: 403, message: "bottle.buddy: loopback or bearer token required" };
						}
						const body = (await request.json(4096)) as { session?: string; clear?: boolean } | null;
						if (body?.clear) {
							focusedSessionId = null;
							return { kind: "json", value: { ok: true, focused: null } };
						}
						const s = typeof body?.session === "string" ? body.session.trim() : "";
						focusedSessionId = s || null;
						if (focusedSessionId) lastActiveSessionId = focusedSessionId;
						return { kind: "json", value: { ok: true, focused: focusedSessionId } };
					},
				},
				"POST /bottle/emote": {
					public: true,
					handler: async (request): Promise<HttpResponse> => {
						if (!authorizeFeedRequest(request)) {
							return { kind: "error", status: 403, message: "bottle.buddy: loopback or bearer token required" };
						}
						const body = (await request.json(4096)) as {
							session?: string;
							mood?: string;
							bubble?: string;
							pip?: string;
							speaker?: string;
							pack?: string;
							outfit?: string;
							bit?: string;
							ttlSeconds?: number;
							clear?: boolean;
						} | null;
						const asked = typeof body?.session === "string" ? body.session.trim() : "active";
						const targets: string[] =
							asked === "active" || asked === ""
								? lastActiveSessionId
									? [lastActiveSessionId]
									: [...emoteListeners.keys()]
								: [asked];
						if (targets.length === 0) {
							return { kind: "json", value: { ok: true, skipped: "no active session yet" } };
						}
						if (body?.clear) {
							for (const s of targets) clearEmote(s);
							return { kind: "json", value: { ok: true, cleared: true } };
						}
						let emote: EmoteRecord | null = null;
						for (const s of targets) {
							emote = writeEmote(
								s,
								body?.mood,
								body?.bubble,
								body?.pip,
								body?.ttlSeconds ?? 45,
								body?.speaker,
								body?.pack,
								body?.outfit,
								body?.bit,
							);
						}
						return { kind: "json", value: { ok: true, emote } };
					},
				},
			},
		});
	});
}

export default defineFacet((host) => {
	serveGoblinHttp(host);

	host.serve(
		GoblinEmotes,
		({ session }, _principal, _admitted, self) => {
			const sig = self.writable<EmoteRecord | null>(readActiveEmote(session));
			let set = emoteListeners.get(session);
			if (!set) {
				set = new Set();
				emoteListeners.set(session, set);
			}
			const onUpdate = (val: EmoteRecord | null) => {
				try {
					sig.set(val);
				} catch {
					set?.delete(onUpdate);
				}
			};
			set.add(onUpdate);
			lastActiveSessionId = session;
			return {
				emote: self.derive([sig], ([v]) => v),
				setEmote: async ({ mood, bubble, pip, speaker, pack, outfit, bit, ttlSeconds }) =>
					writeEmote(session, mood, bubble, pip, ttlSeconds ?? 45, speaker, pack, outfit, bit),
				clearEmote: async () => {
					clearEmote(session);
					return null;
				},
			};
		},
		{
			admit: ({ session }, principal) => {
				if (principal.kind === "person") return constant(allow({ role: "person" }));
				if (principal.kind === "worker" && principal.session === session) {
					return constant(allow({ role: "worker" }));
				}
				return constant(NOT_ALLOWED);
			},
		},
	);

	host.serve(
		GoblinPacks,
		() => ({
			ok: constant(true),
			listPacks: async () => ({ packs: listLocalPacks() }),
			getSprite: async ({ pack, mood }) => {
				if (!SAFE_PACK_ID.test(pack)) return null;
				const packDir = join(packsRoot(), pack);
				const manifest = readPackManifest(packDir);
				const sprites = manifest?.sprites;
				if (!sprites) return null;
				const target = sprites[mood] ?? sprites.idle;
				if (!target) return null;
				const filePath = resolveSpriteFile(packDir, target);
				if (!filePath) return null;
				const mime = mimeForExt(extname(filePath));
				if (!mime) return null;
				const base64 = readFileSync(filePath).toString("base64");
				return {
					dataUrl: `data:${mime};base64,${base64}`,
					label: manifest.name ?? pack,
				};
			},
			getProp: async ({ pack, prop }) => {
				if (!SAFE_PACK_ID.test(pack)) return null;
				const packDir = join(packsRoot(), pack);
				const manifest = readPackManifest(packDir);
				const target = manifest?.props?.[prop];
				if (!target) return null;
				const filePath = resolveSpriteFile(packDir, target);
				if (!filePath) return null;
				const mime = mimeForExt(extname(filePath));
				if (!mime) return null;
				const base64 = readFileSync(filePath).toString("base64");
				return {
					dataUrl: `data:${mime};base64,${base64}`,
					label: prop,
				};
			},
		}),
		{
			admit: (_params, principal) =>
				constant(principal.kind === "person" ? allow({ person: principal.person }) : NOT_PERSON),
		},
	);
});
