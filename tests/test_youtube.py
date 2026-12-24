"""YouTube now-playing: the paired-screen listener (youtube_lounge.py) and its endpoints.

The messages are the ones an Xbox Series X sent on 2026-12-24.
"""
import json

import pytest

import youtube_lounge
from conftest import FakeResponse

A, B = "-nmXvUSngp4", "vEVdcB34l7U"
SCREEN = "screen-1"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def monitor(clock, monkeypatch):
    m = youtube_lounge.YouTubeMonitor(lambda: SCREEN, "device-1", clock=clock, wall=clock, sleep=lambda s: None)
    m._screen = SCREEN
    m._titles = {A: ("Video A", "Channel A"), B: ("Video B", "Channel B")}
    monkeypatch.setattr(m, "_look_up_title", lambda video_id: None)
    return m


def now_playing(video_id, state, at, duration=1631):
    return "nowPlaying", [{"videoId": video_id, "state": str(state), "currentTime": str(at), "duration": str(duration)}]


def state(code, at, duration=1631):
    return "onStateChange", [{"state": str(code), "currentTime": str(at), "duration": str(duration)}]


def shown(monitor, clock, *message):
    """The snapshot once a message's video has settled."""
    monitor.handle(*message)
    clock.now += monitor.settle
    return monitor.snapshot(SCREEN)


# --------------------------------------------------------------------------
# From messages to the now-playing body
# --------------------------------------------------------------------------
def test_a_playing_video_takes_the_music_layout(monitor, clock):
    body = shown(monitor, clock, *now_playing(A, 1, 588.344, 1631.421))
    assert body["playing"] is True and body["source"] == "youtube"
    assert body["mediaType"] == "musicvideo"
    assert (body["displayTitle"], body["artist"]) == ("Video A", "Channel A")
    assert body["poster"] == f"/api/youtube/thumb/{A}"
    assert body["ratingKey"] == f"youtube:{A}"
    assert (body["state"], body["viewOffset"], body["duration"]) == ("playing", 588344, 1631421)
    assert body["offsetAt"] == 1000_000          # when the position was reported, not when asked
    assert body["progress"] == 36.1


def test_nothing_is_shown_until_a_video_has_settled(monitor, clock):
    monitor.handle(*now_playing(A, 1, 0))
    assert monitor.snapshot(SCREEN) is None
    clock.now += monitor.settle
    assert monitor.snapshot(SCREEN)["title"] == "Video A"


def test_a_quick_flip_through_another_video_never_reaches_the_wall(monitor, clock):
    shown(monitor, clock, *now_playing(A, 1, 10))
    monitor.handle(*now_playing(B, 1, 0))
    clock.now += monitor.settle / 2
    held = monitor.snapshot(SCREEN)
    assert (held["title"], held["state"], held["viewOffset"]) == ("Video A", "buffering", 11500)
    monitor.handle(*now_playing(A, 1, 12))
    clock.now += monitor.settle
    assert monitor.snapshot(SCREEN)["title"] == "Video A"


def test_the_next_video_replaces_the_old_one_once_settled(monitor, clock):
    shown(monitor, clock, *now_playing(A, 1, 10))
    assert shown(monitor, clock, *now_playing(B, 1, 0))["title"] == "Video B"


def test_a_video_waits_for_its_title(monitor, clock):
    monitor._titles.clear()
    assert shown(monitor, clock, *now_playing(A, 1, 0)) is None
    monitor._titles[A] = ("Late", "Channel")
    assert monitor.snapshot(SCREEN)["title"] == "Late"


def test_a_failed_title_lookup_still_shows_the_video(monitor, clock):
    monitor._titles.clear()
    monitor.handle(*now_playing(A, 1, 0))
    monitor._titles[A] = ("", "")               # what a failed lookup records
    clock.now += monitor.settle
    body = monitor.snapshot(SCREEN)
    assert (body["title"], body["artist"]) == ("YouTube", "")


@pytest.mark.parametrize("code,expected", [(1, "playing"), (2, "paused"), (3, "buffering")])
def test_player_states(monitor, clock, code, expected):
    shown(monitor, clock, *now_playing(A, 1, 10))
    monitor.handle(*state(code, 20))
    body = monitor.snapshot(SCREEN)
    assert (body["state"], body["viewOffset"]) == (expected, 20000)


@pytest.mark.parametrize("ad", [now_playing(A, 1081, 4.5, 30), ("adPlaying", [{"contentVideoId": A, "currentTime": "4.5", "duration": "30"}])])
def test_an_ad_holds_the_video_where_it_was(monitor, clock, ad):
    """The ad's own times must not move the bar."""
    shown(monitor, clock, *now_playing(A, 1, 600))
    clock.now += 8.5                             # 10 s played since the report
    monitor.handle(*ad)
    clock.now += 20
    body = monitor.snapshot(SCREEN)
    assert body["title"] == "Video A"
    assert (body["state"], body["viewOffset"], body["duration"]) == ("buffering", 610000, 1631000)
    monitor.handle(*state(1, 610))
    assert monitor.snapshot(SCREEN)["state"] == "playing"


