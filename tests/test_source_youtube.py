"""YouTubeSource: matches, resolve, client chain, cache, claim, ffprobe rejection."""

from __future__ import annotations

import json
import logging
import multiprocessing as mp
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from frameweave.config import load
from frameweave.sources.youtube import (
    MediaUnreadable,
    SourceBusy,
    YouTubeSource,
    YtDlpError,
    claim,
    classify,
    cli_flags,
    preflight_checks,
)
from frameweave.util.retry import Outcome, RequestFailed, RetryExhausted
from tests.fakes.ytdlp import FakeYtDlp

RECORDED = Path(__file__).parent / "recorded" / "youtube" / "resolve-dQw4w9WgXcQ.json"
VIDEO_ID = "dQw4w9WgXcQ"
MISSING_TOML = Path("/nonexistent/frameweave-config.toml")


def _tiny_mp4(tmp_path: Path) -> Path:
    out = tmp_path / "tiny.mp4"
    if out.exists():
        return out
    import subprocess as sp

    sp.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=1:size=64x64:rate=5",
            "-pix_fmt",
            "yuv420p",
            str(out),
        ],
        check=True,
    )
    return out


def _resolved() -> object:
    from frameweave.types import Resolved

    return Resolved(
        video_id=VIDEO_ID,
        title="t",
        channel="c",
        source=f"https://www.youtube.com/watch?v={VIDEO_ID}",
        duration=1.0,
    )


@pytest.mark.parametrize(
    "raw",
    [
        f"https://www.youtube.com/watch?v={VIDEO_ID}",
        f"https://youtu.be/{VIDEO_ID}",
        f"https://m.youtube.com/watch?v={VIDEO_ID}",
        f"https://music.youtube.com/watch?v={VIDEO_ID}",
        f"https://www.youtube.com/embed/{VIDEO_ID}",
        f"https://www.youtube.com/shorts/{VIDEO_ID}",
        VIDEO_ID,
    ],
)
def test_matches_url_shapes_and_bare_id(raw: str) -> None:
    assert YouTubeSource().matches(raw) is True


def test_matches_rejects_non_youtube() -> None:
    assert YouTubeSource().matches("https://example.com/watch?v=abc") is False
    assert YouTubeSource().matches("not-a-video-id") is False


def test_resolve_from_recorded_json_links_chapters_and_t() -> None:
    info = json.loads(RECORDED.read_text())
    fake = FakeYtDlp(mode="resolve_only", resolve_json=info)
    src = YouTubeSource(runner=fake, attempts=0)
    raw = f"https://www.youtube.com/watch?v={VIDEO_ID}&t=43"
    resolved = src.resolve(raw)
    assert resolved.video_id == VIDEO_ID
    assert resolved.title == info["title"]
    assert resolved.channel == info["uploader"]
    assert resolved.source == f"https://www.youtube.com/watch?v={VIDEO_ID}&t=43"
    assert resolved.duration == float(info["duration"])
    assert resolved.description == info["description"]
    assert resolved.published == "2009-10-25"
    assert resolved.has_captions is True
    assert resolved.chapters[0].title == "Intro"
    assert resolved.chapters[0].start == 0.0
    assert resolved.chapters[1].title == "The song"
    assert "https://linktr.ee/rickastleynever" in resolved.links
    assert len(resolved.links) == len(set(resolved.links))
    assert fake.calls and "-J" in fake.calls[0]


def test_resolve_playlist_url_uses_watch_and_no_playlist() -> None:
    """Finding 6: playlist query must not be passed to -J."""
    info = json.loads(RECORDED.read_text())
    fake = FakeYtDlp(mode="resolve_only", resolve_json=info)
    src = YouTubeSource(runner=fake, attempts=0)
    raw = f"https://www.youtube.com/watch?v={VIDEO_ID}&list=PLdeadbeef&index=1"
    resolved = src.resolve(raw)
    assert resolved.source == f"https://www.youtube.com/watch?v={VIDEO_ID}"
    assert fake.calls
    assert "--no-playlist" in fake.calls[0]
    target = fake.calls[0][-1]
    assert "list=" not in target
    assert target.startswith(f"https://www.youtube.com/watch?v={VIDEO_ID}")


