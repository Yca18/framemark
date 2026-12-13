// The verdict on the toolbar icon (docs/extension.md "Where the verdict shows"). The icon is
// browser chrome: neither the page nor the video can draw on it, so it's the one place a check's
// result can't be imitated. Green, amber or red get a mark; anything else clears it.

export const DEFAULT_TITLE = "Check this video's framemark signature";
const MARKS = {
  green: { text: "✓", color: "#1a7f37" },
  amber: { text: "!", color: "#a36200" },
  red: { text: "✗", color: "#c62828" },
};

/** verdict.verdict() output -> { text, color, title } for the toolbar icon, or null (clear). */
export function toolbarView(v) {
  const mark = v && MARKS[v.level];
  if (!mark || typeof v.title !== "string") return null;
  return { ...mark, title: `framemark: ${v.title}. Click for the full check.` };
}

/** Show `v` on the toolbar icon for `tabId` (null clears it). Never throws: a closed tab or a
 * missing API leaves the icon as it was. */
export async function markTab(action, tabId, v) {
  if (!action || !Number.isInteger(tabId)) return;
  const t = toolbarView(v);
  try {
    if (t) await action.setBadgeBackgroundColor({ tabId, color: t.color });
    await action.setBadgeText({ tabId, text: t ? t.text : "" });
    await action.setTitle({ tabId, title: t ? t.title : DEFAULT_TITLE });
  } catch {
    // the tab went away
  }
}
