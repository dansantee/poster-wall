"""YouTube "now playing" from a paired TV app (an Xbox, a smart TV).

YouTube's TV apps can be paired with a phone ("Link with TV code"), which then follows and
controls them through YouTube's servers. This is the listening half of that remote: it pairs
once, keeps the screen's id, and holds a long poll open that delivers what is playing, the
position, play/pause and ads. It never sends a playback command.

The protocol (the "Lounge API") is unofficial: YouTube can change it or revoke a pairing.
Every failure here ends as "nothing playing on YouTube", so the wall falls back to Plex only.

The messages used, as measured on an Xbox Series X (2026-12-24): ``nowPlaying`` (videoId, state,
currentTime, duration; no videoId once the video is left), ``onStateChange`` (state, currentTime,
duration) and ``adPlaying``. During steady playback the app sends nothing at all, so a quiet app
is asked for its state (``getNowPlaying``) and is dropped when it stops answering.

Only ``requests`` is needed, so the Pi's venv needs no new package.
"""
import json
import re
import threading
import time

import requests

API = "https://www.youtube.com/api/lounge"
OEMBED = "https://www.youtube.com/oembed"
DATA_API = "https://www.googleapis.com/youtube/v3/videos"
WATCH = "https://www.youtube.com/watch"
HTTP_TIMEOUT = (5, 10)          # connect, read
STREAM_TIMEOUT = (5, 60)        # YouTube's own keepalives can be 2 min apart; probe() fills in
MAX_MESSAGE = 1_000_000

VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")

# YouTube's player states
PLAYING, PAUSED, BUFFERING = 1, 2, 3   # -1, 0 and 5: not started, ended, cued
AD_STATE, AD_SKIPPED = 1081, 1082


NO_DETAILS = {"views": None, "publishedAt": None, "chapters": []}


class PairingRejected(Exception):
    """YouTube does not know this TV code (mistyped or expired)."""


class SessionEnded(Exception):
    """The screen left, or YouTube dropped the session."""


def pair(code):
    """The lasting screen id behind a TV code."""
    r = requests.post(f"{API}/pairing/get_screen", data={"pairing_code": code}, timeout=HTTP_TIMEOUT)
    if r.status_code in (400, 404):
        raise PairingRejected()
    r.raise_for_status()
    return r.json()["screen"]["screenId"]


def message_batches(lines):
    """The JSON arrays in a bind reply: each one follows a line holding only its length."""
    buf = ""
    for raw in lines:
        line = raw.decode("utf-8", "replace")
        if not buf and (not line.strip() or line.strip().isdigit()):
            continue
        buf += line + "\n"
        if len(buf) > MAX_MESSAGE:
            raise ValueError("oversized message")
        try:
            batch = json.loads(buf)
        except ValueError:
            continue            # the array spans more lines
        buf = ""
        yield batch


def _ms(value):
    try:
        return max(0, int(float(value) * 1000))
    except (TypeError, ValueError, OverflowError):
        return 0


def _same(length, other):
    """The app rounds some lengths to a whole second."""
    return abs(length - other) <= 1000


STAMP = r"(?:\d{1,2}:[0-5]?\d|\d{1,3}):[0-5]\d(?!\d|:\d)"     # 1:15:00, or 75:00
# "0:00 Intro", "- (1:02:03) Intro", "0:00 - 1:30 Intro"
CHAPTER = re.compile(rf"\W*({STAMP})(?:\s*[-–—]\s*{STAMP})?(.*)")


def chapters(description):
    """``[{"at": ms, "title"}]`` from a description's timestamps, by YouTube's own rule: at least
    three, in order, the first at 0:00. The API has no field for chapters; see page_chapters()."""
    found = []
    for line in description.splitlines():
        m = CHAPTER.match(line)
        title = m and m.group(2).lstrip(" \t-–—:|.)]>•").strip()
        if title:
            seconds = 0
            for part in m.group(1).split(":"):
                seconds = seconds * 60 + int(part)
            if found and seconds * 1000 <= found[-1]["at"]:
                break                     # past the list: some other note with a time in it
            found.append({"at": seconds * 1000, "title": title})
    return found if len(found) >= 3 and found[0]["at"] == 0 else []


