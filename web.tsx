// Bottle-Buddy web facet: registers the Bottle-Buddy side pane in every session's "+" menu.
import { defineFacet, Translations } from "@earendil-works/pi-roam/v1";
import { AutoAwesomeIcon } from "@earendil-works/pi-roam/v1/web";
import { SessionParts, sidePart } from "@earendil-works/pi-roam/v1/web/transcript";
import { GoblinPane } from "./contract.web.ts";
import { GoblinPaneView } from "./goblin-pane.tsx";
import { messages } from "./messages.ts";

export default defineFacet((_host, self) => {
	self.contribute(SessionParts, [
		sidePart({
			token: GoblinPane,
			title: messages.message("title"),
			icon: AutoAwesomeIcon,
			component: GoblinPaneView,
		}),
	]);
	self.contribute(Translations, messages.translations);
});
