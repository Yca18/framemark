// Where the in-page badge runs, chosen by the user from the popup (docs/extension.md "Badges"):
// every https site with one switch (the optional https://*/* permission, with an off list), or
// one site at a time (that site's https origin). Nothing is granted at install.

export const EVERY_SITE = Object.freeze({ id: "all", name: "every site", origins: Object.freeze(["https://*/*"]) });

/** The host of an https page (for the per-site switch), or null for anything else. */
export function pageHost(url) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.protocol !== "https:" || u.port || u.username || u.password) return null;
  return /^[a-z0-9.-]{1,253}$/.test(u.hostname) ? u.hostname : null;
}
