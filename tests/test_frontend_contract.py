"""Contract tests for the static frontend.

``web/`` has no build step and no JS test runner, and its three files talk to
each other only through string keys: element ids, CSS class names, CSS custom
properties, font files and config keys. Those joins are exactly what breaks
silently during a rename, so they are asserted here from the source text.

These tests check that the names on both sides of each join still line up. Two
groups run JavaScript: the music backdrop colour test and the metadata badge tests
execute app.js's own functions in Node, and skip themselves when Node isn't installed.
"""
import colorsys
import json
import re
import shutil
import subprocess

import pytest

APP_JS = "web/app.js"
SETTINGS_JS = "web/settings.js"
INDEX_HTML = "web/index.html"
SETTINGS_HTML = "web/settings.html"
STYLES_CSS = "web/styles.css"
PROXY_PY = "proxy/app.py"

# Ids referenced defensively by settings.js (guarded by `has(...)`) that are
# deliberately absent from the HTML. Adding to this list is a design decision.
OPTIONAL_IDS = {"adminKey"}

# The kiosk cannot render without these.
REQUIRED_INDEX_IDS = {
    "stage",
    "posterA",
    "posterB",
    "nowShowing",
    "nowShowingTitle",
    "nowShowingProgressBar",
    "nowShowingPoster",
    "nowShowingMetadataIcons",
    "nowShowingBackdrop",
    "nowShowingArtist",
    "nowShowingSong",
    "nowShowingPauseBadge",
    "nowShowingUpNext",
}

# The settings page cannot save without these.
REQUIRED_SETTINGS_IDS = {
    "buildInfo",
    "sectionId",
    "rotateSec",
    "plexUrl",
    "plexToken",
    "plexDevices",
    "plexInsecure",
    "btnSave",
    "btnRestart",
    "btnPing",
    "btnTry",
    "btnPreviewRotation",
    "btnPreviewNowPlaying",
    "btnPreviewMusicVideo",
    "musicVideoSectionId",
    "testOut",
}

# Config keys the proxy supplies but the settings page must never write back.
SERVER_OWNED_KEYS = {"hostname", "ip", "configured", "youtubePaired"}

# Saved for the proxy alone; GET /api/config never hands it to the kiosk.
PROXY_ONLY_KEYS = {"youtubeScreenId"}


# --------------------------------------------------------------------------
# Extraction helpers
# --------------------------------------------------------------------------
def js_element_ids(js):
    """Ids looked up via getElementById, or the has()/el() shorthands."""
    pattern = r"""(?:getElementById|\bhas|\bel)\(\s*['"]([^'"]+)['"]\s*\)"""
    return set(re.findall(pattern, js))


def html_ids(html):
    return set(re.findall(r"""\bid=["']([^"']+)["']""", html))


def js_array_literal(js, name):
    """Parse `const <name> = ['a', 'b'];` into a list of strings."""
    match = re.search(name + r"\s*=\s*\[([^\]]*)\]", js)
    assert match, "could not find the " + name + " array in the source"
    return re.findall(r"""['"]([^'"]+)['"]""", match.group(1))


@pytest.fixture
def transition_types(source):
    types = js_array_literal(source(SETTINGS_JS), "transitionCheckboxes")
    assert types, "settings.js must list the selectable transitions"
    return types


# --------------------------------------------------------------------------
# Element ids
# --------------------------------------------------------------------------
def test_kiosk_uses_only_ids_that_exist_in_index_html(source):
    referenced = js_element_ids(source(APP_JS))
    available = html_ids(source(INDEX_HTML))
    assert referenced <= available, (
        "app.js looks up ids that index.html does not define: "
        + repr(sorted(referenced - available))
    )


def test_index_html_defines_every_required_id(source):
    assert REQUIRED_INDEX_IDS <= html_ids(source(INDEX_HTML))


def test_settings_page_uses_only_ids_that_exist_in_settings_html(source, transition_types):
    referenced = js_element_ids(source(SETTINGS_JS))
    referenced |= {"transition-" + t for t in transition_types}
    available = html_ids(source(SETTINGS_HTML)) | OPTIONAL_IDS
    assert referenced <= available, (
        "settings.js looks up ids that settings.html does not define: "
        + repr(sorted(referenced - available))
    )


def test_settings_html_defines_every_required_id(source):
    assert REQUIRED_SETTINGS_IDS <= html_ids(source(SETTINGS_HTML))


def test_every_settings_input_is_read_by_settings_js(source, transition_types):
    """A control nobody reads is a control that silently does nothing."""
    html = source(SETTINGS_HTML)
    input_ids = set(
        re.findall(r"""<(?:input|select|textarea)[^>]*\bid=["']([^"']+)["']""", html)
    )
    read = js_element_ids(source(SETTINGS_JS)) | {
        "transition-" + t for t in transition_types
    }
    assert input_ids <= read, (
        "settings.html has controls settings.js never reads: "
        + repr(sorted(input_ids - read))
    )


def test_html_ids_are_unique(source):
    for path in (INDEX_HTML, SETTINGS_HTML):
        found = re.findall(r"""\bid=["']([^"']+)["']""", source(path))
        assert len(found) == len(set(found)), "duplicate id in " + path


# --------------------------------------------------------------------------
# Poster transitions: settings.js <-> settings.html <-> styles.css <-> app.js
# --------------------------------------------------------------------------
def test_every_transition_has_a_checkbox(source, transition_types):
    html = source(SETTINGS_HTML)
    for name in transition_types:
        assert 'id="transition-' + name + '"' in html, name + " has no checkbox"


def test_every_transition_has_css(source, transition_types):
    css = source(STYLES_CSS)
    for name in transition_types:
        assert ".poster.transition-" + name in css, (
            name + " is selectable but styles.css has no rule for it, so the "
            "poster would jump instead of animating"
        )


def test_directional_transitions_define_all_three_states(source, transition_types):
    """app.js drives transitions with `entering` -> `visible` -> `exiting`."""
    css = source(STYLES_CSS)
    for name in transition_types:
        if name == "crossfade":
            continue  # crossfade is opacity-only and needs no entering state
        for state in ("entering", "visible", "exiting"):
            selector = ".poster.transition-" + name + "." + state
            assert selector in css, "missing CSS rule " + selector


def test_app_js_builds_the_transition_class_names_css_defines(source):
    assert "`transition-${randomTransitionType}`" in source(APP_JS)


def test_crossfade_is_the_documented_fallback(source, transition_types):
    assert "crossfade" in transition_types
    # Proxy default, kiosk default and settings-page fallback must agree.
    assert "'transitionTypes', ['crossfade']" in source(PROXY_PY)
    assert "['crossfade']" in source(APP_JS)
    assert "['crossfade']" in source(SETTINGS_JS)


def test_unused_css_transitions_are_flagged(source, transition_types):
    """Catches a transition that was styled but never wired into the UI."""
    css = source(STYLES_CSS)
    styled = set(re.findall(r"\.poster\.transition-([a-z-]+?)(?:\.|\s|,|\{)", css))
    unreachable = styled - set(transition_types)
    assert unreachable == {"blur-transition"}, (
        "styles.css transitions that no setting can select changed: "
        + repr(sorted(unreachable))
        + " -- either expose them in settings.js or drop the CSS"
    )


# --------------------------------------------------------------------------
# CSS custom properties written by app.js
# --------------------------------------------------------------------------
def test_every_custom_property_app_js_sets_is_declared_in_root(source):
    app_js = source(APP_JS)
    css = source(STYLES_CSS)
    root = re.search(r":root\s*\{(.*?)\}", css, re.S)
    assert root, "styles.css must declare a :root block with the defaults"
    declared = set(re.findall(r"(--[a-z-]+)\s*:", root.group(1)))
    written = set(re.findall(r"""setProperty\(\s*['"](--[a-z-]+)['"]""", app_js))
    assert written, "app.js should theme the page through custom properties"
    assert written <= declared, (
        "app.js sets custom properties with no :root default, so the kiosk "
        "renders unstyled until config loads: " + repr(sorted(written - declared))
    )


def test_poster_dimming_is_driven_by_the_configured_strength(source):
    css = source(STYLES_CSS)
    assert ".poster.dim" in css
    assert "brightness(var(--poster-dim-brightness" in css
    assert "setProperty('--poster-dim-brightness'" in source(APP_JS)


def test_progress_track_default_matches_the_hex_default(source):
    """The :root rgba() and the settings-page hex default must be the same colour."""
    css = source(STYLES_CSS)
    match = re.search(
        r"--progress-track-color:\s*rgba\((\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\)", css
    )
    assert match, "styles.css must default --progress-track-color to an rgba()"
    r, g, b, alpha = int(match.group(1)), int(match.group(2)), int(match.group(3)), float(match.group(4))
    assert (r, g, b) == (0x78, 0x84, 0x96), "should match the #788496 default"
    assert alpha == 0.92, "should match the progressTrackOpacity default"


# --------------------------------------------------------------------------
# Metadata badges
# --------------------------------------------------------------------------
def _run_badges(source, calls):
    """Run app.js's badge functions in Node: calls is [[function name, [args]], ...]; returns
    each call's result, with badgeHtml's markup for the badge alongside ({badge, html})."""
    body = source(APP_JS)
    code = body[body.index("// ---- metadata badges ----"):body.index("function hexToRgb")]
    code += re.search(r"  function escapeHtml\(s\) \{.*?\n  \}\n", body, re.S).group(0)
    script = code + "\nconst calls = " + json.dumps(calls) + ";\n" \
        "const fns = { videoBadge, audioBadge, ratingBadge };\n" \
        "console.log(JSON.stringify(calls.map(([f, a]) => { const b = fns[f](...a);\n" \
        "  return b && { badge: b, html: badgeHtml(b) }; })));"
    return json.loads(subprocess.run(["node"], input=script, capture_output=True, text=True,
                                     check=True).stdout)


def _shown(result):
    """What a badge reads: its lead (or mark) and its box text, or its rating words."""
    if result is None:
        return None
    b = result["badge"]
    return (b.get("lead") or b.get("mark"), b.get("text") or b.get("title"), b["color"])


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js to run app.js's badge code")


@needs_node
def test_the_video_badge_names_resolution_and_hdr(source):
    cases = {
        ("1080", ""): ("HD", "1080", "gold"),
        ("4k", ""): ("UHD", "4K", "gold"),
        ("4k", "HDR10"): ("4K", "HDR", "gold"),
        ("4k", "HDR10+"): ("4K", "HDR10+", "gold"),
        ("4k", "Dolby Vision"): ("4K", "VISION", "gold"),
        ("720", ""): ("HD", "720", "gold"),
        ("480", ""): ("SD", "480", "gold"),      # the PNG set had no 480 badge
        ("sd", ""): ("SD", "STANDARD", "gold"),
        ("1080p", "HDR10"): ("1080", "HDR", "gold"),
        ("", ""): None,
        ("weird", ""): None,
    }
    out = _run_badges(source, [["videoBadge", list(k)] for k in cases])
    assert [_shown(r) for r in out] == list(cases.values())
    vision = out[list(cases).index(("4k", "Dolby Vision"))]
    assert 'class="badge-box-mark"' in vision["html"], "Dolby Vision should carry the Dolby mark"


@needs_node
def test_the_audio_badge_names_what_plex_reports(source):
    """Dan, 2026-09-30. The PNGs went by channel count alone: Atmos showed "5.1 SURROUND",
    every 7.1 track had no badge, and a 6.1 DTS track showed "TRUEHD 7.1"."""
    cases = {
        ("TRUEHD", "7.1", "dolby truehd + dolby atmos"): ("dolby", "ATMOS"),
        ("EAC3", "5.1", "dolby digital plus + dolby atmos"): ("dolby", "ATMOS"),
        ("TRUEHD", "7.1", ""): ("dolby", "TRUEHD 7.1"),
        ("EAC3", "5.1", ""): ("dolby", "DIGITAL+ 5.1"),
        ("AC3", "5.1", ""): ("dolby", "DIGITAL 5.1"),
        ("DCA", "7.1", "ma + dts:x"): ("speaker", "DTS:X 7.1"),
        ("DCA", "6.1", "ma"): ("speaker", "DTS-HD MA 6.1"),
        ("DCA", "5.1", "dts"): ("speaker", "DTS 5.1"),
        ("AAC", "2.0", "lc"): ("speaker", "2.0 STEREO"),
        ("FLAC", "1.0", ""): ("speaker", "MONO"),
        ("AAC", "7.1", "lc"): ("speaker", "7.1 SURROUND"),
        ("OPUS", "", ""): ("speaker", "OPUS"),
        ("", "", ""): None,
    }
    out = _run_badges(source, [["audioBadge", list(k)] for k in cases])
    assert [_shown(r) and _shown(r)[:2] for r in out] == list(cases.values())


