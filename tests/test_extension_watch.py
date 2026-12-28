"""The extension's in-page badge (roadmap #20 phase 2, docs/extension.md "Badges"):
the watcher that decides which frames to read and when anything may be looked up, the badge
text, and the per-site opt-in.

Privacy is the point of the watcher's gate: on a site the user opted into, every playing video
is scanned, but nothing leaves the browser until one CRC-valid video_tag has been read on 3 or
more frames. CPU is the point of its budget: tags are read at SCAN_FPS for SCAN_GIVE_UP_S of
media time, then only in short windows, and full features only once a tag has passed the gate.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_extension_parity import wasm  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")

# lib/watch.mjs defaults, restated so a change to them is a deliberate change to this test.
SCAN_FPS, COLLECT_FPS, FIRST_SECONDS, FOLLOW_FPS, FOLLOW_SECONDS = 4, 8, 1.5, 20, 2
MIN_FOLLOW_FPS = 5
MIN_TAG_FRAMES, GIVE_UP_S, RESCAN_EVERY_S, RESCAN_FOR_S = 3, 20, 60, 4
TAG = 0x1234


def _frames(seconds: float, fps: float = 60, tag=None, start: float = 0.0):
    """Presented frames; `tag` is a video_tag, None, or a function of t."""
    n = int(round(seconds * fps))
    return [{"t": round(start + i / fps, 6), "tag": tag(start + i / fps) if callable(tag) else tag}
            for i in range(n)]


def _run(watch: dict, badges=(), urls=()) -> dict:
    cases = {"watch": watch, "badges": list(badges), "urls": list(urls)}
    p = subprocess.run([NODE, str(EXT / "tests" / "watch.mjs"), "/dev/stdin"], input=json.dumps(cases),
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_follow_rate_fits_the_cpu_budget():
    """design-20: continuous checking adapts to what a frame costs on this machine."""
    p = subprocess.run([NODE, "--input-type=module", "-e",
                        "import { followRate } from './extension/lib/watch.mjs';"
                        "console.log(JSON.stringify([null, 0, 5, 7.5, 18.4, 25, 37, 120].map((ms) => followRate(ms))))"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    # no measurement yet: the most; 5 ms: capped at 20 (50 ms gaps); a 480p follow frame on a
    # fast core (~7.5 ms): 13 a second; slower: never below 5 (200 ms gaps).
    assert json.loads(p.stdout) == [20, 20, 20, 13, MIN_FOLLOW_FPS, MIN_FOLLOW_FPS, MIN_FOLLOW_FPS, MIN_FOLLOW_FPS]


def test_unsigned_video_is_never_looked_up_and_scanning_stops():
    got = _run({"plain": {"frames": _frames(GIVE_UP_S + 30)}})["plain"]
    assert got["ready"] == [] and got["featured"] == [] and got["checking"] == [] and got["more"] == []
    assert got["states"] == ["scanning", "idle"]
    assert max(got["scanned"]) < GIVE_UP_S + 0.5
    assert len(got["scanned"]) <= SCAN_FPS * GIVE_UP_S + 1      # 4 reads a second, not 60


def test_an_unsigned_video_is_reported_once_after_a_few_seconds():
    """The popup says "This video isn't signed" (nothing is drawn on the page): reported once,
    UNSIGNED_AFTER_S into a video that showed no tag; never for a signed one."""
    got = _run({"plain": {"frames": _frames(GIVE_UP_S + 30)}, "signed": {"frames": _frames(10, tag=TAG)},
                "late": {"frames": _frames(100, tag=lambda t: TAG if t >= 70 else None)}})
    [at] = got["plain"]["unsigned"]
    assert 3 <= at < 3.5
    assert got["signed"]["unsigned"] == []
    late = got["late"]
    assert len(late["unsigned"]) == 1 and late["checking"] and late["checking"][0]["at"] > 70   # still checked


def test_a_tag_read_on_fewer_than_three_frames_is_not_looked_up():
    # A 0.5 s window holds at most two reads at SCAN_FPS (reads land on presented frames, so
    # they're a little over 1/4 s apart).
    two_reads = lambda t: TAG if 1.0 <= t < 1.5 else None       # noqa: E731
    two_each = lambda t: TAG if 1.0 <= t < 1.5 else 0x9999 if 2.0 <= t < 2.5 else None  # noqa: E731
    got = _run({"two": {"frames": _frames(15, tag=two_reads)},
                "two_each": {"frames": _frames(15, tag=two_each)}})
    for name in ("two", "two_each"):
        assert got[name]["ready"] == [] and got[name]["featured"] == [] and got[name]["checking"] == [], name
    assert 1 <= sum(1 for t in got["two"]["scanned"] if 1.0 <= t < 1.5) <= 2


def test_signed_video_says_checking_then_gives_a_first_verdict_then_keeps_checking():
    """design-20 D1-D3: "checking" at the gate, a first verdict after FIRST_SECONDS of frames,
    then a stretch every FOLLOW_SECONDS at FOLLOW_FPS for as long as the video plays."""
    got = _run({"signed": {"frames": _frames(30, tag=TAG)},
                "signed_30fps": {"frames": _frames(30, fps=30, tag=TAG)}})
    for name in ("signed", "signed_30fps"):
        case = got[name]
        assert case["states"] == ["scanning", "first", "following"], name
        assert len(case["scanned"]) == MIN_TAG_FRAMES, name   # the gate reads exactly 3 frames
        assert case["checking"] == [{"at": case["scanned"][-1], "tag": TAG}], name
        assert case["checking"][0]["at"] < 0.8                 # under a second of playback
        [ready] = case["ready"]
        assert ready["tag"] == TAG
        first = case["featured"][0]
        assert first > case["scanned"][-1]                     # features only after the gate
        assert FIRST_SECONDS <= ready["at"] - first < FIRST_SECONDS + 0.2, name
        assert ready["at"] < 2.5, name                         # the first verdict ~2 s in
        assert ready["n"] <= COLLECT_FPS * FIRST_SECONDS + 2
        more = case["more"]
        assert len(more) >= (30 - 2.5) // (FOLLOW_SECONDS + 0.5) - 1, name     # it keeps going
        assert all(FOLLOW_SECONDS - 0.3 <= m["at"] - m["from"] < FOLLOW_SECONDS + 0.3 for m in more), name
        assert all(m["n"] <= FOLLOW_FPS * FOLLOW_SECONDS + 2 for m in more), name
        gaps = [b - a for a, b in zip(case["featured"], case["featured"][1:]) if a > ready["at"]]
        assert max(gaps) <= 1 / MIN_FOLLOW_FPS + 0.05, name     # never more than ~200 ms apart
        assert more[0]["from"] > ready["at"] and more[-1]["at"] > 27, name


def test_the_first_verdict_carries_the_reads_that_passed_the_gate():
    """A swapped middle (youtu.be/1JoCK6qD5pE) blanks the dctmark tag for seconds at a time: on
    YouTube it read on the 3 scan frames of the first half second, then on 0 to 2 of the 12
    frames collected next, and the service worker, counting only those, said gray. The reads
    that passed the gate go with the first stretch, so the worker can count them too. Only
    reads of the gated tag, and a restart (the worker lost the session) sends them again."""
    fade = lambda t: TAG if t < 0.8 else None                    # noqa: E731
    other_first = lambda t: 0x9999 if t < 0.3 else TAG if t < 1.5 else None   # noqa: E731
    got = _run({"fade": {"frames": _frames(5, tag=fade)},
                "other": {"frames": _frames(6, tag=other_first)},
                "restart": {"frames": _frames(3, tag=fade) + [{"restart": True}] + _frames(3, start=3)}})
    [ready] = got["fade"]["ready"]
    assert ready["reads"] == [[TAG, 0]] * MIN_TAG_FRAMES
    [ready] = got["other"]["ready"]
    assert ready["reads"] == [[TAG, 0]] * MIN_TAG_FRAMES                  # not the other tag's read
    first, again = got["restart"]["ready"]
    assert first["reads"] == again["reads"] == [[TAG, 0]] * MIN_TAG_FRAMES


def test_seeking_back_or_a_new_source_starts_over():
    frames = _frames(0.3, tag=TAG)                              # read at 0, 0.25 ...
    frames += _frames(0.4, tag=TAG, start=0.1)                  # then back to 0.1: two more
    frames += _frames(10, start=0.5)
    reset = _frames(0.3, tag=TAG) + [{"reset": True}] + _frames(0.3, tag=TAG, start=5) + _frames(10, start=5.3)
    first_reset = _frames(1.0, tag=TAG) + [{"reset": True}] + _frames(GIVE_UP_S + 1, start=5)
    got = _run({"seek": {"frames": frames}, "reset": {"frames": reset},
                "first_reset": {"frames": first_reset}})
    assert got["seek"]["ready"] == [] and got["reset"]["ready"] == []
    assert got["first_reset"]["ready"] == []                   # a partial first stretch is dropped
    assert got["first_reset"]["states"] == ["scanning", "first", "scanning", "idle"]


def test_a_clip_that_ends_early_is_checked_on_what_was_collected():
    """A clip that ends before FIRST_SECONDS of features is checked on `ended`, if there are
    enough frames to choose a manifest; one that ends while following hands over the rest."""
    short = _frames(1.8, tag=TAG) + [{"ended": True}]
    tiny = _frames(0.9, tag=TAG) + [{"ended": True}]
    scanning = _frames(0.2, tag=TAG) + [{"ended": True}]
    following = _frames(4.5, tag=TAG) + [{"ended": True}]
    got = _run({"short": {"frames": short}, "tiny": {"frames": tiny}, "scanning": {"frames": scanning},
                "following": {"frames": following}})
    [ready] = got["short"]["ready"]
    assert ready["tag"] == TAG and ready["n"] == len(got["short"]["featured"]) >= 8
    assert got["tiny"]["ready"] == [] and got["tiny"]["states"][-1] == "first"
    assert got["scanning"]["ready"] == []
    f = got["following"]
    assert len(f["ready"]) == 1 and f["more"] and f["more"][-1]["at"] > 4.3   # the tail isn't lost


def test_a_lost_session_starts_a_fresh_first_stretch_and_stop_reads_nothing():
    got = _run({"restart": {"frames": _frames(3, tag=TAG) + [{"restart": True}] + _frames(3, tag=TAG, start=3)},
                "stop": {"frames": _frames(2.2, tag=TAG) + [{"stop": True}] + _frames(5, tag=TAG, start=2.2)}})
    r = got["restart"]
    assert len(r["ready"]) == 2 and r["checking"] and len(r["checking"]) == 1   # same tag, no new gate
    assert r["ready"][1]["at"] - r["ready"][0]["at"] > FIRST_SECONDS
    s = got["stop"]
    assert len(s["ready"]) == 1 and s["states"][-1] == "stopped"
    assert max(s["featured"]) < 2.2                              # nothing read after stop()


def test_badge_shows_only_checked_verdicts_and_keeps_text_short():
    long_title = "Partly matches · signed by " + "a" * 80
    got = _run({}, badges=[
        {"level": "grey", "title": "No framemark signature found", "lines": []},
        {"level": "green", "title": "Signed by alice.example", "lines": ["Checked 80 frames."]},
        {"level": "red", "title": "Changed since signing", "lines": ["3 frames of 80 checked don't match."]},
        {"level": "amber", "title": long_title, "lines": ["x"]},
        {"level": "purple", "title": "Signed by mallory", "lines": []},
        None,
    ])["badges"]
    assert got[0] is None and got[4] is None and got[5] is None   # grey and unknown: nothing drawn
    assert got[1] == {"level": "green", "text": "Signed by alice.example",
                      "detail": "Checked 80 frames.\nClick for the details. framemark never draws inside the video.", "panel": None}
    assert got[2]["level"] == "red" and got[2]["text"] == "Changed since signing"
    assert len(got[3]["text"]) <= 60 and got[3]["text"].endswith("…")


def test_badge_never_overlaps_the_picture():
    """A label inside the frame can be burned into any video, so the badge sits outside it: a
    tab above the top edge, else below the bottom edge, else nowhere."""
    got = _run({})["positions"]
    # At the picture's top-left corner.
    assert got["room_above"] == {"top": 76, "left": 50, "side": "above"}
    assert got["at_top"] == {"top": 362, "left": 50, "side": "below"}
    assert got["scrolled_up"] == {"top": 262, "left": 50, "side": "below"}
    assert got["fills_view"] is None                  # no room outside: the toolbar icon carries it
    assert got["right_edge"] == {"top": 76, "left": 1080, "side": "above"}    # kept on screen
    assert got["small"] is None and got["offscreen"] is None
    for at, (top, h) in [(got["room_above"], (100, 360)), (got["at_top"], (0, 360)), (got["scrolled_up"], (-100, 360))]:
        assert at["top"] + 22 <= top or at["top"] >= top + h          # never on the picture


def test_the_badge_anchors_to_the_picture_not_the_letterboxed_box():
    """A <video> box is often the player's size with the picture letterboxed inside it; the
    badge goes above the picture's own top-right corner (badge.pictureRect)."""
    got = _run({})["pictures"]
    box = lambda top, left, w, h: {"top": top, "left": left, "width": w, "height": h,      # noqa: E731
                                   "right": left + w, "bottom": top + h}
    assert got["fills"] == box(100, 0, 640, 360)                    # 16:9 in a 16:9 box
    assert got["pillarbox_4x3"] == box(100, 80, 480, 360)           # bars left and right
    assert got["vertical"] == box(100, 218.75, 202.5, 360)          # a phone video in a 16:9 player
    assert got["letterbox_wide"] == box(100 + 60, 0, 640, 360)      # bars above and below
    assert got["cover"] == box(100, 0, 640, 360)                    # cover fills the box
    assert got["unknown_size"] == box(100, 0, 640, 360)             # no size yet: the box


