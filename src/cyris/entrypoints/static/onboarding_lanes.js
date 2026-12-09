// A source and the lane it is read in, one row of a list, on the hosted wizard's two confirm lists:
// the sources step's own screen, and the import dialog's.
import { t } from "./i18n.js";

// Follow is offered only to a source that has it.
const OFFERED = ["skim", "read"];
const NAMES = {skim: t("lane.skim"), read: t("lane.read"), follow: t("lane.follow")};

let made = 0;

// `held(lane)` tells the row the lane the table holds, which an untouched choice follows.
export function sourceRow({name, url, lane}) {
  const row = document.createElement("li");
  row.className = "list-row";
  const title = document.createElement("span");
  title.className = "name";
  title.id = `o-source-${made += 1}`;
  title.lang = "";
  title.textContent = name;
  if (url) title.title = url;
  const seg = document.createElement("div");
  seg.className = "seg";
  seg.setAttribute("role", "group");
  seg.setAttribute("aria-labelledby", title.id);
  const buttons = new Map();
  let stored = lane;
  let chosen = lane;

  function choose(value) {
    chosen = value;
    for (const [each, button] of buttons) button.setAttribute("aria-pressed", String(each === value));
  }

  function offer(value) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = NAMES[value];
    button.addEventListener("click", () => choose(value));
    buttons.set(value, button);
    seg.append(button);
  }

  function held(value) {
    if (value === "follow" && !buttons.has(value)) offer(value);
    const untouched = chosen === stored;
    stored = value;
    choose(untouched ? value : chosen);
  }

  OFFERED.forEach(offer);
  held(lane);
  row.append(title, seg);
  const lock = (on) => buttons.forEach((button) => { button.disabled = on; });
  return {name, row, title, held, lock, chosen: () => chosen, changed: () => chosen !== stored};
}

// Writes each changed lane through `post`, the lanes locked meanwhile. A source removed elsewhere since
// is `dropped(name)`. Throws what to tell the reader, naming each source not saved.
export async function saveLanes(rows, {post, expired, dropped}) {
  const failed = [];
  rows.forEach((each) => each.lock(true));
  try {
    for (const each of rows.filter((row) => row.changed())) {
      const lane = each.chosen();
      try {
        await post("/api/sources", {name: each.name, lane});
        each.held(lane);
      } catch (err) {
        if (err.data?.reason === "source_missing") {
          dropped(each.name);
          continue;
        }
        const unsent = err !== expired && !err.data;
        failed.push(t("onboarding.feed_refused", {name: each.name, reason: unsent ? t("onboarding.lane_unsent") : err.message}));
        if (err === expired) break;
      }
    }
  } finally {
    rows.forEach((each) => each.lock(false));
  }
  if (failed.length) throw new Error([t("onboarding.lanes_not_saved"), ...failed].join("\n"));
}