def test_fetch_chain_403_then_web_success(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    media = _tiny_mp4(tmp_path)
    fake = FakeYtDlp(mode="chain_403", media_path=media, resolve_json=RECORDED)
    src = YouTubeSource(runner=fake, attempts=0)
    resolved = src.resolve(VIDEO_ID)
    dest = tmp_path / "dest"
    with caplog.at_level(logging.INFO, logger="frameweave.sources.youtube"):
        path = src.fetch_media(resolved, dest)
    assert path.exists()
    assert path.name.startswith("media.")
    meta = json.loads((dest / "media.json").read_text())
    assert meta["client"] == "web"
    assert meta["sha256"]
    assert meta["bytes"] == path.stat().st_size
    assert meta["format_id"] == "fake-web"
    assert "cookies" not in meta
    assert "http_headers" not in meta
    assert "_filename" not in meta
    assert "requested_downloads" not in meta
    clients = [
        next(
            a.split("youtube:player_client=", 1)[1]
            for a in call
            if isinstance(a, str) and a.startswith("youtube:player_client=")
        )
        for call in fake.calls
        if "-J" not in call
    ]
    assert clients == ["default", "default", "android", "mweb", "web"]
    assert any("player_client=web" in r.message for r in caplog.records)
    download_calls = [c for c in fake.calls if "-J" not in c]
    assert download_calls and "--print-json" in download_calls[-1]


@pytest.mark.parametrize(
    "stderr",
    [
        "ERROR: [youtube] x: Requested format is not available. Use --list-formats",
        "ERROR: [youtube] x: No video formats found!; please report this issue",
    ],
)
def test_no_usable_formats_advances_without_retrying(tmp_path: Path, stderr: str) -> None:
    """Issue #67: yt-dlp's real wording must move to the next client."""
    fake = FakeYtDlp(mode="no_formats", media_path=_tiny_mp4(tmp_path), advance_stderr=stderr)
    dest = tmp_path / "dest"
    YouTubeSource(runner=fake, attempts=3).fetch_media(_resolved(), dest)  # type: ignore[arg-type]
    assert len(fake.calls) == 3  # default is in the chain twice
    assert json.loads((dest / "media.json").read_text())["client"] == "android"


def test_part_cleanup(tmp_path: Path) -> None:
    media = _tiny_mp4(tmp_path)
    fake = FakeYtDlp(mode="leave_part", media_path=media)
    src = YouTubeSource(runner=fake, attempts=0)
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "orphan.part").write_bytes(b"old")
    (dest / "orphan.ytdl").write_text("old")
    path = src.fetch_media(_resolved(), dest)  # type: ignore[arg-type]
    assert path.exists()
    assert list(dest.glob("*.part")) == []
    assert list(dest.glob("*.ytdl")) == []


def test_sha256_reuse_zero_runner_calls(tmp_path: Path) -> None:
    media = _tiny_mp4(tmp_path)
    fake = FakeYtDlp(mode="chain_403", media_path=media)
    src = YouTubeSource(runner=fake, attempts=0)
    dest = tmp_path / "dest"
    first = src.fetch_media(_resolved(), dest)  # type: ignore[arg-type]
    calls_after_first = len(fake.calls)
    second = src.fetch_media(_resolved(), dest)  # type: ignore[arg-type]
    assert second == first
    assert len(fake.calls) == calls_after_first


def test_reuse_ignores_media_json_partial(tmp_path: Path) -> None:
    """Finding 8: media.json.partial must not match as media.*."""
    media = _tiny_mp4(tmp_path)
    dest = tmp_path / "dest"
    dest.mkdir()
    final = dest / "media.mp4"
    final.write_bytes(media.read_bytes())
    import hashlib

    sha = hashlib.sha256(final.read_bytes()).hexdigest()
    (dest / "media.json").write_text(json.dumps({"sha256": sha}) + "\n")
    # Leftover partial with different bytes — must not be chosen over media.mp4.
    (dest / "media.json.partial").write_bytes(b"not-media-and-wrong-hash")
    fake = FakeYtDlp(mode="chain_403", media_path=media)
    src = YouTubeSource(runner=fake, attempts=0)
    path = src.fetch_media(_resolved(), dest)  # type: ignore[arg-type]
    assert path == final
    assert fake.calls == []