def test_an_ad_break_never_lends_the_video_its_times(monitor, clock):
    """The Xbox's messages around two ads in a row: "stopped" (-1) carries the ad's length too."""
    shown(monitor, clock, *now_playing(A, 1, 600))
    for message in [state(-1, 0, 6.041), ("adPlaying", [{"currentTime": "0", "duration": "6.041", "adState": "-1"}]),
                    state(1081, 0, 6.041), now_playing(A, 1081, 0.746, 6.041), state(1081, 0, 15),
                    state(-1, 0, 15.001), state(1081, 0, 15.001)]:
        monitor.handle(*message)
        body = monitor.snapshot(SCREEN)
        assert (body["state"], body["viewOffset"], body["duration"]) == ("buffering", 601500, 1631000)


@pytest.mark.parametrize("first,expected", [(state(1, 0, 6), "buffering"), (state(3, 0, 6), "buffering"),
                                            (now_playing(A, 1, 0, 6), "buffering"), (state(2, 1, 6), "paused")])
def test_an_ad_that_starts_as_plain_playback_keeps_the_videos_times(monitor, clock, first, expected):
    """Dan, 2026-12-24: "when it goes to commercial the bar goes way left and says length 0:06"."""
    shown(monitor, clock, *now_playing(A, 1, 600))
    monitor.handle(*first)
    body = monitor.snapshot(SCREEN)
    assert (body["state"], body["viewOffset"], body["duration"]) == (expected, 601500, 1631000)
    monitor.handle(*state(1081, 0, 6.041))
    clock.now += 6
    monitor.handle(*state(1, 0, 15))             # the next ad
    body = monitor.snapshot(SCREEN)
    assert (body["state"], body["viewOffset"], body["duration"]) == ("buffering", 601500, 1631000)
    monitor.handle(*state(1, 601))
    body = monitor.snapshot(SCREEN)
    assert (body["state"], body["viewOffset"], body["duration"]) == ("playing", 601000, 1631000)


def test_an_ad_before_the_video_is_not_taken_for_it(monitor, clock):
    monitor.handle(*now_playing(A, 3, 0, 0))
    monitor.handle(*state(1, 0, 6))
    monitor.handle("adPlaying", [{"currentTime": "0", "duration": "6.041", "adState": "-1"}])
    clock.now += monitor.settle
    body = monitor.snapshot(SCREEN)
    assert (body["state"], body["viewOffset"], body["duration"]) == ("buffering", 0, 0)


def ad_playing(duration):
    return "adPlaying", [{"currentTime": "0", "duration": str(duration), "adState": "-1"}]


@pytest.mark.parametrize("video,messages", [
    # Astra: the values the wall showed (length 6000, at 193), before the video and inside it
    (0, [state(1, 0, 6), ad_playing(6.041), state(3, 0.193, 6), state(1081, 1, 6.041)]),
    (1631, [ad_playing(6.041), state(3, 0.193, 6), state(1081, 1, 6.041)]),
    # an ad longer than the video, reported before and after it's known to be one
    (30, [state(3, 0.193, 60), ad_playing(60.1), state(1, 0.5, 60)]),
    # the next ad doesn't inherit the last one's time
    (1631, [state(1, 0, 6), ad_playing(6.041), 6, state(1, 0, 15), state(1081, 0, 15)]),
    # Astra pass 2: only a nowPlaying names the ad; an ad's plain reports go on for a while; a
    # report between two ads that never announce themselves; a "playing" with no length
    (0, [now_playing(A, 1081, 0, 6.041), state(3, 0.193, 6), now_playing(A, 1081, 1, 6.041)]),
    (1631, [ad_playing(15), state(3, 0, 15), 6, state(1, 6, 15), 6, state(1081, 12, 15)]),
    (1631, [state(3, 0, 6), 3, state(-1, 0, 6), 3, state(3, 0, 15)]),
    (1631, [ad_playing(15), state(1, 0, 0), 5]),
    # an ad as long as the video
    (60, [ad_playing(60.1), state(1081, 1, 60.1)]),
    # a report with no length yet
    (1631, [ad_playing(6.041), state(3, 0, 0)]),
])
def test_an_ads_times_never_reach_the_bar(monitor, clock, video, messages):
    monitor.handle(*now_playing(A, 3, 20 if video else 0, video))
    clock.now += 10
    for message in messages:
        if isinstance(message, int):
            clock.now += message
        else:
            monitor.handle(*message)
            if video > 60:                       # known and longer than any ad: right all along
                assert monitor.snapshot(SCREEN)["duration"] == video * 1000
    body = monitor.snapshot(SCREEN)
    assert (body["viewOffset"], body["duration"]) == (20000 if video else 0, video * 1000)
    assert body["state"] == "buffering"