def test_toolbar_mark_follows_the_verdict():
    got = _run({}, badges=[
        {"level": "grey", "title": "No framemark signature found", "lines": []},
        {"level": "green", "title": "Signed by alice.example", "lines": []},
        {"level": "amber", "title": "Partly matches", "lines": []},
        {"level": "red", "title": "Changed since signing", "lines": []},
        {"level": "purple", "title": "x", "lines": []},
        None,
    ])["toolbar"]
    assert got[0] is None and got[4] is None and got[5] is None
    assert got[1] == {"text": "✓", "color": "#1a7f37",
                      "title": "framemark: Signed by alice.example. Click for the full check."}
    assert (got[2]["text"], got[3]["text"]) == ("!", "✗")


def test_badge_element_uses_text_only_and_cleans_up():
    got = _run({})["badgeElement"]
    assert got["shown"] == {
        "tag": "framemark-badge", "mode": "closed",
        "text": "framemark · Signed by <b>x</b>",                 # as text, never markup
        "title": "one\nClick for the details. framemark never draws inside the video.",
        "display": "block", "top": "76px", "left": "50px", "all": "initial",     # above the top-left corner
        "background": "#1a7f37", "listeners": ["resize", "scroll"],
        "visibility": "visible", "radius": "6px 6px 0 0",
    }
    # No room above (video at the top of the window): a tab under its bottom edge instead.
    assert got["below"] == {"display": "block", "top": "362px", "radius": "0 0 6px 6px"}
    assert got["small"] == "none" and got["offscreen"] == "none"
    assert got["replaced"] == 1                                 # one badge per video, never two
    assert got["cleared"] == {"children": 0, "listeners": []}