def page_chapters(video_id):
    """The chapters on the video's web page, which has the ones YouTube makes itself. Unofficial."""
    r = requests.get(WATCH, params={"v": video_id}, headers={"Accept-Language": "en-US"},
                     timeout=HTTP_TIMEOUT)
    page = r.text if r.ok else ""
    start = page.find('"markersMap":')
    if start < 0:
        return []
    markers, _ = json.JSONDecoder().raw_decode(page[start:].split(":", 1)[1].lstrip())
    for marker in markers:
        found = [c["chapterRenderer"] for c in marker.get("value", {}).get("chapters", [])]
        if found:
            return [{"at": int(c["timeRangeStartMillis"]),
                     "title": c["title"].get("simpleText") or "".join(r["text"] for r in c["title"]["runs"])}
                    for c in found]
    return []


class YouTubeMonitor:
    """Follows one paired screen; ``snapshot()`` is its /api/now-playing body, or ``None``.

    ``settings()`` returns the screen id, or ``None`` when YouTube is off or unpaired.
    ``api_key()`` returns a YouTube Data API key; without one there are no views, age or chapters.
    """

    def __init__(self, settings, device_id, api_key=lambda: None, settle=1.5, idle_grace=5.0, probe_every=20.0,
                 stale_after=50.0, paused_stale_after=900.0, offline_poll=10.0, token_max_age=12 * 3600,
                 retry=5.0, max_retry=300.0, clock=time.monotonic, wall=time.time,
                 sleep=time.sleep):
        self._settings = settings
        self._device_id = device_id
        self._api_key = api_key
        self.settle = settle              # a video must stay on this long to take the wall
        self.idle_grace = idle_grace      # "stopped" shows up briefly between a video and its ads
        self.probe_every = probe_every
        self.stale_after = stale_after    # no word from the app for this long: it's gone
        self.paused_stale_after = paused_stale_after   # a paused app can stop answering for minutes
        self.offline_poll = offline_poll
        self.token_max_age = token_max_age
        self.retry = retry                # after a lost session; doubles up to max_retry
        self.max_retry = max_retry
        self._clock = clock               # deadlines: never jumps, unlike the Pi's wall clock
        self._wall = wall                 # only for the kiosk's offsetAt
        self._sleep = sleep
        self._lock = threading.Lock()
        self._current = None              # what the app says is on
        self._shown = None                # what the wall was last given; lags _current by `settle`
        self._heard = float("-inf")       # when the app itself last said anything
        self._probed = float("-inf")
        self._screen = None               # the screen id all of this is about
        self._short_sessions = 0          # lost in a row soon after connecting
        self._titles = {}                 # video id -> (title, channel); ("", "") if the lookup failed
        self._details = {}                # video id -> views, publishedAt, chapters; failures aren't kept
        self._token = None                # (screen id, lounge token, fetched at)
        self._session = None              # {"sid", "gsessionid", "aid", "offset"}
        self.last_error = None

    def _stale(self):
        paused = self._current is not None and self._current["state"] == "paused"
        return self._clock() - self._heard > (self.paused_stale_after if paused else self.stale_after)

    # -- what the kiosk sees -----------------------------------------------------------------
    def snapshot(self, screen_id):
        """``screen_id``: the screen configured now. Another one's video is never shown."""
        with self._lock:
            now = self._clock()
            cur = self._current
            gone = (cur is None or screen_id != self._screen
                    or self._stale()
                    or (cur["idle_since"] is not None and now - cur["idle_since"] >= self.idle_grace))
            if gone:
                self._shown = None
                return None
            if cur is not self._shown:
                if (cur["idle_since"] is None and now - cur["since"] >= self.settle
                        and cur["id"] in self._titles):
                    self._shown = cur
                elif self._shown is None:
                    return None
            return self._body(self._shown)

    def _body(self, video):
        title, channel = self._titles.get(video["id"], ("", ""))
        title = title or "YouTube"
        duration, offset = video["duration"], video["offset"]
        return {
            "playing": True,
            "source": "youtube",
            "state": video["state"],
            "offsetAt": video["at"],
            "title": title,
            "poster": f"/api/youtube/thumb/{video['id']}",
            "progress": round(min(100, offset / duration * 100), 1) if duration else 0,
            "duration": duration,
            "viewOffset": offset,
            "mediaType": "musicvideo",    # the kiosk's art + title + bar layout
            "ratingKey": f"youtube:{video['id']}",
            "artist": channel,
            "trackTitle": title,
            "displayTitle": title,
            **self._details.get(video["id"], NO_DETAILS),
            "facts": [],
            "upNext": [],
            "upNextPending": False,
        }

    # -- messages from the app ---------------------------------------------------------------
    def handle(self, name, args):
        data = args[0] if args and isinstance(args[0], dict) else {}
        if name == "loungeScreenDisconnected":
            raise SessionEnded("the screen disconnected")
        if name not in ("nowPlaying", "onStateChange", "adPlaying"):
            return
        lookup = details = None
        with self._lock:
            if self._stale():
                self._current = None      # too old to resume; the next nowPlaying says what's on
            self._heard = self._clock()
            if name == "nowPlaying":
                video_id = str(data.get("videoId") or "")
                if not VIDEO_ID.fullmatch(video_id):
                    self._current = None
                    return
                if self._current is None or self._current["id"] != video_id:
                    if self._current is not None:
                        self._freeze(self._current)
                    self._current = {"id": video_id, "since": self._clock(), "idle_since": None,
                                     "state": "buffering", "offset": 0, "duration": 0,
                                     "ad": 0,                       # the last ad's length
                                     "doubt_since": None,           # a length that may be an ad's
                                     "before": (0, 0, self._clock()),   # until the length last changed
                                     "at": int(self._wall() * 1000), "ticked": self._clock()}
                    if not any(self._titles.get(video_id, ())):
                        self._titles.pop(video_id, None)
                        lookup = video_id
                    if video_id not in self._details:
                        details = video_id
            if self._current is not None:
                if name == "adPlaying":
                    self._ad(self._current, _ms(data.get("duration")))
                else:
                    self._update(self._current, data, answer=name == "nowPlaying")
        if lookup:
            threading.Thread(target=self._look_up_title, args=(lookup,), daemon=True).start()
        if details and self._api_key():
            threading.Thread(target=self._look_up_details, args=(details,), daemon=True).start()

    def _ad(self, video, length):
        """An ad is on: hold the video, and undo times just taken from the ad's first messages."""
        self._freeze(video)
        video["idle_since"] = video["doubt_since"] = None
        video["ad"] = length or video["ad"]
        duration, offset, at = video["before"]
        if length and _same(length, video["duration"]) and self._clock() - at < self.idle_grace:
            video["duration"], video["offset"] = duration, offset

    def _update(self, video, data, answer):
        """``answer``: a nowPlaying, what probe() asks for; during an ad it has always said so."""
        try:
            code = int(data.get("state"))
        except (TypeError, ValueError):
            code = None
        if code not in (PLAYING, PAUSED, BUFFERING):
            # Around an ad the times are the ad's, "stopped" included: hold the video where it was
            if code in (AD_STATE, AD_SKIPPED):
                length = _ms(data.get("duration"))
                # A nowPlaying during an ad can carry the video's own length
                self._ad(video, 0 if answer and _same(length, video["duration"]) else length)
                return
            self._freeze(video)
            if video["idle_since"] is None:     # idle, or a state this doesn't know
                video["idle_since"] = self._clock()
            return
        video["idle_since"] = None
        self._freeze(video)
        duration, known = _ms(data.get("duration")), video["duration"]
        if duration and not _same(duration, known):
            # An ad also reports plain "playing" or "buffering" with its own times (the wall showed
            # "Length 0:06", 2026-12-24). So the last ad's length, or a length that shrank, is only
            # believed from an answer some seconds later; probe() asks for it.
            if duration < known or _same(duration, video["ad"]):
                if video["doubt_since"] is None:
                    video["doubt_since"] = self._clock()
                if not answer or self._clock() - video["doubt_since"] < self.idle_grace:
                    if code == PAUSED:
                        video["state"] = "paused"
                    return
            video["before"] = (known, video["offset"], self._clock())
        elif known and not duration:
            return                             # no length yet: nothing to tell an ad by
        video["doubt_since"] = None
        video["state"] = {PLAYING: "playing", PAUSED: "paused"}.get(code, "buffering")
        if "currentTime" in data:
            video["offset"] = _ms(data["currentTime"])
        video["duration"] = duration or known

    def _freeze(self, video):
        """Stop the clock at the position reached by now."""
        if video["state"] == "playing":
            video["offset"] += int((self._clock() - video["ticked"]) * 1000)
            if video["duration"]:
                video["offset"] = min(video["offset"], video["duration"])
        self._stamp(video)
        video["state"] = "buffering"

    def _stamp(self, video):
        video["at"], video["ticked"] = int(self._wall() * 1000), self._clock()

    def _look_up_title(self, video_id):
        title = channel = ""
        try:
            r = requests.get(OEMBED, params={"url": f"https://www.youtube.com/watch?v={video_id}",
                                             "format": "json"}, timeout=HTTP_TIMEOUT)
            if r.ok:
                found = r.json()
                title, channel = str(found.get("title") or ""), str(found.get("author_name") or "")
        except Exception as e:
            self.last_error = f"title: {e}"
        with self._lock:
            self._titles = self._trimmed(self._titles)
            self._titles[video_id] = (title, channel)

    def _look_up_details(self, video_id):
        """Extras only: the video never waits for them, and a failure just leaves them out."""
        try:
            # The key goes in a header, so no error message or log can carry it in a URL
            r = requests.get(DATA_API, params={"part": "snippet,statistics", "id": video_id},
                             headers={"X-Goog-Api-Key": self._api_key()}, timeout=HTTP_TIMEOUT)
            video = r.json()["items"][0]      # a refusal has no items either
            views = video.get("statistics", {}).get("viewCount")     # a channel can hide it
            found = {"views": int(views) if views is not None else None,
                     "publishedAt": video["snippet"].get("publishedAt"),
                     "chapters": chapters(video["snippet"].get("description") or "")}
        except Exception as e:
            self.last_error = f"details: {type(e).__name__}"
            return
        with self._lock:
            if video_id in self._details:
                return                        # flipping back to a video can start a second lookup
            self._details = self._trimmed(self._details)
            self._details[video_id] = found
        if found["chapters"]:
            return
        try:
            found = {**found, "chapters": page_chapters(video_id)}
        except Exception as e:
            self.last_error = f"chapters: {type(e).__name__}"
            return
        with self._lock:
            self._details[video_id] = found

    def _trimmed(self, cache):
        if len(cache) <= 200:
            return cache
        in_use = {v["id"] for v in (self._current, self._shown) if v}
        return {k: v for k, v in cache.items() if k in in_use}

    def _clear(self):
        with self._lock:
            self._current = self._shown = None

    # -- the connection ----------------------------------------------------------------------
    def _lounge_token(self, screen_id):
        held = self._token
        if held and held[0] == screen_id and self._clock() - held[2] < self.token_max_age:
            return held[1]
        r = requests.post(f"{API}/pairing/get_lounge_token_batch", data={"screen_ids": screen_id},
                          timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        token = r.json()["screens"][0]["loungeToken"]
        self._token = (screen_id, token, self._clock())
        return token

    def _online(self, token):
        r = requests.post(f"{API}/pairing/get_screen_availability", data={"lounge_token": token},
                          timeout=HTTP_TIMEOUT)
        if r.status_code == 401:
            self._token = None
        r.raise_for_status()
        screens = r.json().get("screens") or [{}]
        return screens[0].get("status") == "online"

    def _process(self, batch):
        for number, message in batch:
            name, args = message[0], message[1:]
            if name == "c":
                self._session["sid"] = args[0]
            elif name == "S":
                self._session["gsessionid"] = args[0]
            else:
                self.handle(name, args)
            self._session["aid"] = number

    def _connect(self, token):
        self._session = {"sid": None, "gsessionid": None, "aid": 0, "offset": 1}
        r = requests.post(
            f"{API}/bc/bind",
            params={"RID": 1, "VER": 8, "CVER": 1, "auth_failure_option": "send_error"},
            data={"app": "web", "mdx-version": "3", "name": "Poster Wall", "id": self._device_id,
                  "device": "REMOTE_CONTROL", "capabilities": "que,dsdtr,atp,vsp",
                  "magnaKey": "cloudPairedDevice", "ui": "false", "theme": "cl",
                  "deviceContext": "user_agent=dunno&window_width_points=&window_height_points="
                                   "&os_name=android&ms=",
                  "loungeIdToken": token},
            timeout=HTTP_TIMEOUT)
        if r.status_code == 401:
            self._token = None
        r.raise_for_status()
        for batch in message_batches(r.iter_lines()):
            self._process(batch)
        if not self._session["sid"] or not self._session["gsessionid"]:
            raise SessionEnded("no session in the connect reply")

    def _bind_params(self, s, token, **extra):
        return {"name": "Poster Wall", "loungeIdToken": token, "SID": s["sid"], "AID": s["aid"],
                "gsessionid": s["gsessionid"], "device": "REMOTE_CONTROL", "app": "youtube-desktop",
                "VER": 8, "v": 2, **extra}

    def _listen(self, screen_id, token):
        """Long-poll until the session ends, YouTube is turned off or the pairing changes."""
        failures = 0
        while self._settings() == screen_id:
            started = self._clock()
            try:
                with requests.get(f"{API}/bc/bind", stream=True, timeout=STREAM_TIMEOUT,
                                  headers={"Accept-Encoding": "identity"},
                                  params=self._bind_params(self._session, token, RID="rpc", CI=0, TYPE="xmlhttp")) as r:
                    if r.status_code >= 500:
                        raise requests.HTTPError(f"HTTP {r.status_code}")
                    if r.status_code != 200:
                        if r.status_code == 401:
                            self._token = None
                        raise SessionEnded(f"HTTP {r.status_code}")
                    # One byte at a time: a bigger read would sit on a short message
                    for batch in message_batches(r.iter_lines(chunk_size=1)):
                        failures = 0
                        self._process(batch)
                        if self._settings() != screen_id:
                            return
            except requests.RequestException as e:
                # A dropped poll resumes the same session (AID says where), so the TV isn't
                # told about a new remote each time.
                self.last_error = f"poll: {e}"
                failures += 1
                if failures > 5:
                    raise
                self._sleep(failures ** 2)
            if self._clock() - started < 1:
                self._sleep(1)

    def probe(self):
        """Ask a quiet app what it's playing. The answer keeps the snapshot alive, and with
        nothing playing it keeps the long poll from looking dead."""
        with self._lock:
            doubt = self._current["doubt_since"] if self._current else None
            due = self._clock() - max(self._heard, self._probed) >= self.probe_every
            if doubt is not None:              # settle it sooner, and even if the app isn't quiet
                due = self._clock() - max(doubt, self._probed) >= self.idle_grace
        token, s = self._token, self._session
        if not due or not token or not s or not s["gsessionid"]:
            return False
        if self._settings() != self._screen or token[0] != self._screen:
            return False                  # turned off or re-paired; the poll is about to notice
        self._probed = self._clock()
        offset = s["offset"]
        s["offset"] = offset + 1
        try:
            r = requests.post(f"{API}/bc/bind", params=self._bind_params(s, token[1], RID=offset + 1),
                              data={"count": 1, "ofs": offset, "req0__sc": "getNowPlaying"},
                              timeout=HTTP_TIMEOUT)
            if r.status_code == 401 and self._token is token:   # not a newer session's
                self._token = None
            r.raise_for_status()
        except requests.RequestException as e:
            self.last_error = f"probe: {e}"
            return False
        return True

    def step(self):
        """One round: follow the screen while it's online. Returns the seconds to wait after it.

        Each connection may show a notice on the TV, so sessions that keep getting lost are
        retried ever more slowly.
        """
        started = self._clock()
        try:
            screen_id = self._settings()
            if screen_id != self._screen:
                self._clear()
                self._screen, self._short_sessions = screen_id, 0
            if not screen_id:
                return self.offline_poll
            token = self._lounge_token(screen_id)
            if not self._online(token):
                self._clear()
                self._short_sessions = 0
                return self.offline_poll
            self._connect(token)
            self._listen(screen_id, token)
            return 0                      # turned off or re-paired: act on it now
        except SessionEnded as e:
            self.last_error = str(e)
            self._clear()
        except Exception as e:            # keep the last state; snapshot() ages it out
            self.last_error = f"{type(e).__name__}: {e}"
        finally:
            self._session = None
        self._short_sessions = self._short_sessions + 1 if self._clock() - started < 60 else 0
        return min(self.max_retry, self.retry * 2 ** min(self._short_sessions, 10))

    # -- threads -----------------------------------------------------------------------------
    def start(self):
        threading.Thread(target=self._run, name="youtube-monitor", daemon=True).start()
        threading.Thread(target=self._probe_loop, name="youtube-probe", daemon=True).start()

    def _run(self):
        while True:
            self._sleep(self.step())

    def _probe_loop(self):
        while True:
            self._sleep(self.probe_every / 4)
            try:
                self.probe()
            except Exception as e:
                self.last_error = f"probe: {e}"
