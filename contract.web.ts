// Bottle-Buddy web contract: exports the side-pane token.
import { plugin } from "@earendil-works/pi-roam/v1/web";

const goblinWeb = plugin("bottle.buddy");

/** The Bottle-Buddy side pane in a session's "+" menu. */
export const GoblinPane = goblinWeb.sidePart("pane");
