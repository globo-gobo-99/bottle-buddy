#!/usr/bin/env node
// Standalone, character-agnostic TTY Bottle-Buddy subscriber for Pi Roam's `desk.goblin` plugin.
// Zero dependencies, pure Node ESM. Subscribes to GET /bottle/state on localhost.
//
// Usage:
//   node cli/bottle-buddy.mjs [--url http://127.0.0.1:8799/bottle/state] [--session <id>] [--interval 400] [--once]

const MOODS = ["idle", "thinking", "tools", "compacting", "working", "failed", "stopped"];

const THEME = {
	idle: { fg: "\x1b[38;2;94;234;212m", label: "IDLE" },
	thinking: { fg: "\x1b[38;2;56;189;248m", label: "THINKING" },
	tools: { fg: "\x1b[38;2;251;191;36m", label: "TOOLS" },
	compacting: { fg: "\x1b[38;2;192;132;252m", label: "COMPACTING" },
	working: { fg: "\x1b[38;2;52;211;153m", label: "WORKING" },
	failed: { fg: "\x1b[38;2;251;113;133m", label: "FAILED" },
	stopped: { fg: "\x1b[38;2;148;163;184m", label: "STOPPED" },
};

const RST = "\x1b[0m";
const DIM = "\x1b[2m";
const BOLD = "\x1b[1m";
const GREEN = "\x1b[38;2;120;194;87m";
const DARK = "\x1b[38;2;100;116;139m";

function parseArgs(argv) {
	const opts = {
		url: process.env.BOTTLE_STATE_URL ?? "http://127.0.0.1:8799/bottle/state",
		session: process.env.BOTTLE_SESSION ?? "",
		token: process.env.BOTTLE_STREAM_TOKEN ?? "",
		interval: 450,
		once: false,
	};
	for (let i = 0; i < argv.length; i++) {
		const a = argv[i];
		if (a === "--url" && argv[i + 1]) opts.url = argv[++i];
		else if (a === "--session" && argv[i + 1]) opts.session = argv[++i];
		else if (a === "--token" && argv[i + 1]) opts.token = argv[++i];
		else if (a === "--interval" && argv[i + 1]) opts.interval = Math.max(150, Number(argv[++i]) || 450);
		else if (a === "--once") opts.once = true;
	}
	return opts;
}

function goblinArt(mood, tick) {
	const blink = tick % 14 === 0 && mood !== "failed";
	const bounce = (mood === "tools" || mood === "compacting") && tick % 2 === 1;
	const spin = ["◐", "◓", "◑", "◒"][tick % 4];
	const zzz = tick % 4 < 2 ? "z Z" : " Zz";
	const sparks = tick % 2 === 0 ? "✦   ✧" : "✧   ✦";
	const smoke = tick % 2 === 0 ? "∿ ∿" : " ∿ ";

	const eyes =
		mood === "failed"
			? "X   X"
			: blink
				? "-   -"
				: mood === "thinking"
					? "◔   ◔"
					: mood === "tools"
						? "◉   ◉"
						: mood === "compacting"
							? ">   <"
							: "●   ●";

	const mouth =
		mood === "idle"
			? "╰─╯"
			: mood === "thinking"
				? " ◡ "
				: mood === "tools"
					? "▀▄▀"
					: mood === "compacting"
						? "﹏﹏"
						: mood === "failed"
							? "╭─╮"
							: mood === "stopped"
								? "───"
								: "╰─╯";

	const prop =
		mood === "thinking"
			? `  ${spin}`
			: mood === "idle"
				? `${zzz}`
				: mood === "failed"
					? `${smoke}`
					: mood === "tools"
						? `${sparks}`
						: mood === "compacting"
							? "[▤]"
							: "   ";

	const earL = mood === "failed" || mood === "stopped" ? "◢" : "◥";
	const earR = mood === "failed" || mood === "stopped" ? "◣" : "◤";

	const lines = [
		`       ╭─────╮   ${prop}`,
		`     ${earL}─┤ ${eyes} ├─${earR}`,
		`       │  ${mouth}  │`,
		`      ╭┴─────┴╮`,
		mood === "tools" ? `     ╭┤ ⌨⌨⌨⌨⌨ ├╮` : `     ╭┤  ╲ ╱  ├╮`,
	];
	if (bounce) lines.unshift("");
	return lines;
}

function clip(str, max) {
	if (max <= 1) return "";
	return str.length <= max ? str : `${str.slice(0, max - 1)}…`;
}