def test_a_doubtful_length_is_asked_about_soon(monitor, clock, monkeypatch):
    """A 12 s video would be over before the usual 20 s of silence."""
    Lounge(monitor).install(monkeypatch)
    shown(monitor, clock, *now_playing(A, 1, 1, 75))
    monitor._token = (SCREEN, "tok", clock())
    monitor._connect("tok")
    monitor.handle(*state(1, 0, 12))
    assert monitor.probe() is False
    clock.now += monitor.idle_grace - 0.1
    monitor.handle(*state(1, 4.9, 12))           # not quiet, but still in doubt
    clock.now += 0.1
    assert monitor.probe() is True
    monitor.handle(*now_playing(A, 1, 5, 12))
    body = monitor.snapshot(SCREEN)
    assert (body["state"], body["viewOffset"], body["duration"]) == ("playing", 5000, 12000)


def test_a_shorter_length_that_lasts_is_the_videos(monitor, clock):
    """The wrong length was the first one, so the next reports must be able to correct it."""
    shown(monitor, clock, *now_playing(A, 1, 1, 75))
    monitor.handle(*state(1, 0, 60))
    assert monitor.snapshot(SCREEN)["duration"] == 75000
    clock.now += 20
    monitor.handle(*now_playing(A, 1, 20, 60))
    body = monitor.snapshot(SCREEN)
    assert (body["state"], body["viewOffset"], body["duration"]) == ("playing", 20000, 60000)


def test_the_brief_stop_after_a_skipped_ad_keeps_the_wall(monitor, clock):
    shown(monitor, clock, *now_playing(A, 1, 600))
    monitor.handle(*state(-1, 608))
    clock.now += 2.5                             # measured gap
    assert monitor.snapshot(SCREEN)["title"] == "Video A"
    monitor.handle(*state(1, 588))
    clock.now += monitor.idle_grace
    assert monitor.snapshot(SCREEN)["state"] == "playing"


@pytest.mark.parametrize("code", [-1, 0, 5])
def test_a_video_that_stays_stopped_leaves_the_wall(monitor, clock, code):
    shown(monitor, clock, *now_playing(A, 1, 600))
    monitor.handle(*state(code, 0))
    clock.now += monitor.idle_grace / 2
    monitor.handle(*state(code, 0))              # a repeat doesn't restart the wait
    clock.now += monitor.idle_grace / 2
    assert monitor.snapshot(SCREEN) is None


def test_leaving_the_video_clears_the_wall_at_once(monitor, clock):
    shown(monitor, clock, *now_playing(A, 1, 600))
    monitor.handle("nowPlaying", [{}])
    monitor.handle(*state(5, 0, 0))              # the Xbox sends this right after
    assert monitor.snapshot(SCREEN) is None


def test_an_app_that_stops_answering_leaves_the_wall(monitor, clock):
    shown(monitor, clock, *now_playing(A, 1, 600))
    monitor.handle("noop", [])
    clock.now += monitor.stale_after
    monitor.handle("noop", [])                   # YouTube's keepalive, not the app
    assert monitor.snapshot(SCREEN) is None


def test_a_paused_video_outlasts_the_apps_silence(monitor, clock):
    """Measured on the Xbox (2026-12-24): paused, it answered nothing for 2 min 15 s, then everything."""
    shown(monitor, clock, *now_playing(A, 1, 600))
    monitor.handle(*state(2, 610))
    clock.now += 135
    body = monitor.snapshot(SCREEN)
    assert (body["state"], body["viewOffset"]) == ("paused", 610000)
    monitor.handle(*state(1, 610))               # resumed without a nowPlaying first
    assert monitor.snapshot(SCREEN)["state"] == "playing"
    monitor.handle(*state(2, 620))
    clock.now += monitor.paused_stale_after + 1  # the Xbox was turned off
    assert monitor.snapshot(SCREEN) is None


def test_an_aged_out_video_needs_a_fresh_report_to_come_back(monitor, clock):
    shown(monitor, clock, *now_playing(A, 1, 600))
    clock.now += monitor.stale_after + 1
    monitor.handle(*state(1, 650))
    clock.now += monitor.settle
    assert monitor.snapshot(SCREEN) is None
    assert shown(monitor, clock, *now_playing(A, 1, 700))["viewOffset"] == 700000


def test_messages_that_say_nothing_about_playback_do_not_keep_a_video_up(monitor, clock):
    """Astra pass 2: one every 19 s kept the old video on the wall for good."""
    shown(monitor, clock, *now_playing(A, 1, 600))
    for _ in range(4):
        clock.now += 19
        monitor.handle("onAdStateChange", [{"adState": "1"}])
    assert monitor.snapshot(SCREEN) is None


@pytest.mark.parametrize("code", ["77", None])
def test_an_unknown_state_leaves_the_wall(monitor, clock, code):
    shown(monitor, clock, *now_playing(A, 1, 600))
    monitor.handle("onStateChange", [{"state": code, "currentTime": "601"}])
    clock.now += monitor.idle_grace
    assert monitor.snapshot(SCREEN) is None


