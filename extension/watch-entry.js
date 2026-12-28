// The badge script (docs/extension.md "Badges"). Runs in the page's isolated world, only on
// sites the user switched badges on for (background.js registers it after the permission is
// granted). Watches each <video>: reads its tag at a low rate, and only once one tag has been
// read on 3+ frames collects features and asks the service worker for a check. Pixels never
// leave the page; nothing is sent for a video without a tag. Any failure draws nothing.

// tests/test_extension_edgestrip.py runs this bundle in node and needs its capture functions.
// Content scripts have their own global object, so a page can't set this hook or call them.
if (typeof globalThis.__framemarkTest === "function") globalThis.__framemarkTest({ loadVerifier, captureFrames });

if (!globalThis.__framemarkWatching) {
  globalThis.__framemarkWatching = true;
  startWatching();
}

async function startWatching() {
  let verifier;
  try {
    verifier = await loadVerifier(unb64(await chrome.runtime.sendMessage({ target: "background", type: "wasm" })));
  } catch {
    return;
  }
  // design-20 D5: have the log copy and the manifest bucket ready before a video needs them.
  chrome.runtime.sendMessage({ target: "background", type: "warm" }).catch(() => {});
  const watched = new WeakSet();
  const look = () => {
    for (const v of document.querySelectorAll("video")) {
      if (!watched.has(v)) {
        watched.add(v);
        watchVideo(v, verifier);
      }
    }
  };
  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    setTimeout(() => { queued = false; look(); }, 500);
  }).observe(document.documentElement, { childList: true, subtree: true });
  look();
}

