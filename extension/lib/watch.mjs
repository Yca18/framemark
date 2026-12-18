// The in-page watcher behind the badge (docs/extension.md "Badges", and
// docs/design-20-continuous-badges.md): decides which presented frames of a <video> to read,
// and when a check may be asked for.
//
// Stages, all in media time:
//   scanning   read only the tag, SCAN_FPS a second. Unsigned videos never leave it: after
//              SCAN_GIVE_UP_S only RESCAN_FOR_S windows every RESCAN_EVERY_S (idle between).
//   first      a tag was read on MIN_TAG_FRAMES frames (the privacy gate: the service worker
//              applies it again): onChecking(tag), then features at COLLECT_FPS for
//              FIRST_SECONDS, then onReady(frames, tag, reads) for the first verdict. `reads`
//              are the scan reads that passed the gate: an edit can blank the tag right after
//              it (a swapped middle did, for seconds), and the worker counts them with the
//              frames' own.
//   following  features at the following rate (followRate: MIN_FOLLOW_FPS to FOLLOW_FPS, by
//              measured cost; frames read at most 480p tall), handed over every
//              FOLLOW_SECONDS with onMore(frames), for as long as the video plays (D3).
//
// Media time, not wall time, drives all of it, so a paused or background video costs nothing
// (requestVideoFrameCallback doesn't fire) and tests need no clock. docs/bench/extension-cpu.md
// has the per-frame costs these rates were set from.

import { MIN_TAG_FRAMES } from "./capture.mjs";

export const SCAN_FPS = 4;
export const COLLECT_FPS = 8;
export const FIRST_SECONDS = 1.5;
export const FOLLOW_FPS = 20;           // at most (50 ms between frames checked)
export const MIN_FOLLOW_FPS = 5;        // at least (200 ms): followRate never goes below it
export const FOLLOW_BUDGET_MS = 100;    // feature time per second of video while following (~10% of a core)
export const FOLLOW_SECONDS = 2;
export const SCAN_GIVE_UP_S = 20;
export const RESCAN_EVERY_S = 60;
export const RESCAN_FOR_S = 4;
export const MAX_FRAMES = 600;
export const MIN_FINISH_FRAMES = 8;      // stream.MIN_SCORE_FRAMES: enough to choose a manifest
// A playing video with no framemark tag after this long is reported as unsigned (to the popup
// only; nothing is drawn). A signed video passes the tag gate in under a second.
export const UNSIGNED_AFTER_S = 3;
const EPS = 1e-6;

/** The following rate for a measured feature cost (ms per frame) on this machine and video:
 * as many frames a second as fit FOLLOW_BUDGET_MS, between MIN_FOLLOW_FPS and FOLLOW_FPS.
 * Following frames are read at most 480p tall (capture.FOLLOW_MAX_HEIGHT), ~7.5 ms each on a
 * fast core (docs/bench/extension-cpu.md), so about 13 a second; a slow core keeps the floor. */
export function followRate(msPerFrame, { budgetMs = FOLLOW_BUDGET_MS, max = FOLLOW_FPS, min = MIN_FOLLOW_FPS } = {}) {
  if (!(msPerFrame > 0)) return max;
  return Math.max(min, Math.min(max, Math.floor(budgetMs / msPerFrame)));
}

export class VideoWatcher {
  /**
   * softTag(image) -> { videoTag, frameNumber } | null: a CRC-valid tag read from the frame.
   * features(image, t) -> capture.frameFeatures JSON.
   * onChecking(videoTag): the gate passed; a check is coming (the "checking" badge).
   * onReady(frames, videoTag, reads): the frames for the first verdict, and the gated tag's reads
 *   while scanning ([videoTag, frameNumber] each), which the gate counted.
   * onMore(frames): a later stretch of frames, for the session the first verdict started.
   * onUnsigned(): UNSIGNED_AFTER_S of scanning read no tag; once per source (a tag read later,
   *   in a rescan window, still calls onChecking).
   */
  constructor({ softTag, features, onReady, onChecking = () => {}, onMore = () => {}, onUnsigned = () => {},
    unsignedAfterS = UNSIGNED_AFTER_S,
    minTagFrames = MIN_TAG_FRAMES, scanFps = SCAN_FPS, collectFps = COLLECT_FPS, firstSeconds = FIRST_SECONDS,
    followFps = FOLLOW_FPS, followSeconds = FOLLOW_SECONDS, giveUpS = SCAN_GIVE_UP_S,
    rescanEveryS = RESCAN_EVERY_S, rescanForS = RESCAN_FOR_S, maxFrames = MAX_FRAMES }) {
    Object.assign(this, { softTag, features, onReady, onChecking, onMore, onUnsigned, unsignedAfterS,
      minTagFrames, scanFps, collectFps,
      firstSeconds, followFps, followSeconds, giveUpS, rescanEveryS, rescanForS, maxFrames });
    this.reset();
  }