def test_a_wall_clock_correction_changes_only_the_timestamp(clock):
    wall = Clock()
    m = youtube_lounge.YouTubeMonitor(lambda: SCREEN, "d", clock=clock, wall=wall)
    m._screen, m._titles = SCREEN, {A: ("Video A", "")}
    m.handle(*now_playing(A, 1, 600))
    wall.now -= 5000
    clock.now += 10
    m.handle("adPlaying", [{}])
    assert m.snapshot(SCREEN)["viewOffset"] == 610000
    clock.now += m.stale_after + 1
    assert m.snapshot(SCREEN) is None


# --------------------------------------------------------------------------
# Titles
# --------------------------------------------------------------------------
def test_title_lookup(clock, plex):
    plex.route("oembed", FakeResponse({"title": "T", "author_name": "C"}))
    m = youtube_lounge.YouTubeMonitor(lambda: SCREEN, "d", clock=clock)
    m._look_up_title(A)
    assert m._titles[A] == ("T", "C")
    assert plex.calls[0].params["url"].endswith(A)


def test_a_failed_title_lookup_is_tried_again_next_time(clock, monkeypatch, plex):
    started = []
    monkeypatch.setattr(youtube_lounge.threading, "Thread",
                        lambda target, args, daemon: started.append(args) or type("T", (), {"start": lambda s: None})())
    m = youtube_lounge.YouTubeMonitor(lambda: SCREEN, "d", clock=clock)
    m._look_up_title(A)                          # the fake answers 404
    assert m._titles[A] == ("", "")
    m.handle(*now_playing(A, 1, 0))
    m.handle(*now_playing(A, 1, 5))              # same video: no second lookup
    assert started == [(A,)]


def test_trimming_the_title_cache_keeps_the_current_video(clock, plex):
    m = youtube_lounge.YouTubeMonitor(lambda: SCREEN, "d", clock=clock)
    m._titles = {str(i): ("t", "c") for i in range(201)} | {A: ("Video A", "")}
    m.handle(*now_playing(A, 1, 0))
    m._look_up_title(B)
    assert set(m._titles) == {A, B}


# --------------------------------------------------------------------------
# Views, age and chapters (YouTube Data API)
# --------------------------------------------------------------------------
def video_answer(description="", **statistics):
    return FakeResponse({"items": [{"snippet": {"publishedAt": "2026-11-20T15:00:00Z", "description": description},
                                    "statistics": statistics}]})


def test_views_age_and_chapters_are_added_when_they_arrive(monitor, clock, plex):
    plex.route("youtube/v3/videos", video_answer("0:00 Intro\n1:30 Middle\n10:05 End", viewCount="48312"))
    body = shown(monitor, clock, *now_playing(A, 1, 0))
    assert (body["views"], body["publishedAt"], body["chapters"]) == (None, None, [])   # not waited for
    monitor._api_key = lambda: "the-key"
    monitor._look_up_details(A)
    body = monitor.snapshot(SCREEN)
    assert (body["views"], body["publishedAt"]) == (48312, "2026-11-20T15:00:00Z")
    assert body["chapters"] == [{"at": 0, "title": "Intro"}, {"at": 90000, "title": "Middle"},
                                {"at": 605000, "title": "End"}]
    call = plex.calls[-1]
    assert call.headers["X-Goog-Api-Key"] == "the-key" and "the-key" not in f"{call.url} {call.params}"


def test_hidden_views_are_left_out(monitor, plex):
    plex.route("youtube/v3/videos", video_answer())
    monitor._look_up_details(A)
    assert monitor._details[A] == {"views": None, "publishedAt": "2026-11-20T15:00:00Z", "chapters": []}


@pytest.mark.parametrize("answer", [FakeResponse({"error": {}}, status_code=403), FakeResponse({"items": []})])
def test_a_failed_details_lookup_changes_nothing_and_is_tried_again(monitor, clock, plex, answer):
    plex.route("youtube/v3/videos", answer)
    monitor._look_up_details(A)
    body = shown(monitor, clock, *now_playing(A, 1, 0))
    assert (body["title"], body["views"], body["chapters"]) == ("Video A", None, [])
    assert A not in monitor._details


@pytest.mark.parametrize("key, answer, asked", [
    ("k", video_answer("", viewCount="5"), 1),       # kept for next time
    ("k", FakeResponse(status_code=403), 2),         # a failure isn't
    (None, video_answer(), 0),
])
def test_details_are_looked_up_in_the_background_and_only_with_a_key(monitor, monkeypatch, plex, key, answer, asked):
    started = []
    monkeypatch.setattr(youtube_lounge.threading, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda s: started.append(lambda: target(*args))})())
    plex.route("youtube/v3/videos", answer)
    monitor._api_key = lambda: key
    monitor._details[B] = youtube_lounge.NO_DETAILS
    for _ in range(2):
        before = len(plex.calls)
        monitor.handle(*now_playing(A, 1, 0))
        monitor.handle(*now_playing(A, 1, 5))        # same video: no second lookup
        assert len(started) <= 1 and len(plex.calls) == before      # and not on this thread
        while started:
            started.pop()()
        monitor.handle(*now_playing(B, 1, 0))
    assert len(plex.calls_matching("youtube/v3/videos")) == asked