function watchVideo(video, verifier) {
  if (typeof video.requestVideoFrameCallback !== "function") return;
  let generation = 0, handle = null, watcher;
  let videoId = null;                   // this source's id: its session, and what a badge click names
  const badge = new Badge(video, document, { onOpen: () => send({ type: "show-details", session: videoId }),
    others: () => [...document.querySelectorAll("video")] });
  // Two readers: the video's own size while scanning and for the first verdict, and at most
  // FOLLOW_MAX_HEIGHT while following (design-20 D3: scaled down on the GPU, ~5x cheaper to
  // hash). Each keeps its own bar cropper and tag accumulators, which depend on the frame size.
  const readers = { full: null, follow: null };
  const freshReader = (kind) => {
    readers[kind] = video.videoWidth > 0 ? {
      reader: new FrameReader(video, { maxHeight: kind === "follow" ? FOLLOW_MAX_HEIGHT : null }),
      cropper: new BarCropper(verifier), acc: new TagAccumulator(), fullAcc: new TagAccumulator(),
    } : null;
  };
  const current = () => readers[watcher.state === "following" ? "follow" : "full"];

  const onFrame = (_now, meta) => {
    handle = null;
    if (!video.isConnected) {
      endSound();
      clear();
      return;
    }
    try {
      const t = meta.mediaTime;
      if (watcher.wants(t)) {
        const kind = watcher.state === "following" ? "follow" : "full";
        if (!readers[kind] || readers[kind].reader.stale(video)) {
          freshReader(kind);
          if (watcher.state === "first") watcher.restart();   // one first check, one resolution
        }
        const r = readers[kind];
        if (r) watcher.frame(r.reader.read(video), t);
      }
    } catch {
      return;          // DRM, cross-origin or a decoding error: stop; a new source starts over
    }
    handle = video.requestVideoFrameCallback(onFrame);
  };

  // The in-page badge and the toolbar mark describe this source; a new one or a removed video
  // clears both (a stale green must never sit next to a different video).
  let shown = false;
  let reported = false;                 // told the service worker something about this source
  const clear = () => {
    badge.clear();
    if (shown || reported) chrome.runtime.sendMessage({ target: "background", type: "clear-mark", session: videoId }).catch(() => {});
    shown = false;
    reported = false;
  };
  // What the popup shows when there's no verdict yet: kept by the service worker, local only.
  const report = (state) => {
    reported = true;
    chrome.runtime.sendMessage({ target: "background", type: "page-state", state, session: videoId }).catch(() => {});
  };

  const send = (message) => chrome.runtime.sendMessage({ target: "background", ...message });
  const showVerdict = (v, gen) => {
    if (gen !== generation) return;
    const view = badgeView(v);
    badge.show(view);
    shown = view !== null;
  };

  // Format 5: the sound, captured here from the first frame and compared once the picture check
  // says which signed video this is, one block at a time (sound.mjs). It never leaves the page.
  let stopSound = null, soundBlocks = null;
  const endSound = () => { stopSound?.(); stopSound = null; soundBlocks = null; };

  const start = () => {
    generation += 1;
    const gen = generation;
    endSound();
    clear();
    readers.full = readers.follow = null;
    // One session per source (design-20 D3): the first stretch starts it, later ones continue
    // it, one at a time; frames that arrive while a check runs wait for the next one.
    const session = videoId = crypto.randomUUID();
    let tag = null, sessionLive = false, busy = false, waiting = [];
    const more = async (frames) => {
      waiting.push(...frames);
      if (waiting.length > 2 * MAX_FRAMES) waiting.splice(0, waiting.length - MAX_FRAMES);   // a stalled worker
      if (busy || !sessionLive || gen !== generation) return;
      busy = true;
      const batch = waiting.splice(0, MAX_FRAMES);
      try {
        const v = await send({ type: "check-more", session, tag, frames: batch, media: mediaState(video) });
        if (v?.restart) {
          sessionLive = false;
          waiting = [];
          watcher.restart();            // the service worker lost the session: check afresh
        } else if (!v?.busy) {
          showVerdict(v, gen);
        }
      } catch {
        // the worker is restarting; the next stretch tries again
      } finally {
        busy = false;
      }
    };
    // Continuous checking stays within FOLLOW_BUDGET_MS of feature time per second of video:
    // measure what a frame costs here, and follow at the rate that fits (watch.followRate).
    let costMs = null;
    const timedFeatures = (image, t) => {
      const { cropper, acc, fullAcc } = current();
      const t0 = performance.now();
      const f = frameFeatures(verifier, cropper, acc, image, t, fullAcc);
      if (watcher.state === "following") {           // only the (smaller) frames it follows with
        const ms = performance.now() - t0;
        costMs = costMs === null ? ms : 0.8 * costMs + 0.2 * ms;
        watcher.followFps = followRate(costMs);
      }
      return f;
    };
    const sendBlock = async (block) => {
      if (gen !== generation) return;
      try {
        const v = await send({ type: "check-sound", session, tag, block });
        if (v?.restart) endSound();
        else if (!v?.busy) showVerdict(v, gen);
      } catch {
        // the worker is restarting; the next block tries again
      }
    };
    // Keep the sound from now on, unread until there's a plan.
    const listen = () => {
      if (stopSound || gen !== generation) return;
      const blocks = soundBlocks = new SoundBlocks(null, sendBlock);
      stopSound = captureSound(video, blocks, { onNoTrack: () => blocks.missing(video.currentTime) });
    };
    const startSound = async () => {
      let plan = null;
      try {
        plan = await send({ type: "sound-plan", session, tag });
      } catch {
        // no plan: the sound stays unchecked
      }
      if (gen !== generation) return;
      if (!plan) { endSound(); return; }
      if (!soundBlocks) listen();       // stopped meanwhile, e.g. by a session restart
      soundBlocks?.setPlan(plan);
    };
    listen();
    watcher = new VideoWatcher({
      softTag: (image) => { const { cropper, acc, fullAcc } = current(); return scanTag(verifier, cropper, acc, image, fullAcc); },
      features: timedFeatures,
      onChecking: (videoTag) => {
        tag = videoTag;
        if (gen !== generation) return;
        listen();                       // a tag found late, in a rescan, after onUnsigned
        report("checking");
        badge.show(checkingView());
        shown = false;                  // nothing on the toolbar until there's a verdict
      },
      onReady: async (frames, _tag, tagReads) => {
        let v;
        try {
          v = await send({ type: "check-frames", frames, session, tagReads, media: mediaState(video) });
        } catch {
          return;
        }
        showVerdict(v, gen);
        if (gen !== generation) return;
        // final: a verdict with no session behind it (a tag no signed video matches).
        sessionLive = ["green", "amber", "red"].includes(v?.level) && v?.final !== true;
        if (sessionLive && v?.soundCheck) startSound();
        else endSound();                // nothing to compare the sound with: drop it
        if (!sessionLive) {
          watcher.stop();               // nothing to keep checking against
          waiting = [];
        } else if (waiting.length) {
          more([]);
        }
      },
      onMore: (frames) => { more(frames); },
      onUnsigned: () => {
        if (gen !== generation) return;
        endSound();                     // no tag: the kept sound is dropped unread
        report("unsigned");
      },
    });
    if (handle === null) handle = video.requestVideoFrameCallback(onFrame);
  };

  video.addEventListener("loadstart", start);   // a new source (sites reuse the element)
  video.addEventListener("ended", () => watcher.finish());   // a clip shorter than the collection
  start();
}