def test_the_panel_goes_beside_the_picture_and_never_on_it():
    """The badge opens in place, and framemark's rule still holds: nothing on the picture, nor on
    another video. Where there's no room there is no panel (the click opens the popup)."""
    out = _run({})
    got = out["panels"]
    assert got["beside"] == {"top": 94, "left": 692, "maxHeight": 698, "side": "right"}   # level with the picture's top edge
    assert got["left_of_it"]["side"] == "left" and got["left_of_it"]["left"] == 308
    assert got["under_it"]["side"] == "below" and got["under_it"]["top"] == 282      # a phone held upright
    assert got["above_it"]["side"] == "above"
    assert 160 <= got["short_window"]["maxHeight"] < 300                      # smaller, and it scrolls
    assert got["no_room"] is None
    assert got["next_video"]["side"] not in ("right", None)                  # another video is there
    assert got["stays"]["side"] == "below"                    # it doesn't jump sides while it still fits
    assert out["sweep"]["bad"] == [] and out["sweep"]["placed"] > 500


def test_the_panel_opens_as_near_the_badge_as_it_can():
    """The badge sits at the picture's left end, so the free side nearest to it wins. Across a wide
    picture (YouTube), a line in the verdict's color runs from the badge along the picture's top
    edge, outside it, to the panel."""
    out = _run({})
    got = out["panels"]
    assert got["both_sides"]["side"] == "left"                             # next to the badge, not across the picture
    assert got["badge_under"]["side"] == "below"
    assert out["links"]["beside"] == {"left": 250, "top": 94, "width": 442, "height": 4}   # the picture starts at 100
    assert out["links"]["left_of_it"] is None and out["links"]["under_it"] is None    # already side by side
    assert out["sweep"]["badLinks"] == []
    link = _run({})["badgeElement"]["link"]
    assert link == {"left": "250px", "top": "94px", "width": "442px", "background": "#1a7f37",
                    "after": "#c62828", "closed": True}


