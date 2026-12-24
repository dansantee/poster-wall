# Configuration reference

All runtime settings live in a single JSON file on the Pi, `proxy/config.json`,
and are edited through the settings page at
`http://<pi-hostname>:8088/settings.html`.

The file is **gitignored** because it holds your Plex token in plain text. There
is no schema and no migration step: unknown keys are preserved, missing keys fall
back to the defaults below.

Nothing reads this file at boot except the proxy. The kiosk reads it over HTTP at
page load, so changing a setting takes effect on the wall when the page reloads —
that is what the **Restart Kiosk** button is for.

## Example

```json
{
  "plexUrl": "http://192.168.1.3:32400",
  "plexToken": "xxxxxxxxxxxxxxxxxxxx",
  "plexInsecure": true,
  "sectionId": ["1", "3"],
  "plexDevices": ["192.168.1.100"],
  "rotateSec": 60,
  "posterTransitions": true,
  "transitionTypes": ["scale-fade"],
  "autoDim": true,
  "autoDimStrength": 0.5,
  "nowShowingText": "NOW SHOWING",
  "musicVideoSectionId": ["8"],
  "nowShowingFont": "'Bebas Neue', sans-serif",
  "nowShowingFontSize": 21,
  "nowShowingFontWeight": 400,
  "nowShowingKerning": 0.035,
  "nowShowingColor": "#e0b44c",
  "progressBarColor": "#e0b44c",
  "progressTrackColor": "#788496",
  "progressTrackOpacity": 0.92,
  "progressBarPadding": 0.3,
  "progressBarHeight": 0.5
}
```