@needs_node
def test_the_rating_badge_covers_every_rating_with_a_fallback(source):
    cases = {
        "PG-13": ("PG-13", "PARENTS STRONGLY CAUTIONED", "orange"),
        "G": ("G", "GENERAL AUDIENCES", "green"),
        "R": ("R", "RESTRICTED", "red"),
        "TV-MA": ("TV-MA", "MATURE AUDIENCES ONLY", "red"),
        "TV-Y7-FV": ("TV-Y7-FV", "DIRECTED TO OLDER CHILDREN", "green"),
        "TV-Y7 FV": ("TV-Y7-FV", "DIRECTED TO OLDER CHILDREN", "green"),
        "Not Rated": ("NR", "NOT RATED", "gray"),
        "Passed": ("PASSED", "APPROVED", "gray"),
        "": ("N/A", "NOT RATED", "gray"),
        "N/A": ("N/A", "NOT RATED", "gray"),
        "gb/15": ("15", "RATED 15", "gray"),     # a country prefix is dropped
        "18+": ("18+", "RATED 18+", "gray"),
    }
    out = _run_badges(source, [["ratingBadge", [k]] for k in cases])
    assert [_shown(r) for r in out] == list(cases.values())


@needs_node
def test_badge_text_from_plex_is_escaped(source):
    out = _run_badges(source, [["ratingBadge", ['<img src=x onerror=alert(1)>']]])
    assert "<img" not in out[0]["html"] and "&lt;IMG" in out[0]["html"]


@needs_node
def test_every_badge_class_is_styled(source):
    calls = [["videoBadge", ["4k", "Dolby Vision"]], ["videoBadge", ["1080", ""]],
             ["audioBadge", ["TRUEHD", "7.1", "dolby truehd + dolby atmos"]], ["audioBadge", ["AAC", "2.0", "lc"]],
             ["ratingBadge", ["PG-13"]], ["ratingBadge", ["G"]], ["ratingBadge", ["R"]], ["ratingBadge", [""]],
             ["audioBadge", ["DCA", "5.1", "ma"]]]
    classes = set()
    for r in _run_badges(source, calls):
        for attr in re.findall(r'class="([^"]+)"', r["html"]):
            classes.update(attr.split())
    css = source(STYLES_CSS)
    classes.discard("badge-tag")   # the default layout; only badge-rating differs from it
    unstyled = sorted(c for c in classes if not re.search(r"\." + re.escape(c) + r"(?![\w-])", css))
    assert unstyled == [], "badge classes with no CSS rule: " + repr(unstyled)


def test_badges_need_no_image_files(source, repo_root):
    """The badges are drawn, not loaded: no PNG icon set to keep in step with the formats."""
    assert "info-icons" not in source(APP_JS)
    assert not (repo_root / "web/info-icons").exists()


def test_every_font_face_file_is_in_the_repo(source, repo_root):
    urls = re.findall(r"@font-face\s*\{[^}]*?url\('([^']+)'\)", source(STYLES_CSS))
    assert urls, "the badges need their font"
    missing = [u for u in urls if not (repo_root / "web" / u).is_file()]
    assert missing == [], missing
    assert (repo_root / "web/fonts/LeagueSpartan-OFL.txt").is_file(), "ship the font's licence with it"


def test_the_default_marquee_font_is_served_from_the_pi(source):
    """Bebas Neue, the default and the wall's marquee font, comes from web/fonts, not Google
    Fonts (Dan, 2026-09-30: no Google services; it also renders with the internet down)."""
    css = source(STYLES_CSS)
    assert re.search(r"@font-face \{\s*font-family: 'Bebas Neue';\s*src: url\('fonts/BebasNeue-Regular.woff2'\)", css)
    for page in (INDEX_HTML, SETTINGS_HTML):
        assert "Bebas+Neue" not in source(page), page + " still asks Google Fonts for Bebas Neue"


def test_badges_keep_the_shape_of_the_icons_they_replaced(source):
    """The movie layout sizes the row from each badge's own box (height: auto), so the badge
    must carry the old 1408x238 aspect ratio and override the base icon height."""
    rule = re.search(r"(?m)^\.badge \{([^}]*)\}", source(STYLES_CSS)).group(1)
    assert "aspect-ratio: 1408 / 238;" in rule
    assert "height: auto;" in rule
    assert "container-type: inline-size;" in rule


# --------------------------------------------------------------------------
# Movie/TV: poster colour, the details line, the poster always full width
# --------------------------------------------------------------------------
def _run_js(source, names, calls, prelude="", setup="", path=APP_JS):
    """Run named top-level-in-the-IIFE functions (and consts) from app.js in Node.
    names: function or const names to lift; calls: JS expressions; returns their values.
    prelude runs before the lifted code (mocks it uses), setup after it (data built with it)."""
    body = source(path)
    parts = []
    for name in names:
        m = re.search(r"\n  ((?:const|let) %s = [^\n]*\n)" % re.escape(name), body) or \
            re.search(r"\n  ((?:async )?function %s\(.*?\n  \}\n)" % re.escape(name), body, re.S)
        assert m, "app.js has no " + name
        parts.append(m.group(1))
    # Promise.all: a call may be async; plain values pass straight through
    script = prelude + "".join(parts) + setup + \
        "\nPromise.all([" + ",".join(calls) + "]).then(v => console.log(JSON.stringify(v)));"
    return json.loads(subprocess.run(["node"], input=script, capture_output=True, text=True,
                                     check=True).stdout)


@needs_node
def test_the_details_line_names_the_episode_or_the_movie(source):
    out = _run_js(source, ["detailsText"], [
        "detailsText({mediaType: 'episode', title: 'Doom Patrol - S2E9 - Wax Patrol'})",
        "detailsText({mediaType: 'episode', title: 'Show - S?E? - Pilot - Part 1'})",
        "detailsText({mediaType: 'movie', title: 'Ghosted', year: 2023})",
        "detailsText({mediaType: 'movie', title: 'Ghosted'})",
        "detailsText({mediaType: 'episode', title: 'Odd Title'})",
    ])
    assert out == ["S2 · E9 · Wax Patrol", "S? · E? · Pilot - Part 1", "Ghosted · 2023", "Ghosted", "Odd Title"]


@needs_node
def test_the_end_time_counts_the_time_left(source):
    """Dan, 2026-10-04: a 12-hour clock with no AM/PM. The Pi's locale gave 24-hour, so the
    time is formatted by hand, not by toLocaleTimeString."""
    out = _run_js(source, ["endsAtText"], [
        "endsAtText(new Date(2026, 8, 30, 23, 0).getTime(), 47 * 60000)",
        "endsAtText(new Date(2026, 8, 30, 23, 30).getTime(), 35 * 60000)",   # past midnight
        "endsAtText(new Date(2026, 8, 30, 11, 50).getTime(), 15 * 60000)",   # noon hour
        "endsAtText(new Date(2026, 8, 30, 9, 0).getTime(), 3 * 60000)",
        "endsAtText(Date.now(), 0)",
        "endsAtText(Date.now(), -5)",
        "endsAtText(Date.now(), NaN)",
    ])
    assert out == ["Ends 11:47", "Ends 12:05", "Ends 12:05", "Ends 9:03", "", "", ""]
    assert "toLocaleTimeString" not in source(APP_JS)
    app_js = source(APP_JS)
    # recomputed on every progress tick, so a pause pushes the end time out
    assert re.search(r"function renderProgress\(\) \{(?:(?!\n  \}\n).)*renderEndsAt\(\);", app_js, re.S)


@needs_node
def test_the_poster_fills_the_width_when_the_crop_is_small(source):
    """Dan, 2026-09-30: "nothing we do should make those [black side bars] come back". A 2:3
    poster in a box a little shorter than it fills the box (cover); an episode frame (16:9)
    or anything needing more than POSTER_FILL_MAX_CROP is still drawn whole."""
    out = _run_js(source, ["POSTER_FILL_MAX_CROP", "posterFillCrop"], [
        "posterFillCrop(1000, 1500, 1080, 1580)",   # 2:3, box 2.5% short: fill
        "posterFillCrop(1000, 1500, 1080, 1620)",   # exactly fits: nothing to do
        "posterFillCrop(1920, 1080, 1080, 1580)",   # a wide frame: never cropped
        "posterFillCrop(1000, 1500, 1080, 1400)",   # 13% short: too much, drawn whole
        "posterFillCrop(0, 0, 1080, 1580)",         # not loaded yet
    ])
    assert 0.02 < out[0] < 0.03
    assert out[1:] == [0, 0, 0, 0]
    css = source(STYLES_CSS)
    assert re.search(r"\.now-showing:not\(\.music\) \.now-showing-poster\.fill \{\s*object-fit: cover;", css)
    app_js = source(APP_JS)
    assert "poster.onload = () => { placePauseBadge(); fitPoster(); };" in app_js


@needs_node
def test_the_poster_refits_when_its_box_changes_later(source):
    """Astra pass 1 #1: on a cold load the fallback marquee font wrapped, the poster's box was
    too short to fill, and when Bebas loaded and unwrapped it nothing refitted: bars stayed.
    A ResizeObserver on the poster refits on any change to its box."""
    prelude = """
const box = { w: 1080, h: 1400 };
const classes = new Set();
const poster = { naturalWidth: 1000, naturalHeight: 1500,
  get clientWidth() { return box.w; }, get clientHeight() { return box.h; },
  classList: { toggle: (c, on) => on ? classes.add(c) : classes.delete(c) } };
const nowShowing = { classList: { contains: () => false } };
const document = { getElementById: id => ({ nowShowingPoster: poster, nowShowing })[id] || null };
const requestAnimationFrame = f => f();
let observed = null;
class ResizeObserver { constructor(cb) { this.cb = cb; } observe(el) { observed = { el, cb: this.cb }; } }
const window = { ResizeObserver, addEventListener() {} };
"""
    out = _run_js(source, ["POSTER_FILL_MAX_CROP", "posterFillCrop", "fitPoster", "watchPosterBox"], [
        "(watchPosterBox(), observed !== null && observed.el === poster)",
        "(fitPoster(), classes.has('fill'))",          # 13% short: drawn whole
        "(box.h = 1580, observed.cb(), classes.has('fill'))",   # the title unwrapped: fill
    ], prelude=prelude)
    assert out == [True, False, True]


def test_the_marquee_and_bar_take_the_posters_colour(source):
    css = source(STYLES_CSS)
    # `initial` in :root makes the var() fall back to the configured colours
    assert "--movie-accent: initial;" in css
    assert "color: var(--movie-accent, var(--now-showing-color));" in css
    assert "background-color: var(--movie-accent, var(--progress-bar-color, #E0B44C));" in css
    app_js = source(APP_JS)
    assert "const accent = movieAccent(colors, cfg.nowShowingColor);" in app_js
    assert "nowShowing.style.setProperty('--movie-accent', accent);" in app_js
    # back to the configured colours between items and on the way back to the rotation
    assert app_js.count("nowShowing.style.removeProperty('--movie-accent');") >= 3
    # Dan, 2026-10-04: a mixed poster made the pick look random; standardize on the configured
    # colour unless the posterColorMarquee setting is on (off by default). The else branch
    # clears any accent; a changed setting reaches the kiosk when it reloads (the config watcher
    # does that once posters are showing).
    assert "posterColorMarquee:!!j.posterColorMarquee," in app_js
    assert "if (!isMusicVideo && data.poster && cfg.posterColorMarquee) {" in app_js
    assert 'id="posterColorMarquee"' in source(SETTINGS_HTML)
    assert "el('posterColorMarquee').checked = !!cfg.posterColorMarquee;" in source(SETTINGS_JS)


@needs_node
def test_a_muted_poster_still_colours_the_movie_marquee(source):
    """Dan, 2026-10-04: Lanterns' muted olive-green poster scored 0.149, under the 0.15 cutoff,
    and kept the default yellow. Movies and TV use a lower cutoff; the music screen keeps its
    own (white for near-greyscale art), and black-and-white art gets no accent either way."""
    names = ["rgbToHsl", "ACCENT_SECOND_GAP", "ACCENT_SECOND_MIN_SCORE", "ACCENT_MIN_SCORE",
             "MOVIE_ACCENT_MIN_SCORE", "MUTED_ACCENT_SAT", "hueGap", "artAccents"]
    setup = """
const px = (rgb) => { const h = rgbToHsl(...rgb); return { rgb, score: h.s * (1 - Math.abs(h.l - 0.5) * 2) }; };
const olive = Array(256).fill([85, 95, 60]).map(px);            // muted: scores about 0.14
const blackAndWhite = Array(256).fill([120, 122, 118]).map(px);  // about 0.02
const vividGreen = Array(256).fill([40, 170, 60]).map(px);      // well over 0.15
"""
    out = _run_js(source, names, [
        "olive[0].score",
        "artAccents(olive).accent",
        "artAccents(olive, MOVIE_ACCENT_MIN_SCORE).accent",
        "artAccents(blackAndWhite, MOVIE_ACCENT_MIN_SCORE).accent",
        "artAccents(vividGreen, MOVIE_ACCENT_MIN_SCORE).accent",
    ], setup=setup)
    assert 0.08 < out[0] < 0.15
    assert out[1] is None                                   # the music screen's cutoff: no accent
    # Dan, 2026-10-04: a muted poster gets a dusty version of its colour (sage for Lanterns'
    # olive), its saturation held at 28-35%, not lifted to 55% ("pea green")
    sage = re.fullmatch(r"hsl\((7\d|8\d), (\d+)%, 66%\)", out[2])
    assert sage and 28 <= int(sage.group(2)) <= 35, out[2]
    assert out[3] is None
    assert re.fullmatch(r"hsl\(1[23]\d, (5[5-9]|[6-9]\d)%, 66%\)", out[4]), out[4]   # vivid: unchanged rule
    app_js = source(APP_JS)
    assert "computeArtColors(prox(data.poster), MOVIE_ACCENT_MIN_SCORE).then(colors => {" in app_js
    # ...and computeArtColors hands it on (Astra P2: without this the test above still passed)
    assert "function computeArtColors(src, minScore = ACCENT_MIN_SCORE) {" in app_js
    assert "resolve({ backdrop, ...artAccents(pixels, minScore) });" in app_js