@pytest.mark.parametrize("description, expected", [
    ("Links\n0:00 Intro\n1:02 - Two\n1:01:05 Three\nBye", [(0, "Intro"), (62, "Two"), (3665, "Three")]),
    ("(00:00) A\n\u2022 [2:00] (B) side\n4:00 | C", [(0, "A"), (120, "(B) side"), (240, "C")]),
    ("0:00 - 1:30 A\n1:30 \u2013 2:00 B\n2:00 - 3:00 C", [(0, "A"), (90, "B"), (120, "C")]),
    ("0:00 A\n1:00 B\n2:00 C\nNotes\n0:40 a correction", [(0, "A"), (60, "B"), (120, "C")]),
    ("0:00: A\n1:00: B\n1:00:00: C", [(0, "A"), (60, "B"), (3600, "C")]),
    ("0:00 A\n45:00 B\n75:00 C\n120:30 D", [(0, "A"), (2700, "B"), (4500, "C"), (7230, "D")]),
    ("0:00 A\n0:75 no such time\n1:00 B\n2:00 C", [(0, "A"), (60, "B"), (120, "C")]),
    ("0:00 A\n1:00 B", []),                          # YouTube wants three
    ("0:10 A\n1:00 B\n2:00 C", []),                 # and the first at 0:00
    ("0:00\nA\n1:00\nB\n2:00\nC", []),           # no names on the lines
    ("", []),
])
def test_chapters_come_from_the_description(description, expected):
    assert youtube_lounge.chapters(description) == [{"at": s * 1000, "title": t} for s, t in expected]


def watch_page(*markers, status_code=200):
    """The part of a watch page that holds the player bar's chapters (as served 2026-12-24)."""
    bar = {"multiMarkersPlayerBarRenderer": {"visibleOnLoad": {"key": "x"}, "markersMap": list(markers)}}
    r = FakeResponse(status_code=status_code)
    r.text = f'<script>var ytInitialData = {json.dumps({"playerBar": bar})};</script><p>"after"'
    return r


def marker(key, *chapters):
    return {"key": key, "value": {"chapters": [
        {"chapterRenderer": {"title": title, "timeRangeStartMillis": at}} for at, title in chapters]}}


def test_chapters_youtube_made_itself_come_from_the_watch_page(monitor, plex):
    """Dan, 2026-12-24: Hot Ones had chapters on the TV and none on the wall. The API leaves them out."""
    plex.route("youtube/v3/videos", video_answer("no times here", viewCount="5"))
    page = watch_page(
        {"key": "HEATSEEKER", "value": {"heatmap": {}}},
        marker("AUTO_CHAPTERS", (0, {"simpleText": "Introduction"}), (96990, {"runs": [{"text": "First "}, {"text": "wings"}]})))
    already = []        # the views don't wait for the page
    plex.route("youtube.com/watch", lambda call: already.append(monitor._details[A]["views"]) or page)
    monitor._api_key = lambda: "the-key"
    monitor._look_up_details(A)
    monitor._look_up_details(A)      # a second one, started while the first was still out
    assert already == [5]
    assert monitor._details[A]["chapters"] == [{"at": 0, "title": "Introduction"}, {"at": 96990, "title": "First wings"}]
    call = plex.calls_matching("youtube.com/watch")[0]
    assert call.params == {"v": A} and "the-key" not in f"{call.url} {call.headers}"


def test_the_watch_page_is_not_fetched_when_the_description_has_chapters(monitor, plex):
    plex.route("youtube/v3/videos", video_answer("0:00 A\n1:00 B\n2:00 C"))
    monitor._look_up_details(A)
    assert len(monitor._details[A]["chapters"]) == 3 and not plex.calls_matching("youtube.com/watch")


@pytest.mark.parametrize("page", [ConnectionError("down"), watch_page(),
                                  watch_page(marker("AUTO_CHAPTERS", (0, {"simpleText": "A"})), status_code=429),
                                  watch_page({"key": "AUTO_CHAPTERS", "value": {"chapters": [{"other": 1}]}})])
def test_a_watch_page_without_usable_chapters_keeps_the_views(monitor, plex, page):
    plex.route("youtube/v3/videos", video_answer(viewCount="5"))
    plex.route("youtube.com/watch", page)
    monitor._look_up_details(A)
    assert (monitor._details[A]["views"], monitor._details[A]["chapters"]) == (5, [])
    assert len(plex.calls_matching("youtube.com/watch")) == 1


# --------------------------------------------------------------------------
# The connection
# --------------------------------------------------------------------------
def test_message_batches():
    text = '27\n[[0,["c","sid","",8]]\n]\n\n9\n[[1,["noop"]\n]]\n'
    assert list(youtube_lounge.message_batches(text.encode().splitlines())) == [
        [[0, ["c", "sid", "", 8]]], [[1, ["noop"]]]]


class FakeStatus:
    def __init__(self, status_code):
        self.status_code = status_code

    def raise_for_status(self):
        raise youtube_lounge.requests.HTTPError(str(self.status_code))