def _claim_worker(
    source_dir: str,
    ready: mp.synchronize.Event,
    hold: mp.synchronize.Event,
    result: mp.Queue,
) -> None:
    try:
        with claim(Path(source_dir)):
            ready.set()
            hold.wait(timeout=10)
            result.put(("ok", None))
    except SourceBusy as exc:
        result.put(("busy", exc.pid))
    except Exception as exc:  # noqa: BLE001
        result.put(("err", repr(exc)))


def test_claim_second_process_raises_source_busy(tmp_path: Path) -> None:
    """Second process raises SourceBusy (does not wait)."""
    ctx = mp.get_context("spawn")
    source_dir = tmp_path / "source"
    ready = ctx.Event()
    hold = ctx.Event()
    queue: mp.Queue = ctx.Queue()

    holder = ctx.Process(target=_claim_worker, args=(str(source_dir), ready, hold, queue))
    holder.start()
    assert ready.wait(timeout=10)

    with pytest.raises(SourceBusy) as exc:
        with claim(source_dir):
            pass
    assert exc.value.pid == holder.pid

    hold.set()
    holder.join(timeout=10)
    assert holder.exitcode == 0
    assert queue.get(timeout=2)[0] == "ok"


def test_claim_stale_pid_is_taken(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    claim_dir = source_dir / ".claim"
    claim_dir.mkdir(parents=True)
    claim_dir.joinpath("pid").write_text("999999999\n")
    with claim(source_dir):
        assert (source_dir / ".claim" / "pid").exists()
    assert not (source_dir / ".claim").exists()


def test_claim_missing_pid_is_busy_not_stolen(tmp_path: Path) -> None:
    """Finding 4: mkdir without pid must not be removed by a racer."""
    source_dir = tmp_path / "source"
    claim_dir = source_dir / ".claim"
    claim_dir.mkdir(parents=True)
    # No pid file — live holder mid-write.
    with pytest.raises(SourceBusy) as exc:
        with claim(source_dir):
            pass
    assert exc.value.pid == 0
    assert claim_dir.is_dir()
    assert not (claim_dir / "pid").exists()


def test_ffprobe_rejects_html_body(tmp_path: Path) -> None:
    fake = FakeYtDlp(mode="html_body")
    src = YouTubeSource(runner=fake, attempts=0)
    dest = tmp_path / "dest"
    with pytest.raises(MediaUnreadable) as exc:
        src.fetch_media(_resolved(), dest)  # type: ignore[arg-type]
    assert "media" in str(exc.value.path)
    assert not Path(exc.value.path).exists()
    assert not (dest / "media.mp4").exists()


def test_fetch_captions_returns_none() -> None:
    assert YouTubeSource().fetch_captions(_resolved()) is None  # type: ignore[arg-type]


def test_print_json_and_allowlist_in_media_json(tmp_path: Path) -> None:
    """Finding 2: --print-json on download; secrets never land in media.json."""
    media = _tiny_mp4(tmp_path)
    fake = FakeYtDlp(mode="chain_403", media_path=media)
    src = YouTubeSource(runner=fake, youtube_client="web", attempts=0)
    dest = tmp_path / "dest"
    src.fetch_media(_resolved(), dest)  # type: ignore[arg-type]
    assert any("--print-json" in c for c in fake.calls)
    meta = json.loads((dest / "media.json").read_text())
    for forbidden in ("cookies", "http_headers", "_filename", "requested_downloads"):
        assert forbidden not in meta
    assert meta["format_id"] == "fake-web"
    assert meta["title"] == "fake"


def test_default_runner_passes_timeout_and_stdin_devnull() -> None:
    """Finding 3: hard timeout + closed stdin on the real runner."""
    src = YouTubeSource(timeout_s=17.0)
    with patch("frameweave.sources.youtube.subprocess.run") as run:
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="{}", stderr=""
        )
        src._default_runner(["-J", "--", VIDEO_ID])
    kwargs = run.call_args.kwargs
    assert kwargs["timeout"] == 17.0
    assert kwargs["stdin"] is subprocess.DEVNULL