@needs_node
def test_a_poster_whose_colour_is_the_marquees_own_uses_its_second(source):
    """Dan, 2026-10-01: Doom Patrol's Season 3 poster is nearly all yellow, so its accent came out
    beside the default pale yellow; he expected the red that's also in it. When the accent's hue
    is within ACCENT_LIKE_CONFIGURED of the configured marquee colour, use the poster's second
    colour (at least ACCENT_SECOND_GAP away), if it has one."""
    names = ["rgbToHsl", "hexToRgb", "ACCENT_SECOND_GAP", "ACCENT_SECOND_MIN_SCORE", "ACCENT_MIN_SCORE",
             "MOVIE_ACCENT_MIN_SCORE", "MUTED_ACCENT_SAT", "hueGap", "artAccents", "ACCENT_LIKE_CONFIGURED", "movieAccent"]
    # scored pixels as computeArtColors builds them
    setup = """
const px = (rgb) => { const h = rgbToHsl(...rgb); return { rgb, score: h.s * (1 - Math.abs(h.l - 0.5) * 2) }; };
const yellowRed = [...Array(200).fill([232, 190, 20]), ...Array(20).fill([200, 25, 40]), ...Array(36).fill([20, 20, 20])].map(px);
const yellowOnly = [...Array(220).fill([232, 190, 20]), ...Array(36).fill([20, 20, 20])].map(px);
const blueRed = [...Array(200).fill([30, 90, 220]), ...Array(20).fill([200, 25, 40]), ...Array(36).fill([20, 20, 20])].map(px);
const grey = Array(256).fill([128, 128, 128]).map(px);
"""
    out = _run_js(source, names, [
        "artAccents(yellowRed)",
        "artAccents(grey)",
        "movieAccent(artAccents(yellowRed), '#E0B44C')",    # yellow like the default: the red
        "movieAccent(artAccents(yellowOnly), '#E0B44C')",   # no second colour: keep the yellow
        "movieAccent(artAccents(blueRed), '#E0B44C')",      # unlike the default: keep the blue
        "movieAccent(artAccents(yellowRed), '#cccccc')",    # a grey marquee colour: no rule
        "movieAccent(artAccents(grey), '#E0B44C')",
        "movieAccent(null, '#E0B44C')",
    ], setup=setup)
    hue = lambda c: int(re.match(r"hsl\((\d+),", c).group(1))
    first, none = out[0], out[1]
    assert 40 <= hue(first["accent"]) <= 55 and 345 <= hue(first["second"]) <= 359, first
    assert none == {"accent": None, "accentHue": None, "second": None, "secondHue": None}
    assert out[2] == first["second"]                     # the red
    assert 40 <= hue(out[3]) <= 55                       # still yellow
    assert 210 <= hue(out[4]) <= 230                     # still blue
    assert out[5] == first["accent"]
    assert out[6] is None and out[7] is None


def test_the_marquee_box_is_trimmed_to_its_capitals(source):
    """Dan, 2026-10-01: the space between NOW SHOWING and the bar was the font's own room under
    the capitals. Trimming the box to them let the marquee grow (Bebas 21) at the same height."""
    css = source(STYLES_CSS)
    assert re.search(r"@supports \(text-box: trim-both cap alphabetic\) \{\s*"
                     r"\.now-showing:not\(\.music\) \.now-showing-title \{\s*line-height: 1;\s*"
                     r"text-box: trim-both cap alphabetic;", css)
    # the settings page accepts the wall's values (size 21, kerning 0.035)
    settings = source(SETTINGS_HTML)
    assert 'id="nowShowingFontSize" min="5" max="24"' in settings
    assert 'id="nowShowingKerning" min="-0.5" max="1.0" step="0.005"' in settings


@needs_node
def test_fact_marks_sit_where_the_bubbles_will_pop_up(source):
    """Dan, 2026-10-02: YouTube-style marks on the music bar for when the next fact comes. One
    per slot updatePopup() would fill: from `first` every `every`, up to POPUP_REPEATS rounds of
    the facts, while the bubble can finish before the song's quiet end."""
    names = ["POPUP_END_QUIET_MS", "POPUP_MAX_READ_MS", "POPUP_REPEATS", "popupReadMs",
             "POPUP_MIN_EVERY_MS", "popupEvery", "FACT_MARK_SLACK_MS", "factMarkTimes"]
    t = "{first: 15000, every: 35000}"
    twenty = "'" + "x" * 204 + "'"   # popupReadMs = 3 s + 204/12 s = 20 s
    out = _run_js(source, names, [
        f"factMarkTimes(240000, ['a', 'b', 'c'], {t})",          # 6 slots, all fit
        f"factMarkTimes(240000, ['a', 'b', 'c', 'd'], {t})",     # the 7th (225 s) runs into the quiet end
        f"factMarkTimes(60000, ['a', 'b'], {t})",                # a short song: squeezed so both fit
        f"factMarkTimes(240000, [], {t})",
        f"factMarkTimes(0, ['a'], {t})",
        f"factMarkTimes(25000, ['a'], {t})",                     # too short for even one
        # Astra pass 1 #1: the 85 s slot ends exactly on the 105 s quiet end, so the bubble, judged
        # on the tick after 85 s, never shows; it mustn't be marked
        f"factMarkTimes(120000, [{twenty}, {twenty}], {t})",
        f"popupReadMs({twenty})",
    ])
    assert out[7] == 20000
    assert out[:7] == [[15000, 50000, 85000, 120000, 155000, 190000],
                       [15000, 50000, 85000, 120000, 155000, 190000],
                       [15000, 40916], [], [], [],
                       [15000, 50000]]
    app_js = source(APP_JS)
    assert re.search(r"function renderProgress\(\) \{(?:(?!\n  \}\n).)*renderFactMarks\(\);", app_js, re.S)
    css = source(STYLES_CSS)
    assert re.search(r"(?m)^\.now-showing-marks \{\s*display: none;", css)
    assert re.search(r"\.now-showing\.music \.now-showing-marks \{\s*display: block;", css)
    assert ".now-showing-mark.passed {" in css
    # a thin line, not the first version's dot (Dan, 2026-10-02: "a little more subtle")
    mark = re.search(r"(?m)^\.now-showing-mark \{([^}]*)\}", css).group(1)
    assert "width: 0.28vw;" in mark and "height: 100%;" in mark and "border-radius" not in mark
    assert 'id="nowShowingMarks"' in source(INDEX_HTML)


@needs_node
def test_a_long_song_spreads_its_fact_bubbles_to_the_end(source):
    """Dan, 2026-10-07: on Father Figure and Thriller the facts crammed in at the front and the
    end had nothing. Slots stay at least `every` apart but stretch to fill a long song up to its
    quiet end; the marks and updatePopup() use the same slots."""
    names = ["POPUP_END_QUIET_MS", "POPUP_MAX_READ_MS", "POPUP_REPEATS", "popupReadMs",
             "POPUP_MIN_EVERY_MS", "popupEvery", "FACT_MARK_SLACK_MS", "factMarkTimes", "updatePopup"]
    prelude = """
let playback, popupFacts, popupTiming, popupSlot, popupShown, popupShownAt, popupHideAt, posNow;
let popupNotBefore = 0, trackAnimating = false;
function positionMs() { return posNow; }
function popInPopup(slot) { popupSlot = slot; popupShown.add(slot); }
function popOutPopup() { popupSlot = -1; }
"""
    setup = """
const t = {first: 15000, every: 35000};
const four = ['a', 'b', 'c', 'd'];
function slotAt(duration, pos) {
  playback = {duration}; popupFacts = four; popupTiming = t;
  popupSlot = -1; popupShown = new Set(); posNow = pos;
  updatePopup();
  return popupSlot;
}
"""
    out = _run_js(source, names, [
        "factMarkTimes(400000, four, t)",   # 6:40: (400 - 15 - 15) s / 8 slots = 46.25 s apart
        "factMarkTimes(820000, four, t)",   # Thriller's 13:40: 98.75 s apart
        "factMarkTimes(240000, four, t)",   # a short song keeps the 35 s minimum
        "slotAt(400000, 300000)",           # was past the last 35 s slot: now slot 6
        "slotAt(400000, 339000)",           # the last slot, near the end
        "slotAt(240000, 50000)",            # unchanged on a short song
    ], prelude=prelude, setup=setup)
    assert out[0] == [15000, 61250, 107500, 153750, 200000, 246250, 292500, 338750]
    assert out[1] == [15000, 113750, 212500, 311250, 410000, 508750, 607500, 706250]
    assert out[2] == [15000, 50000, 85000, 120000, 155000, 190000]
    assert out[3:] == [6, 7, 1]


@needs_node
def test_a_short_song_squeezes_its_slots_so_every_fact_shows(source):
    """Dan, 2026-10-07: Foil (2:32) has five facts but showed three, since only three 35 s slots
    fit after the first at 25 s. A short song squeezes the slots, down to 20 s, until every fact
    fits once; the repeats are what's dropped. The marks and updatePopup() share the slots.
    Astra pass 1: a song whose first round already fits at 35 s isn't squeezed (#2), and a slot
    never gets too short for its longest fact to finish, so every mark gets its bubble (#1)."""
    names = ["POPUP_END_QUIET_MS", "POPUP_MAX_READ_MS", "POPUP_REPEATS", "popupReadMs",
             "POPUP_MIN_EVERY_MS", "popupEvery", "FACT_MARK_SLACK_MS", "factMarkTimes",
             "POPUP_SEEK_BACK_MS", "updatePopup"]
    prelude = """
let playback, popupFacts, popupTiming, popupSlot, popupShown, popupShownAt, popupHideAt, posNow;
let popupNotBefore = 0, trackAnimating = false;
function positionMs() { return posNow; }
function popInPopup(slot) { popupSlot = slot; popupShown.add(slot); }
function popOutPopup() { popupSlot = -1; }
"""
    setup = """
const t = {first: 25000, every: 35000};
const five = ['a', 'b', 'c', 'd', 'e'].map(c => c.repeat(100));  // 100 characters: 11.3 s each
const longest = ['a', 'b', 'c', 'd', 'e'].map(c => c.repeat(204));  // 20 s each, the cap
function slotAt(duration, pos) {
  playback = {duration}; popupFacts = five; popupTiming = t;
  popupSlot = -1; popupShown = new Set(); posNow = pos;
  updatePopup();
  return popupSlot;
}
// Plays a song through on 250 ms ticks that never land on a slot's opening; the slots that popped.
function play(duration, facts) {
  playback = {duration}; popupFacts = facts; popupTiming = t;
  popupSlot = -1; popupShown = new Set();
  for (posNow = 100; posNow < duration; posNow += 250) updatePopup();
  return [...popupShown];
}
"""
    out = _run_js(source, names, [
        "factMarkTimes(151800, five, t)",   # Foil: the last 12.3 s bubble ends right at the quiet end
        "play(151800, five)",
        "factMarkTimes(120000, five, t)",   # 2:00: floored at 20 s, so four of the five fit
        "factMarkTimes(240000, five, t)",   # room for all five at 35 s: unchanged
        "factMarkTimes(200000, five, t)",   # #2: the first round fits at 35 s, so no squeeze
        # pass 2: only the last fact's bubble needs room at the end; 174 s with slack, before 175 s
        "factMarkTimes(190000, [110, 100, 90, 80, 60].map(n => 'x'.repeat(n)), t)",
        "factMarkTimes(120000, longest, t)",   # #1: 21 s slots, room for a 20 s bubble and a tick
        "play(120000, longest)",
        "slotAt(151800, 125000)",           # the fifth fact, in the slot opening at 124.46 s
        "popupEvery(30000, ['a', 'b', 'c', 'd'], {first: 3000, every: 12000})",  # demo: stays 12 s
    ], prelude=prelude, setup=setup)
    assert out[0] == [25000, 49866, 74732, 99598, 124464]
    assert out[1] == [0, 1, 2, 3, 4]
    assert out[2] == [25000, 45000, 65000, 85000]
    assert out[3] == [25000, 60000, 95000, 130000, 165000, 200000]
    assert out[4] == [25000, 60000, 95000, 130000, 165000]
    assert out[5] == [25000, 60000, 95000, 130000, 165000]
    assert out[6] == [25000, 46000, 67000]
    assert out[7] == [0, 1, 2]
    assert out[8] == 4
    assert out[9] == 12000


@needs_node
def test_the_setup_screen_names_addresses_a_phone_can_reach(source):
    """Dan, 2026-10-02: simpler setup. A bare hostname ("poster-wall") doesn't resolve on most
    networks; with .local it does over mDNS, and the IP address works everywhere."""
    out = _run_js(source, ["settingsUrls"], [
        "settingsUrls({hostname: 'poster-wall', ip: '192.168.1.119'})",
        "settingsUrls({hostname: 'wall.example.lan', ip: ''})",
        "settingsUrls({hostname: '<hostname>'})",
        "settingsUrls(null)",
    ], prelude="const location = { port: '8088' };")
    assert out == [
        ["http://poster-wall.local:8088/settings.html", "http://192.168.1.119:8088/settings.html"],
        ["http://wall.example.lan:8088/settings.html"],
        ["http://poster-wall.local:8088/settings.html"],
        ["http://poster-wall.local:8088/settings.html"],
    ]