## Plex connection

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `plexUrl` | string | `""` | Base URL of the Plex server. Saved without a scheme, `http://` is added — by the settings page and again by the proxy on `PUT`. Overridden by the `PLEX_URL` environment variable. |
| `plexToken` | string | `""` | Plex auth token, stored in plain text. Overridden by the `PLEX_TOKEN` environment variable. See [the README](../README.md#getting-your-plex-token) for how to find it. |
| `plexInsecure` | boolean | `false` | Skip TLS certificate verification on every Plex call. Needed for self-signed certs; leave off for plain `http://`. |
| `sectionId` | array of strings | `["1"]` | Plex library section IDs to include. Entered comma-separated in the UI, or set by Connect to Plex's library picker. An empty field saves `[]` (no poster rotation, for example a music-videos-only wall); only a config that never had the key gets `["1"]`. A bare string is still accepted for backward compatibility. Controls **both** the poster rotation and which libraries "Now Playing" reacts to. |
| `plexDevices` | array of strings | `[]` | IP addresses or hostnames whose playback triggers "Now Showing" mode. One per line in the UI. **Empty turns off "Now Showing" for Plex** — the proxy never even polls it (a paired YouTube app still shows). Matched case-insensitively against `Player.address`. |
| `musicVideoSectionId` | array of strings | `[]` | Library section IDs whose playback uses the music-video layout (album art, song, artist, progress bar on a colour taken from the art; no marquee) instead of the movie marquee, plus an "Up next" row from the play queue and an accent colour picked from the art. Entered comma-separated in the UI; a bare value is accepted. Independent of `sectionId`: a music library does **not** need to be in `sectionId`, and should not be, or its video-frame thumbnails join the poster rotation. The music layout ignores the marquee font/colour and progress-bar colour settings. A `musicVideoText` key from the first version of this feature is now unused and harmless. |

Finding a section ID: open `http://<plex>:32400/library/sections?X-Plex-Token=<token>`
and read the `key` attribute of each `Directory`.

## YouTube

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `youtubeEnabled` | boolean | `false` | Show what the paired YouTube app is playing whenever Plex isn't playing. Takes effect right away for a video that's on; the kiosk picks up the change by itself while posters show. |
| `youtubeScreenId` | string | `""` | The paired app's lasting id, filled in by **Pair** in the settings page's YouTube section from the app's TV code. Whoever has it can follow and control that app, so `GET /api/config` never returns it (it reports `youtubePaired`), and a save without it keeps the stored one. YouTube can revoke it, and resetting the app may change it; then pair again. One app at a time. |
| `youtubeApiKey` | string | `""` | Optional YouTube Data API v3 key, for a video's views, age and chapters. There's no field for it on the settings page: add it with `PUT /api/config` (the whole document plus this key) or in `config.json`. `GET /api/config` never returns it, and a save without it keeps the stored one. |

## Rotation

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `rotateSec` | number | `10` | Seconds per poster. Floor of 3 is enforced in three places: the HTML `min`, the settings-page save, and the kiosk's own normalisation. The UI caps it at 3600. |
| `posterTransitions` | boolean | `false` | Off means a plain opacity crossfade. On enables the animated transitions below. |
| `transitionTypes` | array of strings | `["crossfade"]` | Pool of effects; one is chosen at random per poster change. Never saved empty — the settings page falls back to `["crossfade"]`. |

Valid `transitionTypes` values — each is half of a CSS class name, so they must
match `.poster.transition-<value>` rules in `styles.css`:

`crossfade`, `slide-left`, `slide-right`, `slide-up`, `slide-down`, `flip`,
`scale-fade`

`styles.css` also contains rules for `blur-transition`, which no setting can
select. `tests/test_frontend_contract.py` asserts that list stays as-is, so
exposing or removing it is a deliberate change.

## Auto-dimming

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `autoDim` | boolean | `false` | Measure each poster's average brightness and dim the bright ones. |
| `autoDimStrength` | number | `0.5` | CSS `brightness()` multiplier applied to a poster that trips the threshold. Clamped to 0.2–1; `1` means no visible dimming. Lower is darker. |

The threshold itself is not configurable: a poster is dimmed when its average
Rec. 601 luma over a 32×32 sample is ≥ 200 of 255.

## "Now Showing" marquee

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `nowShowingText` | string | `"NOW SHOWING"` | The marquee text. The movie or episode title appears in the smaller details line under the bar, not the marquee. |
| `nowShowingFont` | string | `"'Bebas Neue', sans-serif"` | A CSS `font-family` value, chosen from the dropdown. Bebas Neue is served from `web/fonts/`; the other Google Fonts options are preloaded by `index.html` from Google; anything else must be installed on the Pi. |
| `nowShowingFontSize` | number | `9` | Size in `vw` (YouTube ignores it: there the marquee is as wide as the thumbnail). Rendered as `clamp(size*5.33px, size vw, size*10.67px)` so it stays sane on odd resolutions. The pixel caps mean the same value looks twice as big at 1080p as at 4K (22 was right at 4K; the 1080p wall uses 11). At 1080×1920 the wall uses Bebas Neue at 21 with kerning 0.05 (weight 400): with the marquee box trimmed to its capitals and widened by the invisible spacing, that runs "NOW SHOWING" to within about 10 px of each edge. At 21, kerning 0.053 wraps it. UI range 5–24. Kerning 0.1 at 19, or 0.22 at 15, wraps it. With Cinzel, 11 just fits. |
| `nowShowingKerning` | number | `0.1` | `letter-spacing` in `em`. UI range −0.5 to 1, step 0.005. The title box is wider than the screen by that spacing (`--now-showing-kerning`), so every line stays centred on its visible letters despite the spacing after the last one, negative values included. |
| `nowShowingFontWeight` | number | `700` | 300–900 in steps of 100. Only weights the loaded font actually ships will look different. |
| `nowShowingColor` | string | `"#E0B44C"` (warm gold; the pale yellow `#F4E88A` before 2026-10-04) | Marquee text colour, written to the `--now-showing-color` custom property. |
| `posterColorMarquee` | boolean | `false` | Movies and TV: the marquee text, its glow, the progress bar and the end time take a colour from the poster (a muted poster gets a dusty version, a poster whose main colour matches `nowShowingColor` its second colour). Off, the default: they always use `nowShowingColor` / `progressBarColor`. Dan turned it off (2026-10-04) because a mixed poster made the pick look random. "Match the marquee to the poster's color" in the settings page. |

Some fonts get extra treatment in `applyFontSettings()` — `text-transform:
uppercase` for the display faces, plus `small-caps` for Playfair Display and
Libre Baskerville, and `font-stretch: condensed` for the Impact combination.

## Progress bar

Shown only in "Now Showing" mode, reflecting `viewOffset / duration`.

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `progressBarColor` | string | `"#E0B44C"` | The filled portion (`--progress-bar-color`). |
| `progressTrackColor` | string | `"#788496"` | The unfilled track. Combined with the opacity below into an `rgba()` value for `--progress-track-color`. Must be a 6-digit hex; anything else is ignored and the CSS default stands. |
| `progressTrackOpacity` | number | `0.92` | Track alpha, clamped to 0.1–1. |
| `progressBarPadding` | number | `1.5` | Vertical space around the bar, in `vh`. |
| `progressBarHeight` | number | `2.5` | Bar thickness, in `vh`. |

## Server-injected and legacy keys

| Key | Notes |
| --- | --- |
| `hostname`, `ip`, `configured`, `youtubePaired` | Computed by the proxy on every `GET /api/config`. The kiosk's setup and error screens print the settings URL from `hostname` (with `.local`) and `ip`. `configured` is false until a Plex URL and token are set, which shows the setup screen. `PUT` drops them, so they are never stored. |
| `transitionType` | Singular. A pre-multi-select leftover; nothing reads it. |
| `excludedLibraries` | An abandoned blacklist approach; library selection is now a whitelist via `sectionId`. Nothing reads it. |

Both legacy keys are preserved on save rather than stripped. Deleting them by
hand is safe.

## Known quirks

- **`PUT` replaces, it does not merge.** A client must send the whole document.
  `settings.js` does this by spreading the config it loaded.
- **Server-injected keys are written back.** Because of that spread, `hostname`
  lands in `config.json`. `GET` always overwrites it, so it is cosmetic.
- **Zero is not a settable value for several numbers.** The settings page saves
  with `Number(value) || default`, so entering `0` for `progressBarPadding`,
  `progressBarHeight`, `nowShowingKerning` or `nowShowingFontSize` silently
  stores the default instead. Use a small non-zero value such as `0.01`.
- **The settings page cannot authenticate.** `settings.js` will send an
  `X-Admin-Key` header if an `adminKey` input exists, but `settings.html` has no
  such field. With `PW_ADMIN_KEY` set on the proxy, saving from the UI returns
  403; use `curl`/`Invoke-RestMethod` with the header instead.
- **Saving does not reload the wall.** The kiosk only re-reads config on page
  load. Press **Restart Kiosk** after saving.

## Environment variables

Several settings can be forced from the environment, which is how the example
units in [`systemd-examples.txt`](systemd-examples.txt) pin a server without a
config file. Environment values **win** over the saved config, so a stray
`PLEX_URL` in a unit file makes the settings-page field look ignored. The full
list is in [API.md](API.md#environment-variables).
