import os
import tempfile
from pathlib import Path

from zaliver.processing.banner_overlay import banner_lookup, banner_overlay_filters
from zaliver.processing.ffmpeg_vf import build_uniquify_filtergraph
from zaliver.processing.pipeline import UniquifySettings
from zaliver.processing.slicing import _scene_filter_chain

_HERE = Path(__file__).resolve().parent


def _workdir():
    return tempfile.TemporaryDirectory(prefix="banner_graph_", dir=_HERE)


def test_banner_filters_scale_to_frame_fraction():
    with _workdir() as raw:
        image = Path(raw) / "logo.png"
        image.write_bytes(b"png")
        graph = banner_overlay_filters(
            [{"path": str(image), "x": 0.1, "y": 0.2, "w": 0.5, "h": 0.25}],
            width=200,
            height=400,
            first_input_index=3,
            input_label="v0",
            output_label="outv",
            prefix="u",
        )
    assert "[3:v]setpts=PTS-STARTPTS,format=rgba,scale=100:100[bnu0]" in graph
    assert "[v0][bnu0]overlay=20:80:shortest=1[outv]" in graph


def test_animated_banner_keeps_time_offset():
    with _workdir() as raw:
        clip = Path(raw) / "banner.mp4"
        clip.write_bytes(b"mp4")
        graph = banner_overlay_filters(
            [{"path": str(clip), "x": 0, "y": 0, "w": 1, "h": 1}],
            width=10,
            height=10,
            first_input_index=1,
            input_label="0:v",
            output_label="mid0",
            prefix="s0",
            time_offset=2.5,
        )
    assert "trim=start=2.500000" in graph
    assert "[0:v][bns00]overlay=0:0:shortest=1[mid0]" in graph


def test_uniquify_graph_includes_banner_input():
    with _workdir() as raw:
        image = Path(raw) / "logo.png"
        image.write_bytes(b"png")
        graph, extra = build_uniquify_filtergraph(
            start_frame=30,
            frame_count=10,
            settings=UniquifySettings(),
            crop=None,
            w=100,
            h=200,
            w_out=100,
            h_out=200,
            fps=30,
            banners=[{"path": str(image), "x": 0, "y": 0, "w": 0.2, "h": 0.2}],
            banner_time_offset=1,
        )
        assert extra[3] == str(image)
    assert graph.endswith("[outv]")
    assert "overlay=" in graph
    assert extra[:3] == ["-loop", "1", "-i"]
    plain, no_extra = build_uniquify_filtergraph(
        start_frame=0,
        frame_count=1,
        settings=UniquifySettings(),
        crop=None,
        w=100,
        h=200,
        w_out=100,
        h_out=200,
    )
    assert plain.endswith("[v0]null[outv]")
    assert no_extra == []
    assert "overlay=" not in plain.split("[v0]")[-1]


def test_scene_chain_overlays_before_scale():
    with _workdir() as raw:
        image = Path(raw) / "logo.png"
        image.write_bytes(b"png")
        chain, nxt = _scene_filter_chain(
            1, 1080, 1920, 30, 15, "s1",
            banners=[{"path": str(image), "x": 0, "y": 0, "w": 0.5, "h": 0.5}],
            banner_input_index=4,
            source_size=(200, 400),
        )
    assert "[1:v][bns10]overlay=0:0:shortest=1[mid1]" in chain
    assert "scale=100:200" in chain
    assert chain.endswith("[s1]")
    assert nxt == 5
    plain, same = _scene_filter_chain(0, 100, 100, 30, 2, "s0")
    assert plain.startswith("[0:v]fps=")
    assert "overlay=" not in plain
    assert same == 0


def test_banner_lookup_matches_normalized_path():
    with _workdir() as raw:
        video = Path(raw) / "Clip.MP4"
        video.write_bytes(b"v")
        key = os.path.normcase(os.path.abspath(video))
        found = banner_lookup(
            {key: [{"path": "a.png", "x": 0, "y": 0, "w": 1, "h": 1}]},
            video,
        )
        assert found[0]["path"] == "a.png"
        assert banner_lookup({key: []}, video) == []