def test_a_click_expands_the_badge_and_collapses_it():
    """docs/extension.md "Details". A page can make up a click, so only the viewer's own counts."""
    got = _run({})["badgeElement"]
    assert got["element"] == {"tag": "button", "type": "button"}       # Tab, Enter and Space work
    assert got["collapsed"] == {"expanded": "false", "visible": False}
    assert got["untrusted"] == {"opened": 0, "visible": False}
    assert got["clickStopped"] is True and got["keyStopped"] is True    # Space doesn't also pause the video
    assert got["panelKeyStopped"] is True
    opened = got["open"]
    assert opened["visible"] is True and opened["expanded"] == "true" and opened["opened"] == 0
    assert (opened["left"], opened["top"]) == ("692px", "94px")           # beside the picture
    assert opened["text"] == "framemark · Signed by <b>x</b>"                # the badge itself stays short
    for words in ("Signed by <b>x</b>", "one", "Picture Matches",
                  "Identity Checked by framemark framemark checked <i>x</i>."):       # text, never markup
        assert words in opened["panel"]
    assert got["closedByClick"] == {"visible": False, "expanded": "false"} and got["reopened"] is True
    assert got["madeUpClose"] is True                                  # the page can't close it either
    assert got["escapeInside"] == {"stopped": True, "visible": False, "focused": True}
    assert got["escapeOutside"] == {"stopped": False, "visible": False, "focused": False}   # the page's Escape
    assert got["clickInside"] is True and got["clickOutside"] is False
    # Listening on the page only while it's open.
    assert opened["listeners"] == ["keydown", "pointerdown", "resize", "scroll"]
    assert got["listenersClosed"] == ["resize", "scroll"]