def test_an_unconfigured_wall_shows_the_setup_screen_and_reloads_when_set_up(source):
    app_js = source(APP_JS)
    assert "configured:    j.configured    !== false," in app_js
    assert "if (!cfg.configured || previewMode === 'setup') {" in app_js
    assert "showSetup(cfg, !cfg.configured);" in app_js   # no reload loop for ?preview=setup
    setup = re.search(r"function showSetup\(cfg, watch\) \{(.*?)\n  \}\n", app_js, re.S).group(1)
    assert "if (!watch) return;" in setup
    assert "(await r.json()).configured) { clearInterval(timer); location.reload(); }" in setup
    assert "escapeHtml(first)" in setup
    css = source(STYLES_CSS)
    for cls in (".setup-screen {", ".setup-url {", ".setup-title {"):
        assert cls in css


@needs_node
def test_a_first_setup_suggests_a_role_for_each_library(source):
    """An "Other Videos" library (Plex's none agent; how music videos are usually kept) reports
    type movie too: measured on Dan's server, 2026-10-02. It mustn't land in the poster rotation."""
    out = _run_js(source, ["freshLibraryRole"], [
        "freshLibraryRole({title: 'Movies', type: 'movie', agent: 'tv.plex.agents.movie'})",
        "freshLibraryRole({title: 'TV Shows', type: 'show', agent: 'tv.plex.agents.series'})",
        "freshLibraryRole({title: 'Music Videos', type: 'movie', agent: 'com.plexapp.agents.none'})",
        "freshLibraryRole({title: 'Home Videos', type: 'movie', agent: 'com.plexapp.agents.none'})",
        "freshLibraryRole({title: 'Music', type: 'artist', agent: 'tv.plex.agents.music'})",
        "freshLibraryRole({title: 'Photos', type: 'photo', agent: 'com.plexapp.agents.none'})",
    ], path=SETTINGS_JS)
    assert out == ["posters", "posters", "music", "off", "off", "off"]
    # Suggestions only on a first setup: keyed off nothing ever saved, not the section field,
    # which the page fills with the old default "1" (seen in a render, 2026-10-02)
    settings_js = source(SETTINGS_JS)
    assert "librariesChosen = cfg.sectionId !== undefined || cfg.musicVideoSectionId !== undefined;" in settings_js
    assert "const fresh = !librariesChosen;" in settings_js
    # Astra pass 1 #1: on a first setup the suggestion wins over the field's default "1"
    assert "const role = fresh ? freshLibraryRole(lib)" in settings_js
    # Astra pass 1 #2: "Not shown" everywhere saves no poster libraries, not section "1"
    assert settings_js.count("const sections = (el('sectionId').value || '').split(',')") == 2
    assert "(el('sectionId').value || '1')" not in settings_js
    # Astra pass 2: and the kiosk then skips the rotation instead of failing before the
    # now-playing monitor starts (fetchItems throws on an empty result)
    app_js = source(APP_JS)
    assert "const items = cfg.sectionId.length ? await fetchItems(cfg) : [];" in app_js
    assert re.search(r"function startRotation\(cfg, list\)\{\n    if \(!list\.length\) return;", app_js)
    assert "sectionId:     Array.isArray(j.sectionId) ? j.sectionId : [j.sectionId || '1']," in app_js


@needs_node
def test_a_slow_earlier_server_choice_cannot_overwrite_a_newer_one(source):
    """Astra pass 1 #3: connect to slow server A, then pick B; when A answered it replaced B's
    URL and token. Each choice takes a number; an answer for an older one is dropped."""
    prelude = """
const fields = { plexUrl: { value: '' }, plexToken: { value: '' }, plexServer: { value: '0' } };
const status = { textContent: '' };
const el = id => fields[id] || status;
const say = (id, text) => { status.textContent = text; };
const setupHeaders = h => h || {};
let serverGen = 0;
let plexServers = [{ name: 'A', token: 'tok-a', candidates: ['http://a'], id: 'a' },
                   { name: 'B', token: 'tok-b', candidates: ['http://b'], id: 'b' }];
const pending = {};
const setupFetch = (path, opts) => new Promise(res => { pending[JSON.parse(opts.body).machineId] = res; });
const loaded = [];
async function loadLibraries(gen) { loaded.push(gen); }
"""
    out = _run_js(source, ["useServer"], [
        """(async () => {
          const a = useServer();                       // A: slow
          fields.plexServer.value = '1';
          const b = useServer();                       // B: picked after
          pending.b({ plexUrl: 'http://b' }); await b;
          pending.a({ plexUrl: 'http://a' }); await a; // A answers last
          return { url: fields.plexUrl.value, token: fields.plexToken.value, loaded };
        })()""",
    ], prelude=prelude, path=SETTINGS_JS)
    assert out == [{"url": "http://b", "token": "tok-b", "loaded": [2]}]


def test_the_settings_page_wires_up_plex_sign_in(source):
    settings_js, html = source(SETTINGS_JS), source(SETTINGS_HTML)
    for path in ("'/api/plex/pin'", "`/api/plex/pin/${encodeURIComponent(pin.id)}`", "'/api/plex/connect'",
                 "'/api/plex/libraries'", "'/api/plex/players'"):
        assert path in settings_js
    for el_id in ("btnPlexSignIn", "plexPinCode", "plexLinkUrl", "plexServer", "btnPlexUseServer",
                  "plexLibraryList", "btnFindPlayers", "playersList"):
        assert f'id="{el_id}"' in html
    # the choices land in the fields Save Settings already reads
    assert "el('sectionId').value = picked('posters').join(', ');" in settings_js
    assert "el('musicVideoSectionId').value = picked('music').join(', ');" in settings_js
    # Plex text goes in with textContent, never innerHTML
    assert "name.textContent = lib.title;" in settings_js
    assert "opt.textContent = s.owned ? s.name : `${s.name} (shared with you)`;" in settings_js


@needs_node
def test_saved_settings_reach_the_wall_without_a_restart(source):
    """Astra pass 3: following the README (first Save, then Find players and Save again), the
    second Save never reached the running kiosk, so the TV was never watched. The kiosk compares
    the stored config every CONFIG_WATCH_MS and reloads on a change, only while posters show."""
    prelude = """
let stored = { rotateSec: 30, plexDevices: [], hostname: 'poster-wall', ip: '192.168.1.2', configured: true };
let failNext = false;
let onFetch = () => {};
const proxyBase = () => '';
const fetch = async () => {
  onFetch();
  if (failNext) { failNext = false; throw new Error('proxy restarting'); }
  return { ok: true, json: async () => JSON.parse(JSON.stringify(stored)) };
};
let currentMode = 'rotation';
"""
    out = _run_js(source, ["COMPUTED_CONFIG_KEYS", "configSignatureOf", "configSignature", "configChangedWhileIdle"], [
        """(async () => {
          const loaded = configSignatureOf(stored);   // as loadCfg() takes it, from its own response
          const results = [];
          results.push(await configChangedWhileIdle(loaded));            // nothing changed
          stored = { ...stored, ip: '192.168.1.3', hostname: 'other' };
          results.push(await configChangedWhileIdle(loaded));            // only computed keys
          stored = { configured: true, plexDevices: [], rotateSec: 30, ip: 'x', hostname: 'y' };
          results.push(await configChangedWhileIdle(loaded));            // same config, keys reordered
          stored = { ...stored, plexDevices: ['192.168.1.100'] };
          currentMode = 'nowplaying';
          results.push(await configChangedWhileIdle(loaded));            // changed, but mid-Now Playing
          currentMode = 'rotation';
          onFetch = () => { currentMode = 'nowplaying'; };               // playback starts mid-fetch
          results.push(await configChangedWhileIdle(loaded));            // Astra pass 4: still no reload
          onFetch = () => {};
          currentMode = 'rotation';
          failNext = true;
          results.push(await configChangedWhileIdle(loaded));            // the proxy restarting: no verdict
          results.push(await configChangedWhileIdle(loaded));            // ...and the next tick still sees it
          return results;
        })()""",
    ], prelude=prelude)
    assert out == [[False, False, False, False, False, False, True]]
    app_js = source(APP_JS)
    # Astra pass 4: the baseline is the response the page loaded with, never a later fetch
    assert "signature:     configSignatureOf(j)," in app_js
    assert "if (!previewMode) watchConfig(cfg.signature);" in app_js
    assert "if (await configChangedWhileIdle(loaded)) location.reload();" in app_js


@needs_node
def test_a_paired_youtube_app_is_enough_to_watch_for_playback(source):
    """Without it, a wall with no Plex players listed would never ask what's playing."""
    out = _run_js(source, ["watchesPlayback"], [
        "watchesPlayback({ plexDevices: [] })",
        "watchesPlayback({ plexDevices: ['192.168.1.100'] })",
        "watchesPlayback({ plexDevices: [], youtube: true })",
    ])
    assert out == [False, True, True]
    app_js = source(APP_JS)
    assert "youtube:       !!(j.youtubeEnabled && j.youtubePaired)" in app_js
    assert "if (previewMode !== 'rotation' && watchesPlayback(cfg)) {" in app_js
    assert "if (!watchesPlayback(cfg)) {" in app_js


@needs_node
def test_a_youtube_seek_to_the_same_offset_moves_the_bar(source):
    """Astra pass 1: restarting a video repeats offset 0, which for Plex means a stale report."""
    prelude = """
const nowPlayingKey = d => d.ratingKey;
const resetPopups = () => {}, adoptLateFacts = () => {}, renderUpNext = () => {}, renderProgress = () => {};
const positionMs = () => 12000;
const document = { getElementById: () => null };
const PROGRESS_TICK_MS = 250;
let playback = null, progressTimer = 1, queueHasMore = false;
function run(source) {
  const at = t => ({ ratingKey: 'k', state: 'playing', viewOffset: 0, offsetAt: t, source });
  applyPlayback(at(1000), true);
  applyPlayback(at(13000), false);
  return playback.at;
}
"""
    out = _run_js(source, ["applyPlayback"], ["run('youtube')", "run(undefined)"], prelude=prelude)
    assert out == [13000, 1000]


def test_youtube_art_gets_a_16_9_frame(source):
    app_js = source(APP_JS)
    assert "nowShowing.classList.toggle('youtube', data.source === 'youtube');" in app_js
    assert "classList.remove('visible', 'music', 'youtube', 'paused', 'loading')" in app_js
    assert '"source": "youtube"' in source("proxy/youtube_lounge.py")
    rule = re.search(r"\.now-showing\.music\.youtube \.now-showing-poster \{([^}]*)\}", source(STYLES_CSS)).group(1)
    assert "aspect-ratio: 16 / 9;" in rule and "height: auto;" in rule


def test_youtube_shows_when_the_video_ends(source):
    """Dan, 2026-12-24: the movie view's end time, under the YouTube bar. Music videos stay without."""
    css = source(STYLES_CSS)
    details = re.search(r"\.now-showing\.music\.youtube \.now-showing-details \{([^}]*)\}", css).group(1)
    assert "display: flex;" in details and "order: 3;" in details and "justify-content: space-between;" in details
    what = re.search(r"\.now-showing\.music\.youtube \.now-showing-what \{([^}]*)\}", css).group(1)
    assert "overflow: visible;" in what and "display" not in what   # hidden cut off the "g" of "Length"
    # after the bar, and in a colour that reads on any art's background, not the art's accent
    assert "color: rgba(255, 255, 255, 0.7);" in details
    ends = re.search(r"\.now-showing\.music\.youtube \.now-showing-ends \{([^}]*)\}", css).group(1)
    assert "color: inherit;" in ends and "display" not in ends
    assert not re.search(r"\.now-showing\.music \.now-showing-details", css)


@needs_node
def test_youtube_shows_the_video_length(source):
    """Dan, 2026-12-24: the total length, at the left. A new video's duration can arrive late."""
    prelude = """
const nowPlayingKey = d => d.ratingKey;
const resetPopups = () => {}, adoptLateFacts = () => {}, renderUpNext = () => {}, renderProgress = () => {};
const positionMs = () => 0;
const what = { textContent: 'before' };
const document = { getElementById: id => id === 'nowShowingWhat' ? what : null };
const PROGRESS_TICK_MS = 250;
let playback = null, progressTimer = 1, queueHasMore = false;
function run(source, ...durations) {
  what.textContent = 'before';
  return durations.map((duration, i) => {
    applyPlayback({ ratingKey: 'k', viewOffset: 0, offsetAt: 1000, duration, source }, i === 0);
    return what.textContent;
  });
}
"""
    out = _run_js(source, ["clockText", "lengthText", "applyPlayback"], [
        "run('youtube', 0, 1442101)",
        "run('youtube', 225000)",             # known from the start
        "run(undefined, 1442101)",            # Plex keeps its own text there
        "lengthText(45000)", "lengthText(225999)", "lengthText(3600000)", "lengthText(40271000)",
        "lengthText(NaN)",
    ], prelude=prelude)
    assert out == [["", "Length 24:02"], ["Length 3:45"], ["before"],
                   "Length 0:45", "Length 3:45", "Length 1:00:00", "Length 11:11:11", ""]