def test_ffprobe_passes_timeout_and_stdin_devnull(tmp_path: Path) -> None:
    """Finding 3: same for ffprobe."""
    path = tmp_path / "x.mp4"
    path.write_bytes(b"not-really")
    src = YouTubeSource(timeout_s=9.0)
    with patch("frameweave.sources.youtube.subprocess.run") as run:
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="bad"
        )
        with pytest.raises(MediaUnreadable):
            src._ffprobe_or_raise(path)
    kwargs = run.call_args.kwargs
    assert kwargs["timeout"] == 9.0
    assert kwargs["stdin"] is subprocess.DEVNULL


def test_classify_timeout_expired_is_timeout() -> None:
    """Finding 3: TimeoutExpired branch is reachable once subprocess uses timeout=."""
    exc = subprocess.TimeoutExpired(cmd=["yt-dlp"], timeout=1)
    assert classify(exc) == Outcome(status="timeout")


def test_classify_private_video_is_fail() -> None:
    """Finding 5: permanent yt-dlp messages must not retry."""
    assert classify(YtDlpError("ERROR: [youtube] Private video")) == Outcome(
        status="fail"
    )


def test_private_video_does_not_advance_clients(tmp_path: Path) -> None:
    """Finding 5: only 403 / no usable formats advances the chain."""
    fake = FakeYtDlp(mode="private_video")
    src = YouTubeSource(runner=fake, attempts=0)
    with pytest.raises(RequestFailed):
        src.fetch_media(_resolved(), tmp_path / "dest")  # type: ignore[arg-type]
    download_calls = [c for c in fake.calls if "-J" not in c]
    assert len(download_calls) == 1
    assert "youtube:player_client=default" in " ".join(download_calls[0])


def test_cli_flags_youtube_client() -> None:
    """Finding 7: --youtube-client FlagSpec."""
    flags = cli_flags()
    assert len(flags) == 1
    assert flags[0].name == "--youtube-client"
    assert flags[0].dest == "youtube_client"
    assert flags[0].default is None
    assert flags[0].type is str


def test_preflight_checks_ytdlp_importable() -> None:
    """Finding 7: yt-dlp version Check."""
    cfg = load(env={}, toml_path=MISSING_TOML, dotenv_paths=[])
    checks = preflight_checks(cfg)
    assert len(checks) == 1
    assert checks[0].name == "yt-dlp"
    assert checks[0].ok is True
    assert checks[0].remedy == "uv sync"
    assert "yt-dlp" in checks[0].detail


def test_media_download_timeout_scales_with_duration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #46: a 38-minute HLS download died at the 120 s per-call cap."""
    from dataclasses import replace

    timeouts: list[tuple[str, float]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        kind = "metadata" if "-J" in cmd else "download"
        timeouts.append((kind, float(kwargs["timeout"])))  # type: ignore[arg-type]
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ERROR: boom")

    monkeypatch.setattr("frameweave.sources.youtube.subprocess.run", fake_run)
    src = YouTubeSource(timeout_s=120.0, attempts=0)
    long_video = replace(_resolved(), duration=2282.0)  # type: ignore[type-var]
    short_video = replace(_resolved(), duration=30.0)  # type: ignore[type-var]

    for resolved in (long_video, short_video):
        with pytest.raises(YtDlpError):
            src._download_once(resolved, tmp_path, "web", degraded=False)
    with pytest.raises(RetryExhausted):
        src._resolve_info(f"https://www.youtube.com/watch?v={VIDEO_ID}")

    assert timeouts == [("download", 2282.0), ("download", 120.0), ("metadata", 120.0)]


def test_pick_source_forwards_configured_timeout() -> None:
    from frameweave.cli import _pick_source as cli_pick_source
    from frameweave.pipeline import _pick_source as pipeline_pick_source

    for url in (
        f"https://www.youtube.com/watch?v={VIDEO_ID}",
        "https://x.com/poteto/status/2102050467505430555",
    ):
        for picked in (pipeline_pick_source(url, 900.0), cli_pick_source(url, None, 900.0)):
            assert picked._timeout_s == 900.0  # type: ignore[attr-defined]