def test_the_expanded_badge_points_to_the_popup():
    """A page could draw a panel like this one, so it says so and ends at framemark's own popup."""
    got = _run({})["badgeElement"]
    assert "A web page could fake this panel, but not framemark's own popup." in got["open"]["panel"]
    assert "Open the full details" in got["open"]["panel"]
    assert got["openedSoFar"] == 0                                      # expanding alone never opens it
    assert got["noRoom"] == {"visible": False, "opened": 1}               # no room beside the picture: the popup
    assert got["buttonUntrusted"] == 1
    assert got["button"]["opened"] == 2
    # If Chrome won't open the popup, say where it is, then go back to the verdict.
    assert got["fallback"] == got["duringFallback"] == "Click the framemark button in Chrome's toolbar"
    assert got["afterFallback"] == {"text": "framemark · Changed since signing", "background": "#c62828"}


def test_the_panel_follows_the_layout_and_the_verdict():
    got = _run({})["badgeElement"]
    assert got["updated"]["sameButton"] is True and got["updated"]["visible"] is True
    assert "Changed since signing" in got["updated"]["panel"] and "Matches" not in got["updated"]["panel"]
    # The page scrolled or resized and no room is left: it closes rather than cover the picture.
    assert got["roomGone"] == {"visible": False, "expanded": "false", "badge": "block"}


def test_a_new_verdict_updates_the_badge_in_place():
    """A followed video gets a verdict every 2 s: rebuilding the button each time would lose a
    click half way through, and keyboard focus."""
    got = _run({})["badgeElement"]
    assert got["sameButton"] is True and got["replaced"] == 1