@needs_node
def test_youtube_shows_views_and_age(source):
    """Dan, 2026-12-24: on the channel's line. They can arrive after the video, or never."""
    prelude = """
const nowPlayingKey = d => d.ratingKey;
const resetPopups = () => {}, adoptLateFacts = () => {}, renderUpNext = () => {}, renderProgress = () => {};
const positionMs = () => 0;
const meta = { textContent: 'before' }, channel = { textContent: 'before' };
const document = { getElementById: id => ({ nowShowingMeta: meta, nowShowingChannel: channel })[id] || null };
const PROGRESS_TICK_MS = 250;
let playback = null, progressTimer = 1, queueHasMore = false;
const now = Date.parse('2026-12-24T12:00:00Z');
function run(source, details) {
  meta.textContent = 'before';
  applyPlayback({ ratingKey: 'k', viewOffset: 0, offsetAt: 1000, source, artist: 'Who', ...details }, false);
  return [channel.textContent, meta.textContent];
}
"""
    day = 86400000
    out = _run_js(source, ["videoMetaText", "agoText", "applyPlayback"], [
        "run('youtube', { views: 48312 })",
        "run('youtube', { views: null, publishedAt: null })",
        "run(undefined, { views: 5 })",
        "videoMetaText({ views: 48312, publishedAt: '2026-11-20T15:00:00Z' }, now)",
        "videoMetaText({ views: 1, publishedAt: null }, now)",
        "videoMetaText({ views: 1234567890, publishedAt: '2026-12-24T11:59:50Z' }, now)",
        "videoMetaText({ views: null, publishedAt: '2024-01-01T00:00:00Z' }, now)",
        f"[1, 6, 7, 29, 30, 364, 365].map(d => agoText(d * {day}))",
        "[5 * 60000, 60 * 60000, -1].map(agoText)",
    ], prelude=prelude)
    assert out == [["Who", "48K views"], ["Who", ""], ["", ""], "48K views \u00b7 1 month ago", "1 view", "1.2B views \u00b7 just now",
                   "2 years ago",
                   ["1 day ago", "6 days ago", "1 week ago", "4 weeks ago", "1 month ago", "12 months ago",
                    "1 year ago"],
                   ["5 minutes ago", "1 hour ago", ""]]


@needs_node
def test_youtube_lists_the_chapters_around_now_and_splits_the_bar(source):
    """Dan, 2026-12-24 (layout B): the last chapter, this one highlighted and what's next, five in
    all, and a gap in the bar where each one starts."""
    prelude = """
let posNow = 0, drawn = 0, playback = null, popupFacts = [], popupTiming = {}, factMarksFor = '';
const positionMs = () => posNow;
const factMarkTimes = () => [777];
const escapeHtml = s => s.replace(/</g, '&lt;');
const list = { hidden: true, html: '', set innerHTML(v) { drawn++; this.html = v; } };
const marks = { innerHTML: '', children: [] };
const nowShowing = { classList: { contains: () => true } };
const document = { getElementById: id => ({ nowShowingChapters: list, nowShowingMarks: marks, nowShowing })[id] };
const seven = 'ABCDEFG'.split('').map((title, i) => ({ at: i * 60000, title }));
const three = seven.slice(0, 3);
function at(chapters, position, key = 'a', duration = 420000) {
  playback = { key, chapters, duration }; posNow = position;
  renderChapters();
  const rows = [...list.html.matchAll(/now-showing-chapter ?([a-z]*)"><span>([\\d:]+)<\\/span><span>([^<]*)</g)];
  return [list.hidden, rows.map(r => r[3] + (r[1] === 'now' ? '*' : r[1] === 'past' ? '-' : '')).join(' '), drawn];
}
function markTimes(chapters, duration) {
  playback = { key: 'a', chapters, duration }; factMarksFor = '';
  renderFactMarks();
  return [...marks.innerHTML.matchAll(/data-at="(\\d+)"/g)].map(m => Number(m[1]));
}
"""
    out = _run_js(source, ["CHAPTER_ROWS", "clockText", "chaptersShown", "renderChapters", "renderFactMarks"], [
        "at(seven, 0)", "at(seven, 59999)", "at(seven, 60000)", "at(seven, 185000)", "at(seven, 400000)",
        "at(seven, 10)",                                        # a seek back
        "at([], 10)", "at(three, 130000, 'b')",
        "at(seven, 0, 'c', 0)",    # an ad before a resumed video: where it resumes isn't known yet
        "at(three, 0, 'e')", "at(three.map(c => ({ ...c, title: 'Z' })), 0, 'f')",   # the next video, same row
        "at(three.map(c => ({ ...c, title: 'Z' })), 0, 'f', 120000)",   # times past the end of the video, as on the bar
        "at([{ at: 0, title: '<b>' }, { at: 3725000, title: 'x' }], 0, 'd', 4000000) && list.html",
        "markTimes(three, 420000)", "markTimes(three, 100000)", "markTimes([], 420000)",
    ], prelude=prelude)
    assert out[:9] == [[False, "A* B C D E", 1], [False, "A* B C D E", 1], [False, "A- B* C D E", 2],
                       [False, "C- D* E F G", 3], [False, "C- D- E- F- G*", 4], [False, "A* B C D E", 5],
                       [True, "", 6], [False, "A- B- C*", 7], [False, "A B C D E", 8]]
    assert [o[1] for o in out[9:12]] == ["A* B C", "Z* Z Z", "Z* Z"]
    assert "<span>0:00</span><span>&lt;b>" in out[12] and "<span>1:02:05</span>" in out[12]
    assert out[13:] == [[60000, 120000], [60000], [777]]   # none at 0:00; music keeps its facts
    app_js, css = source(APP_JS), source(STYLES_CSS)
    assert re.search(r"function renderProgress\(\) \{(?:(?!\n  \}\n).)*renderChapters\(\);", app_js, re.S)
    assert "chapters: data.source === 'youtube' && Array.isArray(data.chapters) ? data.chapters : []" in app_js
    assert re.search(r"(?m)^\.now-showing-chapters \{\s*display: none;", css)
    assert re.search(r"\.now-showing\.music\.youtube \.now-showing-chapters\[hidden\] \{\s*display: none;", css)


def test_the_youtube_layout_puts_the_bar_first_and_wraps_the_title(source):
    """Dan, 2026-12-24, picked layout B: thumbnail, bar and times, title, channel line, chapters."""
    css, html = source(STYLES_CSS), source(INDEX_HTML)

    def rule(selector):
        return re.search(re.escape(".now-showing.music.youtube " + selector) + r" \{([^}]*)\}", css).group(1)
    orders = [int(re.search(r"\border: (\d);", rule(s)).group(1)) for s in
              (".now-showing-progress", ".now-showing-details", ".now-showing-track", ".now-showing-chapters")]
    assert orders == [2, 3, 4, 5]
    song = rule(".now-showing-song")
    assert "white-space: normal;" in song and "-webkit-line-clamp: 3;" in song
    # inline, so the clamp sees its lines and setScrollingText() measures nothing to scroll
    assert "display: inline;" in rule(".now-showing-song .now-showing-scroll")
    assert "display: none;" in rule(".now-showing-artist")      # it's on the byline here
    assert "display: block;" in rule(".now-showing-byline") and "display: grid;" in rule(".now-showing-chapters")
    assert re.search(r"\.now-showing-chapter\.now span:last-child \{[^}]*font-weight: 700;", css)
    assert re.search(r"(?m)^\.now-showing-byline \{\s*display: none;", css)
    assert re.search(r'<b id="nowShowingChannel"></b><span id="nowShowingMeta"></span>', html)
    # the bar's gaps show the background through
    assert "background: var(--music-backdrop);" in rule(".now-showing-mark")
    assert "setProperty('--music-backdrop', colors.backdrop)" in source(APP_JS)


def test_both_save_paths_store_the_youtube_pairing(source):
    settings_js = source(SETTINGS_JS)
    assert settings_js.count("next.youtubeEnabled = !!el('youtubeEnabled').checked;") == 2
    # only a new pairing is sent; the proxy keeps the stored one when it's left out
    assert settings_js.count("if (has('youtubeScreenId') && el('youtubeScreenId').value) "
                             "next.youtubeScreenId = el('youtubeScreenId').value;") == 2
    assert "el('youtubeScreenId').value = paired.screenId;" in settings_js
    # Astra pass 2: and only once, or an old tab's next save would undo a newer pairing
    save = settings_js[settings_js.index("async function saveServerCfg"):settings_js.index("async function loadBuildInfo")]
    assert save.index("throw new Error") < save.index("el('youtubeScreenId').value = '';")


def test_the_details_line_is_movie_and_tv_only(source):
    css = source(STYLES_CSS)
    assert re.search(r"(?m)^\.now-showing-details \{\s*display: none;", css)
    assert re.search(r"\.now-showing:not\(\.music\) \.now-showing-details \{\s*display: flex;", css)
    index = source(INDEX_HTML)
    assert 'id="nowShowingWhat"' in index and 'id="nowShowingEnds"' in index
    # Dan, 2026-10-04: half as far from the screen edges (was 1.5vw)
    rule = re.search(r"\.now-showing:not\(\.music\) \.now-showing-details \{([^}]*)\}", css).group(1)
    assert "padding: 0 0.75vw;" in rule


# --------------------------------------------------------------------------
# Fonts
# --------------------------------------------------------------------------
def test_every_specially_styled_font_is_offered_in_the_dropdown(source):
    """app.js applies per-font tweaks by substring; the option must exist."""
    app_js = source(APP_JS)
    options = source(SETTINGS_HTML).lower()
    families = set(re.findall(r"""fontFamily\.includes\(['"]([^'"]+)['"]\)""", app_js))
    assert families, "app.js should special-case at least one font"
    missing = [f for f in sorted(families) if f not in options]
    assert missing == [], "app.js styles fonts that cannot be selected: " + repr(missing)


def test_google_fonts_used_by_the_dropdown_are_preloaded(source):
    """A font offered but not linked would silently fall back to a system face. A family is
    either linked from Google Fonts or self-hosted with an @font-face in styles.css."""
    settings_html = source(SETTINGS_HTML)
    index_html = source(INDEX_HTML)
    google_link = re.search(r"fonts\.googleapis\.com/css2\?([^\"']+)", index_html)
    assert google_link, "index.html must link the Google Fonts stylesheet"
    linked = google_link.group(1).lower()
    hosted = {f.lower() for f in re.findall(r"@font-face\s*\{\s*font-family: '([^']+)'", source(STYLES_CSS))}
    for family in ("anton", "bebas+neue", "cinzel", "oswald", "playfair+display", "raleway", "libre+baskerville"):
        assert family in linked or family.replace("+", " ") in hosted, family + " is neither linked nor hosted"
        assert family.replace("+", " ") in settings_html.lower()


# --------------------------------------------------------------------------
# Config keys: proxy <-> kiosk <-> settings page
# --------------------------------------------------------------------------
def kiosk_config_keys(app_js):
    """Keys the kiosk reads out of /api/config."""
    body = re.search(r"const config = \{(.*?)\n    \};", app_js, re.S)
    assert body, "could not find the loadCfg() config object in app.js"
    return set(re.findall(r"\bj\.([A-Za-z][A-Za-z0-9]*)", body.group(1)))


def settings_written_keys(settings_js):
    """Keys the settings page writes back via PUT /api/config."""
    return set(re.findall(r"\bnext\.([A-Za-z][A-Za-z0-9]*)\s*=", settings_js))


def test_the_settings_page_can_set_everything_the_kiosk_reads(source):
    read = kiosk_config_keys(source(APP_JS))
    written = settings_written_keys(source(SETTINGS_JS))
    orphans = read - written - SERVER_OWNED_KEYS
    assert orphans == set(), (
        "the kiosk reads config keys the settings page cannot set: "
        + repr(sorted(orphans))
    )


def test_the_settings_page_does_not_write_server_owned_keys(source):
    written = settings_written_keys(source(SETTINGS_JS))
    assert written & SERVER_OWNED_KEYS == set(), (
        "hostname is injected by the proxy on GET; writing it back persists a "
        "stale value into config.json"
    )


def test_the_settings_page_writes_nothing_the_kiosk_ignores(source):
    read = kiosk_config_keys(source(APP_JS))
    written = settings_written_keys(source(SETTINGS_JS))
    written -= PROXY_ONLY_KEYS
    assert written <= read, (
        "the settings page saves keys nothing consumes: " + repr(sorted(written - read))
    )


def test_both_save_paths_write_the_same_keys(source):
    """settings.js duplicates its save payload for the button and the form submit.

    Until that duplication is factored out, every key must appear in both copies
    or one save path will quietly drop a setting.
    """
    settings_js = source(SETTINGS_JS)
    assignments = re.findall(r"\bnext\.([A-Za-z][A-Za-z0-9]*)\s*=", settings_js)
    counts = {}
    for key in assignments:
        counts[key] = counts.get(key, 0) + 1
    odd = sorted(k for k, n in counts.items() if n != 2)
    assert odd == [], (
        "these keys are not written by both save paths in settings.js: " + repr(odd)
    )


def test_the_settings_page_resaves_the_whole_config_document(source):
    """PUT /api/config replaces the file, so the page must round-trip everything.

    A side effect: the spread also carries back keys the proxy *injected* on GET
    (notably ``hostname``), which is how they end up persisted in config.json.
    See "Known quirks" in docs/CONFIGURATION.md.
    """
    assert source(SETTINGS_JS).count("{ ...cfg }") == 2


