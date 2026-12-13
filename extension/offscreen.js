// Offscreen document: decodes a video file the user pasted the URL of (reading its embedded
// manifest if it has one) and captures frame features, all inside the extension.

import { NotPlaying, ProtectedVideo, captureFrames, mediaState } from "./lib/capture.mjs";
import { extractManifestDict } from "./lib/mp4.mjs";
import { loadVerifier } from "./lib/verifier.mjs";

const MAX_BYTES = 2 * 1024 ** 3;
let verifierPromise = null;
const verifier = () => (verifierPromise ??= loadVerifier(fetch("lib/verifier.wasm")));

async function checkUrl(url, seconds) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return { kind: "error", message: "That isn't a URL." };
  }
  if (u.protocol !== "https:") return { kind: "error", message: "Only https:// video URLs can be checked." };
  let blob;
  try {
    const r = await fetch(u, { credentials: "omit", referrerPolicy: "no-referrer" });
    if (!r.ok) return { kind: "error", message: `The server answered HTTP ${r.status}.` };
    if (Number(r.headers.get("content-length") ?? 0) > MAX_BYTES) return { kind: "error", message: "The file is too large." };
    blob = await r.blob();
  } catch {
    return { kind: "error", message: "Couldn't download the video (the site may not allow it)." };
  }
  const read = async (offset, length) => new Uint8Array(await blob.slice(offset, offset + length).arrayBuffer());
  const embedded = await extractManifestDict(read, blob.size).catch(() => null);
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.src = URL.createObjectURL(blob);
  try {
    await video.play();
    const frames = await captureFrames(video, await verifier(), { seconds });
    return { kind: "frames", frames, embedded, media: mediaState(video) };
  } catch (e) {
    if (e instanceof ProtectedVideo) return { kind: "protected" };
    if (e instanceof NotPlaying) return { kind: "unreadable", message: "The file didn't play." };
    return { kind: "error", message: `Couldn't decode the video: ${e && e.message || e}` };
  } finally {
    video.pause();
    URL.revokeObjectURL(video.src);
  }
}


chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (sender.id !== chrome.runtime.id || msg.target !== "offscreen") return false;
  if (msg.type === "check-url") {
    checkUrl(msg.url, msg.seconds).then(reply);
    return true;
  }
  return false;
});