def test_the_popup_switches_one_https_host_at_a_time():
    """sites.pageHost: the popup's per-site switch names the page's https host, nothing else
    (no http, ports, credentials or other schemes). The only optional host permission is
    every https site; a single site is a narrower request within it."""
    urls = ["https://www.youtube.com/watch?v=x", "https://m.youtube.com/shorts/y",
            "https://youtube.com.evil.example/?u=https://www.youtube.com/", "http://www.youtube.com/watch?v=x",
            "https://www.youtube.com:8443/", "https://user:pw@www.youtube.com/", "chrome://extensions/",
            "file:///tmp/a.mp4", "not a url"]
    got = _run({}, urls=urls)
    assert got["hosts"] == ["www.youtube.com", "m.youtube.com", "youtube.com.evil.example",
                            None, None, None, None, None, None]
    manifest = json.loads((EXT / "manifest.json").read_text())
    assert manifest["optional_host_permissions"] == got["everyOrigins"] == ["https://*/*"]


FIXTURES = ROOT / "tests" / "fixtures" / "extension"
# Per-frame ceilings, about 10x what an M3 Max takes (docs/bench/extension-cpu.md), so a slow CI
# runner passes and only a gross regression (an accidental full-frame copy per read, say) fails.
SCAN_CEILING_MS, FEATURES_CEILING_MS = 150, 300


def test_cpu_benchmark_runs_and_stays_in_budget(wasm):  # noqa: F811
    p = subprocess.run([NODE, str(EXT / "tests" / "bench.mjs"), str(wasm), str(FIXTURES), "15"],
                       capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    got = json.loads(p.stdout)
    assert got["rates"] == {"SCAN_FPS": SCAN_FPS, "COLLECT_FPS": COLLECT_FPS, "FIRST_SECONDS": FIRST_SECONDS,
                            "FOLLOW_FPS": FOLLOW_FPS, "MIN_FOLLOW_FPS": MIN_FOLLOW_FPS, "FOLLOW_BUDGET_MS": 100,
                            "SCAN_GIVE_UP_S": GIVE_UP_S}
    for r in got["rows"]:
        assert int(r["follow_size"].split("x")[1]) <= 480, r          # followed at most 480p
        assert r["follow_gap_ms"] <= 200, r                            # never more than 200 ms apart
    sizes = {(r["width"], r["height"]) for r in got["rows"]}
    assert {(854, 480), (1280, 720), (1920, 1080), (1080, 1920)} <= sizes
    for r in got["rows"]:
        assert r["scan_ms"] < SCAN_CEILING_MS and r["features_ms"] < FEATURES_CEILING_MS, r


def test_follow_frames_are_read_at_480p_in_steps_of_at_most_2x():
    """capture.readSize / shrinkSteps: follow-up frames are at most 480 tall, reached by halving
    and then one step of at most 2x (a single big bilinear shrink aliases)."""
    script = (
        "import { readSize, shrinkSteps } from './extension/lib/capture.mjs';"
        "const cases = [[1920, 1080], [1280, 720], [3840, 2160], [854, 480], [640, 360], [1080, 1920]];"
        "console.log(JSON.stringify(cases.map(([w, h]) => { const t = readSize(w, h, 480);"
        " return { t, steps: shrinkSteps(w, h, t) }; })));")
    p = subprocess.run([NODE, "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    got = json.loads(p.stdout)
    sz = lambda w, h: {"width": w, "height": h}          # noqa: E731
    assert got[0] == {"t": sz(854, 480), "steps": [sz(960, 540), sz(854, 480)]}
    assert got[1] == {"t": sz(854, 480), "steps": [sz(854, 480)]}          # 1.5x: one step
    assert got[2]["steps"] == [sz(1920, 1080), sz(960, 540), sz(854, 480)]
    assert got[3] == {"t": sz(854, 480), "steps": []} and got[4] == {"t": sz(640, 360), "steps": []}
    assert got[5]["t"] == sz(270, 480)                                      # portrait keeps its shape
    for case in got:
        prev = None
        for s in case["steps"]:
            if prev:
                assert prev["height"] / s["height"] <= 2 + 1e-9
            prev = s