def test_the_proxy_defaults_the_keys_the_kiosk_needs_before_first_save(source):
    proxy = source(PROXY_PY)
    for key in ("posterTransitions", "transitionTypes"):
        assert "setdefault('" + key + "'" in proxy


# --------------------------------------------------------------------------
# Defaults must agree across the three layers
# --------------------------------------------------------------------------
DEFAULTS = [
    ("nowShowingText", "'NOW SHOWING'"),
    ("nowShowingFont", "\"'Bebas Neue', sans-serif\""),
    ("nowShowingFontSize", "9"),
    ("nowShowingKerning", "0.1"),
    ("nowShowingFontWeight", "700"),
    ("nowShowingColor", "'#E0B44C'"),
    ("progressBarColor", "'#E0B44C'"),
    ("progressTrackColor", "'#788496'"),
    ("progressTrackOpacity", "0.92"),
    ("progressBarPadding", "1.5"),
    ("progressBarHeight", "2.5"),
    ("autoDimStrength", "0.5"),
    ("rotateSec", "10"),
]


@pytest.mark.parametrize("key,literal", DEFAULTS, ids=[d[0] for d in DEFAULTS])
def test_kiosk_and_settings_page_agree_on_defaults(source, key, literal):
    """A default that drifts makes the preview differ from the live wall."""
    for path in (APP_JS, SETTINGS_JS):
        text = source(path)
        assert key in text, key + " is not referenced in " + path
        line = [ln for ln in text.splitlines() if key in ln and literal in ln]
        assert line, (
            "expected default " + literal + " for " + key + " in " + path
        )


@pytest.mark.parametrize(
    "key,literal",
    [
        ("nowShowingColor", "#E0B44C"),
        ("progressBarColor", "#E0B44C"),
        ("progressTrackColor", "#788496"),
        ("progressTrackOpacity", "0.92"),
        ("progressBarPadding", "1.5"),
        ("progressBarHeight", "2.5"),
        ("autoDimStrength", "0.5"),
    ],
)
def test_settings_html_shows_the_same_defaults(source, key, literal):
    html = source(SETTINGS_HTML)
    match = re.search(r"""id=["']""" + key + r"""["'][^>]*""", html)
    assert match, key + " has no control in settings.html"
    tag_start = html.rfind("<", 0, match.start())
    tag = html[tag_start : html.index(">", match.end()) + 1]
    assert literal.lower() in tag.lower(), (
        key + " control should default to " + literal + ", got: " + tag
    )


def test_the_minimum_rotation_interval_is_consistent(source):
    """3s is the floor everywhere: HTML min, kiosk clamp and settings clamp."""
    assert 'id="rotateSec"' in source(SETTINGS_HTML)
    assert 'min="3"' in source(SETTINGS_HTML)
    assert "Math.max(3, Number(j.rotateSec)" in source(APP_JS)
    assert "Math.max(3, Number(el('rotateSec').value)" in source(SETTINGS_JS)


def test_music_video_mode_is_driven_by_the_proxy_media_type(source):
    """The proxy labels music videos "musicvideo"; the kiosk and CSS key off that."""
    assert '"musicvideo"' in source(PROXY_PY) or "'musicvideo'" in source(PROXY_PY)
    assert "data.mediaType === 'musicvideo'" in source(APP_JS)
    assert ".now-showing.music " in source(STYLES_CSS)
    assert "classList.toggle('music'" in source(APP_JS)


def test_the_kiosk_rerenders_when_the_playing_item_changes(source):
    """A playlist moves to the next video without a stop; the wall must follow."""
    app_js = source(APP_JS)
    assert "nowPlayingKey(nowPlayingData) !== currentItemKey" in app_js
    assert '"ratingKey": rating_key' in source(PROXY_PY)


def test_music_video_background_is_a_solid_colour_from_the_art(source):
    """Spotify-style: one averaged colour, not a blurred copy of the image."""
    app_js = source(APP_JS)
    assert "computeArtColors(prox(data.poster))" in app_js
    assert "backdrop.style.backgroundColor = colors.backdrop" in app_js
    assert "backgroundImage" not in app_js


def test_music_video_accent_colour_comes_from_the_art_with_a_white_fallback(source):
    app_js = source(APP_JS)
    assert "nowShowing.style.setProperty('--music-accent', colors.accent)" in app_js
    assert "nowShowing.style.removeProperty('--music-accent')" in app_js
    # Astra pass 1 #4: a late result for an earlier item must not recolour the current one
    assert "if (!colors || currentItemKey !== colorsFor) return;" in app_js
    css = source(STYLES_CSS)
    assert "--music-accent: #ffffff;" in css
    assert "background-color: var(--music-accent);" in css


def test_a_session_gap_holds_longer_when_more_is_queued(source):
    """Measured 2026-09-26: a slow-loading next item leaves no session for 3.9-4.2 s, which
    looks exactly like a Stop; only the queue says more is coming."""
    app_js = source(APP_JS)
    assert "const STOP_GRACE_MS = 3000;" in app_js
    assert "const QUEUE_GRACE_MS = 8000;" in app_js
    assert "const LOADING_LOOK_AFTER_MS = 1000;" in app_js
    assert "gone >= (queueHasMore ? QUEUE_GRACE_MS : STOP_GRACE_MS)" in app_js
    # Music videos only (Dan, 2026-09-30): an episode's queue holds the show's next episodes,
    # so backing out of a show sat on the loading look for 8 s instead of going to posters.
    assert ("queueHasMore = data.mediaType === 'musicvideo' && Array.isArray(data.upNext) "
            "&& data.upNext.length > 0;") in app_js
    css = source(STYLES_CSS)
    assert ".now-showing.loading .now-showing-pause::before" in css
    assert "@keyframes now-showing-spin" in css


def test_song_and_artist_stay_on_one_line_and_scroll_when_too_long(source):
    """Dan: a title wrapping onto a second line threw the layout off badly."""
    css = source(STYLES_CSS)
    rule = re.search(r"\.now-showing-artist,\s*\.now-showing-song \{([^}]*)\}", css)
    assert rule and "white-space: nowrap" in rule.group(1) and "overflow: hidden" in rule.group(1)
    assert "-webkit-line-clamp: 2" not in rule.group(1)
    app_js = source(APP_JS)
    assert "setScrollingText(songEl," in app_js and "setScrollingText(artistEl," in app_js
    body = app_js[app_js.index("function setScrollingText"):app_js.index("function escapeHtml")]
    assert "span.textContent = text" in body, "text, not HTML"
    # Astra pass 1 #1: fonts.ready can already be settled before the web font starts loading,
    # so the line's own font is loaded explicitly and the text measured again afterwards.
    assert "document.fonts.load(`${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`, text)" in body
    assert ".then(() => requestAnimationFrame(measure)" in body
    assert "document.fonts.ready.then" not in body
    assert "span.getAnimations().forEach(a => a.cancel())" in body, "re-measuring restarts, never stacks"
    assert "iterations: Infinity" in body


@needs_node
def test_a_new_title_stops_the_old_titles_endless_scroll(source):
    """2026-10-22: after 14 days up, the Pi's renderer had its main and compositor threads
    pegged and every animation lagged. Each long title's infinite scroll kept running on its
    span after the next song replaced it, so they piled up song after song."""
    prelude = """
    const running = [];
    const document = { createElement: () => ({
      anims: [], parentNode: null, className: '', textContent: '', scrollWidth: 1000,
      getAnimations() { return this.anims.filter(a => a.playState === 'running'); },
      animate() { const a = { playState: 'running', cancel() { this.playState = 'idle'; } };
                  this.anims.push(a); running.push(a); return a; } }) };
    const requestAnimationFrame = cb => cb();
    const line = { children: [], clientWidth: 300, classList: { add() {}, remove() {} },
      set textContent(v) { this.children.forEach(c => { c.parentNode = null; }); this.children = []; },
      appendChild(c) { c.parentNode = this; this.children.push(c); },
      querySelectorAll(sel) { return this.children.filter(c => '.' + c.className === sel); } };
    """
    setup = "['Song one', 'Song two', 'Song three'].forEach(t => setScrollingText(line, t));"
    out = _run_js(source, ["SCROLL_PX_PER_SECOND", "SCROLL_PAUSE_MS", "setScrollingText"],
                  ["running.length", "running.filter(a => a.playState === 'running').length"],
                  prelude=prelude, setup=setup)
    assert out == [3, 1], "only the title on screen may still be scrolling"


def test_up_next_titles_wrap_evenly_and_keep_the_row_aligned(source):
    """On the 4K wall "This Is What You Came / For" left one word alone, and one-line titles
    left the artist lines at different heights across the row."""
    css = source(STYLES_CSS)
    rule = re.search(r"\.now-showing-upnext-song \{([^}]*)\}", css)
    assert rule, "no .now-showing-upnext-song rule"
    assert "text-wrap: balance;" in rule.group(1)
    assert "min-height: 2.3em;" in rule.group(1), "two lines reserved (2 x line-height 1.15)"
    assert "line-height: 1.15;" in rule.group(1)
    assert "-webkit-line-clamp: 2;" in rule.group(1)


def test_up_next_puts_the_artist_above_a_trimmed_song_title(source):
    """Dan: a one-line title left a gap before its artist that looked unintentional. The
    artist now comes first, so the spare reserved line falls at the bottom of the tile, and
    titles drop their "(...)" / "ft." extras."""
    app_js = source(APP_JS)
    body = app_js[app_js.index("function upNextTileHtml"):app_js.index("function renderUpNext")]
    assert body.index("now-showing-upnext-artist") < body.index("now-showing-upnext-song")
    # The trimming itself lives in the proxy (app.short_title, behaviour-tested in
    # test_now_playing_api.py); the kiosk only displays it.
    assert "escapeHtml(item.shortTitle || item.trackTitle || item.title)" in body


def test_the_loading_spinner_is_a_fading_ring_that_turns_slowly(source):
    """The wall runs 4K at 30 Hz; a solid arc turning once a second stepped visibly."""
    css = source(STYLES_CSS)
    rule = re.search(r"\.now-showing\.loading \.now-showing-pause::before \{([^}]*)\}", css)
    assert rule
    body = rule.group(1)
    assert "conic-gradient(" in body and "mask: radial-gradient(" in body
    assert "animation: now-showing-spin 1.5s linear infinite;" in body
    assert "border-top-color" not in body


def test_a_song_change_in_the_music_layout_goes_through_the_transition(source):
    """The first up-next cover flies into the main art when that item starts (matched by
    ratingKey); other changes crossfade; the poll loop waits while a transition runs."""
    app_js = source(APP_JS)
    tick = app_js[app_js.index("async function tick()"):]
    assert "if (trackAnimating) {" in tick[:200], "the poll loop waits for a running transition"
    assert "await changeTrack(nowPlayingData, cfg, () => checkNowPlaying(cfg));" in tick
    change = app_js[app_js.index("function changeTrack"):app_js.index("async function settleTrack")]
    assert "String(lastUpNext[0].ratingKey) === String(data.ratingKey)" in change
    assert "animateAdvance(data, cfg, askAgain) : animateCrossfade(data, cfg)" in change
    assert "data.mediaType !== 'musicvideo'" in change, "movies/TV keep the instant swap"
    css = source(STYLES_CSS)
    assert ".now-showing-fly {" in css and "transform-origin: top left;" in css