  /** A new source, or the viewer seeked back: start over, dropping anything collected. */
  reset() {
    this.state = "scanning";
    this.start = null;          // media time scanning began
    this.windowEnd = null;      // current scan window ends here
    this.nextWindow = null;     // next rescan window starts here
    this.lastSeen = null;
    this.lastRead = null;
    this.counts = new Map();
    this.reads = [];            // [videoTag, frameNumber] read while scanning
    this.tag = null;
    this.frames = [];
    this.saidUnsigned = false;
  }

  /** The session behind the verdict is gone (the service worker restarted): collect a fresh
   * first stretch for the same tag. */
  restart() {
    if (this.tag === null) return this.reset();
    this.state = "first";
    this.frames = [];
    this.lastRead = null;
  }

  /** No verdict came of the first stretch (no manifest, an error): read nothing more of this
   * source. A new source (reset) starts over. */
  stop() {
    this.state = "stopped";
    this.frames = [];
  }

  /** Whether the frame presented at media time `t` should be read. Cheap: call it first. */
  wants(t) {
    if (this.lastSeen !== null && t < this.lastSeen - EPS) this.reset();
    if (this.state === "stopped") return false;
    this.lastSeen = t;
    if (this.start === null) {
      this.start = t;
      this.windowEnd = t + this.giveUpS;
      this.nextWindow = this.windowEnd + this.rescanEveryS;
    }
    if (this.state === "scanning" && t >= this.windowEnd - EPS) this.state = "idle";
    if (this.state === "idle") {
      while (t >= this.nextWindow + this.rescanForS - EPS) this.nextWindow += this.rescanEveryS;  // seeked ahead
      if (t < this.nextWindow - EPS) return false;
      this.state = "scanning";
      this.windowEnd = this.nextWindow + this.rescanForS;
      this.nextWindow += this.rescanEveryS;
      this.counts = new Map();
      this.reads = [];
      this.lastRead = null;
    }
    const fps = { scanning: this.scanFps, first: this.collectFps, following: this.followFps }[this.state];
    return this.lastRead === null || t - this.lastRead >= 1 / fps - EPS;
  }

  /** The video ended: hand over what was collected, if there's enough to say anything. Without
   * this a clip shorter than the scan plus FIRST_SECONDS never got a verdict. */
  finish() {
    if (this.state === "first" && this.frames.length >= MIN_FINISH_FRAMES) this.#ready();
    else if (this.state === "following" && this.frames.length) this.#more();
  }

  /** Read the frame `wants(t)` asked for. */
  frame(image, t) {
    this.lastRead = t;
    if (this.state === "scanning") {
      const tag = this.softTag(image);
      if (!tag) {
        if (!this.saidUnsigned && this.start !== null && t - this.start >= this.unsignedAfterS - EPS) {
          this.saidUnsigned = true;
          this.onUnsigned();
        }
        return;
      }
      const n = (this.counts.get(tag.videoTag) ?? 0) + 1;
      this.counts.set(tag.videoTag, n);
      this.reads.push([tag.videoTag, tag.frameNumber]);
      if (n >= this.minTagFrames) {
        this.state = "first";
        this.tag = tag.videoTag;
        this.reads = this.reads.filter(([v]) => v === this.tag);
        this.lastRead = null;                 // collect from the next frame on
        this.onChecking(this.tag);
      }
      return;
    }
    if (this.state !== "first" && this.state !== "following") return;
    this.frames.push(this.features(image, t));
    const span = t - this.frames[0].t;
    if (this.state === "first") {
      if (span >= this.firstSeconds - EPS || this.frames.length >= this.maxFrames) this.#ready();
    } else if (span >= this.followSeconds - EPS || this.frames.length >= this.maxFrames) {
      this.#more();
    }
  }

  #ready() {
    const frames = this.frames;
    this.frames = [];
    this.state = "following";
    this.onReady(frames, this.tag, this.reads);
  }

  #more() {
    const frames = this.frames;
    this.frames = [];
    this.onMore(frames);
  }
}
