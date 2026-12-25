// Bottle-Buddy side pane: subscribes live to AgentKind + SessionPresence and renders either
// the built-in animated SVG goblin or any local sprite pack from ~/.config/goblin-packs/.
import { Button, Stack, Text } from "@earendil-works/elanor-react";
import type { SessionId } from "@earendil-works/pi-roam/v1";
import type { ConversationKey } from "@earendil-works/pi-roam/v1/harness";
import { SessionPresence } from "@earendil-works/pi-roam/v1/sessions";
import { ErrorLine, NotAvailable, useAction, useHeld, useMessages } from "@earendil-works/pi-roam/v1/web";
import { useSessionAgent } from "@earendil-works/pi-roam/v1/web/sessions";
import type { SidePartProps } from "@earendil-works/pi-roam/v1/web/transcript";
import { useEffect, useMemo, useState } from "react";
import { GoblinEmotes, GoblinPacks } from "./contract.ts";
import { GoblinSvg } from "./goblin-svg.tsx";
import { messages } from "./messages.ts";
import { deriveGoblinState, GOBLIN_MOODS, type GoblinMood, previewSnapshot } from "./state.ts";

const AGENT_READ = ["conversations", "main"] as const;
const PRESENCE_READ = ["count"] as const;
const EMOTE_READ = ["emote"] as const;
const EMPTY_PARAMS = {} as const;
const NO_READ = [] as const;
const BUILTIN_PACK = "__builtin__";
const PACK_STORAGE_KEY = "bottle.buddy.selectedPack";

function readSavedPack(): string {
	try {
		return globalThis.localStorage?.getItem(PACK_STORAGE_KEY) || BUILTIN_PACK;
	} catch {
		return BUILTIN_PACK;
	}
}

type PackOption = { readonly id: string; readonly name: string; readonly moods: readonly string[] };

export function GoblinPaneView({ session, conversation }: SidePartProps<undefined>) {
	return <GoblinStage bound={conversation} key={session} session={session} />;
}