def test_the_new_third_tile_slides_in_with_the_row(source):
    """Dan: the third tile faded and slid in after the rest, like an extra step; then: slide it
    "at the same pace as the other two", with the current song's fly-up going right away and
    the row waiting "as needed" for the queue's third item, "so what's up top is always
    correct"."""
    app_js = source(APP_JS)
    assert "upNextEnterLast" not in app_js and "translateX(4vw)" not in app_js
    advance = app_js[app_js.index("async function animateAdvance"):app_js.index("async function animateCrossfade")]
    # The top animations start before any wait for the queue.
    wait = advance.index("await waitForUpNext(data, askAgain)")
    assert advance.index("anims.push(fly.animate(") < wait
    assert advance.index("anims.push(track.animate(") < wait
    assert "if (!known && tiles.length === 3 && data.upNextPending && askAgain) {" in advance
    # The row: the same slide options for the two leaving tiles and the entering one.
    row = advance[wait:advance.index("await Promise.all(anims.map(a => a.finished));")]
    assert "const slide = { duration: TRACK_ANIM_MS * 0.75, delay: 60, easing: TRACK_EASE };" in row
    assert "[{ transform: 'translateX(0)' }, { transform: `translateX(${-step}px)` }], { ...slide, fill: 'forwards' }" in row
    assert "entering.animate([{ transform: `translateX(${step}px)` }, { transform: 'none' }]" in row
    assert "{ ...slide, fill: 'backwards' }" in row and "gridArea" in row
    assert "opacity" not in row, "slides, no fade"
    # The wait is bounded, polls, and gives up if the song changed or stopped.
    helper = app_js[app_js.index("async function waitForUpNext"):app_js.index("async function animateAdvance")]
    assert "const until = Date.now() + THIRD_WAIT_MS;" in helper
    assert "String(fresh.ratingKey) !== String(data.ratingKey)) return null;" in helper
    assert "if (!fresh.upNextPending || (fresh.upNext || []).length >= 3) return fresh.upNext || [];" in helper
    assert "const THIRD_WAIT_MS = 1000;" in app_js
    # Later still: renderUpNext slides tiles that extend the row in, at the same pace.
    render = app_js[app_js.index("function renderUpNext"):app_js.index("// ---- song-change transition")]
    assert "const grows = before.length > 0 && before.length < list.length" in render
    assert "tile.animate([{ transform: `translateX(${step}px)` }, { transform: 'none' }]" in render
    assert "{ duration: TRACK_ANIM_MS * 0.75, easing: TRACK_EASE }" in render
    # Astra pass 1 (earlier): a late third item arrives by poll, so the first poll after a
    # change is soon, and a crossfade still fades its third tile in.
    assert "const AFTER_CHANGE_POLL_MS = 250;" in app_js
    tick = app_js[app_js.index("async function tick()"):]
    change = tick[tick.index("await changeTrack(nowPlayingData, cfg, () => checkNowPlaying(cfg));"):]
    assert change.index("setTimeout(tick, AFTER_CHANGE_POLL_MS)") < change.index("return;") < change.index("} else {")
    crossfade = app_js[app_js.index("async function animateCrossfade"):app_js.index("function holdForNextItem")]
    assert "await settleTrack(data, cfg, anims, true);" in crossfade
    # Astra pass 2: the fade starts as the row is drawn, before the (up to 500 ms) decode wait.
    settle = app_js[app_js.index("async function settleTrack"):app_js.index("async function animateAdvance")]
    # Conveyor pass 1: a crossfade's row is new content, so renderUpNext's "row grows" slide
    # must not also run on it (the third tile would slide and fade at once).
    assert settle.index("if (fadeThirdTile) lastUpNext = [];") < settle.index("showNowPlaying(data, cfg);")
    assert (settle.index("showNowPlaying(data, cfg);")
            < settle.index("third.animate([{ opacity: 0 }, { opacity: 1 }]")
            < settle.index("await Promise.race([poster.decode()"))


def test_a_failed_or_stalled_transition_cleans_up_and_frees_the_poll_loop(source):
    """Astra pass 1 #1/#2: an exception mid-animation must not leave the clone over the art or
    animations running, and a poster that never decodes must not hold trackAnimating forever."""
    app_js = source(APP_JS)
    advance = app_js[app_js.index("async function animateAdvance"):app_js.index("async function animateCrossfade")]
    cleanup = advance[advance.index("} finally {"):]
    assert "anims.forEach(a => a.cancel());" in cleanup and "fly.remove();" in cleanup
    assert "tiles[0].style.visibility = '';" in cleanup
    assert advance.index("try {") < advance.index("nowShowing.appendChild(fly);")
    crossfade = app_js[app_js.index("async function animateCrossfade"):app_js.index("function holdForNextItem")]
    assert "anims.forEach(a => a.cancel());" in crossfade[crossfade.index("} finally {"):]
    settle = app_js[app_js.index("async function settleTrack"):app_js.index("async function animateAdvance")]
    assert "await Promise.race([poster.decode()" in settle and "TRACK_DECODE_WAIT_MS" in settle
    assert "await poster.decode()" not in settle


def test_fun_fact_bubbles_pop_over_the_art_on_the_agreed_clock(source):
    """Dan approved the Pop-Up Video style bubbles on the TV (2026-09-26): classic pop, first at
    15 s, one per 30-40 s, each held for its reading time, none in a song's last 15 s or during
    a song change; a song without facts just has none. 2026-10-07: the first moved to 25 s."""
    app_js = source(APP_JS)
    popup = app_js[app_js.index("// ---- fun-fact bubbles"):app_js.index("// Centre the pause badge")]
    assert "let popupTiming = { first: 25000, every: 35000 };" in popup
    assert "const POPUP_END_QUIET_MS = 15000;" in popup
    # Dan: a little more time; capped so a long fact still fits its 35 s slot (Astra).
    assert "return Math.min(POPUP_MAX_READ_MS, 3000 + String(text).length / 12 * 1000);" in popup
    assert "const POPUP_MAX_READ_MS = 20000;" in popup
    # Driven by the playback position (a pause holds the bubble; a seek picks the slot).
    assert "const pos = positionMs();" in popup
    assert "const slot = Math.floor((pos - popupTiming.first) / every);" in popup
    assert "playback.duration - POPUP_END_QUIET_MS" in popup
    # Astra pass 1: every shown slot is remembered (a seek back doesn't repeat a fact); the
    # start position is stored, not recomputed (a paused bubble must stay); and new bubbles
    # wait out a change's last animations.
    assert "popupShown.has(slot)" in popup and "popupShown.add(slot);" in popup
    # Dan: the facts loop, each repeating once, a slow stream for anyone who missed one.
    assert "const POPUP_REPEATS = 2;" in popup
    assert "slot >= popupFacts.length * POPUP_REPEATS" in popup
    assert "el.textContent = popupFacts[slot % popupFacts.length];" in popup
    assert "popupReadMs(popupFacts[slot % popupFacts.length])" in popup
    assert "popupShownSlot" not in popup
    assert "popupShownAt = pos;" in popup
    # A Plex report re-anchoring the clock steps the position back a little; only a real seek
    # (more than 3 s back) may end a bubble (they lasted ~0.5 s on real playback).
    assert "pos < popupShownAt - POPUP_SEEK_BACK_MS" in popup
    assert "const POPUP_SEEK_BACK_MS = 3000;" in popup
    # The pop-out's scale(0) fill must not linger: every bubble after the first vanished ~0.5 s
    # in (when its pop-in ended) on the Pi's kiosk. Hidden, then the pop-out is cancelled.
    out = popup[popup.index("function popOutPopup"):popup.index("function popInPopup")]
    assert out.index("el.classList.remove('showing');") < out.index("anim.cancel();")
    assert "popupHideAt - popupReadMs" not in popup
    assert "if (trackAnimating || Date.now() < popupNotBefore) return;" in popup
    assert "popupNotBefore = Date.now() + POPUP_SETTLE_MS;" in popup
    # The classic pop, in and out, with transforms only.
    assert "{ transform: 'scale(1.08)', offset: 0.65 }" in popup
    assert "{ transform: 'scale(0)' }" in popup
    # Wired in: ticks with the progress bar; reset per item (music facts only), on rotation;
    # the old bubble pops out when a song change starts.
    render = app_js[app_js.index("function renderProgress"):app_js.index("// ---- fun-fact bubbles")]
    assert "updatePopup();" in render
    assert "if (newItem) resetPopups(data.mediaType === 'musicvideo' ? data.facts : []);" in app_js
    # The proxy's facts lookup has a short timeout, so facts can arrive a poll or two into the
    # song; they're taken up if the song has none yet.
    assert "else if (data.mediaType === 'musicvideo') adoptLateFacts(data.facts);" in app_js
    assert "if (popupFacts.length || !Array.isArray(facts)) return;" in popup
    rotation = app_js[app_js.index("function showRotation"):app_js.index("// ---- up next and the gap")]
    assert "resetPopups([]);" in rotation
    change = app_js[app_js.index("function changeTrack"):app_js.index("async function settleTrack")]
    assert change.index("popOutPopup();") < change.index("trackAnimating = true;")
    css = source(STYLES_CSS)
    for rule in (".now-showing-popup {", ".now-showing-popup.showing {", ".now-showing-popup.corner-tr {",
                 ".now-showing-popup.corner-bl {", ".now-showing-popup.corner-tr::after {",
                 ".now-showing-popup.corner-bl::after {"):
        assert rule in css, rule


def test_the_bubble_has_an_outline_so_it_shows_on_white_art(source):
    """Dan, 2026-10-03: the white bubbles blended into white album art. A thin dark outline,
    a drop-shadow filter so the tail is outlined too (option B of four rendered)."""
    rule = re.search(r"(?m)^\.now-showing-popup \{([^}]*)\}", source(STYLES_CSS)).group(1)
    assert "filter: drop-shadow(0 0 0.06em rgba(0, 0, 0, 0.9)) drop-shadow(0 0 0.06em rgba(0, 0, 0, 0.9));" in rule
    assert "background: #fff;" in rule


def test_the_flying_cover_is_not_forced_back_into_the_layout(source):
    """The fly is appended to #nowShowing, whose children get position: relative from a more
    specific rule; unless it's excluded, the fly lands in the flow and shoves the art down."""
    css = source(STYLES_CSS)
    relative_rules = re.findall(r"([^{}]*)\{[^}]*position:\s*relative", css)
    child_rules = [sel for sel in relative_rules if ".now-showing >" in sel]
    assert child_rules, "expected the .now-showing > child rule"
    for sel in child_rules:
        assert ":not(.now-showing-fly)" in sel, sel.strip()
        # The fact bubble is positioned the same way (fixed, from the art's box).
        assert ":not(.now-showing-popup)" in sel, sel.strip()


def test_up_next_titles_are_html_escaped(source):
    """Library titles contain &, quotes and apostrophes, and the row is built as HTML."""
    app_js = source(APP_JS)
    body = app_js[app_js.index("function upNextTileHtml"):app_js.index("function renderUpNext")]
    assert "escapeHtml(item.shortTitle || item.trackTitle || item.title)" in body
    assert "escapeHtml(item.artist)" in body
    assert "escapeHtml(prox(item.poster))" in body
    # Both places that build tiles go through it (the advance adds the incoming tile).
    assert "list.map(upNextTileHtml)" in app_js
    assert "insertAdjacentHTML('beforeend', upNextTileHtml(incoming))" in app_js


def test_the_music_stack_leaves_the_art_a_side_sized_top_margin(source):
    """Dan: at 1080p the art sat too close to the top. These paddings make the centred stack
    leave it 54 px from the top at 1080x1920, the same as the 5vw sides (measured in Edge)."""
    css = source(STYLES_CSS)
    track = re.search(r"\.now-showing\.music \.now-showing-track \{([^}]*)\}", css).group(1)
    upnext = re.search(r"\.now-showing\.music \.now-showing-upnext \{([^}]*)\}", css).group(1)
    assert "padding: 3.5vh 5vw 3vh;" in track
    assert "padding: 2.5vh 5vw 0;" in upnext


def test_the_movie_stack_has_even_gaps_and_runs_edge_to_edge(source):
    """Dan, 2026-09-28: the movie/TV spacing. Measured in Edge at 1080x1920 before: the title
    clipped at the top edge, 6 px from bar to poster, icons 56 px tall in a 160 px box.
    Dan, 2026-09-30: edge to edge. With 3vw margins and 2.5vw gaps a 2:3 poster was
    height-bound and drew 32 px of black down each side; it needs 1620 px at 1080 wide."""
    css = source(STYLES_CSS)
    rule = lambda sel: re.search(re.escape(sel) + r" \{([^}]*)\}", css).group(1)
    stack = rule(".now-showing:not(.music)")
    assert "justify-content: center;" in stack and "gap: 1.5vw;" in stack
    assert "padding: 1.5vw 0 0;" in stack
    title = rule(".now-showing:not(.music) .now-showing-title")
    # Dan, 2026-09-30: a line box of 1 left a black band above and below the capitals
    assert "margin: 0;" in title and "line-height: 0.8;" in title
    # Dan, 2026-10-04: the spacing after each line's last letter is invisible but counted, so
    # the title wrapped ~20 px short of the edges. The box is wider than the screen by that
    # spacing, to the right: every centred line, wrapped ones included, sits on the screen's
    # centre and only its visible letters count. (An indent only re-centred the first line,
    # and with a negative margin clipped a wrapped second line: Astra.)
    assert "width: calc(100vw + var(--now-showing-kerning, 0.1em));" in title
    assert "max-width: none;" in title
    assert "text-indent" not in title and "padding-left" not in title and "margin-left" not in title
    assert "nowrap" not in title
    assert re.search(r"(?m)^\.now-showing \{\s*overflow: hidden;", css)   # the extra box is clipped
    assert "titleEl.style.setProperty('--now-showing-kerning', `${kerning}em`)" in source(APP_JS)
    # A big nowShowingFontSize (UI max 20) must wrap, not run off the edges (Astra pass 1 #1).
    assert "nowrap" not in title
    # The bar keeps its configurable vertical padding; bar, poster and badges have no side margin.
    assert "margin: var(--progress-bar-padding, 1.5vh) 0;" in rule(".now-showing:not(.music) .now-showing-progress")
    poster = rule(".now-showing:not(.music) .now-showing-poster")
    # A set width: with only max-width, a poster smaller than the screen stayed at its own size.
    # (?<!-): "max-width: 100vw;" alone must not satisfy it (Astra pass 1 #2).
    assert re.search(r"(?<![-\w])width: 100vw;", poster) and "flex: 0 1 auto;" in poster
    assert "margin: 0;" in rule(".now-showing:not(.music) .now-showing-info")
    assert "height: auto;" in rule(".now-showing:not(.music) .now-showing-metadata-icon")


def _sample(ring, centre):
    """A 16x16 RGBA sample: `ring` on the outer pixels, `centre` inside."""
    data = []
    for y in range(16):
        for x in range(16):
            edge = x in (0, 15) or y in (0, 15)
            data += list(ring if edge else centre) + [255]
    return data