function render(state, opts) {
	const cols = Math.max(28, process.stdout.columns || 48);
	const inner = Math.min(cols - 4, 46);
	const mood = state.mood && THEME[state.mood] ? state.mood : "idle";
	const theme = THEME[mood];

	const bar = "─".repeat(inner);
	const pad = (text) => {
		const raw = clip(text, inner - 2);
		return raw + " ".repeat(Math.max(0, inner - 2 - raw.length));
	};

	const art = goblinArt(mood, state.tick);
	const out = [];
	out.push(`${theme.fg}╭${bar}╮${RST}`);
	const header = `● ${theme.label}${state.preview ? " (PREVIEW)" : ""}`;
	out.push(`${theme.fg}│${RST} ${theme.fg}${BOLD}${pad(header)}${RST} ${theme.fg}│${RST}`);
	out.push(`${theme.fg}├${bar}┤${RST}`);

	for (const line of art) {
		const centered = " ".repeat(Math.max(0, Math.floor((inner - 2 - line.length) / 2))) + line;
		out.push(`${theme.fg}│${RST} ${GREEN}${pad(centered)}${RST} ${theme.fg}│${RST}`);
	}

	out.push(`${theme.fg}├${bar}┤${RST}`);
	out.push(`${theme.fg}│${RST} ${BOLD}${pad(state.caption || "Chilling in the bottle")}${RST} ${theme.fg}│${RST}`);

	if (state.tools?.length) {
		const chips = `tools: ${state.tools.join(", ")}`;
		out.push(`${theme.fg}│${RST} ${theme.fg}${pad(chips)}${RST} ${theme.fg}│${RST}`);
	}
	if (state.reason) {
		out.push(`${theme.fg}│${RST} ${DIM}${pad(state.reason)}${RST} ${theme.fg}│${RST}`);
	}

	const metaParts = [
		state.sessionName ? `sess:${state.sessionName}` : null,
		state.modelLabel ? state.modelLabel : null,
		state.rounds > 0 ? `r:${state.rounds}` : null,
		`here:${state.viewers ?? 0}`,
	].filter(Boolean);
	out.push(`${theme.fg}│${RST} ${DARK}${pad(metaParts.join(" · "))}${RST} ${theme.fg}│${RST}`);

	if (state.error) {
		out.push(`${theme.fg}│${RST} \x1b[38;2;251;113;133m${pad(`feed: ${state.error}`)}${RST} ${theme.fg}│${RST}`);
	}

	out.push(`${theme.fg}╰${bar}╯${RST}`);
	if (!opts.once) {
		out.push(`${DARK} [p] preview  [s] session  [a] auto  [q] quit${RST}`);
	}
	return out.join("\n");
}

async function fetchFeed(opts, pinnedSession) {
	const u = new URL(opts.url);
	if (pinnedSession) u.searchParams.set("session", pinnedSession);
	const headers = {};
	if (opts.token) headers.Authorization = `Bearer ${opts.token}`;
	const res = await fetch(u, { headers, signal: AbortSignal.timeout(2500) });
	if (!res.ok) throw new Error(`HTTP ${res.status}`);
	return await res.json();
}

async function main() {
	const opts = parseArgs(process.argv.slice(2));
	let pinnedSession = opts.session || null;
	let previewIdx = -1;
	let tick = 0;
	let lastData = null;
	let lastError = null;

	const buildViewState = () => {
		if (previewIdx >= 0) {
			const mood = MOODS[previewIdx];
			return {
				mood,
				preview: true,
				tick,
				caption: `Previewing ${mood} animation`,
				tools: mood === "tools" ? ["bash", "read"] : [],
				rounds: mood === "idle" ? 0 : 3,
				modelLabel: "preview",
				sessionName: "demo",
				viewers: 1,
				reason: mood === "failed" ? "Simulated fault injection" : null,
				error: null,
			};
		}
		const active = lastData?.active;
		return {
			mood: active?.mood ?? "idle",
			preview: false,
			tick,
			caption: active?.caption ?? (lastError ? "Waiting for Pi Roam…" : "No active sessions"),
			tools: active?.tools ?? [],
			rounds: active?.rounds ?? 0,
			modelLabel: active?.modelLabel ?? null,
			sessionName: active?.name ?? null,
			viewers: active?.viewers ?? 0,
			reason: active?.reason ?? null,
			error: lastError,
		};
	};

	const poll = async () => {
		try {
			lastData = await fetchFeed(opts, pinnedSession);
			lastError = null;
		} catch (e) {
			lastError = e instanceof Error ? e.message : String(e);
		}
	};

	await poll();

	if (opts.once) {
		process.stdout.write(`${render(buildViewState(), opts)}\n`);
		return;
	}

	const isTty = Boolean(process.stdout.isTTY);
	const draw = () => {
		tick++;
		const frame = render(buildViewState(), opts);
		if (isTty) {
			process.stdout.write(`\x1b[H\x1b[2J${frame}\n`);
		} else {
			process.stdout.write(`${frame}\n`);
		}
	};

	const cleanup = () => {
		if (isTty) process.stdout.write("\x1b[?25h\x1b[?1049l");
		if (process.stdin.isTTY) process.stdin.setRawMode(false);
		process.exit(0);
	};

	if (isTty) process.stdout.write("\x1b[?1049h\x1b[?25l");
	process.on("SIGINT", cleanup);
	process.on("SIGTERM", cleanup);
	process.on("SIGWINCH", draw);

	if (process.stdin.isTTY) {
		process.stdin.setRawMode(true);
		process.stdin.resume();
		process.stdin.setEncoding("utf8");
		process.stdin.on("data", (key) => {
			if (key === "q" || key === "\u0003") return cleanup();
			if (key === "p") {
				previewIdx = previewIdx >= MOODS.length - 1 ? -1 : previewIdx + 1;
				draw();
			} else if (key === "a") {
				pinnedSession = null;
				previewIdx = -1;
				void poll().then(draw);
			} else if (key === "s" && Array.isArray(lastData?.sessions) && lastData.sessions.length > 0) {
				const ids = lastData.sessions.map((s) => s.session);
				const idx = pinnedSession ? ids.indexOf(pinnedSession) : -1;
				pinnedSession = ids[(idx + 1) % ids.length];
				previewIdx = -1;
				void poll().then(draw);
			}
		});
	}

	draw();
	setInterval(draw, 250);
	setInterval(() => {
		void poll();
	}, opts.interval);
}

void main();