class Lounge:
    """YouTube's side: answers like the real service and records every request."""

    def __init__(self, monitor, online=True, polls=()):
        self.monitor, self.online, self.polls, self.sent = monitor, online, list(polls), []

    @staticmethod
    def stream(*batches, status=200):
        r = FakeResponse(status_code=status)
        text = "".join(f"{len(json.dumps(b))}\n{json.dumps(b)}\n" for b in batches)
        r.iter_lines = lambda chunk_size=1: iter(text.encode().splitlines())
        r.raise_for_status = lambda: None if r.ok else (_ for _ in ()).throw(RuntimeError(status))
        r.__class__ = type("Stream", (FakeResponse,), {"__enter__": lambda s: s, "__exit__": lambda s, *a: None})
        return r

    def post(self, url, data=None, params=None, timeout=None):
        self.sent.append(("POST", url, params, data))
        r = self.stream([[0, ["c", "SID1", "", 8]], [1, ["S", "GS1"]],
                         [2, list(now_playing(A, 1, 10)[:1]) + now_playing(A, 1, 10)[1]]])
        if "get_lounge_token_batch" in url:
            r._json = {"screens": [{"loungeToken": "tok"}]}
        elif "get_screen_availability" in url:
            r._json = {"screens": [{"status": "online" if self.online else "offline"}]}
        return r

    def get(self, url, params=None, headers=None, stream=False, timeout=None):
        self.sent.append(("GET", url, params, None))
        reply = self.polls.pop(0) if self.polls else self.stream(status=400)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def polls_sent(self):
        return [s[2] for s in self.sent if s[0] == "GET"]

    def install(self, monkeypatch):
        monkeypatch.setattr(youtube_lounge.requests, "post", self.post)
        monkeypatch.setattr(youtube_lounge.requests, "get", self.get)
        return self


def test_an_offline_app_is_not_connected_to(monitor, monkeypatch):
    lounge = Lounge(monitor, online=False).install(monkeypatch)
    assert monitor.step() == monitor.offline_poll
    assert not [s for s in lounge.sent if "/bc/bind" in s[1]]


def test_nothing_is_contacted_while_youtube_is_off(monitor, monkeypatch):
    lounge = Lounge(monitor).install(monkeypatch)
    monitor._settings = lambda: None
    monitor.handle(*now_playing(A, 1, 10))
    monitor.step()
    assert lounge.sent == [] and monitor._current is None


def test_the_poll_carries_the_session_and_resumes_after_a_drop(monitor, monkeypatch):
    seen = []
    real = monitor.handle
    monkeypatch.setattr(monitor, "handle", lambda name, args: (seen.append(name), real(name, args)))
    lounge = Lounge(monitor, polls=[
        Lounge.stream([[3, ["noop"]]]),
        youtube_lounge.requests.ConnectionError("dropped"),
        Lounge.stream([[4, ["loungeScreenDisconnected", {}]]]),
    ]).install(monkeypatch)
    monitor.step()
    assert [(p["SID"], p["gsessionid"], p["AID"]) for p in lounge.polls_sent()] == [
        ("SID1", "GS1", 2), ("SID1", "GS1", 3), ("SID1", "GS1", 3)]
    assert seen == ["nowPlaying", "noop", "loungeScreenDisconnected"]
    assert monitor._current is None              # the screen left


def test_an_expired_token_is_fetched_again(monitor, monkeypatch):
    lounge = Lounge(monitor, polls=[Lounge.stream(status=401)]).install(monkeypatch)
    monitor.step()
    monitor.step()
    assert len([s for s in lounge.sent if "get_lounge_token_batch" in s[1]]) == 2


def test_turning_youtube_off_ends_the_poll(monitor, monkeypatch):
    answers = iter([SCREEN, SCREEN, None, None])
    monitor._settings = lambda: next(answers)
    lounge = Lounge(monitor, polls=[Lounge.stream([[3, ["noop"]]], [[4, ["noop"]]])]).install(monkeypatch)
    assert monitor.step() == 0                   # and the next step clears up at once
    assert len(lounge.polls_sent()) == 1
    monitor.step()
    assert monitor._current is None


def test_a_server_error_resumes_the_session(monitor, monkeypatch):
    """A new connection may show a notice on the TV, so a 503 must not cause one (Astra pass 1)."""
    lounge = Lounge(monitor, polls=[Lounge.stream(status=503)] * 3).install(monkeypatch)
    monitor.step()
    assert len([s for s in lounge.sent if s[0] == "POST" and "/bc/bind" in s[1]]) == 1
    assert len(lounge.polls_sent()) == 4         # the fake then answers 400: session over


def test_lost_sessions_are_retried_ever_more_slowly(monitor, monkeypatch):
    Lounge(monitor).install(monkeypatch)
    waits = [monitor.step() for _ in range(9)]
    assert waits[:3] == [10, 20, 40] and waits[-1] == monitor.max_retry


def test_a_settings_error_does_not_end_the_listener(monitor):
    def broken():
        raise OSError("disk")
    monitor._settings = broken
    assert monitor.step() > 0