def _two_sides_black(bright):
    """Levitating-like: top and right edges black, the rest of the image `bright`."""
    data = []
    for y in range(16):
        for x in range(16):
            data += ([0, 0, 0] if y == 0 or x == 15 else list(bright)) + [255]
    return data


def _one_side_dark(side, bright=(90, 90, 90), row=((0, 0, 0), (40, 40, 40))):
    """Only `side` (top/bottom/left/right) is dark, its pixels alternating through `row`, so
    the side's mean differs from its darkest pixel (Astra pass 1 #1, P2)."""
    data = []
    for y in range(16):
        for x in range(16):
            on = {"top": y == 0, "bottom": y == 15, "left": x == 0, "right": x == 15}[side]
            k = x if side in ("top", "bottom") else y
            data += list(row[k % len(row)] if on else bright) + [255]
    return data


def _side_means(data):
    light = lambda x, y: _lightness(*data[(y * 16 + x) * 4:(y * 16 + x) * 4 + 3])
    return [sum(light(k, 0) for k in range(16)) / 16, sum(light(k, 15) for k in range(16)) / 16,
            sum(light(0, k) for k in range(16)) / 16, sum(light(15, k) for k in range(16)) / 16]


def _lightness(r, g, b):
    return colorsys.rgb_to_hls(r / 255, g / 255, b / 255)[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js to run app.js's colour code")
def test_the_music_backdrop_stays_lighter_than_a_dark_edged_cover(source):
    """Dan, 2026-09-29: covers with a black border or black design (Billie Jean) melted into a
    near-black backdrop and looked puny. The backdrop keeps a lightness gap of at least
    BACKDROP_EDGE_GAP above the art's outer ring; covers without a dark edge keep the plain
    darkened average. Runs app.js's own rgbToHsl/backdropColor in Node (Astra pass 1 #2)."""
    body = source(APP_JS)
    code = body[body.index("function rgbToHsl"):body.index("function computeArtColors")]
    cases = {
        "black": _sample((1, 1, 1), (1, 1, 1)),                # uniform near-black (Astra's case)
        "black_frame_purple": _sample((0, 0, 0), (40, 5, 35)),  # Sober-like
        "black_frame_white": _sample((0, 0, 0), (255, 255, 255)),  # dark edge, light middle
        "red": _sample((200, 30, 40), (200, 30, 40)),           # Toto-like: must not change
        "just_above": _sample((32, 32, 32), (32, 32, 32)),      # edge L 0.125 > 0.12: no lift
        # Levitating (Dan, 2026-09-29): two black sides, the rest a dark grey. The whole-ring
        # average is ~0.13 (> 0.12, so a ring rule leaves it), but the darkest side is black.
        "two_black_sides": _two_sides_black((70, 70, 70)),
        # each side darkest in turn, with a mixed row, so the lift must use that side's MEAN
        **{f"only_{s}": _one_side_dark(s) for s in ("top", "bottom", "left", "right")},
    }
    script = code + "\nconst cases = " + json.dumps(cases) + ";\n" \
        "const out = {}; for (const k in cases) out[k] = backdropColor(cases[k]);\n" \
        "console.log(JSON.stringify(out));"
    # On stdin: the script outgrows the Windows command-line limit when passed with -e
    out = json.loads(subprocess.run(["node"], input=script, capture_output=True, text=True,
                                    check=True).stdout)
    gap = float(re.search(r"const BACKDROP_EDGE_GAP = ([\d.]+);", body).group(1))

    def js_round(x):   # JavaScript's Math.round: halves go up (Python's round() goes to even)
        return int(x + 0.5)

    def darkened(rgb_px):
        return tuple(js_round(c * 0.55) for c in rgb_px)

    def mean(data, k):
        return sum(data[k::4]) / 256

    lifted_cases = ("black", "black_frame_purple", "two_black_sides",
                    "only_top", "only_bottom", "only_left", "only_right")
    for name in lifted_cases:
        data = cases[name]
        lifted = re.fullmatch(r"hsl\(([\d.]+), ([\d.]+)%, ([\d.]+)%\)", out[name])
        assert lifted, (name, "not lifted", out[name])
        h, s, l = map(float, lifted.groups())
        edge = min(_side_means(data))                             # the darkest side's mean
        assert l / 100 >= edge + gap, (name, out[name])          # never under the gap
        assert l / 100 < edge + gap + 0.0011, (name, out[name])  # and no more (0.1% round-up)
        avg = [mean(data, k) * 0.55 for k in range(3)]
        hh, ll, ss = colorsys.rgb_to_hls(*(c / 255 for c in avg))
        assert abs(h - hh * 360) < 0.01 and abs(s - ss * 100) < 0.01, (name, out[name])  # own hue
    # no dark edge, or an already-light backdrop: exactly the darkened average
    assert out["red"] == "rgb(%d, %d, %d)" % darkened((200, 30, 40))
    assert out["just_above"] == "rgb(%d, %d, %d)" % darkened((32, 32, 32))
    avg = [js_round(mean(cases["black_frame_white"], k) * 0.55) for k in range(3)]
    assert out["black_frame_white"] == "rgb(%d, %d, %d)" % tuple(avg)


def test_a_non_square_cover_keeps_its_shape_from_tile_to_main_art(source):
    """Dan, 2026-09-29: "Another Night" (1200x1048) was square in up next, then jumped to its
    true shape with bars once playing. The tile, the flying copy and the main art must all fit
    the cover the same way (contain), with the same bars.

    Dan, 2026-09-30: bars matching the backdrop looked odd (Prince Ali's poster floated in an
    empty square), so all three paint the same darker --music-art-bars in them."""
    css = source(STYLES_CSS)
    rule = lambda sel: re.search(re.escape(sel) + r" \{([^}]*)\}", css).group(1)
    assert "object-fit: contain;" in rule(".now-showing-poster")        # the main art (base rule)
    assert "object-fit: contain;" in rule(".now-showing-fly")
    assert "object-fit: contain;" in rule(".now-showing-upnext-item img")
    assert "object-fit: cover" not in css[css.index(".now-showing-upnext-item img"):]
    root = re.search(r":root\s*\{([^}]*)\}", css).group(1)              # written ":root{"
    assert "--music-art-bars: rgba(0, 0, 0, 0.55);" in root
    for sel in (".now-showing.music .now-showing-poster", ".now-showing-fly",
                ".now-showing-upnext-item img"):
        assert "background: var(--music-art-bars);" in rule(sel), sel
    # the shared tile/placeholder rule has no fill of its own (the placeholder keeps its own)
    assert "background" not in rule(".now-showing-upnext-item img,\n.now-showing-upnext-blank")
    # The empty placeholder (no poster) keeps its faint fill (Astra pass 1 #1, P2).
    # its own rule, not the shared "img,\n.now-showing-upnext-blank {" one
    blank = re.search(r"(?<!,)\n\.now-showing-upnext-blank \{([^}]*)\}", css).group(1)
    assert "background: rgba(255, 255, 255, 0.08);" in blank


def test_the_playing_song_shows_the_proxy_display_title(source):
    """Dan, 2026-09-29: hide tags like "(Videoclip)" in the now-playing title. The proxy strips
    them into displayTitle; the kiosk falls back to trackTitle for an older proxy."""
    assert ("isMusicVideo ? (data.displayTitle || data.trackTitle || data.title || '')"
            in source(APP_JS))


def test_music_video_mode_hides_the_marquee(source):
    css = source(STYLES_CSS)
    rule = re.search(r"\.now-showing\.music \.now-showing-title[^{]*\{([^}]*)\}", css)
    assert rule and "display: none" in rule.group(1)


@needs_node
def test_youtube_has_the_marquee_above_the_thumbnail(source):
    """Dan, 2026-12-24: NOW SHOWING "right above the thumbnail and the width of the thumbnail"."""
    out = _run_js(source, ["marqueeFit"], [
        "marqueeFit({ actualBoundingBoxLeft: -4, actualBoundingBoxRight: 454 }, 90)",   # inked from 4 to 454
        "marqueeFit({ actualBoundingBoxLeft: 0, actualBoundingBoxRight: 0 }, 90)",      # no text
        "marqueeFit({ actualBoundingBoxLeft: 0, actualBoundingBoxRight: 90 }, 90)",     # "HI": capped
    ])
    assert out == [{"size": 20, "shift": -0.8}, None, {"size": 24, "shift": 0}]
    assert "if (data.source === 'youtube') fitYoutubeMarquee(titleEl);" in source(APP_JS)
    css = source(STYLES_CSS)
    title = re.search(r"\.now-showing\.music\.youtube \.now-showing-title \{([^}]*)\}", css).group(1)
    assert "display: block;" in title
    assert "margin: 0 0 calc(3.5vh + 1.56vw) calc(5vw + var(--marquee-shift, 0vw));" in title
    assert "text-align: left;" in title and "white-space: nowrap;" in title
    assert "max-width: none;" in title and "line-height: 0.8;" in title and "currentColor" in title
    assert re.search(r"@supports \(text-box: trim-both cap alphabetic\) \{\s*"
                     r"\.now-showing\.music\.youtube \.now-showing-title \{\s*line-height: 1;\s*"
                     r"text-box: trim-both cap alphabetic;", css)
    details = re.search(r"\.now-showing\.music\.youtube \.now-showing-details \{([^}]*)\}", css).group(1)
    assert "margin: 1.3vh 5vw 0;" in details     # no auto margins: the whole group is centred
    # Astra pass 1: the empty "Up next" row's padding pushed the rest 24 px off centre
    assert re.search(r"\.now-showing\.music\.youtube \.now-showing-upnext \{\s*display: none;", css)


def test_the_kiosk_polls_the_proxy_every_second_with_a_three_second_stop_grace(source):
    """Measured 2026-09-26: events reach Plex within ~1 s, and a playlist's next item appears
    ~1 s after the previous session vanishes. 1 s polls are cheap because the proxy answers
    from its websocket-fed cache; the grace period stops the wall flashing posters between
    songs."""
    app_js = source(APP_JS)
    assert "const POLL_MS = 1000;" in app_js
    assert "const STOP_GRACE_MS = 3000;" in app_js
    assert "setTimeout(tick, POLL_MS)" in app_js
    assert "}, 5000);" not in app_js, "the old 5 s poll is gone"


def test_the_progress_bar_runs_from_the_last_report_and_only_while_playing(source):
    app_js = source(APP_JS)
    assert "Number(data.offsetAt)" in app_js
    assert "if (playback.state === 'playing') position += Date.now() - playback.at;" in app_js
    assert "anchorOffset = playback.offset;\n      anchorAt = playback.at;" in app_js.replace("\r\n", "\n"), (
        "a repeated report must keep the whole anchor (offset and timestamp)")
    assert "playback.reported === offset" in app_js, "repeats compare against the reported offset"
    # Astra pass 1 #1: a state change on an unchanged report freezes/resumes from the
    # on-screen position instead of snapping back to the stale offset.
    assert "anchorOffset = positionMs();" in app_js
    assert "transition: width 0.25s linear" in source(STYLES_CSS)


@needs_node
def test_youtube_shows_the_waiting_look_during_ads_and_buffering(source):
    """Dan, 2026-12-24: during a commercial "it doesn't show paused or waiting in any way"."""
    prelude = """
const nowPlayingKey = d => d.ratingKey;
const resetPopups = () => {}, adoptLateFacts = () => {}, renderUpNext = () => {}, renderProgress = () => {};
const positionMs = () => 0;
let badge = 0;
const placePauseBadge = () => { badge++; };
const classes = new Set();
const nowShowing = { classList: { toggle: (c, on) => on ? classes.add(c) : classes.delete(c),
                                  remove: (...c) => c.forEach(x => classes.delete(x)) } };
const document = { getElementById: id => id === 'nowShowing' ? nowShowing : null };
const PROGRESS_TICK_MS = 250;
let playback = null, progressTimer = 1, queueHasMore = false;
function run(source, state) {
  badge = 0;
  applyPlayback({ ratingKey: 'k', viewOffset: 0, offsetAt: 1000, state, source }, false);
  return [[...classes].join(), badge];
}
"""
    out = _run_js(source, ["applyPlayback"], [
        "run('youtube', 'buffering')", "run('youtube', 'paused')", "run('youtube', 'playing')",
        "run(undefined, 'buffering')", "run(undefined, 'paused')",
    ], prelude=prelude)
    assert out == [["loading", 1], ["paused", 1], ["", 0], ["", 0], ["paused", 1]]


def test_pause_dims_the_art_and_shows_a_badge_for_all_media(source):
    css = source(STYLES_CSS)
    assert ".now-showing.paused .now-showing-poster" in css
    assert ".now-showing.paused .now-showing-pause" in css
    assert "classList.toggle('paused', state === 'paused')" in source(APP_JS)


def test_the_proxy_starts_the_push_monitor_only_as_the_service(source):
    proxy = source(PROXY_PY)
    main = proxy[proxy.index("if __name__ == '__main__':"):]
    assert "NowPlayingMonitor(" in main and "MONITOR.start()" in main
    assert "MONITOR = None" in proxy[: proxy.index("if __name__ == '__main__':")]


def test_music_video_preview_mode_exists(source):
    assert "preview=musicvideo" in source(SETTINGS_JS)
    assert "previewMode === 'musicvideo'" in source(APP_JS)


def test_auto_dim_threshold_is_pinned(source):
    """Posters brighter than this average luma get dimmed."""
    assert "return avgLuma >= 200" in source(APP_JS)
