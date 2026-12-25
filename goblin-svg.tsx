// Built-in animated SVG Bottle-Buddy — zero external assets, 100% character-agnostic default pack.
import type { GoblinMood } from "./state.ts";

const ACCENT: Record<GoblinMood, string> = {
	idle: "#5eead4",
	thinking: "#38bdf8",
	tools: "#fbbf24",
	compacting: "#c084fc",
	working: "#34d399",
	failed: "#fb7185",
	stopped: "#94a3b8",
};

const SCREEN_BG: Record<GoblinMood, string> = {
	idle: "#0d1b22",
	thinking: "#0b1929",
	tools: "#1f180b",
	compacting: "#1c1228",
	working: "#0c201b",
	failed: "#261016",
	stopped: "#141820",
};

export function GoblinSvg({ mood }: { readonly mood: GoblinMood }) {
	const accent = ACCENT[mood];
	const screenBg = SCREEN_BG[mood];

	return (
		<svg
			aria-label={`Bottle-Buddy (${mood})`}
			role="img"
			style={{ width: "100%", maxWidth: 260, height: "auto", display: "block" }}
			viewBox="0 0 240 220"
		>
			<style>{`
				@keyframes dg-bob {
					0%, 100% { transform: translateY(0px); }
					50% { transform: translateY(-3px); }
				}
				@keyframes dg-type {
					0%, 100% { transform: translateY(0px); }
					50% { transform: translateY(2.5px); }
				}
				@keyframes dg-spin {
					from { transform: rotate(0deg); }
					to { transform: rotate(360deg); }
				}
				@keyframes dg-blink {
					0%, 92%, 100% { transform: scaleY(1); }
					96% { transform: scaleY(0.1); }
				}
				@keyframes dg-pulse {
					0%, 100% { opacity: 0.45; }
					50% { opacity: 1; }
				}
				@keyframes dg-shake {
					0%, 100% { transform: translateX(0px); }
					25% { transform: translateX(-2px); }
					75% { transform: translateX(2px); }
				}
				.dg-body-idle { animation: dg-bob 3.2s ease-in-out infinite; }
				.dg-body-thinking { animation: dg-bob 2.2s ease-in-out infinite; }
				.dg-body-tools { animation: dg-type 0.28s ease-in-out infinite; }
				.dg-body-compacting { animation: dg-shake 0.45s ease-in-out infinite; }
				.dg-body-working { animation: dg-bob 1.2s ease-in-out infinite; }
				.dg-body-failed { animation: dg-shake 0.9s ease-in-out infinite; }
				.dg-body-stopped { transform: none; }
				.dg-eyes { transform-origin: 120px 104px; animation: dg-blink 4.4s infinite; }
				.dg-gear { transform-origin: 184px 56px; animation: dg-spin 4s linear infinite; }
				.dg-pulse { animation: dg-pulse 1.4s ease-in-out infinite; }
			`}</style>

			{/* Outer CRT / bottle bezel */}
			<rect fill="#11161d" height="208" rx="22" stroke="#2a3544" strokeWidth="3" width="228" x="6" y="6" />
			<rect fill={screenBg} height="176" rx="14" stroke={accent} strokeOpacity="0.45" strokeWidth="2" width="204" x="18" y="20" />

			{/* Subtle scanlines */}
			<g opacity="0.08" stroke={accent} strokeWidth="1">
				<line x1="20" x2="220" y1="44" y2="44" />
				<line x1="20" x2="220" y1="72" y2="72" />
				<line x1="20" x2="220" y1="100" y2="100" />
				<line x1="20" x2="220" y1="128" y2="128" />
				<line x1="20" x2="220" y1="156" y2="156" />
			</g>

			{/* Status LED */}
			<circle className="dg-pulse" cx="34" cy="36" fill={accent} r="4.5" />
			<text fill={accent} fontFamily="ui-monospace, monospace" fontSize="10" fontWeight="700" opacity="0.9" x="45" y="40">
				{mood.toUpperCase()}
			</text>

			{/* Goblin character group */}
			<g className={`dg-body-${mood}`}>
				{/* Pointed ears */}
				<path
					d={
						mood === "failed" || mood === "stopped"
							? "M 74 102 L 42 114 L 72 118 Z"
							: "M 74 100 L 38 82 L 72 116 Z"
					}
					fill="#6ab04c"
					stroke="#1e293b"
					strokeLinejoin="round"
					strokeWidth="3"
				/>
				<path
					d={
						mood === "failed" || mood === "stopped"
							? "M 166 102 L 198 114 L 168 118 Z"
							: "M 166 100 L 202 82 L 168 116 Z"
					}
					fill="#6ab04c"
					stroke="#1e293b"
					strokeLinejoin="round"
					strokeWidth="3"
				/>

				{/* Hoodie / shoulders */}
				<path
					d="M 78 164 Q 120 144 162 164 L 172 192 L 68 192 Z"
					fill="#1f2937"
					stroke="#0f172a"
					strokeWidth="3"
				/>
				<path d="M 104 156 L 120 172 L 136 156" fill="none" stroke={accent} strokeLinecap="round" strokeWidth="2.5" />

				{/* Head */}
				<ellipse cx="120" cy="106" fill="#78c257" rx="46" ry="42" stroke="#1e293b" strokeWidth="3" />

				{/* Messy hair tuft */}
				<path
					d="M 80 86 Q 94 56 116 66 Q 128 50 142 66 Q 158 58 162 86 Q 140 74 120 76 Q 98 74 80 86 Z"
					fill="#334155"
					stroke="#0f172a"
					strokeLinejoin="round"
					strokeWidth="2.5"
				/>

				{/* Eyes by mood */}
				{mood === "failed" ? (
					<g stroke="#0f172a" strokeLinecap="round" strokeWidth="3.5">
						<line x1="94" x2="108" y1="97" y2="111" />
						<line x1="108" x2="94" y1="97" y2="111" />
						<line x1="132" x2="146" y1="97" y2="111" />
						<line x1="146" x2="132" y1="97" y2="111" />
					</g>
				) : (
					<g className="dg-eyes">
						<circle cx="102" cy="104" fill="#f8fafc" r="10.5" stroke="#0f172a" strokeWidth="2.5" />
						<circle cx="138" cy="104" fill="#f8fafc" r="10.5" stroke="#0f172a" strokeWidth="2.5" />
						<circle
							cx={mood === "thinking" ? 106 : 103}
							cy={mood === "thinking" ? 100 : 104}
							fill="#0f172a"
							r={mood === "tools" ? 5.5 : 4.5}
						/>
						<circle
							cx={mood === "thinking" ? 142 : 139}
							cy={mood === "thinking" ? 100 : 104}
							fill="#0f172a"
							r={mood === "tools" ? 5.5 : 4.5}
						/>
						<circle cx={mood === "thinking" ? 108 : 105} cy={mood === "thinking" ? 98 : 102} fill="#ffffff" r="1.8" />
						<circle cx={mood === "thinking" ? 144 : 141} cy={mood === "thinking" ? 98 : 102} fill="#ffffff" r="1.8" />
						{/* Eyebrows */}
						{mood === "tools" || mood === "compacting" ? (
							<g stroke="#0f172a" strokeLinecap="round" strokeWidth="3">
								<line x1="90" x2="112" y1="88" y2="93" />
								<line x1="150" x2="128" y1="88" y2="93" />
							</g>
						) : mood === "thinking" ? (
							<g stroke="#0f172a" strokeLinecap="round" strokeWidth="2.5">
								<line x1="92" x2="111" y1="90" y2="87" />
								<line x1="129" x2="148" y1="91" y2="91" />
							</g>
						) : null}
					</g>
				)}

				{/* Nose */}
				<path d="M 118 111 L 122 117 L 116 118" fill="none" stroke="#1e293b" strokeLinecap="round" strokeWidth="2.2" />

				{/* Mouth by mood */}
				{mood === "idle" && (
					<path d="M 106 127 Q 120 135 134 127" fill="none" stroke="#0f172a" strokeLinecap="round" strokeWidth="2.8" />
				)}
				{mood === "thinking" && (
					<path d="M 110 129 Q 120 125 131 130" fill="none" stroke="#0f172a" strokeLinecap="round" strokeWidth="2.8" />
				)}
				{mood === "tools" && (
					<path
						d="M 104 126 Q 120 138 136 126 Z"
						fill="#0f172a"
						stroke="#0f172a"
						strokeLinejoin="round"
						strokeWidth="2"
					/>
				)}
				{mood === "compacting" && (
					<path d="M 106 130 L 113 126 L 120 130 L 127 126 L 134 130" fill="none" stroke="#0f172a" strokeWidth="2.6" />
				)}
				{mood === "working" && (
					<path d="M 107 128 Q 120 134 133 127" fill="none" stroke="#0f172a" strokeLinecap="round" strokeWidth="2.8" />
				)}
				{mood === "failed" && (
					<path d="M 106 133 Q 120 123 134 133" fill="none" stroke="#0f172a" strokeLinecap="round" strokeWidth="2.8" />
				)}
				{mood === "stopped" && <line stroke="#0f172a" strokeLinecap="round" strokeWidth="2.8" x1="108" x2="132" y1="129" y2="129" />}
			</g>

			{/* Mood-specific props */}
			{mood === "thinking" && (
				<g className="dg-gear" fill="none" stroke={accent} strokeWidth="2.5">
					<circle cx="184" cy="56" r="10" />
					<circle cx="184" cy="56" r="3.5" />
					<line x1="184" x2="184" y1="42" y2="46" />
					<line x1="184" x2="184" y1="66" y2="70" />
					<line x1="170" x2="174" y1="56" y2="56" />
					<line x1="194" x2="198" y1="56" y2="56" />
				</g>
			)}

			{mood === "tools" && (
				<g>
					{/* Mini keyboard + sparks */}
					<rect fill="#0f172a" height="14" rx="3" stroke={accent} strokeWidth="2" width="84" x="78" y="176" />
					<g className="dg-pulse" stroke={accent} strokeLinecap="round" strokeWidth="2.2">
						<line x1="56" x2="66" y1="158" y2="164" />
						<line x1="184" x2="174" y1="158" y2="164" />
						<line x1="188" x2="196" y1="142" y2="136" />
					</g>
				</g>
			)}

			{mood === "compacting" && (
				<g className="dg-pulse" fill="none" stroke={accent} strokeLinecap="round" strokeWidth="2.5">
					<rect height="20" rx="3" width="24" x="174" y="44" />
					<line x1="178" x2="194" y1="50" y2="50" />
					<line x1="178" x2="190" y1="56" y2="56" />
				</g>
			)}

			{mood === "failed" && (
				<g className="dg-pulse" fill="none" stroke={accent} strokeLinecap="round" strokeWidth="2.4">
					<path d="M 172 68 Q 166 56 176 48 Q 186 40 180 32" />
					<path d="M 188 72 Q 184 62 192 54" />
				</g>
			)}

			{mood === "idle" && (
				<g fill={accent} fontFamily="ui-monospace, monospace" fontSize="13" fontWeight="700" opacity="0.75">
					<text className="dg-pulse" x="174" y="56">
						z
					</text>
					<text className="dg-pulse" x="184" y="46">
						Z
					</text>
				</g>
			)}
		</svg>
	);
}