def test_a_refused_probe_drops_the_token(monitor, clock, monkeypatch):
    lounge = Lounge(monitor).install(monkeypatch)
    monitor._token = (SCREEN, "tok", clock())
    monitor._connect("tok")
    clock.now += monitor.probe_every
    monkeypatch.setattr(youtube_lounge.requests, "post", lambda *a, **k: FakeStatus(401))
    assert monitor.probe() is False and monitor._token is None


def test_a_late_refusal_does_not_drop_a_newer_token(monitor, clock, monkeypatch):
    """Astra pass 2: the listener reconnected while the old session's probe was out."""
    Lounge(monitor).install(monkeypatch)
    monitor._token = (SCREEN, "tok", clock())
    monitor._connect("tok")
    clock.now += monitor.probe_every
    newer = (SCREEN, "tok2", clock())

    def refuse(*a, **k):
        monitor._token = newer
        return FakeStatus(401)
    monkeypatch.setattr(youtube_lounge.requests, "post", refuse)
    assert monitor.probe() is False and monitor._token is newer


@pytest.mark.parametrize("configured", [None, "screen-2"])
def test_a_screen_no_longer_configured_is_neither_shown_nor_asked(monitor, clock, monkeypatch, configured):
    lounge = Lounge(monitor).install(monkeypatch)
    monitor._token = (SCREEN, "tok", clock())
    monitor._connect("tok")
    clock.now += monitor.probe_every
    assert monitor.snapshot(SCREEN) and monitor.snapshot(configured) is None
    sent = len(lounge.sent)
    monitor._settings = lambda: configured
    assert monitor.probe() is False and len(lounge.sent) == sent


def test_an_idle_app_is_asked_too(monitor, clock, monkeypatch):
    """YouTube's keepalives can be 2 minutes apart, longer than the poll waits."""
    Lounge(monitor).install(monkeypatch)
    monitor._token = (SCREEN, "tok", clock())
    monitor._connect("tok")
    monitor.handle("nowPlaying", [{}])
    clock.now += monitor.probe_every
    assert monitor.probe() is True


def test_a_quiet_app_is_asked_what_it_plays(monitor, clock, monkeypatch):
    """The only command ever sent, and it changes nothing on the TV."""
    lounge = Lounge(monitor).install(monkeypatch)
    monitor._token = (SCREEN, "tok", clock())
    monitor._connect("tok")
    assert monitor.probe() is False
    clock.now += monitor.probe_every
    assert monitor.probe() is True
    assert monitor.probe() is False              # unanswered: not asked again until it's due
    clock.now += monitor.probe_every
    assert monitor.probe() is True
    asked = [(s[2]["RID"], s[3]) for s in lounge.sent if s[3] and "req0__sc" in s[3]]
    assert asked == [(2, {"count": 1, "ofs": 1, "req0__sc": "getNowPlaying"}),
                     (3, {"count": 1, "ofs": 2, "req0__sc": "getNowPlaying"})]


# --------------------------------------------------------------------------
# /api/now-playing
# --------------------------------------------------------------------------
class Playing:
    def snapshot(self, screen_id):
        assert screen_id == SCREEN
        return {"playing": True, "source": "youtube"}


class EmptyMonitor:
    def __init__(self, mode):
        self.mode = mode

    def snapshot(self):
        return None


@pytest.fixture
def youtube_on(write_cfg, plex, proxy_app, monkeypatch):
    monkeypatch.setattr(proxy_app, "YOUTUBE", Playing())

    def _cfg(**extra):
        write_cfg(**{"plexUrl": "http://plex.test:32400", "plexToken": "tok", "plexDevices": ["192.168.1.100"],
                     "youtubeEnabled": True, "youtubeScreenId": SCREEN, **extra})
    _cfg()
    return _cfg


def plex_plays(plex):
    plex.route("/status/sessions", FakeResponse({"MediaContainer": {"Metadata": [
        {"type": "movie", "title": "Heat", "librarySectionID": "1", "Player": {"address": "192.168.1.100"}}]}}))


def test_youtube_shows_when_plex_is_idle(client, plex, youtube_on):
    plex.route("/status/sessions", FakeResponse({"MediaContainer": {}}))
    assert client.get("/api/now-playing").get_json()["source"] == "youtube"


def test_plex_wins(client, plex, youtube_on):
    plex_plays(plex)
    assert client.get("/api/now-playing").get_json()["title"] == "Heat"


def test_youtube_works_without_plex_players_or_with_plex_down(client, plex, youtube_on):
    assert client.get("/api/now-playing").get_json()["source"] == "youtube"     # sessions answer 404
    youtube_on(plexDevices=[])
    assert client.get("/api/now-playing").get_json()["source"] == "youtube"
    youtube_on(plexToken="")
    assert client.get("/api/now-playing").get_json()["source"] == "youtube"