function GoblinStage({ session, bound }: { readonly session: SessionId; readonly bound: ConversationKey }) {
	const { t } = useMessages(messages);
	const agent = useSessionAgent(session, AGENT_READ);
	const presenceParams = useMemo(() => ({ session }), [session]);
	const presence = useHeld(SessionPresence, presenceParams, PRESENCE_READ);
	const emoteHold = useHeld(GoblinEmotes, presenceParams, EMOTE_READ);
	const activeEmote = emoteHold.kind === "ready" ? emoteHold.held.data.emote : null;
	const packsHold = useHeld(GoblinPacks, EMPTY_PARAMS, NO_READ);
	const packsApi = packsHold.kind === "ready" ? packsHold.held.plain : undefined;
	const packAction = useAction();
	const spriteAction = useAction();
	const propAction = useAction();

	const [previewMood, setPreviewMood] = useState<GoblinMood | null>(null);
	const [packs, setPacks] = useState<readonly PackOption[]>([]);
	const [selectedPack, setSelectedPack] = useState<string>(readSavedPack);
	const [spriteUrl, setSpriteUrl] = useState<string | null>(null);
	const [pipUrl, setPipUrl] = useState<string | null>(null);

	const choosePack = (id: string) => {
		setSelectedPack(id);
		try {
			globalThis.localStorage?.setItem(PACK_STORAGE_KEY, id);
		} catch {
			// Ignore storage errors in private browsing
		}
	};

	// Discover optional local sprite packs from ~/.config/goblin-packs/
	useEffect(() => {
		if (!packsApi) return;
		let alive = true;
		void (async () => {
			const res = await packAction.run((ctx) => packsApi.listPacks({}, ctx));
			if (alive && res.kind === "done") {
				setPacks(res.value.packs);
			}
		})();
		return () => {
			alive = false;
		};
	}, [packsApi]);

	const viewers = presence.kind === "ready" ? presence.held.data.count : 1;

	const liveSnapshot = useMemo(() => {
		if (agent.kind !== "ready") return null;
		const target = bound ?? agent.held.data.main;
		const base = deriveGoblinState(agent.held.data.conversations.rows, target, viewers);
		if (activeEmote?.mood && (GOBLIN_MOODS as readonly string[]).includes(activeEmote.mood)) {
			return { ...base, mood: activeEmote.mood as GoblinMood };
		}
		return base;
	}, [agent, bound, viewers, activeEmote]);

	const snapshot = previewMood !== null ? previewSnapshot(previewMood, viewers) : liveSnapshot;
	const activeMood = snapshot?.mood ?? "idle";
	const bubbleText = previewMood === null ? (activeEmote?.bubble ?? null) : null;
	const pipProp = previewMood === null ? (activeEmote?.pip ?? null) : null;
	const speakerLabel = previewMood === null ? (activeEmote?.speaker ?? null) : null;
	const effectivePack =
		previewMood === null && activeEmote?.pack && packs.some((p) => p.id === activeEmote.pack)
			? activeEmote.pack
			: selectedPack;

	// Load sprite image when a local pack is selected (or overridden by active speaker)
	useEffect(() => {
		if (effectivePack === BUILTIN_PACK || !packsApi) {
			setSpriteUrl(null);
			return;
		}
		let alive = true;
		void (async () => {
			const res = await spriteAction.run((ctx) => packsApi.getSprite({ pack: effectivePack, mood: activeMood }, ctx));
			if (alive && res.kind === "done") {
				setSpriteUrl(res.value?.dataUrl ?? null);
			}
		})();
		return () => {
			alive = false;
		};
	}, [effectivePack, activeMood, packsApi]);

	// Load optional PiP prop image when an agent sets `pip`
	useEffect(() => {
		if (!pipProp || effectivePack === BUILTIN_PACK || !packsApi) {
			setPipUrl(null);
			return;
		}
		let alive = true;
		void (async () => {
			const res = await propAction.run((ctx) => packsApi.getProp({ pack: effectivePack, prop: pipProp }, ctx));
			if (alive && res.kind === "done") {
				setPipUrl(res.value?.dataUrl ?? null);
			}
		})();
		return () => {
			alive = false;
		};
	}, [pipProp, effectivePack, packsApi]);

	if (agent.kind === "loading" && previewMood === null) {
		return (
			<div style={{ padding: 16 }}>
				<Text>{t("loading")}</Text>
			</div>
		);
	}
	if (agent.kind === "unavailable" && previewMood === null) {
		return (
			<div style={{ padding: 16 }}>
				<NotAvailable />
				<Text>{agent.why ?? t("noAccess")}</Text>
			</div>
		);
	}
	if (agent.kind === "failed" && previewMood === null) {
		return (
			<div style={{ padding: 16 }}>
				<ErrorLine text={agent.error} />
			</div>
		);
	}

	const shown = snapshot ?? previewSnapshot("idle", viewers);

	return (
		<div
			data-goblin-mood={shown.mood}
			style={{
				padding: 16,
				display: "flex",
				flexDirection: "column",
				alignItems: "center",
				gap: 14,
				height: "100%",
				overflowY: "auto",
			}}
		>
			{/* Stage frame */}
			<div
				style={{
					width: "100%",
					maxWidth: 280,
					display: "flex",
					flexDirection: "column",
					alignItems: "center",
					gap: 10,
				}}
			>
				{pipUrl ? (
					<div
						style={{
							width: "82%",
							padding: "6px 8px",
							borderRadius: 12,
							background: "rgba(15, 23, 42, 0.85)",
							border: "1px solid rgba(148, 163, 184, 0.45)",
							display: "flex",
							flexDirection: "column",
							alignItems: "center",
							gap: 4,
						}}
					>
						<img
							alt={`PiP: ${pipProp ?? ""}`}
							src={pipUrl}
							style={{ maxHeight: 96, maxWidth: "100%", borderRadius: 6, objectFit: "contain" }}
						/>
						<span style={{ fontFamily: "ui-monospace, monospace", fontSize: 10, opacity: 0.78 }}>
							▣ {pipProp}
						</span>
					</div>
				) : null}
				{speakerLabel ? (
					<span
						style={{
							fontFamily: "ui-monospace, monospace",
							fontSize: 11,
							fontWeight: 600,
							padding: "2px 10px",
							borderRadius: 999,
							background: "rgba(56, 189, 248, 0.18)",
							border: "1px solid rgba(56, 189, 248, 0.5)",
						}}
					>
						🗣️ {speakerLabel}
					</span>
				) : null}
				{bubbleText ? (
					<div
						style={{
							width: "100%",
							padding: "8px 12px",
							borderRadius: 12,
							background: "rgba(56, 189, 248, 0.14)",
							border: "1px solid rgba(56, 189, 248, 0.45)",
							fontSize: 13,
							lineHeight: 1.35,
							textAlign: "center",
						}}
					>
						“{bubbleText}”
					</div>
				) : null}
				{spriteUrl ? (
					<img
						alt={`Bottle-Buddy (${shown.mood})`}
						src={spriteUrl}
						style={{
							width: "100%",
							maxWidth: 260,
							borderRadius: 16,
							border: "2px solid rgba(148, 163, 184, 0.35)",
							background: "#0d1b22",
							objectFit: "contain",
						}}
					/>
				) : (
					<GoblinSvg mood={shown.mood} />
				)}

				<Stack gap="small" style={{ width: "100%", textAlign: "center" }}>
					<Text style={{ fontWeight: 600 }}>{shown.caption}</Text>
					{shown.reason ? (
						<Text style={{ fontSize: 12, opacity: 0.78 }}>{shown.reason}</Text>
					) : null}
				</Stack>

				{/* Live tool chips */}
				{shown.tools.length > 0 ? (
					<div style={{ display: "flex", flexWrap: "wrap", gap: 6, justifyContent: "center" }}>
						{shown.tools.map((name) => (
							<span
								key={name}
								style={{
									fontFamily: "ui-monospace, monospace",
									fontSize: 11,
									padding: "2px 8px",
									borderRadius: 999,
									background: "rgba(251, 191, 36, 0.16)",
									border: "1px solid rgba(251, 191, 36, 0.45)",
								}}
							>
								{name}
							</span>
						))}
					</div>
				) : null}

				{/* Compact telemetry line */}
				<div
					style={{
						display: "flex",
						flexWrap: "wrap",
						gap: 10,
						justifyContent: "center",
						fontSize: 11,
						opacity: 0.72,
						fontFamily: "ui-monospace, monospace",
					}}
				>
					<span>mode: {previewMood ? "preview" : "live"}</span>
					{shown.rounds > 0 ? <span>rounds: {shown.rounds}</span> : null}
					<span>here: {shown.viewers}</span>
					{shown.modelLabel ? <span>{shown.modelLabel}</span> : null}
				</div>
			</div>

			{/* Optional local sprite pack selector */}
			{packs.length > 0 ? (
				<div style={{ display: "flex", flexWrap: "wrap", gap: 6, justifyContent: "center", maxWidth: 280 }}>
					<Button
						onClick={() => choosePack(BUILTIN_PACK)}
						size="small"
						variant={selectedPack === BUILTIN_PACK ? "primary" : "ghost"}
					>
						{t("packBuiltin")}
					</Button>
					{packs.map((pack) => (
						<Button
							key={pack.id}
							onClick={() => choosePack(pack.id)}
							size="small"
							variant={selectedPack === pack.id ? "primary" : "ghost"}
						>
							{pack.name}
						</Button>
					))}
				</div>
			) : null}

			{/* Live / Preview mood test strip */}
			<div style={{ display: "flex", flexWrap: "wrap", gap: 4, justifyContent: "center", maxWidth: 280 }}>
				<Button
					onClick={() => setPreviewMood(null)}
					size="small"
					variant={previewMood === null ? "primary" : "ghost"}
				>
					{t("modeLive")}
				</Button>
				{GOBLIN_MOODS.map((m) => (
					<Button
						key={m}
						onClick={() => setPreviewMood(m)}
						size="small"
						variant={previewMood === m ? "primary" : "ghost"}
					>
						{m}
					</Button>
				))}
			</div>
		</div>
	);
}