def test_an_unreachable_plex_does_not_hold_youtube_up(client, plex, youtube_on, proxy_app, monkeypatch):
    """With the monitor's cache aged out, asking Plex directly could block for 10 s."""
    monkeypatch.setattr(proxy_app, "MONITOR", EmptyMonitor("poll"))
    assert client.get("/api/now-playing").get_json()["source"] == "youtube"
    monkeypatch.setattr(proxy_app.YOUTUBE, "snapshot", lambda screen_id: None)     # leaving it is quick too
    assert client.get("/api/now-playing").get_json()["playing"] is False
    assert plex.calls == []


def test_plex_still_wins_before_the_monitor_has_tried(client, plex, youtube_on, proxy_app, monkeypatch):
    """Astra pass 2: an idle monitor has no cache either, for up to 30 s after a player is added."""
    plex_plays(plex)
    monkeypatch.setattr(proxy_app, "MONITOR", EmptyMonitor("idle"))
    assert client.get("/api/now-playing").get_json()["title"] == "Heat"


@pytest.mark.parametrize("off", [{"youtubeEnabled": False}, {"youtubeScreenId": ""}])
def test_youtube_off_or_unpaired_stays_off_the_wall(client, plex, youtube_on, off):
    youtube_on(**off)
    assert client.get("/api/now-playing").get_json()["playing"] is False


# --------------------------------------------------------------------------
# Pairing and thumbnails
# --------------------------------------------------------------------------
@pytest.fixture
def get_screen(plex, monkeypatch):
    def _answer(**kw):
        r = FakeResponse(**kw)
        r.raise_for_status = lambda: None if r.ok else (_ for _ in ()).throw(RuntimeError("boom"))
        plex.route("/pairing/get_screen", r)
        return plex
    return _answer


@pytest.mark.parametrize("code", ["292969971307", "292 969 971 307", "292-969-971-307"])
def test_pairing_returns_the_screen_id_and_saves_nothing(client, get_screen, read_cfg, code):
    sent = get_screen(json_data={"screen": {"screenId": "abc", "loungeToken": "t"}})
    assert client.post("/api/youtube/pair", json={"code": code}).get_json() == {"screenId": "abc"}
    assert sent.calls[0].params == {"pairing_code": "292969971307"}
    assert read_cfg() is None


def test_the_screen_id_is_never_given_out_and_survives_a_save(client, write_cfg, read_cfg):
    write_cfg(youtubeScreenId="secret", youtubeEnabled=True)
    r = client.get("/api/config")
    assert "secret" not in r.get_data(as_text=True)
    assert r.get_json()["youtubePaired"] is True
    client.put("/api/config", json={**r.get_json(), "rotateSec": 30})
    assert read_cfg()["youtubeScreenId"] == "secret" and "youtubePaired" not in read_cfg()
    client.put("/api/config", json={"youtubeScreenId": "new"})
    assert read_cfg()["youtubeScreenId"] == "new"


def test_the_api_key_is_never_given_out_and_survives_a_save(client, write_cfg, read_cfg):
    write_cfg(youtubeApiKey="secret")
    r = client.get("/api/config")
    assert "secret" not in r.get_data(as_text=True) and "youtubeApiKey" not in r.get_json()
    client.put("/api/config", json={**r.get_json(), "rotateSec": 30})
    assert read_cfg()["youtubeApiKey"] == "secret"
    client.put("/api/config", json={"youtubeApiKey": ""})
    assert read_cfg()["youtubeApiKey"] == ""


@pytest.mark.parametrize("body", [{}, {"code": "123"}, {"code": "abcdefghijkl"}, ["x"]])
def test_a_malformed_code_is_refused_without_asking_youtube(client, plex, body):
    assert client.post("/api/youtube/pair", json=body).status_code == 400
    assert plex.calls == []


@pytest.mark.parametrize("status,answer", [(404, 400), (500, 502)])
def test_pairing_failures(client, get_screen, status, answer):
    get_screen(status_code=status)
    r = client.post("/api/youtube/pair", json={"code": "292969971307"})
    assert r.status_code == answer and r.get_json()["error"]


def test_pairing_needs_the_admin_key_when_set(client, plex, proxy_app, monkeypatch):
    monkeypatch.setattr(proxy_app, "ADMIN_KEY", "k")
    assert client.post("/api/youtube/pair", json={"code": "292969971307"}).status_code == 403


def test_the_thumbnail_falls_back_to_a_size_that_exists(client, plex):
    big = FakeResponse(status_code=404)
    small = FakeResponse(content_type="image/jpeg")
    small.content = b"jpg"
    plex.route("maxresdefault", big).route("hq720", big).route("mqdefault", small)
    r = client.get(f"/api/youtube/thumb/{A}")
    assert (r.status_code, r.data) == (200, b"jpg")
    assert r.headers["Access-Control-Allow-Origin"] == "*"      # the kiosk samples its colours


@pytest.mark.parametrize("video_id", ["short", "..%2f..%2fetc", A + "x"])
def test_only_video_ids_reach_youtube(client, plex, video_id):
    assert client.get(f"/api/youtube/thumb/{video_id}").status_code in (400, 404)
    assert plex.calls == []
