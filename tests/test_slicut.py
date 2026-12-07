# slicut/tests/test_slicut.py
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from keyframes import apply_easing, evaluate_property, set_keyframe
from sfx_generator import SFX_PRESETS, generate_sfx_wav
from transitions_library import TRANSITION_BY_NAME


class TestKeyframes(unittest.TestCase):
    def test_linear_interpolation(self):
        kfs = []
        set_keyframe(kfs, 0.0, 0.2, "Linear")
        set_keyframe(kfs, 2.0, 0.8, "Linear")
        self.assertAlmostEqual(evaluate_property(0.0, kfs, 0.0), 0.2, places=3)
        self.assertAlmostEqual(evaluate_property(0.0, kfs, 1.0), 0.5, places=3)
        self.assertAlmostEqual(evaluate_property(0.0, kfs, 2.0), 0.8, places=3)

    def test_easing_bounds(self):
        for mode in ["Linear", "Smooth (Ease In-Out)", "Punch (Fast Out)", "Slow Start (Ease In)", "Bounce", "Hold (Step)"]:
            self.assertGreaterEqual(apply_easing(0.0, mode), -0.1)
            self.assertAlmostEqual(apply_easing(1.0, mode), 1.0, places=3)


class TestExporterParity(unittest.TestCase):
    def _mock_clip(self, **kw):
        defaults = dict(
            clip_id="c1",
            name="clip.mp4",
            filepath="/tmp/fake.mp4",
            track_index=1,
            start_sec=0.0,
            duration_sec=4.0,
            media_type="video",
            source_offset=0.0,
            waveform=[],
            pos_x=0.5,
            pos_y=0.5,
            scale=1.0,
            scale_x=1.0,
            scale_y=1.0,
            rotation=0.0,
            opacity=100.0,
            keyframes={},
            speed=1.0,
            reversed=False,
            transition_in="None",
            transition_out="None",
            transition_dur=0.6,
            transition_in_dur=0.6,
            transition_out_dur=0.6,
            fx_stack=[],
            chroma_key={"enabled": False},
            volume=100,
            muted=False,
            fade_in_sec=0.0,
            fade_out_sec=0.0,
            audio_fx_stack=[],
            text_content="Hello, [World]; 100%: Test",
            font_family="Inter",
            font_size=36,
            fill_color="#FFFFFF",
            bg_color="none",
            stroke_color="#E53935",
            strokes=[],
            sub_clips=[],
        )
        defaults.update(kw)
        return types.SimpleNamespace(**defaults)

    def test_drawtext_escaping_and_keyframe_expr(self):
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        ns = {"math": __import__("math")}
        m_esc = exp_src[exp_src.index("def _escape_drawtext("):exp_src.index("def _keyframes_to_ffmpeg_expr(")]
        m_kf = exp_src[exp_src.index("def _keyframes_to_ffmpeg_expr("):exp_src.index("def _flatten_clips(")]
        exec(m_esc + "\n" + m_kf, ns)

        escaped = ns["_escape_drawtext"]("Title, [1]; 50%: A'B")
        self.assertIn("\\,", escaped)
        self.assertIn("\\[", escaped)
        self.assertIn("\\]", escaped)
        self.assertIn("\\;", escaped)
        self.assertIn("\\:", escaped)
        self.assertIn("\\%", escaped)

        expr = ns["_keyframes_to_ffmpeg_expr"](
            0.5, [{"t": 0.0, "v": 0.2}, {"t": 2.0, "v": 0.8}], clip_start=1.0, scale_mult=1920.0
        )
        self.assertIn("if(between(t,1.000,3.000)", expr)

    def test_xfade_chain_grouping(self):
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        ns = {}
        m_grp = exp_src[exp_src.index("def _group_track_xfade_chains("):exp_src.index("def build_ffmpeg_export_command(")]
        exec(m_grp, ns)

        c1 = self._mock_clip(clip_id="a", start_sec=0.0, duration_sec=4.0, transition_out="Cross Dissolve")
        c2 = self._mock_clip(clip_id="b", start_sec=4.0, duration_sec=4.0, transition_in="Cross Dissolve")
        c3 = self._mock_clip(clip_id="c", start_sec=10.0, duration_sec=3.0)
        chains = ns["_group_track_xfade_chains"]([c1, c2, c3])
        self.assertEqual(len(chains), 2)
        self.assertEqual(len(chains[0]), 2)
        self.assertEqual(len(chains[1]), 1)


class TestSfxGenerator(unittest.TestCase):
    def test_all_presets_generate_valid_wav(self):
        for kind, _ in SFX_PRESETS:
            out = Path(generate_sfx_wav(kind))
            self.assertTrue(out.exists())
            self.assertGreater(out.stat().st_size, 1000)


class TestTransitionsCatalog(unittest.TestCase):
    def test_every_transition_has_xfade_mapping(self):
        self.assertGreaterEqual(len(TRANSITION_BY_NAME), 55)
        for name, meta in TRANSITION_BY_NAME.items():
            self.assertTrue(meta.get("xfade"), f"{name} missing xfade key")


class TestV3Features(unittest.TestCase):
    def test_per_clip_color_filter_builder(self):
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        helper = exp_src[exp_src.index("def _grading_to_ffmpeg_filter("):exp_src.index("def build_ffmpeg_export_command(")]
        ns = {}
        exec(helper, ns)
        result = ns["_grading_to_ffmpeg_filter"]({
            "exposure": 20, "contrast": 10, "saturation": -20,
            "temperature": 35, "gamma": 0,
        })
        self.assertIn("brightness=0.100", result)
        self.assertIn("contrast=1.100", result)
        self.assertIn("saturation=0.800", result)
        self.assertIn("colorbalance=rs=0.100:bs=-0.100", result)
        self.assertEqual(ns["_grading_to_ffmpeg_filter"]({}), "")

    def test_rig_pose_and_keyframes_evaluate_accurately(self):
        rig_src = (ROOT / "ui" / "rigging.py").read_text(encoding="utf-8")
        normalize = rig_src[rig_src.index("def _normalize_bone("):rig_src.index("def evaluate_puppet(")]
        evaluate = rig_src[rig_src.index("def evaluate_puppet("):rig_src.index("def deform_image_with_bones(")]
        ns = {"math": __import__("math"), "evaluate_property": evaluate_property}
        exec(normalize + "\n" + evaluate, ns)
        clip = types.SimpleNamespace(
            bones=[{"name": "root", "parent": -1, "rx": 0.5, "ry": 0.5,
                    "rtx": 0.5, "rty": 0.3, "angle": 0.0, "radius": 0.22}],
            keyframes={"limb_0_angle": [{"t": 0.0, "v": 0.0}, {"t": 1.0, "v": 45.0}]},
        )
        rest = ns["evaluate_puppet"](clip, 0.0)
        mid = ns["evaluate_puppet"](clip, 0.5)
        posed = ns["evaluate_puppet"](clip, 1.0)
        self.assertAlmostEqual(rest[0]["world_angle"], 0.0, places=3)
        self.assertAlmostEqual(mid[0]["world_angle"], 22.5, places=3)
        self.assertAlmostEqual(posed[0]["world_angle"], 45.0, places=3)

    def test_aspect_ratio_fit_and_radial_warp(self):
        import numpy as np
        comp_src = (ROOT / "compositor.py").read_text(encoding="utf-8")
        fit_fn = comp_src[comp_src.index("def compute_fit_rect("):comp_src.index("def apply_crop_qimage(")]
        warp_fn = comp_src[comp_src.index("def _np_warp_radial("):comp_src.index("def _np_box_blur_rgba(")]
        ns = {"np": np}
        exec(fit_fn + "\n" + warp_fn, ns)
        # Portrait 1080x1920 fitted into 1920x1080 must NOT stretch to 1920x1080
        bw, bh = ns["compute_fit_rect"](1080, 1920, 1920, 1080)
        self.assertAlmostEqual(bh, 1080.0, places=1)
        self.assertAlmostEqual(bw, 607.5, places=1)
        # Radial warp fisheye & pinch_bulge produce valid RGBA arrays
        arr = np.full((64, 64, 4), 200, dtype=np.uint8)
        fe = ns["_np_warp_radial"](arr, k1=0.6, k2=0.2)
        pb = ns["_np_warp_radial"](arr, k1=-0.7, k2=0.0)
        self.assertEqual(fe.shape, (64, 64, 4))
        self.assertEqual(pb.shape, (64, 64, 4))

    def test_default_auto_split_and_logo_exists(self):
        from config import CONFIG
        self.assertTrue(CONFIG["AUTO_SPLIT_AUDIO"])
        self.assertEqual(CONFIG["APP_VERSION"], "4.2.0")
        self.assertTrue(Path(CONFIG["LOGO_PATH"]).exists())



class TestV31Features(unittest.TestCase):
    def test_text_presets_and_apply_to_caption(self):
        from text_presets import BUILTIN_TEXT_PRESETS, apply_text_preset_to_clip, extract_text_preset_from_clip
        self.assertGreaterEqual(len(BUILTIN_TEXT_PRESETS), 14)
        names = [p["name"] for p in BUILTIN_TEXT_PRESETS]
        self.assertIn("Shorts Word-Pop", names)
        self.assertIn("Active Word Pill", names)
        self.assertIn("Typewriter Terminal", names)

        clip = types.SimpleNamespace(text_content="Original Caption")
        apply_text_preset_to_clip(clip, BUILTIN_TEXT_PRESETS[0], keep_text=True)
        self.assertEqual(clip.text_content, "Original Caption")
        self.assertEqual(clip.text_anim, "Word-by-Word Pop")
        self.assertEqual(clip.text_stroke_width, 6)

        saved = extract_text_preset_from_clip(clip, "My Custom Style")
        self.assertEqual(saved["name"], "My Custom Style")
        self.assertEqual(saved["anim"], "Word-by-Word Pop")

    def test_fx_keyframe_evaluation(self):
        comp_src = (ROOT / "compositor.py").read_text(encoding="utf-8")
        fn_src = comp_src[comp_src.index("def eval_fx_param("):comp_src.index("def compute_fit_rect(")]
        ns = {"evaluate_property": evaluate_property}
        exec(fn_src, ns)

        clip = types.SimpleNamespace(
            keyframes={"fx_abc123_intensity": [{"t": 0.0, "v": 0.0, "ease": "Linear"}, {"t": 2.0, "v": 100.0, "ease": "Linear"}]}
        )
        fx = {"uid": "abc123", "id": "fisheye", "intensity": 50}
        self.assertAlmostEqual(ns["eval_fx_param"](clip, fx, "intensity", 50, 0.0), 0.0, places=2)
        self.assertAlmostEqual(ns["eval_fx_param"](clip, fx, "intensity", 50, 1.0), 50.0, places=2)
        self.assertAlmostEqual(ns["eval_fx_param"](clip, fx, "intensity", 50, 2.0), 100.0, places=2)



class TestAudioEngineV311(unittest.TestCase):
    def test_all_28_audio_fx_generate_valid_filters(self):
        from audio_fx import AUDIO_FX_CATALOG, build_mpv_af_chain, single_audio_fx_to_ffmpeg
        self.assertGreaterEqual(len(AUDIO_FX_CATALOG), 28)
        for item in AUDIO_FX_CATALOG:
            flt = single_audio_fx_to_ffmpeg({"id": item["id"], "enabled": True, "intensity": item["default"]})
            self.assertTrue(flt, f"Audio FX {item['id']} produced empty filter")

        clip = types.SimpleNamespace(audio_fx_stack=[
            {"id": "voice_cleanup", "enabled": True, "intensity": 60},
            {"id": "stadium_reverb", "enabled": True, "intensity": 55},
        ])
        af = build_mpv_af_chain(clip)
        self.assertTrue(af.startswith("lavfi=[") and af.endswith("]"))
        self.assertIn("highpass=", af)
        self.assertIn("aecho=", af)

    def test_fade_in_and_fade_out_volume_ramps(self):
        from audio_fx import compute_fade_volume_multiplier
        clip = types.SimpleNamespace(start_sec=2.0, duration_sec=6.0, fade_in_sec=1.0, fade_out_sec=2.0)
        self.assertAlmostEqual(compute_fade_volume_multiplier(clip, 2.0), 0.0, places=3)
        self.assertAlmostEqual(compute_fade_volume_multiplier(clip, 2.5), 0.5, places=3)
        self.assertAlmostEqual(compute_fade_volume_multiplier(clip, 4.0), 1.0, places=3)
        self.assertAlmostEqual(compute_fade_volume_multiplier(clip, 7.0), 0.5, places=3)
        self.assertAlmostEqual(compute_fade_volume_multiplier(clip, 8.0), 0.0, places=3)



class TestKitsAndLutsV32(unittest.TestCase):
    def test_starter_kits_import_enable_delete_and_cube_lut(self):
        import tempfile
        import numpy as np
        from kit_manager import KitManager, apply_cube_lut_rgb, load_cube_lut

        with tempfile.TemporaryDirectory() as tmpd:
            km = KitManager(kits_dir=tmpd)
            starters = km.list_starter_packs()
            self.assertEqual(len(starters), 3)

            for sp in starters:
                kit = km.import_kit_archive(str(sp))
                self.assertTrue(kit["id"])
                self.assertTrue(Path(kit["thumbnail"]).exists())

            self.assertEqual(len(km.kits), 3)
            self.assertGreaterEqual(len(km.get_all_enabled_transitions()), 7)
            self.assertGreaterEqual(len(km.get_all_enabled_text_presets()), 7)
            luts = km.get_all_enabled_luts()
            self.assertGreaterEqual(len(luts), 4)

            # Verify .cube 3D LUT parsing & vectorized trilinear lookup
            loaded = load_cube_lut(luts[0]["path"])
            self.assertIsNotNone(loaded)
            rgb = np.full((16, 16, 3), 0.5, dtype=np.float32)
            out_rgb = apply_cube_lut_rgb(rgb, luts[0]["path"], 1.0)
            self.assertEqual(out_rgb.shape, (16, 16, 3))
            self.assertTrue(np.all((out_rgb >= 0.0) & (out_rgb <= 1.0)))

            # Verify custom kit export & delete
            out_pack = Path(tmpd) / "custom_test.slicutpack"
            km.export_custom_kit(str(out_pack), "Custom Pack", "#E53935", "Test", [{"name": "T1"}], [])
            self.assertTrue(out_pack.exists())
            self.assertTrue(km.delete_kit("youtube_shorts_kit"))
            self.assertEqual(len(km.kits), 2)


    def test_fx_cache_uses_original_image_key_before_scaling(self):
        comp_src = (ROOT / "compositor.py").read_text(encoding="utf-8")
        fn_src = comp_src[comp_src.index("def apply_clip_fx_qimage("):comp_src.index("    non_ck_fx = []")]
        self.assertIn("orig_key = img.cacheKey()", fn_src)
        self.assertIn("_get_preview_scaled(img, preview_max_w)", fn_src)
        self.assertLess(fn_src.index("if cache_key in _FX_IMG_CACHE:"), fn_src.index("out = _get_preview_scaled(img, preview_max_w)"))




class TestV340Regressions(unittest.TestCase):
    def test_atomic_write_and_backup(self):
        import tempfile
        from config import atomic_write_text
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "proj.slicut.json"
            atomic_write_text(target, '{"v": 1}', keep_backup=True)
            self.assertEqual(target.read_text(encoding="utf-8"), '{"v": 1}')
            atomic_write_text(target, '{"v": 2}', keep_backup=True)
            self.assertEqual(target.read_text(encoding="utf-8"), '{"v": 2}')
            bak = Path(str(target) + ".bak")
            self.assertTrue(bak.exists())
            self.assertEqual(bak.read_text(encoding="utf-8"), '{"v": 1}')

    def test_audio_fx_pitch_resamples_and_cubic_volume(self):
        from audio_fx import build_audio_filter_chain, single_audio_fx_to_ffmpeg, volume_pct_to_gain
        self.assertAlmostEqual(volume_pct_to_gain(50), 0.125, places=4)
        self.assertAlmostEqual(volume_pct_to_gain(100), 1.0, places=4)
        pitch = single_audio_fx_to_ffmpeg({"id": "pitch_up", "enabled": True, "intensity": 50})
        self.assertTrue(pitch.startswith("aresample=48000,asetrate="))

        # Pre-rendered reversed clip must NOT add areverse again
        clip = types.SimpleNamespace(
            muted=False, speed=1.0, reversed=True,
            filepath="/tmp/rev.mp4", reversed_filepath="/tmp/rev.mp4",
            volume=80, duration_sec=4.0, fade_in_sec=0.5, fade_out_sec=0.5,
            audio_fx_stack=[{"id": "echo_delay", "enabled": True, "intensity": 55}],
        )
        flt = build_audio_filter_chain(clip)
        self.assertNotIn("areverse", flt)
        self.assertIn("asetpts=PTS-STARTPTS", flt)
        self.assertIn("apad=pad_dur=2.5", flt)

    def test_split_keyframe_boundary_interpolation_math(self):
        # Verify evaluate_property gives exact midpoint value for linear split boundary
        kfs = [
            {"t": 0.0, "v": 1.0, "ease": "Linear", "bezier": [0.42, 0.0, 0.58, 1.0]},
            {"t": 4.0, "v": 2.0, "ease": "Linear", "bezier": [0.42, 0.0, 0.58, 1.0]},
        ]
        mid = evaluate_property(1.0, kfs, 2.0)
        self.assertAlmostEqual(mid, 1.5, places=4)

    def test_delete_bone_reindexes_keyframes(self):
        # Test bone keyframe re-indexing logic directly without requiring Qt runtime
        clip = types.SimpleNamespace(
            bones=[
                {"name": "Torso", "parent": -1},
                {"name": "Head", "parent": 0},
                {"name": "Arm", "parent": 0},
            ],
            keyframes={
                "limb_0_angle": [{"t": 0.0, "v": 10.0}],
                "limb_1_angle": [{"t": 0.0, "v": 20.0}],
                "limb_2_angle": [{"t": 0.0, "v": 30.0}],
            },
        )
        # Replicate delete_bone_joint(clip, 1) logic
        idx = 1
        old_len = len(clip.bones)
        removed_parent = clip.bones[idx].get("parent", -1)
        clip.bones.pop(idx)
        for b in clip.bones:
            p = b.get("parent", -1)
            if p == idx:
                b["parent"] = removed_parent
            elif p > idx:
                b["parent"] = p - 1
        for suffix in ("angle", "tx", "ty"):
            clip.keyframes.pop(f"limb_{idx}_{suffix}", None)
            for j in range(idx + 1, old_len):
                old_k = f"limb_{j}_{suffix}"
                if old_k in clip.keyframes:
                    clip.keyframes[f"limb_{j - 1}_{suffix}"] = clip.keyframes.pop(old_k)
        self.assertEqual(len(clip.bones), 2)
        self.assertEqual(clip.keyframes["limb_0_angle"][0]["v"], 10.0)
        self.assertEqual(clip.keyframes["limb_1_angle"][0]["v"], 30.0)
        self.assertNotIn("limb_2_angle", clip.keyframes)




class TestV350SmartSegmentExport(unittest.TestCase):
    def _load_helpers(self):
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        g_start = exp_src.index("def _grading_to_ffmpeg_filter(")
        g_end = exp_src.index("def build_ffmpeg_export_command(")
        fx_src = (ROOT / "fx_library.py").read_text(encoding="utf-8")
        fx_ns = {"chroma_key_to_ffmpeg": lambda _fx: ""}
        exec(fx_src[fx_src.index("def fx_to_ffmpeg("):fx_src.index("def build_mpv_vf_chain(")], fx_ns)
        start = exp_src.index("def _has_active_grading_dict(")
        end = exp_src.index("class CompositorExportWorker(")
        ns = {"fx_to_ffmpeg": fx_ns["fx_to_ffmpeg"]}
        exec(exp_src[g_start:g_end] + "\n" + exp_src[start:end], ns)
        return ns

    def _clip(self, **kw):
        d = dict(
            clip_id="v1", name="main.mp4", filepath="/tmp/main.mp4",
            track_index=2, start_sec=0.0, duration_sec=540.742, media_type="video",
            source_offset=0.0, orig_duration_sec=540.742, reversed_filepath="",
            pos_x=0.5, pos_y=0.5, scale=1.0, scale_x=1.0, scale_y=1.0,
            crop_left=0.0, crop_right=0.0, crop_top=0.0, crop_bottom=0.0,
            rotation=0.0, opacity=100.0, blend_mode="Normal", keyframes={},
            bg_removed=False, speed=1.0, reversed=False,
            transition_in="None", transition_out="None", transition_dur=0.6,
            transition_in_dur=0.6, transition_out_dur=0.6,
            fx_stack=[], color_grading={}, chroma_key={"enabled": False}, bones=[],
        )
        d.update(kw)
        return types.SimpleNamespace(**d)

    def test_smart_segment_plan_splits_overlays_from_pure_gpu_video(self):
        ns = self._load_helpers()
        tracks = [
            {"name": "V3", "type": "video", "visible": True},
            {"name": "V2", "type": "video", "visible": True},
            {"name": "V1", "type": "video", "visible": True},
            {"name": "A1", "type": "audio", "visible": True},
        ]
        # Mirrors project.asdas.slicut.json: 9-min video + 3 image overlays in first 15.555s
        clips = [
            self._clip(clip_id="vid", track_index=2, start_sec=0.0, duration_sec=540.742),
            self._clip(clip_id="img1", media_type="image", filepath="/tmp/1.jpg", track_index=1, start_sec=0.0, duration_sec=5.0),
            self._clip(clip_id="img2", media_type="image", filepath="/tmp/2.jpg", track_index=1, start_sec=5.245, duration_sec=5.0),
            self._clip(clip_id="img3", media_type="image", filepath="/tmp/3.jpg", track_index=1, start_sec=10.555, duration_sec=5.0),
        ]
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}
        segs = ns["_plan_export_segments"](clips, tracks, 540.742, 30, 1920, 1080, True, {}, probe_map)
        # In v4.1.0, the 3 static image overlays route to Tier 3 ffmpeg_overlay (zero Python frames)
        # while the remaining 9-minute plain video stays on Tier 1 gpu_direct.
        self.assertTrue(any(s["kind"] == "ffmpeg_overlay" for s in segs))
        self.assertEqual(segs[-1]["kind"], "gpu_direct")
        self.assertGreater(segs[-1]["f_end"] - segs[-1]["f_start"], 15000)

    def test_portrait_video_in_landscape_routes_to_ffmpeg_direct(self):
        ns = self._load_helpers()
        tracks = [{"name": "V1", "type": "video", "visible": True}]
        clips = [self._clip(track_index=0, duration_sec=20.0)]
        probe_map = {"/tmp/main.mp4": {"width": 1080, "height": 1920}}
        segs = ns["_plan_export_segments"](clips, tracks, 20.0, 30, 1920, 1080, True, {}, probe_map)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["kind"], "ffmpeg_direct")
        self.assertTrue(segs[0]["pad_aspect"])

    def test_global_grading_uses_gpu_direct_procamp_or_ffmpeg_direct_and_lut_uses_compositor(self):
        ns = self._load_helpers()
        tracks = [{"name": "V1", "type": "video", "visible": True}]
        clips = [self._clip(track_index=0, duration_sec=20.0)]
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}
        # Basic contrast stays 100% Pure-GPU via procamp_vaapi
        segs = ns["_plan_export_segments"](clips, tracks, 20.0, 30, 1920, 1080, True, {"contrast": 15}, probe_map)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["kind"], "gpu_direct")
        self.assertIn("procamp_vaapi=c=1.150", segs[0]["vaapi_grade_filter"])
        # Temperature/gamma routes to native C ffmpeg_direct
        segs_tmp = ns["_plan_export_segments"](clips, tracks, 20.0, 30, 1920, 1080, True, {"temperature": 20}, probe_map)
        self.assertEqual(segs_tmp[0]["kind"], "ffmpeg_direct")
        # 3D .cube LUT still routes to UnifiedCompositor
        segs_lut = ns["_plan_export_segments"](clips, tracks, 20.0, 30, 1920, 1080, True, {"lut_path": "/tmp/film.cube", "lut_intensity": 100}, probe_map)
        self.assertEqual(segs_lut[0]["kind"], "compositor")

    def test_direct_vaapi_cmd_flags(self):
        ns = self._load_helpers()
        cmd = ns["_build_direct_segment_cmd"](
            "/tmp/main.mp4", 15.56, 15755, 30, 1920, 1080, "/tmp/seg.mp4",
            vaapi_dev="/dev/dri/renderD128", pure_vaapi=True, enc_threads=2,
        )
        self.assertIn("-hwaccel_output_format", cmd)
        self.assertIn("vaapi", cmd)
        self.assertIn("scale_vaapi=w=1920:h=1080:format=nv12,setsar=1", cmd)
        self.assertIn("h264_vaapi", cmd)
        self.assertIn("-bf", cmd)
        self.assertIn("90000", cmd)




class TestV360PreviewRelinkPreflight(unittest.TestCase):
    def test_preview_audio_resync_thresholds_and_no_160px_fallback(self):
        me_src = (ROOT / "media_engine.py").read_text(encoding="utf-8")
        self.assertIn("AUDIO_RESYNC_THRESHOLD_SEC = 0.45", me_src)
        self.assertIn("AUDIO_RESYNC_COOLDOWN_SEC = 1.20", me_src)
        self.assertIn("def get_master_clock_sec(", me_src)
        # Ensure extract_video_frame and get_transition_frame do NOT fall back to 160px get_cached_thumbnail
        evf = me_src[me_src.index("def extract_video_frame("):me_src.index("def get_transition_frame(")]
        gtf = me_src[me_src.index("def get_transition_frame("):me_src.index("class MediaImportWorker(")]
        self.assertNotIn("get_cached_thumbnail", evf)
        self.assertNotIn("get_cached_thumbnail", gtf)
        self.assertIn("ASYNC_DECODER.request(filepath, time_sec, 960, is_trans=True)", gtf)

    def test_mpv_native_fx_allows_gpu_preview(self):
        fx_src = (ROOT / "fx_library.py").read_text(encoding="utf-8")
        start = fx_src.index("MPV_NATIVE_FX_IDS = {")
        end = fx_src.index("def fx_to_ffmpeg(")
        ns = {}
        exec(fx_src[start:end], ns)
        native_ids = ns["MPV_NATIVE_FX_IDS"]
        self.assertIn("bw", native_ids)
        self.assertIn("gaussian_blur", native_ids)
        self.assertNotIn("chroma_green", native_ids)
        pc_src = (ROOT / "ui/preview_canvas.py").read_text(encoding="utf-8")
        self.assertIn("MPV_NATIVE_FX_IDS", pc_src)

    def test_missing_media_collect_auto_match_and_relink(self):
        import tempfile
        from ui.relink_dialog import apply_relink_map, auto_match_missing_in_folder, collect_missing_media

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            moved_dir = td_p / "new_location"
            moved_dir.mkdir()
            real_vid = moved_dir / "gameplay.mp4"
            real_vid.write_bytes(b"fake_mp4")
            real_img = moved_dir / "thumb.png"
            real_img.write_bytes(b"fake_png")

            proj = {
                "clips": [
                    {"clip_id": "1", "filepath": "/old/path/gameplay.mp4", "orig_filepath": "", "reversed_filepath": "", "sub_clips": []},
                    {"clip_id": "2", "filepath": "/old/path/missing_only.wav", "orig_filepath": "", "reversed_filepath": "", "sub_clips": []},
                ],
                "media_bin": {
                    "folders": ["Footage"],
                    "items": [
                        {"path": "/old/path/gameplay.mp4", "name": "gameplay.mp4", "folder": "Footage"},
                        {"path": "/old/path/thumb.png", "name": "thumb.png", "folder": ""},
                    ],
                },
            }

            missing = collect_missing_media(proj["clips"], proj["media_bin"]["items"])
            self.assertEqual(len(missing), 3)

            matched = auto_match_missing_in_folder(missing, str(moved_dir))
            self.assertEqual(len(matched), 2)
            self.assertEqual(matched["/old/path/gameplay.mp4"], str(real_vid.resolve()))
            self.assertEqual(matched["/old/path/thumb.png"], str(real_img.resolve()))

            updated = apply_relink_map(proj, matched)
            self.assertEqual(updated, 3)  # 1 clip + 2 bin items
            self.assertEqual(proj["clips"][0]["filepath"], str(real_vid.resolve()))
            self.assertEqual(proj["media_bin"]["items"][1]["path"], str(real_img.resolve()))

    def test_export_preflight_checks_missing_and_reverse_cap(self):
        import tempfile
        ed_src = (ROOT / "ui/export_dialog.py").read_text(encoding="utf-8")
        # Extract run_export_preflight cleanly without importing Qt
        start = ed_src.index("def run_export_preflight(")
        end = ed_src.index("try:\n    from PySide6")
        ns = {
            "os": __import__("os"),
            "shutil": __import__("shutil"),
            "Path": Path,
            "MAX_SAFE_REVERSE_SEC": 35.0,
            "_flatten_clips": lambda cs: list(cs),
        }
        exec(ed_src[start:end], ns)
        preflight_fn = ns["run_export_preflight"]

        with tempfile.TemporaryDirectory() as td:
            good_vid = Path(td) / "good.mp4"
            good_vid.write_bytes(b"ok")
            out_mp4 = str(Path(td) / "out.mp4")
            tracks = [{"name": "V1", "type": "video", "visible": True}]

            # 1. All missing -> error
            c_miss = types.SimpleNamespace(
                name="lost.mp4", filepath=str(Path(td) / "lost.mp4"),
                media_type="video", track_index=0, start_sec=0.0, duration_sec=5.0,
                reversed=False, reversed_filepath="", speed=1.0,
            )
            res_err = preflight_fn([c_miss], tracks, out_mp4, {"width": 1920, "height": 1080})
            self.assertTrue(res_err["errors"])

            # 2. One good + one long reversed -> warning, no error
            c_good = types.SimpleNamespace(
                name="good.mp4", filepath=str(good_vid),
                media_type="video", track_index=0, start_sec=0.0, duration_sec=45.0,
                reversed=True, reversed_filepath="", speed=1.0,
            )
            res_warn = preflight_fn([c_good], tracks, out_mp4, {"width": 1920, "height": 1080})
            self.assertFalse(res_warn["errors"])
            self.assertTrue(any("RAM-safe cap" in w for w in res_warn["warnings"]))




class TestV370SafetyHardening(unittest.TestCase):
    def test_atomic_kit_import_preserves_existing_on_corrupt_zip_and_blocks_unsafe(self):
        import json
        import stat
        import tempfile
        import zipfile
        from kit_manager import KitManager

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            km = KitManager(kits_dir=str(td_p / "kits"))

            # 1. Install a valid kit v1
            good_zip = td_p / "mykit_v1.slicutpack"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"id": "mykit", "name": "My Kit v1", "version": "1.0"}))
                zf.writestr("fx_presets.json", json.dumps([{"name": "FX1", "fx": []}]))
            installed = km.import_kit_archive(str(good_zip))
            self.assertEqual(installed["name"], "My Kit v1")

            # 2. Overwrite with allow_overwrite=False must fail and keep v1 intact
            with self.assertRaises(FileExistsError):
                km.import_kit_archive(str(good_zip), allow_overwrite=False)

            # 3. Corrupt replacement ZIP (exceeds file count cap) must NOT delete existing v1
            too_many_zip = td_p / "mykit_bomb.slicutpack"
            with zipfile.ZipFile(too_many_zip, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"id": "mykit", "name": "Bomb Kit"}))
                for i in range(6):
                    zf.writestr(f"f{i}.txt", "x")
            with self.assertRaises(ValueError):
                km.import_kit_archive(str(too_many_zip), allow_overwrite=True, max_file_count=3)
            km.reload()
            self.assertEqual(len(km.kits), 1)
            self.assertEqual(km.kits[0]["name"], "My Kit v1")

            # 4. Symlink entry and zip-slip '..' entry are safely skipped
            tricky_zip = td_p / "tricky.slicutpack"
            with zipfile.ZipFile(tricky_zip, "w") as zf:
                zf.writestr("manifest.json", json.dumps({"id": "tricky", "name": "Tricky"}))
                zf.writestr("../escape.txt", "bad")
                zi = zipfile.ZipInfo("evil_link")
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, "/etc/passwd")
            tricky = km.import_kit_archive(str(tricky_zip))
            self.assertFalse((Path(tricky["folder"]) / "evil_link").exists())
            self.assertFalse((td_p / "kits" / "escape.txt").exists())

            # 5. Size cap enforcement
            big_zip = td_p / "big.slicutpack"
            with zipfile.ZipFile(big_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", json.dumps({"id": "bigkit", "name": "Big"}))
                zf.writestr("blob.bin", b"0" * 50000)
            with self.assertRaises(ValueError):
                km.import_kit_archive(str(big_zip), max_uncompressed_bytes=4096)
            self.assertFalse(km.has_kit("bigkit"))

    def test_direct_download_validation(self):
        wd_src = (ROOT / "ui/web_downloader.py").read_text(encoding="utf-8")
        start = wd_src.index("DIRECT_ALLOWED_EXTS = {")
        end = wd_src.index("def load_bookmarks()")
        ns = {
            "urllib": __import__("urllib.parse"),
            "Path": Path,
            "CONFIG": {"MAX_DIRECT_DOWNLOAD_MB": 10},
        }
        exec(wd_src[start:end], ns)
        val_url = ns["validate_direct_download_url"]
        val_resp = ns["validate_direct_download_response"]

        self.assertFalse(val_url("file:///etc/passwd")[0])
        self.assertFalse(val_url("https://example.com/payload.exe")[0])
        self.assertTrue(val_url("https://example.com/video.mp4")[0])

        self.assertFalse(val_resp("https://example.com/page.mp4", "text/html; charset=utf-8", 1024)[0])
        self.assertFalse(val_resp("https://example.com/huge.mp4", "video/mp4", 50 * 1024 * 1024)[0])
        self.assertTrue(val_resp("https://example.com/clip.mp4", "video/mp4", 2 * 1024 * 1024)[0])
        self.assertTrue(val_resp("https://example.com/clip.mp4", "application/octet-stream", 1024)[0])

    def test_project_schema_migrations_and_corruption_detection(self):
        from project_migrations import CURRENT_SCHEMA_VERSION, migrate

        old_v0 = {
            "version": "3.4.0",
            "custom_future_field": "preserve_me",
            "clips": [
                {"clip_id": "c1", "name": "v.mp4", "filepath": "/tmp/v.mp4", "extra_tag": 42},
            ],
        }
        migrated = migrate(old_v0)
        self.assertEqual(migrated["schema_version"], CURRENT_SCHEMA_VERSION)
        self.assertEqual(migrated["custom_future_field"], "preserve_me")
        self.assertEqual(migrated["clips"][0]["extra_tag"], 42)
        self.assertIn("media_bin", migrated)
        self.assertIn("tracks", migrated)
        self.assertIn("exposure", migrated["color_grading"])
        self.assertIsInstance(migrated["clips"][0]["keyframes"], dict)
        self.assertIsInstance(migrated["clips"][0]["fx_stack"], list)

        with self.assertRaises(ValueError):
            migrate(["not", "a", "dict"])
        with self.assertRaises(ValueError):
            migrate({"clips": "corrupted"})

    def test_media_engine_bounded_lru_caches_and_no_silent_excepts(self):
        me_src = (ROOT / "media_engine.py").read_text(encoding="utf-8")
        self.assertIn("_THUMB_CACHE: OrderedDict", me_src)
        self.assertIn("_WAVEFORM_CACHE: OrderedDict", me_src)
        self.assertIn("_MAX_THUMB_CACHE = 256", me_src)
        self.assertIn("_MAX_WAVEFORM_CACHE = 128", me_src)

        # Test bounded LRU eviction logic directly
        start = me_src.index("_THUMB_CACHE: OrderedDict")
        end = me_src.index("try:\n    import mpv")
        ns = {
            "OrderedDict": __import__("collections").OrderedDict,
            "threading": __import__("threading"),
            "Path": Path,
            "QImage": object,
        }
        exec(me_src[start:end], ns)
        ns["_MAX_THUMB_CACHE"] = 3
        ns["_MAX_WAVEFORM_CACHE"] = 3
        for i in range(5):
            ns["_put_thumb_cache"](f"/f{i}.mp4", (f"/f{i}.mp4", i, i), f"img_{i}")
            ns["_put_waveform_cache"]((f"/f{i}.mp4", i, i), [0.1 * i])
        self.assertEqual(len(ns["_THUMB_CACHE"]), 3)
        self.assertEqual(len(ns["_THUMB_LATEST_KEY"]), 3)
        self.assertEqual(len(ns["_WAVEFORM_CACHE"]), 3)
        self.assertNotIn(("/f0.mp4", 0, 0), ns["_THUMB_CACHE"])
        self.assertIn(("/f4.mp4", 4, 4), ns["_THUMB_CACHE"])

        # Verify zero silent 'except Exception: pass' in core modules
        for rel in ("media_engine.py", "exporter.py", "main.py"):
            lns = (ROOT / rel).read_text(encoding="utf-8").splitlines()
            silent = sum(
                1 for i, ln in enumerate(lns)
                if "except Exception" in ln and i + 1 < len(lns) and lns[i + 1].strip() == "pass"
            )
            self.assertEqual(silent, 0, f"Found silent except in {rel}")




class TestV370Pass2HardwareAndRefactor(unittest.TestCase):
    def test_detect_vaapi_devices_and_encoder_selection_fallbacks(self):
        import tempfile
        from config import detect_vaapi_devices, get_default_vaapi_device

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            self.assertEqual(detect_vaapi_devices(str(td_p)), [])
            self.assertEqual(get_default_vaapi_device(str(td_p)), "/dev/dri/renderD128")
            (td_p / "renderD129").write_text("", encoding="utf-8")
            (td_p / "renderD128").write_text("", encoding="utf-8")
            nodes = detect_vaapi_devices(str(td_p))
            self.assertEqual(nodes, [str(td_p / "renderD128"), str(td_p / "renderD129")])
            self.assertEqual(get_default_vaapi_device(str(td_p)), str(td_p / "renderD128"))

        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        start = exp_src.index("def select_video_encoder(")
        end = exp_src.index("def _escape_drawtext(")
        ns = {
            "Path": Path,
            "get_default_vaapi_device": lambda: "/dev/dri/renderD128",
            "probe_hardware_encoders": lambda dev="": {"vaapi_ok": False, "vaapi_device": None, "nvenc_ok": False, "libx264_ok": True},
        }
        exec(exp_src[start:end], ns)
        sel = ns["select_video_encoder"]

        # Auto prefers VAAPI when working
        self.assertEqual(
            sel({"video_encoder": "auto"}, probe_result={"vaapi_ok": True, "vaapi_device": "/dev/dri/renderD129", "nvenc_ok": True}),
            ("vaapi", "/dev/dri/renderD129"),
        )
        # Auto falls back to NVENC when VAAPI unavailable
        self.assertEqual(
            sel({"video_encoder": "auto"}, probe_result={"vaapi_ok": False, "vaapi_device": None, "nvenc_ok": True}),
            ("nvenc", None),
        )
        # Auto falls back to libx264 when neither HW encoder works
        self.assertEqual(
            sel({"video_encoder": "auto"}, probe_result={"vaapi_ok": False, "vaapi_device": None, "nvenc_ok": False}),
            ("libx264", None),
        )
        # Explicit override to libx264 or use_hw_override=False forces software
        self.assertEqual(
            sel({"video_encoder": "libx264"}, probe_result={"vaapi_ok": True, "vaapi_device": "/dev/dri/renderD128", "nvenc_ok": True}),
            ("libx264", None),
        )
        self.assertEqual(
            sel({"video_encoder": "auto"}, use_hw_override=False, probe_result={"vaapi_ok": True, "vaapi_device": "/dev/dri/renderD128", "nvenc_ok": True}),
            ("libx264", None),
        )

    def test_direct_segment_cmd_nvenc_and_libx264_and_vaapi(self):
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        start = exp_src.index("def _build_direct_segment_cmd(")
        end = exp_src.index("class CompositorExportWorker(")
        ns = {}
        exec(exp_src[start:end], ns)
        build_cmd = ns["_build_direct_segment_cmd"]

        cmd_nv = build_cmd("/tmp/a.mp4", 0.0, 60, 30, 1920, 1080, "/tmp/o.mp4", encoder_kind="nvenc")
        self.assertIn("h264_nvenc", cmd_nv)
        self.assertIn("-cq", cmd_nv)

        cmd_sw = build_cmd("/tmp/a.mp4", 0.0, 60, 30, 1920, 1080, "/tmp/o.mp4", encoder_kind="libx264")
        self.assertIn("libx264", cmd_sw)

        cmd_va = build_cmd("/tmp/a.mp4", 0.0, 60, 30, 1920, 1080, "/tmp/o.mp4", vaapi_dev="/dev/dri/renderD129", pure_vaapi=True, encoder_kind="vaapi")
        self.assertIn("h264_vaapi", cmd_va)
        self.assertIn("/dev/dri/renderD129", cmd_va)

    def test_run_sh_prefers_python313_and_desktop_installer_valid(self):
        rsh = (ROOT / "run.sh").read_text(encoding="utf-8")
        self.assertIn("python3.13", rsh)
        self.assertIn('main.py "$@"', rsh)
        inst = (ROOT / "install_desktop_icon.sh").read_text(encoding="utf-8")
        self.assertIn("slicut.desktop", inst)
        self.assertIn("slicut.png", inst)
        self.assertIn("kbuildsycoca6", inst)

    def test_project_io_and_playback_controller_extracted(self):
        self.assertTrue((ROOT / "project_io.py").exists())
        self.assertTrue((ROOT / "playback_controller.py").exists())
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("ProjectIOController(self)", main_src)
        self.assertIn("PlaybackController(self)", main_src)
        self.assertIn("self.project_io.serialize_project()", main_src)
        self.assertIn("self.playback.do_play_tick()", main_src)
        self.assertLess(len(main_src.splitlines()), 2850)




class TestEndToEndFFmpegSmoke(unittest.TestCase):
    @unittest.skipUnless(
        __import__("shutil").which("ffmpeg") and __import__("shutil").which("ffprobe"),
        "ffmpeg/ffprobe not installed in this environment",
    )
    def test_end_to_end_2sec_clip_render_and_audio_premix(self):
        import json
        import subprocess
        import tempfile
        from audio_fx import build_audio_filter_chain

        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        # Load _build_direct_segment_cmd and _premix_audio_tracks without requiring PySide6 runtime
        s_cmd = exp_src.index("def _build_direct_segment_cmd(")
        e_cmd = exp_src.index("class CompositorExportWorker(")
        s_aud = exp_src.index("def _premix_audio_tracks(")
        e_aud = exp_src.index("class _SequentialVideoReader")

        ns = {
            "Path": Path,
            "subprocess": subprocess,
            "build_audio_filter_chain": build_audio_filter_chain,
            "_log": types.SimpleNamespace(warning=lambda *a, **k: None, debug=lambda *a, **k: None),
        }
        exec(exp_src[s_cmd:e_cmd] + "\n" + exp_src[s_aud:e_aud], ns)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src_mp4 = td_p / "input_2s.mp4"
            out_vid = td_p / "exported_seg.mp4"

            # 1. Generate a 2-second 640x360 @ 30fps test video with a 440Hz sine audio track
            gen = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=2:size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2:sample_rate=48000",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k",
                    str(src_mp4),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(gen.returncode, 0, f"Synthetic clip generation failed: {gen.stderr}")
            self.assertTrue(src_mp4.exists())

            # 2. Export video segment through SliCut's _build_direct_segment_cmd (software libx264)
            cmd = ns["_build_direct_segment_cmd"](
                str(src_mp4), 0.0, 60, 30, 640, 360, str(out_vid),
                vaapi_dev=None, pure_vaapi=False, enc_threads=2, encoder_kind="libx264",
            )
            enc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            self.assertEqual(enc.returncode, 0, f"Direct segment render failed: {enc.stderr}")
            self.assertTrue(out_vid.exists())
            self.assertGreater(out_vid.stat().st_size, 1000)

            # 3. Probe the rendered MP4 and verify real resolution & duration
            pr = subprocess.run(
                ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(out_vid)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(pr.returncode, 0, pr.stderr)
            info = json.loads(pr.stdout)
            vstreams = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
            self.assertEqual(len(vstreams), 1)
            self.assertEqual(int(vstreams[0]["width"]), 640)
            self.assertEqual(int(vstreams[0]["height"]), 360)
            dur = float(info.get("format", {}).get("duration", 0.0))
            self.assertGreater(dur, 1.7)
            self.assertLess(dur, 2.3)

            # 4. Run SliCut's _premix_audio_tracks on the clip and verify the 48kHz stereo WAV
            mock_aclip = types.SimpleNamespace(
                filepath=str(src_mp4),
                start_sec=0.0,
                duration_sec=2.0,
                source_offset=0.0,
                speed=1.0,
                reversed=False,
                reversed_filepath="",
                volume=100,
                muted=False,
                fade_in_sec=0.2,
                fade_out_sec=0.2,
                audio_fx_stack=[],
            )
            mixed_wav = ns["_premix_audio_tracks"]([mock_aclip], 2.0, td_p)
            self.assertIsNotNone(mixed_wav)
            self.assertTrue(Path(mixed_wav).exists())
            self.assertGreater(Path(mixed_wav).stat().st_size, 10000)




class TestV380Kits2AndUiFixes(unittest.TestCase):
    def test_no_bottom_statusbar_calls_and_amp_escaped(self):
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        pio_src = (ROOT / "project_io.py").read_text(encoding="utf-8")
        kp_src = (ROOT / "ui/kits_panel.py").read_text(encoding="utf-8")
        cfg_src = (ROOT / "config.py").read_text(encoding="utf-8")

        self.assertNotIn("statusBar().showMessage(", main_src)
        self.assertNotIn("statusBar().showMessage(", pio_src)
        self.assertIn("def show_status(", main_src)
        self.assertIn("QStatusBar {{", cfg_src)
        self.assertIn('tabs.addTab(tools_tab, "Tools && SFX")', main_src)
        self.assertIn("def _esc_amp(", kp_src)
        self.assertIn("_esc_amp(kit[\"name\"])", kp_src)

    def test_kit_schema_v2_version_compare_and_motion_presets(self):
        import tempfile
        import json
        import zipfile
        from kit_manager import (
            KIT_SCHEMA_VERSION,
            KitManager,
            apply_motion_preset_to_clip,
            compare_versions,
        )

        self.assertEqual(KIT_SCHEMA_VERSION, 2)
        self.assertEqual(compare_versions("3.8.0", "3.8.0"), 0)
        self.assertEqual(compare_versions("3.8.0", "3.7.0"), 1)
        self.assertEqual(compare_versions("3.7.0", "3.8.0"), -1)
        self.assertEqual(compare_versions("3.10.0", "3.8.0"), 1)

        with tempfile.TemporaryDirectory() as td:
            km = KitManager(kits_dir=td)
            for sp in km.list_starter_packs():
                kit = km.import_kit_archive(str(sp))
                self.assertEqual(kit["schema_version"], 2)
                self.assertTrue(kit["compatible"])
                self.assertTrue(kit["tags"])
                self.assertGreaterEqual(len(kit["motion_presets"]), 2)

            self.assertGreaterEqual(len(km.get_all_enabled_motion_presets()), 7)
            self.assertGreaterEqual(len(km.get_all_enabled_mograph_templates()), 1)

            # Test apply_motion_preset_to_clip with mul/add/abs modes
            clip = types.SimpleNamespace(
                start_sec=2.0, duration_sec=5.0,
                scale=1.0, pos_x=0.5, pos_y=0.5, rotation=0.0, opacity=100.0,
                keyframes={},
            )
            preset = {
                "name": "Test Beat Punch",
                "anchor": "playhead",
                "keyframes": {
                    "scale": [
                        {"dt": 0.0, "v": 1.0, "mode": "mul", "ease": "Punch (Fast Out)"},
                        {"dt": 0.15, "v": 1.25, "mode": "mul", "ease": "Smooth (Ease In-Out)"},
                    ],
                    "rotation": [
                        {"dt": 0.0, "v": 0.0, "mode": "add", "ease": "Linear"},
                        {"dt": 0.15, "v": 5.0, "mode": "add", "ease": "Linear"},
                    ],
                    "opacity": [
                        {"dt": 0.0, "v": 50.0, "mode": "abs", "ease": "Linear"},
                    ],
                },
            }
            written = apply_motion_preset_to_clip(clip, preset, playhead_sec=3.0)
            self.assertEqual(written, 5)
            self.assertAlmostEqual(clip.keyframes["scale"][0]["t"], 1.0, places=3)
            self.assertAlmostEqual(clip.keyframes["scale"][1]["v"], 1.25, places=3)
            self.assertAlmostEqual(clip.keyframes["rotation"][1]["v"], 5.0, places=3)
            self.assertAlmostEqual(clip.keyframes["opacity"][0]["v"], 50.0, places=3)

            # Test bundled font scanning & future-version compatibility flag
            font_zip = Path(td) / "font_future_kit.slicutpack"
            with zipfile.ZipFile(font_zip, "w") as zf:
                zf.writestr("manifest.json", json.dumps({
                    "schema_version": 2,
                    "min_slicut_version": "9.9.0",
                    "id": "future_fonts",
                    "name": "Future & Fonts",
                    "version": "1.0",
                    "tags": ["fonts"],
                }))
                zf.writestr("fonts/Cyber_Bold.ttf", b"dummy_ttf_bytes")
            fkit = km.import_kit_archive(str(font_zip))
            self.assertFalse(fkit["compatible"])
            self.assertEqual(len(fkit["fonts"]), 1)
            self.assertEqual(fkit["fonts"][0]["name"], "Cyber Bold")




class TestV390KitBuilderAndCommunityStore(unittest.TestCase):
    def test_starter_kits_v21_themes_color_presets_and_project_templates(self):
        import tempfile
        from config import SettingsManager
        from kit_manager import KitManager

        with tempfile.TemporaryDirectory() as td:
            km = KitManager(kits_dir=td)
            for sp in km.list_starter_packs():
                kit = km.import_kit_archive(str(sp))
                self.assertEqual(kit["schema_version"], 2)
                self.assertEqual(kit["version"], "2.1")
                self.assertGreaterEqual(len(kit["themes"]), 1)
                self.assertGreaterEqual(len(kit["color_presets"]), 2)
                self.assertGreaterEqual(len(kit["project_templates"]), 1)

            self.assertGreaterEqual(len(km.get_all_enabled_themes()), 3)
            self.assertGreaterEqual(len(km.get_all_enabled_color_presets()), 6)
            self.assertGreaterEqual(len(km.get_all_enabled_project_templates()), 3)

            # Verify SettingsManager merges kit theme palette cleanly
            sm = SettingsManager()
            sm.data["theme"] = "kit"
            sm.data["kit_theme_palette"] = {"bg_main": "#000000", "accent": "#FF1E1E"}
            pal = sm.get_active_palette()
            self.assertEqual(pal["bg_main"], "#000000")
            self.assertEqual(pal["accent"], "#FF1E1E")
            self.assertIn("text", pal)

    def test_kit_builder_export_local_append_and_motion_extract(self):
        import tempfile
        from kit_manager import KitManager, compute_file_sha256, extract_clip_motion_preset

        clip = types.SimpleNamespace(
            keyframes={
                "scale": [{"t": 1.0, "v": 1.0, "ease": "Punch (Fast Out)"}, {"t": 1.2, "v": 1.25, "ease": "Smooth (Ease In-Out)"}],
                "rotation": [{"t": 1.0, "v": 0.0, "ease": "Linear"}, {"t": 1.2, "v": 6.0, "ease": "Linear"}],
            }
        )
        motion = extract_clip_motion_preset(clip, "Hit Zoom")
        self.assertIsNotNone(motion)
        self.assertEqual(motion["keyframes"]["scale"][0]["dt"], 0.0)
        self.assertAlmostEqual(motion["keyframes"]["scale"][1]["dt"], 0.2, places=3)
        self.assertAlmostEqual(motion["keyframes"]["scale"][1]["v"], 1.25, places=3)
        self.assertAlmostEqual(motion["keyframes"]["rotation"][1]["v"], 6.0, places=3)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            km = KitManager(kits_dir=str(td_p / "kits"))
            local = km.create_local_kit("My Personal Kit")
            self.assertTrue(km.append_asset_to_local_kit(local["id"], "motion_presets.json", motion))
            self.assertEqual(len(km.get_all_enabled_motion_presets()), 1)

            # Export full Schema v2 kit with theme, color preset, template, and a dummy SFX file
            dummy_sfx = td_p / "boom.wav"
            dummy_sfx.write_bytes(b"RIFF0000WAVE")
            out_pack = td_p / "full_custom.slicutpack"
            saved = km.export_custom_kit(
                str(out_pack),
                name="Full Custom Pack",
                color="#FF1E1E",
                description="All asset types",
                text_presets=[{"name": "T1"}],
                mograph_templates=[],
                motion_presets=[motion],
                themes=[{"name": "Dark Red", "palette": {"bg_main": "#000000", "accent": "#FF1E1E"}}],
                color_presets=[{"name": "Punch", "values": {"contrast": 20}}],
                project_templates=[{"name": "Shorts", "width": 1080, "height": 1920, "fps": 60, "clips": []}],
                sfx_files=[str(dummy_sfx)],
            )
            self.assertTrue(Path(saved).exists())
            sha = compute_file_sha256(saved)
            self.assertEqual(len(sha), 64)

            reloaded = km.import_kit_archive(saved, allow_overwrite=True)
            self.assertEqual(len(reloaded["themes"]), 1)
            self.assertEqual(len(reloaded["color_presets"]), 1)
            self.assertEqual(len(reloaded["project_templates"]), 1)
            self.assertEqual(len(reloaded["sfx"]), 1)

    def test_community_kits_catalog_validation_sha256_and_status(self):
        import tempfile
        from kit_manager import compute_file_sha256
        from ui.community_kits import (
            get_kit_install_status,
            validate_catalog_data,
            validate_kit_download_url,
            verify_sha256,
        )

        self.assertTrue(validate_kit_download_url("https://github.com/u/r/releases/download/v1/k.slicutpack")[0])
        self.assertFalse(validate_kit_download_url("file:///etc/passwd")[0])

        raw_cat = {
            "kits": [
                {
                    "id": "phonk_v2",
                    "name": "Phonk Pack",
                    "author": "Slikko",
                    "version": "2.2",
                    "tags": ["phonk", "gaming"],
                    "download_url": "https://example.com/phonk.slicutpack",
                    "sha256": "abc123",
                },
                {
                    "id": "bad_scheme",
                    "name": "Bad",
                    "download_url": "ftp://example.com/bad.slicutpack",
                },
            ]
        }
        parsed = validate_catalog_data(raw_cat)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["id"], "phonk_v2")

        installed = [{"id": "phonk_v2", "version": "2.1"}]
        self.assertEqual(get_kit_install_status(parsed[0], installed), "update_available")
        self.assertEqual(get_kit_install_status({"id": "phonk_v2", "version": "2.1"}, installed), "installed")
        self.assertEqual(get_kit_install_status({"id": "new_pack", "version": "1.0"}, installed), "not_installed")

        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "sample.bin"
            f.write_bytes(b"slicut-kit-payload")
            good_sha = compute_file_sha256(f)
            self.assertTrue(verify_sha256(f, good_sha))
            self.assertFalse(verify_sha256(f, "0" * 64))
            self.assertTrue(verify_sha256(f, ""))




class TestV400AutoEditProxiesAndExportPresets(unittest.TestCase):
    def test_kit_builder_amp_escaped_and_transitions_preserved(self):
        import tempfile
        from kit_manager import KitManager

        kb_src = (ROOT / "ui/kit_builder.py").read_text(encoding="utf-8")
        self.assertIn("1. Kit Info && Cover", kb_src)
        self.assertIn("2. Presets, Themes && Templates", kb_src)
        self.assertIn("3. Media, LUTs && Fonts", kb_src)
        self.assertIn("Build && Export .slicutpack...", kb_src)
        self.assertIn("edit_kit_id", kb_src)

        kp_src = (ROOT / "ui/kits_panel.py").read_text(encoding="utf-8")
        self.assertIn("reset_theme_requested", kp_src)
        self.assertIn("edit_kit_requested", kp_src)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            wipe = td_p / "slash.png"
            wipe.write_bytes(b"\x89PNG\r\n\x1a\n0000")
            km = KitManager(kits_dir=str(td_p / "kits"))
            out_pack = td_p / "with_wipes.slicutpack"
            saved = km.export_custom_kit(
                str(out_pack),
                name="Wipe Pack",
                color="#E53935",
                description="Preserves wipes",
                text_presets=[],
                mograph_templates=[],
                transitions=[{"name": "Slash Wipe", "kind": "luma_wipe", "luma_map": str(wipe), "xfade": "wipeleft"}],
            )
            reloaded = km.import_kit_archive(saved, allow_overwrite=True)
            self.assertEqual(len(reloaded["transitions"]), 1)
            self.assertTrue(Path(reloaded["transitions"][0]["luma_map"]).exists())

    def test_auto_beat_detection_and_silence_remover_math(self):
        import numpy as np
        from auto_edit import (
            compute_non_silent_segments,
            detect_beats_from_pcm,
            parse_silencedetect_stderr,
        )

        # Synthetic 120 BPM kick pulses (every 0.5s over 3.0s at 22050 Hz)
        sr = 22050
        pcm = np.zeros(sr * 3, dtype=np.float32)
        for beat_t in (0.5, 1.0, 1.5, 2.0, 2.5):
            i0 = int(beat_t * sr)
            pcm[i0 : i0 + 800] = 0.9
        beats = detect_beats_from_pcm(pcm, sample_rate=sr, sensitivity=0.6, min_gap_sec=0.3)
        self.assertGreaterEqual(len(beats), 4)
        self.assertTrue(any(abs(b - 0.5) < 0.08 for b in beats))
        self.assertTrue(any(abs(b - 1.5) < 0.08 for b in beats))

        # Silence parsing & padding
        fake_stderr = (
            "[silencedetect @ 0x1] silence_start: 1.000\n"
            "[silencedetect @ 0x1] silence_end: 2.200 | silence_duration: 1.200\n"
            "[silencedetect @ 0x1] silence_start: 4.500\n"
            "[silencedetect @ 0x1] silence_end: 5.500 | silence_duration: 1.000\n"
        )
        sils = parse_silencedetect_stderr(fake_stderr, total_dur=7.0)
        self.assertEqual(len(sils), 2)
        keep = compute_non_silent_segments(7.0, sils, pad_sec=0.10)
        self.assertEqual(len(keep), 3)
        self.assertAlmostEqual(keep[0][0], 0.0, places=2)
        self.assertAlmostEqual(keep[0][1], 1.10, places=2)
        self.assertAlmostEqual(keep[1][0], 2.10, places=2)
        self.assertAlmostEqual(keep[1][1], 4.60, places=2)

    def test_keyframeable_volume_and_auto_ducking(self):
        from audio_fx import (
            build_audio_filter_chain,
            evaluate_clip_volume_pct,
            volume_keyframes_to_ffmpeg_expr,
        )
        from auto_edit import compute_ducking_keyframes

        music = types.SimpleNamespace(
            clip_id="m1", start_sec=0.0, duration_sec=10.0, volume=100,
            muted=False, speed=1.0, reversed=False, filepath="/tmp/m.mp3",
            reversed_filepath="", fade_in_sec=0.0, fade_out_sec=0.0,
            audio_fx_stack=[], keyframes={},
        )
        voice = types.SimpleNamespace(clip_id="v1", start_sec=2.0, duration_sec=3.0, muted=False)
        kfs = compute_ducking_keyframes(music, [voice], duck_volume=25.0, ramp_sec=0.25)
        self.assertGreaterEqual(len(kfs), 4)
        music.keyframes["volume"] = kfs

        # Before voice -> 100%, during voice -> 25%, after voice -> 100%
        self.assertAlmostEqual(evaluate_clip_volume_pct(music, 0.5), 100.0, places=1)
        self.assertAlmostEqual(evaluate_clip_volume_pct(music, 3.5), 25.0, places=1)
        self.assertAlmostEqual(evaluate_clip_volume_pct(music, 8.0), 100.0, places=1)

        expr = volume_keyframes_to_ffmpeg_expr(music)
        self.assertIn("if(between(t,", expr)
        flt = build_audio_filter_chain(music)
        self.assertIn(":eval=frame", flt)

    def test_proxy_pipeline_and_export_presets_size_estimation(self):
        import tempfile
        from proxy_manager import ProxyManager, build_proxy_ffmpeg_cmd, proxy_cache_path

        cmd_va = build_proxy_ffmpeg_cmd("/tmp/4k.mp4", "/tmp/p.mp4", target_height=540, encoder_kind="vaapi", vaapi_device="/dev/dri/renderD128")
        self.assertIn("h264_vaapi", cmd_va)
        self.assertIn("-g", cmd_va)
        cmd_sw = build_proxy_ffmpeg_cmd("/tmp/4k.mp4", "/tmp/p.mp4", target_height=540, encoder_kind="libx264")
        self.assertIn("libx264", cmd_sw)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src = td_p / "clip.mp4"
            src.write_bytes(b"original_video_bytes")
            px_dir = td_p / "proxies"
            px_dir.mkdir()
            px_file = proxy_cache_path(str(src), 540, str(px_dir))
            px_file.write_bytes(b"0" * 2048)

            sm = types.SimpleNamespace(data={"proxy_scale": 540, "use_proxy_playback": False, "enable_proxies": True})
            pm = ProxyManager(sm, proxies_dir=str(px_dir))
            # Proxy playback OFF -> returns original
            self.assertEqual(pm.resolve_for_preview(str(src)), str(src))
            # Proxy playback ON -> returns cached proxy
            sm.data["use_proxy_playback"] = True
            self.assertEqual(pm.resolve_for_preview(str(src)), str(px_file))

        # Test Export Presets & Size Estimation directly without requiring Qt
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        start = exp_src.index("EXPORT_PRESETS = [")
        end = exp_src.index("MAX_OPEN_VIDEO_READERS = 3")
        ns = {}
        exec(exp_src[start:end], ns)
        self.assertGreaterEqual(len(ns["EXPORT_PRESETS"]), 8)
        self.assertIn("transparent_webm", ns["EXPORT_PRESET_BY_ID"])
        self.assertIn("gif", ns["EXPORT_PRESET_BY_ID"])
        self.assertIn("audio_mp3", ns["EXPORT_PRESET_BY_ID"])
        self.assertEqual(ns["quality_pct_to_crf"](75), 20)
        mb_hi, _ = ns["estimate_export_size_mb"]("youtube_1080p", 1920, 1080, 30, 60.0, 90)
        mb_lo, _ = ns["estimate_export_size_mb"]("youtube_1080p", 1920, 1080, 30, 60.0, 30)
        self.assertGreater(mb_hi, mb_lo)
        mb_mp3, _ = ns["estimate_export_size_mb"]("audio_mp3", 0, 0, 0, 60.0, 75)
        self.assertGreater(mb_mp3, 1.0)


    def test_v401_marker_toggle_delete_and_clear_all(self):
        tl_src = (ROOT / "ui/timeline.py").read_text(encoding="utf-8")
        self.assertIn("def _hit_marker_index(", tl_src)
        self.assertIn("def remove_marker_at_index(", tl_src)
        self.assertIn("def clear_all_markers(", tl_src)
        self.assertIn("self.btn_clear_markers", tl_src)
        self.assertIn("Delete Marker (", tl_src)
        self.assertIn("Clear All Markers (", tl_src)

        # Verify pure marker toggle / delete / clear math
        start = tl_src.index("    def _hit_marker_index(")
        end = tl_src.index("    def set_pps(")
        block = "\n".join(line[4:] for line in tl_src[start:end].splitlines())
        ns = {}
        exec("class _Dummy:\n" + "\n".join("    " + ln for ln in block.splitlines()), ns)
        Dummy = ns["_Dummy"]
        obj = Dummy()
        obj.markers = []
        obj.playhead_sec = 2.0
        obj.pps = 60.0
        obj.scroll_x_sec = 0.0
        obj.sec_to_x = lambda s: 140.0 + s * 60.0
        obj._undos = 0
        obj.push_undo = lambda: setattr(obj, "_undos", obj._undos + 1)
        obj.state_changed = types.SimpleNamespace(emit=lambda: None)
        obj.update = lambda: None

        obj.add_marker_at_playhead()
        self.assertEqual(obj.markers, [2.0])
        self.assertEqual(obj._undos, 1)
        # Toggle off at same playhead
        obj.add_marker_at_playhead()
        self.assertEqual(obj.markers, [])
        # Add two markers, hit-test and delete one, then clear remaining
        obj.playhead_sec = 5.0
        obj.add_marker_at_playhead()
        obj.playhead_sec = 8.0
        obj.add_marker_at_playhead()
        self.assertEqual(obj._hit_marker_index(obj.sec_to_x(5.0) + 3.0), 0)
        self.assertTrue(obj.remove_marker_at_index(0))
        self.assertEqual(obj.markers, [8.0])
        self.assertEqual(obj.clear_all_markers(), 1)
        self.assertEqual(obj.markers, [])




class TestV402SettingsShortcutsAndExportPolish(unittest.TestCase):
    def test_v402_config_defaults_validation_and_unbound_shortcuts(self):
        import tempfile
        from config import (
            CONFIG,
            SHORTCUT_ACTIONS,
            SHORTCUT_PRESETS,
            SettingsManager,
            clear_cache_dir,
            get_cache_stats,
            get_track_height_px,
        )

        self.assertEqual(CONFIG["APP_VERSION"], "4.2.0")
        self.assertEqual(get_track_height_px("compact"), 42)
        self.assertEqual(get_track_height_px("normal"), 54)
        self.assertEqual(get_track_height_px("tall"), 68)
        self.assertEqual(get_track_height_px("unknown"), 54)

        action_ids = [aid for aid, _ in SHORTCUT_ACTIONS]
        self.assertGreaterEqual(len(action_ids), 44)
        default_preset = SHORTCUT_PRESETS["SliCut Default"]
        for power_act in ("next_marker", "prev_marker", "duplicate_clip", "toggle_proxy", "add_text_clip"):
            self.assertIn(power_act, action_ids)
            self.assertEqual(default_preset.get(power_act, ""), "")

        sm = SettingsManager()
        sm.data["undo_limit"] = 999
        sm.data["proxy_scale"] = 9999
        sm.data["ui_font_scale"] = "invalid"
        sm.data["track_height_mode"] = "invalid"
        sm._validate()
        self.assertEqual(sm.data["undo_limit"], 200)
        self.assertEqual(sm.data["proxy_scale"], 640)
        self.assertEqual(sm.data["ui_font_scale"], "normal")
        self.assertEqual(sm.data["track_height_mode"], "normal")
        self.assertEqual(sm.get_shortcut("next_marker"), "")
        self.assertIn("font-size: 13px;", sm.build_stylesheet())
        sm.data["ui_font_scale"] = "large"
        self.assertIn("font-size: 14px;", sm.build_stylesheet())

        # Cache stats & clear_cache_dir on temp directory
        with tempfile.TemporaryDirectory() as td:
            old_px = CONFIG["PROXIES_DIR"]
            old_gen = CONFIG["GENERATED_DIR"]
            try:
                CONFIG["PROXIES_DIR"] = str(Path(td) / "proxies")
                CONFIG["GENERATED_DIR"] = str(Path(td) / "generated")
                Path(CONFIG["PROXIES_DIR"]).mkdir()
                Path(CONFIG["GENERATED_DIR"]).mkdir()
                (Path(CONFIG["PROXIES_DIR"]) / "p1.mp4").write_bytes(b"a" * 512)
                (Path(CONFIG["GENERATED_DIR"]) / "g1.wav").write_bytes(b"b" * 256)
                st = get_cache_stats()
                self.assertEqual(st["proxies_files"], 1)
                self.assertEqual(st["generated_files"], 1)
                self.assertEqual(st["total_bytes"], 768)
                self.assertEqual(clear_cache_dir("proxies"), 1)
                self.assertEqual(get_cache_stats()["proxies_files"], 0)
                self.assertEqual(get_cache_stats()["generated_files"], 1)
            finally:
                CONFIG["PROXIES_DIR"] = old_px
                CONFIG["GENERATED_DIR"] = old_gen

    def test_v402_settings_and_export_ui_polish_and_wiring(self):
        sd_src = (ROOT / "ui/settings_dialog.py").read_text(encoding="utf-8")
        self.assertIn("Resolution && Aspect Preset:", sd_src)
        self.assertNotIn('"Resolution & Aspect Preset:"', sd_src)
        self.assertIn("TAB_SHORTCUTS = 4", sd_src)
        self.assertIn("TAB_STORAGE = 5", sd_src)
        self.assertIn("self.sidebar.setCurrentRow(self.TAB_SHORTCUTS)", sd_src)
        self.assertIn("self.sc_search", sd_src)
        self.assertIn("self.sc_filter_combo", sd_src)
        self.assertIn("AI Tools (Optional)", sd_src)
        self.assertIn("Reset Paths", sd_src)

        ed_src = (ROOT / "ui/export_dialog.py").read_text(encoding="utf-8")
        self.assertIn("self.btn_adv_toggle", ed_src)
        self.assertIn("self.btn_log_toggle", ed_src)
        self.assertIn("self.adv_panel.setVisible(False)", ed_src)
        self.assertIn("self.log_box.setVisible(False)", ed_src)

        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("def _sync_ai_rail_visibility(", main_src)
        for act in ("next_marker", "prev_marker", "clear_markers", "duplicate_clip", "toggle_proxy", "cycle_preview_quality"):
            self.assertIn(f'"{act}":', main_src)

        tl_src = (ROOT / "ui/timeline.py").read_text(encoding="utf-8")
        self.assertIn("def track_height_px(", tl_src)
        self.assertIn("def next_marker_sec(", tl_src)
        self.assertIn("def prev_marker_sec(", tl_src)
        self.assertIn('self.settings.data.get("undo_limit"', tl_src)





class TestV403PerformanceAndBugFixes(unittest.TestCase):
    def test_playback_scrub_skips_audio_sync_and_shuttle_updates_speed(self):
        pc_src = (ROOT / "playback_controller.py").read_text(encoding="utf-8")
        self.assertIn("SCRUB_COALESCE_MS = 25", pc_src)
        self.assertIn("if fast_scrub and not w.is_playing:", pc_src)
        self.assertIn("def on_playhead_scrub(", pc_src)
        self.assertIn("w.preview.set_interactive_preview(True)", pc_src)
        self.assertIn("w.preview.needs_software_compositor(t)", pc_src)
        self.assertIn("w.preview.needs_overlay_tick(", pc_src)
        self.assertIn("set_playback_speed(", pc_src)
        self.assertIn("update_playhead_only()", pc_src)

        # Runtime behavioral test of sync_preview(fast_scrub=True) skipping audio seeks
        ns = {}
        exec(
            "import time\n"
            "get_icon = lambda *a, **k: None\n"
            "QTimer = None\n"
            + pc_src[pc_src.index("class PlaybackController:"):],
            ns,
        )
        PlaybackController = ns["PlaybackController"]
        calls = {"mpv": 0, "audio": 0}
        clip = types.SimpleNamespace(
            clip_id="v1", media_type="video", filepath="/tmp/a.mp4",
            track_index=0, start_sec=0.0, duration_sec=10.0, speed=1.0,
            muted=False, waveform=[0.5],
        )
        win = types.SimpleNamespace(
            is_playing=False,
            shuttle_rate=1.0,
            timeline=types.SimpleNamespace(
                canvas=types.SimpleNamespace(
                    playhead_sec=2.5,
                    tracks=[{"name": "V1", "type": "video", "visible": True}],
                    clips=[clip],
                )
            ),
            preview=types.SimpleNamespace(
                overlay=types.SimpleNamespace(mpv_active_clip_id=None),
                sync_mpv=lambda *a, **k: calls.__setitem__("mpv", calls["mpv"] + 1),
            ),
            audio_player=types.SimpleNamespace(
                sync_clips=lambda *a, **k: calls.__setitem__("audio", calls["audio"] + 1),
            ),
        )
        ctrl = PlaybackController(win)
        ctrl.sync_preview(force=False, fast_scrub=True)
        self.assertEqual(calls["mpv"], 1)
        self.assertEqual(calls["audio"], 0)
        ctrl.sync_preview(force=True, fast_scrub=False)
        self.assertEqual(calls["mpv"], 2)
        self.assertEqual(calls["audio"], 1)

    def test_async_decoder_per_file_queue_and_timeline_backing_cache(self):
        me_src = (ROOT / "media_engine.py").read_text(encoding="utf-8")
        self.assertIn("_pending_map: OrderedDict", me_src)
        self.assertIn("def set_playback_speed(", me_src)
        self.assertIn("shuttle_rate: float = 1.0", me_src)

        tl_src = (ROOT / "ui/timeline.py").read_text(encoding="utf-8")
        self.assertIn("self._bg_cache: QPixmap | None = None", tl_src)
        self.assertIn("def update_playhead_only(self):", tl_src)
        self.assertIn("self._drag_undo_pushed = False", tl_src)
        self.assertIn("if not self._drag_undo_pushed:", tl_src)
        self.assertIn('self._drag_mode in ("trim_l", "trim_r") and self._drag_undo_pushed', tl_src)

    def test_compositor_vector_cache_chroma_key_orig_key_and_no_double_popin(self):
        comp_src = (ROOT / "compositor.py").read_text(encoding="utf-8")
        self.assertIn("_VECTOR_IMG_CACHE: OrderedDict", comp_src)
        self.assertIn("_VECTOR_IMG_CACHE.clear()", comp_src)
        self.assertIn("def _vector_clip_cache_key(", comp_src)
        self.assertIn("interactive_fast: bool = False", comp_src)
        self.assertIn("(clip.clip_id, orig_key, frame_bucket, idx)", comp_src)
        draw_fn = comp_src[comp_src.index("    def draw_clip("):comp_src.index("    def draw_joined_transition(")]
        self.assertNotIn('getattr(clip, "text_anim", "None") == "Pop-In Bounce"', draw_fn)

    def test_preview_canvas_temperature_dims_cache_and_inspector_debouncing(self):
        pvc_src = (ROOT / "ui/preview_canvas.py").read_text(encoding="utf-8")
        self.assertIn("def _get_media_dims(", pvc_src)
        self.assertIn("def set_interactive_preview(", pvc_src)
        self.assertIn("def needs_software_compositor(", pvc_src)
        self.assertIn("def needs_overlay_tick(", pvc_src)
        self.assertIn("def refresh_mpv_vf_only(", pvc_src)
        self.assertIn('int(gvals.get("temperature", 0) or 0) != 0', pvc_src)
        box_fn = pvc_src[pvc_src.index("    def _clip_screen_box("):pvc_src.index("    def _draw_gizmo(")]
        self.assertNotIn("extract_video_frame(", box_fn)

        ins_src = (ROOT / "ui/inspector.py").read_text(encoding="utf-8")
        self.assertIn("visual_fx_changed = Signal()", ins_src)
        self.assertIn("interactive_drag_changed = Signal(bool)", ins_src)
        self.assertIn("self._speed_debounce", ins_src)
        self.assertIn("self._fx_debounce.timeout.connect(self.visual_fx_changed.emit)", ins_src)
        self.assertIn("def _bind_interactive_slider(", ins_src)

        cg_src = (ROOT / "ui/color_grading.py").read_text(encoding="utf-8")
        self.assertIn("interactive_drag_changed = Signal(bool)", cg_src)

        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("def _on_inspector_visual_fx_changed(", main_src)
        self.assertIn("def _on_color_grading_changed(", main_src)
        self.assertIn("self.playback.on_playhead_scrub(sec, is_scrubbing)", main_src)

    def test_audio_export_temp_cleanup_and_proxy_height_label(self):
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        aud_block = exp_src[exp_src.index('if self.export_preset in ("audio_mp3", "audio_wav"):'):exp_src.index("# Pre-probe unique video files")]
        self.assertIn("finally:", aud_block)
        self.assertIn("shutil.rmtree(tmp_dir, ignore_errors=True)", aud_block)

        sd_src = (ROOT / "ui/settings_dialog.py").read_text(encoding="utf-8")
        self.assertIn('"640p Height (Default)"', sd_src)
        self.assertNotIn('"640px Width (Default)"', sd_src)


class TestV404AudioPlacementGroupsAndTimeline(unittest.TestCase):
    def test_audio_only_extension_and_attached_pic_ignored(self):
        me_src = (ROOT / "media_engine.py").read_text(encoding="utf-8")
        self.assertIn("AUDIO_ONLY_EXTS =", me_src)
        self.assertIn("def is_audio_only_extension(", me_src)
        self.assertIn("attached_pic", me_src)
        self.assertIn('command_async("seek"', me_src)

        ns = {"Path": Path}
        start = me_src.index("AUDIO_ONLY_EXTS =")
        end = me_src.index("_FRAME_CACHE:")
        exec(me_src[start:end], ns)
        is_aud = ns["is_audio_only_extension"]
        self.assertTrue(is_aud("/tmp/cinematic-boom-hq.mp3"))
        self.assertTrue(is_aud("/tmp/voice.WAV"))
        self.assertTrue(is_aud("/tmp/track.m4a"))
        self.assertFalse(is_aud("/tmp/screencast.mp4"))
        self.assertFalse(is_aud("/tmp/cover.png"))

        pio_src = (ROOT / "project_io.py").read_text(encoding="utf-8")
        self.assertIn("is_audio_only_extension", pio_src)
        self.assertIn("audio_pair_keys", pio_src)

    def test_media_bin_double_click_setting_default_off(self):
        from config import SettingsManager
        sm = SettingsManager()
        self.assertFalse(sm.data.get("media_bin_double_click_to_timeline", True))

        sd_src = (ROOT / "ui/settings_dialog.py").read_text(encoding="utf-8")
        self.assertIn("self.chk_bin_dblclick", sd_src)
        self.assertIn('"media_bin_double_click_to_timeline"', sd_src)

        mb_src = (ROOT / "ui/media_bin.py").read_text(encoding="utf-8")
        self.assertIn("media_double_clicked = Signal(str)", mb_src)
        self.assertIn("self.media_double_clicked.emit(val)", mb_src)

        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("def _on_media_bin_double_clicked(", main_src)
        self.assertIn("find_or_create_free_track(", main_src)

    def test_find_or_create_free_track_and_rigid_group_snap_and_batched_waveforms(self):
        tl_src = (ROOT / "ui/timeline.py").read_text(encoding="utf-8")
        self.assertIn("def find_or_create_free_track(", tl_src)
        self.assertIn("painter.drawLines(wf_lines)", tl_src)
        self.assertIn("min_member_start", tl_src)
        self.assertIn("ignore_ids: set | None = None", tl_src)
        self.assertIn("total_delta = max(-min_member_start, new_sec - orig_clip_start)", tl_src)

        s_ov = tl_src.index("    def _has_overlap(")
        e_ov = tl_src.index("    def _resolve_non_overlapping_start(")
        s_ft = tl_src.index("    def find_or_create_free_track(")
        e_ft = tl_src.index("    def _renumber_tracks(")
        s_rn = tl_src.index("    def _renumber_tracks(")
        e_rn = tl_src.index("    def add_track(")

        body = tl_src[s_ov:e_ov] + "\n" + tl_src[s_ft:e_ft] + "\n" + tl_src[s_rn:e_rn]
        ns = {}
        exec("class _DummyTL:\n" + body, ns)
        tl = ns["_DummyTL"]()
        tl.tracks = [
            {"name": "V2", "type": "video", "visible": True, "locked": False},
            {"name": "V1", "type": "video", "visible": True, "locked": False},
            {"name": "A1", "type": "audio", "visible": True, "locked": False},
            {"name": "A2", "type": "audio", "visible": True, "locked": False},
        ]
        tl.clips = [
            types.SimpleNamespace(clip_id="a1", track_index=2, start_sec=0.0, duration_sec=100.0),
        ]
        tl.markers = []
        tl.playhead_sec = 0.0
        tl.pps = 60.0
        tl.snap_enabled = True

        # A1 is occupied at 1.0..6.0 -> should pick A2 (index 3)
        t_idx = tl.find_or_create_free_track("audio", 2, 1.0, 5.0)
        self.assertEqual(t_idx, 3)

        # Now occupy A2 too -> should auto-create A3 (index 4)
        tl.clips.append(types.SimpleNamespace(clip_id="a2", track_index=3, start_sec=0.0, duration_sec=10.0))
        t_idx2 = tl.find_or_create_free_track("audio", 2, 1.0, 5.0)
        self.assertEqual(t_idx2, 4)
        self.assertEqual(tl.tracks[4]["name"], "A3")

        # Snap must ignore groupmates in ignore_ids
        tl.clips.append(types.SimpleNamespace(clip_id="g1", track_index=1, start_sec=5.0, duration_sec=4.0))
        tl.clips.append(types.SimpleNamespace(clip_id="g2", track_index=2, start_sec=5.05, duration_sec=4.0))
        snapped_with_group = tl._snap_time(5.03, ignore_clip=tl.clips[-2], ignore_ids={"g1", "g2"})
        self.assertAlmostEqual(snapped_with_group, 5.03, places=3)





class TestV405NativeDirectExport(unittest.TestCase):
    def _load(self):
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        g_start = exp_src.index("def _grading_to_ffmpeg_filter(")
        g_end = exp_src.index("def build_ffmpeg_export_command(")
        fx_src = (ROOT / "fx_library.py").read_text(encoding="utf-8")
        fx_ns = {"chroma_key_to_ffmpeg": lambda _fx: ""}
        exec(fx_src[fx_src.index("def fx_to_ffmpeg("):fx_src.index("def build_mpv_vf_chain(")], fx_ns)
        start = exp_src.index("def _has_active_grading_dict(")
        end = exp_src.index("class CompositorExportWorker(")
        ns = {"fx_to_ffmpeg": fx_ns["fx_to_ffmpeg"]}
        exec(exp_src[g_start:g_end] + "\n" + exp_src[start:end], ns)
        return ns

    def _clip(self, **kw):
        d = dict(
            clip_id="v1", name="main.mp4", filepath="/tmp/main.mp4",
            track_index=0, start_sec=0.0, duration_sec=20.0, media_type="video",
            source_offset=0.0, orig_duration_sec=20.0, reversed_filepath="",
            pos_x=0.5, pos_y=0.5, scale=1.0, scale_x=1.0, scale_y=1.0,
            crop_left=0.0, crop_right=0.0, crop_top=0.0, crop_bottom=0.0,
            rotation=0.0, opacity=100.0, blend_mode="Normal", keyframes={},
            bg_removed=False, speed=1.0, reversed=False,
            transition_in="None", transition_out="None", transition_dur=0.6,
            transition_in_dur=0.6, transition_out_dur=0.6,
            fx_stack=[], color_grading={}, chroma_key={"enabled": False}, bones=[],
        )
        d.update(kw)
        return types.SimpleNamespace(**d)

    def test_volume_keyframes_stay_on_gpu_direct(self):
        ns = self._load()
        tracks = [{"name": "V1", "type": "video", "visible": True}]
        c = self._clip(keyframes={"volume": [{"t": 0.0, "v": 100.0}, {"t": 5.0, "v": 25.0}]})
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}
        segs = ns["_plan_export_segments"]([c], tracks, 20.0, 30, 1920, 1080, True, {}, probe_map)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["kind"], "gpu_direct")
        self.assertTrue(segs[0]["same_dims"])

    def test_speed_and_crop_build_native_ffmpeg_direct_command(self):
        ns = self._load()
        tracks = [{"name": "V1", "type": "video", "visible": True}]
        c = self._clip(speed=1.5, crop_left=0.1, crop_right=0.1)
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}
        segs = ns["_plan_export_segments"]([c], tracks, 20.0, 30, 1920, 1080, True, {"exposure": 10}, probe_map)
        self.assertEqual(segs[0]["kind"], "ffmpeg_direct")
        cmd = ns["_build_direct_segment_cmd"](
            "/tmp/main.mp4", 0.0, 600, 30, 1920, 1080, "/tmp/out.mp4",
            vaapi_dev="/dev/dri/renderD128", pure_vaapi=False, encoder_kind="vaapi",
            speed=segs[0]["speed"], crop_vals=segs[0]["crop_vals"],
            pad_aspect=segs[0]["pad_aspect"], grade_filter=segs[0]["grade_filter"],
            same_dims=segs[0]["same_dims"], hwaccel_decode=True,
        )
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("setpts=(PTS-STARTPTS)/1.5000", vf)
        self.assertIn("crop=iw*0.8:ih*1.0:iw*0.1000:ih*0.0000", vf)
        self.assertIn("eq=brightness=0.050", vf)
        self.assertIn("hwupload", vf)
        self.assertIn("h264_vaapi", cmd)

    def test_compositor_segments_report_fallback_reason_and_low_queue_depth(self):
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        self.assertIn("frame_queue: queue.Queue = queue.Queue(maxsize=2)", exp_src)
        ns = self._load()
        tracks = [{"name": "V1", "type": "video", "visible": True}]
        c = self._clip(fx_stack=[{"id": "particle_rain", "enabled": True, "intensity": 50}])
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}
        segs = ns["_plan_export_segments"]([c], tracks, 20.0, 30, 1920, 1080, True, {}, probe_map)
        self.assertEqual(segs[0]["kind"], "compositor")
        self.assertEqual(segs[0].get("reason"), "video FX (particle_rain)")





class TestV410FourTierNativeExport(unittest.TestCase):
    def _load(self):
        fx_src = (ROOT / "fx_library.py").read_text(encoding="utf-8")
        fx_ns = {"chroma_key_to_ffmpeg": lambda _fx: ""}
        exec(fx_src[fx_src.index("def fx_to_ffmpeg("):fx_src.index("def build_mpv_vf_chain(")], fx_ns)
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        g_start = exp_src.index("def _grading_to_ffmpeg_filter(")
        g_end = exp_src.index("def build_ffmpeg_export_command(")
        start = exp_src.index("def _has_active_grading_dict(")
        end = exp_src.index("class CompositorExportWorker(")
        ns = {"fx_to_ffmpeg": fx_ns["fx_to_ffmpeg"]}
        exec(exp_src[g_start:g_end] + "\n" + exp_src[start:end], ns)
        return ns

    def _clip(self, **kw):
        d = dict(
            clip_id="v1", name="main.mp4", filepath="/tmp/main.mp4",
            track_index=2, start_sec=0.0, duration_sec=20.0, media_type="video",
            source_offset=0.0, orig_duration_sec=20.0, reversed_filepath="",
            pos_x=0.5, pos_y=0.5, scale=1.0, scale_x=1.0, scale_y=1.0,
            crop_left=0.0, crop_right=0.0, crop_top=0.0, crop_bottom=0.0,
            rotation=0.0, opacity=100.0, blend_mode="Normal", keyframes={},
            bg_removed=False, speed=1.0, reversed=False,
            transition_in="None", transition_out="None", transition_dur=0.6,
            transition_in_dur=0.6, transition_out_dur=0.6,
            fx_stack=[], color_grading={}, chroma_key={"enabled": False}, bones=[],
            text_anim="None",
        )
        d.update(kw)
        return types.SimpleNamespace(**d)

    def test_native_fx_routes_to_ffmpeg_direct_and_builds_filter(self):
        ns = self._load()
        tracks = [{"name": "V1", "type": "video", "visible": True}]
        c = self._clip(track_index=0, fx_stack=[
            {"id": "bw", "enabled": True, "intensity": 100},
            {"id": "vignette", "enabled": True, "intensity": 60},
        ])
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}
        segs = ns["_plan_export_segments"]([c], tracks, 20.0, 30, 1920, 1080, True, {}, probe_map)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["kind"], "ffmpeg_direct")
        self.assertEqual(len(segs[0]["fx_filters"]), 2)

        cmd = ns["_build_direct_segment_cmd"](
            "/tmp/main.mp4", 0.0, 600, 30, 1920, 1080, "/tmp/out.mp4",
            vaapi_dev="/dev/dri/renderD128", pure_vaapi=False, encoder_kind="vaapi",
            fx_filters=segs[0]["fx_filters"], same_dims=True, hwaccel_decode=True,
        )
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("hue=s=0", vf)
        self.assertIn("vignette=PI/4", vf)
        self.assertIn("hwupload", vf)

    def test_static_overlays_route_to_ffmpeg_overlay_and_build_filter_complex(self):
        ns = self._load()
        tracks = [
            {"name": "V3", "type": "video", "visible": True},
            {"name": "V2", "type": "video", "visible": True},
            {"name": "V1", "type": "video", "visible": True},
        ]
        vid = self._clip(clip_id="v1", track_index=2, start_sec=0.0, duration_sec=20.0)
        logo = self._clip(clip_id="img1", media_type="image", filepath="/tmp/logo.png", track_index=1, start_sec=0.0, duration_sec=20.0, scale=0.3)
        title = self._clip(clip_id="txt1", media_type="text", filepath="", track_index=0, start_sec=0.0, duration_sec=20.0, text_anim="None")
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}

        segs = ns["_plan_export_segments"]([vid, logo, title], tracks, 20.0, 30, 1920, 1080, True, {"contrast": 10}, probe_map)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["kind"], "ffmpeg_overlay")
        self.assertEqual(segs[0]["overlay_ids"], ("img1", "txt1"))

        cmd = ns["_build_direct_segment_cmd"](
            "/tmp/main.mp4", 0.0, 600, 30, 1920, 1080, "/tmp/out.mp4",
            vaapi_dev="/dev/dri/renderD128", pure_vaapi=False, encoder_kind="vaapi",
            same_dims=True, overlay_png="/tmp/seg_ov_000.png",
            global_grade_filter=segs[0]["global_grade_filter"],
        )
        self.assertIn("-filter_complex", cmd)
        fg = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("overlay=0:0:shortest=1:format=auto", fg)
        self.assertIn("contrast=1.100", fg)
        self.assertIn("hwupload[vfinal]", fg)
        self.assertIn("-loop", cmd)

    def test_dynamic_overlays_stay_on_compositor(self):
        ns = self._load()
        tracks = [
            {"name": "V2", "type": "video", "visible": True},
            {"name": "V1", "type": "video", "visible": True},
        ]
        vid = self._clip(clip_id="v1", track_index=1, start_sec=0.0, duration_sec=20.0)
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}

        # 1. Animated text (Word-by-Word Pop) -> compositor
        anim_txt = self._clip(clip_id="t1", media_type="text", filepath="", track_index=0, start_sec=0.0, duration_sec=20.0, text_anim="Word-by-Word Pop")
        segs1 = ns["_plan_export_segments"]([vid, anim_txt], tracks, 20.0, 30, 1920, 1080, True, {}, probe_map)
        self.assertEqual(segs1[0]["kind"], "compositor")

        # 2. Screen blend mode overlay -> compositor
        blend_img = self._clip(clip_id="i1", media_type="image", filepath="/tmp/flare.png", track_index=0, start_sec=0.0, duration_sec=20.0, blend_mode="Screen")
        segs2 = ns["_plan_export_segments"]([vid, blend_img], tracks, 20.0, 30, 1920, 1080, True, {}, probe_map)
        self.assertEqual(segs2[0]["kind"], "compositor")

        # 3. Overlay with Particle Rain -> compositor
        rain_img = self._clip(clip_id="i2", media_type="image", filepath="/tmp/star.png", track_index=0, start_sec=0.0, duration_sec=20.0, fx_stack=[{"id": "particle_rain", "enabled": True}])
        segs3 = ns["_plan_export_segments"]([vid, rain_img], tracks, 20.0, 30, 1920, 1080, True, {}, probe_map)
        self.assertEqual(segs3[0]["kind"], "compositor")





class TestV411DirectionalBlurAndMultiGpuZeroCopy(unittest.TestCase):
    def _load_exporter(self):
        fx_src = (ROOT / "fx_library.py").read_text(encoding="utf-8")
        fx_ns = {"chroma_key_to_ffmpeg": lambda _fx: ""}
        exec(fx_src[fx_src.index("def fx_to_ffmpeg("):fx_src.index("def build_mpv_vf_chain(")], fx_ns)
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        g_start = exp_src.index("def _grading_to_ffmpeg_filter(")
        g_end = exp_src.index("def build_ffmpeg_export_command(")
        start = exp_src.index("def _has_active_grading_dict(")
        end = exp_src.index("class CompositorExportWorker(")
        ns = {"fx_to_ffmpeg": fx_ns["fx_to_ffmpeg"]}
        exec(exp_src[g_start:g_end] + "\n" + exp_src[start:end], ns)
        return ns

    def _clip(self, **kw):
        d = dict(
            clip_id="v1", name="main.mp4", filepath="/tmp/main.mp4",
            track_index=0, start_sec=0.0, duration_sec=20.0, media_type="video",
            source_offset=0.0, orig_duration_sec=20.0, reversed_filepath="",
            pos_x=0.5, pos_y=0.5, scale=1.0, scale_x=1.0, scale_y=1.0,
            crop_left=0.0, crop_right=0.0, crop_top=0.0, crop_bottom=0.0,
            rotation=0.0, opacity=100.0, blend_mode="Normal", keyframes={},
            bg_removed=False, speed=1.0, reversed=False,
            transition_in="None", transition_out="None", transition_dur=0.6,
            transition_in_dur=0.6, transition_out_dur=0.6,
            fx_stack=[], color_grading={}, chroma_key={"enabled": False}, bones=[],
            text_anim="None",
        )
        d.update(kw)
        return types.SimpleNamespace(**d)

    def test_directional_speed_blur_uses_planar_avgblur_and_horiz_numpy_blur(self):
        import numpy as np
        fx_src = (ROOT / "fx_library.py").read_text(encoding="utf-8")
        ns = {"chroma_key_to_ffmpeg": lambda _fx: "", "FX_REQUIRING_SOFTWARE_PREVIEW": set()}
        exec(fx_src[fx_src.index("def fx_to_ffmpeg("):], ns)

        ff_dir = ns["fx_to_ffmpeg"]({"id": "dir_blur", "enabled": True, "intensity": 60})
        self.assertIn("format=yuv420p,avgblur=sizeX=", ff_dir)
        self.assertIn(":sizeY=1", ff_dir)
        self.assertNotIn("boxblur", ff_dir)

        mpv_dir = ns["build_mpv_vf_chain"]([{"id": "dir_blur", "enabled": True, "intensity": 60}])
        self.assertIn("lavfi=[format=yuv420p,avgblur=sizeX=", mpv_dir)
        self.assertIn(":sizeY=1]", mpv_dir)

        # Verify _np_horiz_blur_rgba blurs horizontally without bleeding vertically
        comp_src = (ROOT / "compositor.py").read_text(encoding="utf-8")
        h_start = comp_src.index("def _np_horiz_blur_rgba(")
        h_end = comp_src.index("def _load_luma_wipe_map(")
        c_ns = {"np": np}
        exec(comp_src[h_start:h_end], c_ns)
        arr = np.zeros((16, 32, 4), dtype=np.uint8)
        arr[8, 16] = [255, 255, 255, 255]
        out = c_ns["_np_horiz_blur_rgba"](arr, 4)
        self.assertGreater(int(out[8, 14, 0]), 0)   # blurred horizontally
        self.assertEqual(int(out[7, 16, 0]), 0)     # zero vertical bleed

    def test_pure_gpu_vaapi_speed_procamp_sharpness_and_nvidia_cuda_zero_copy(self):
        ns = self._load_exporter()
        tracks = [{"name": "V1", "type": "video", "visible": True}]
        probe_map = {"/tmp/main.mp4": {"width": 1920, "height": 1080}}

        # Speed + Exposure/Contrast + Sharpen -> stays Tier 1 gpu_direct!
        c = self._clip(speed=1.5, fx_stack=[{"id": "sharpen", "enabled": True, "intensity": 50}])
        segs = ns["_plan_export_segments"]([c], tracks, 20.0, 30, 1920, 1080, True, {"exposure": 20, "contrast": 10}, probe_map)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0]["kind"], "gpu_direct")

        va_cmd = ns["_build_direct_segment_cmd"](
            "/tmp/main.mp4", 0.0, 600, 30, 1920, 1080, "/tmp/out.mp4",
            vaapi_dev="/dev/dri/renderD128", pure_vaapi=True, encoder_kind="vaapi",
            speed=segs[0]["speed"], same_dims=True,
            vaapi_grade_filter=segs[0]["vaapi_grade_filter"],
            vaapi_sharpness_filter=segs[0]["vaapi_sharpness_filter"],
        )
        self.assertIn("-hwaccel_output_format", va_cmd)
        vf_va = va_cmd[va_cmd.index("-vf") + 1]
        self.assertIn("setpts=(PTS-STARTPTS)/1.5000", vf_va)
        self.assertIn("procamp_vaapi=b=10.00:c=1.100", vf_va)
        self.assertIn("sharpness_vaapi=sharpness=32", vf_va)

        # NVIDIA CUDA zero-copy command for plain/sped-up video
        cu_cmd = ns["_build_direct_segment_cmd"](
            "/tmp/main.mp4", 0.0, 600, 30, 1920, 1080, "/tmp/out.mp4",
            encoder_kind="nvenc", pure_cuda=True, speed=1.5, same_dims=True,
        )
        self.assertIn("-hwaccel", cu_cmd)
        self.assertIn("cuda", cu_cmd)
        vf_cu = cu_cmd[cu_cmd.index("-vf") + 1]
        self.assertIn("setpts=(PTS-STARTPTS)/1.5000", vf_cu)
        self.assertIn("scale_cuda=format=nv12", vf_cu)
        self.assertIn("h264_nvenc", cu_cmd)





class TestTodo1RealFourTierFFmpegRenders(unittest.TestCase):
    @unittest.skipUnless(
        __import__("shutil").which("ffmpeg") and __import__("shutil").which("ffprobe"),
        "ffmpeg/ffprobe not installed in this environment",
    )
    def test_real_render_all_four_tiers_and_concat_mux_verified_with_ffprobe(self):
        import json
        import subprocess
        import tempfile
        from audio_fx import build_audio_filter_chain

        fx_src = (ROOT / "fx_library.py").read_text(encoding="utf-8")
        fx_ns = {"chroma_key_to_ffmpeg": lambda _fx: ""}
        exec(fx_src[fx_src.index("def fx_to_ffmpeg("):fx_src.index("def build_mpv_vf_chain(")], fx_ns)

        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        g_start = exp_src.index("def _grading_to_ffmpeg_filter(")
        g_end = exp_src.index("def build_ffmpeg_export_command(")
        s_plan = exp_src.index("def _has_active_grading_dict(")
        e_plan = exp_src.index("class CompositorExportWorker(")
        s_aud = exp_src.index("def _premix_audio_tracks(")
        e_aud = exp_src.index("class _SequentialVideoReader")

        ns = {
            "Path": Path,
            "subprocess": subprocess,
            "fx_to_ffmpeg": fx_ns["fx_to_ffmpeg"],
            "build_audio_filter_chain": build_audio_filter_chain,
            "_log": types.SimpleNamespace(warning=lambda *a, **k: None, debug=lambda *a, **k: None),
        }
        exec(
            exp_src[g_start:g_end] + "\n" + exp_src[s_plan:e_plan] + "\n" + exp_src[s_aud:e_aud],
            ns,
        )
        build_cmd = ns["_build_direct_segment_cmd"]
        plan_segs = ns["_plan_export_segments"]
        premix_audio = ns["_premix_audio_tracks"]

        def _probe(mp4_path: Path) -> dict:
            pr = subprocess.run(
                ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(mp4_path)],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(pr.returncode, 0, pr.stderr)
            return json.loads(pr.stdout)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            src_mp4 = td_p / "src_60fps.mp4"
            ov_png = td_p / "overlay.png"

            # Generate a 2s 640x360 @ 60fps source video + 440Hz stereo audio
            gen = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc2=duration=2:size=640x360:rate=60",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2:sample_rate=48000",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k",
                    str(src_mp4),
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(gen.returncode, 0, gen.stderr)

            # Generate a 640x360 RGBA transparent overlay PNG
            gen_ov = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=red@0.4:s=640x360:d=0.1,format=rgba",
                    "-frames:v", "1", str(ov_png),
                ],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(gen_ov.returncode, 0, gen_ov.stderr)

            # --- Tier 1: gpu_direct (exercised via libx264 encoder_kind for CI portability) ---
            seg1 = td_p / "tier1_direct.mp4"
            cmd1 = build_cmd(
                str(src_mp4), 0.0, 24, 24, 640, 360, str(seg1),
                pure_vaapi=False, enc_threads=2, encoder_kind="libx264", crf_val=24, same_dims=True,
            )
            r1 = subprocess.run(cmd1, capture_output=True, text=True, timeout=30)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            info1 = _probe(seg1)
            v1 = [s for s in info1["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual((int(v1["width"]), int(v1["height"])), (640, 360))
            self.assertAlmostEqual(float(info1["format"]["duration"]), 1.0, delta=0.25)

            # --- Tier 2: ffmpeg_direct (fps=24 first + letterbox + film_grain + vignette) ---
            seg2 = td_p / "tier2_fx.mp4"
            fx_list = [
                fx_ns["fx_to_ffmpeg"]({"id": "letterbox", "enabled": True, "intensity": 55}),
                fx_ns["fx_to_ffmpeg"]({"id": "film_grain", "enabled": True, "intensity": 45}),
                fx_ns["fx_to_ffmpeg"]({"id": "vignette", "enabled": True, "intensity": 60}),
            ]
            cmd2 = build_cmd(
                str(src_mp4), 0.0, 24, 24, 640, 360, str(seg2),
                pure_vaapi=False, enc_threads=2, encoder_kind="libx264", crf_val=24,
                same_dims=True, fx_filters=fx_list,
            )
            self.assertIn("fps=24", cmd2[cmd2.index("-vf") + 1])
            r2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=30)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            info2 = _probe(seg2)
            v2 = [s for s in info2["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual((int(v2["width"]), int(v2["height"])), (640, 360))
            self.assertAlmostEqual(float(info2["format"]["duration"]), 1.0, delta=0.25)

            # --- Tier 3: ffmpeg_overlay (base video + baked static PNG overlay) ---
            seg3 = td_p / "tier3_overlay.mp4"
            cmd3 = build_cmd(
                str(src_mp4), 0.0, 24, 24, 640, 360, str(seg3),
                pure_vaapi=False, enc_threads=2, encoder_kind="libx264", crf_val=24,
                same_dims=True, overlay_png=str(ov_png),
            )
            r3 = subprocess.run(cmd3, capture_output=True, text=True, timeout=30)
            self.assertEqual(r3.returncode, 0, r3.stderr)
            info3 = _probe(seg3)
            v3 = [s for s in info3["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual((int(v3["width"]), int(v3["height"])), (640, 360))
            self.assertAlmostEqual(float(info3["format"]["duration"]), 1.0, delta=0.25)

            # --- Tier 4: compositor rawvideo RGB24 stdin pipe + lossless concat + premixed audio mux ---
            seg4 = td_p / "tier4_compositor.mp4"
            comp_cmd = [
                "ffmpeg", "-y", "-loglevel", "warning", "-threads", "2",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "640x360", "-r", "24", "-i", "-",
                "-filter_complex", "[0:v]setsar=1,format=yuv420p[vfinal]",
                "-map", "[vfinal]", "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-g", "48", "-bf", "0",
                "-video_track_timescale", "90000", str(seg4),
            ]
            one_frame = bytes([40, 80, 120]) * (640 * 360)
            with subprocess.Popen(comp_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as p4:
                for _ in range(24):
                    p4.stdin.write(one_frame)
                p4.stdin.close()
                err4 = p4.stderr.read().decode("utf-8", errors="replace")
                self.assertEqual(p4.wait(timeout=30), 0, err4)

            # Premix 4s audio and concat all 4 tier segments losslessly
            mock_aclip = types.SimpleNamespace(
                filepath=str(src_mp4), start_sec=0.0, duration_sec=2.0, source_offset=0.0,
                speed=1.0, reversed=False, reversed_filepath="", volume=100, muted=False,
                fade_in_sec=0.1, fade_out_sec=0.1, audio_fx_stack=[],
            )
            mixed_wav = premix_audio([mock_aclip], 4.0, td_p)
            self.assertIsNotNone(mixed_wav)

            concat_txt = td_p / "concat.txt"
            concat_txt.write_text("\n".join(f"file '{p}'" for p in (seg1, seg2, seg3, seg4)) + "\n", encoding="utf-8")
            final_mp4 = td_p / "final_4tier.mp4"
            mux = subprocess.run(
                [
                    "ffmpeg", "-y", "-loglevel", "warning",
                    "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                    "-i", str(mixed_wav),
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart", "-t", "4.000", str(final_mp4),
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(mux.returncode, 0, mux.stderr)
            finfo = _probe(final_mp4)
            fv = [s for s in finfo["streams"] if s["codec_type"] == "video"]
            fa = [s for s in finfo["streams"] if s["codec_type"] == "audio"]
            self.assertEqual(len(fv), 1)
            self.assertEqual(len(fa), 1)
            self.assertEqual((int(fv[0]["width"]), int(fv[0]["height"])), (640, 360))
            self.assertAlmostEqual(float(finfo["format"]["duration"]), 4.0, delta=0.35)


class TestTodo2And6PreflightQualityAndFxWarnings(unittest.TestCase):
    def test_default_export_quality_and_temp_preflight_check(self):
        import tempfile
        ed_src = (ROOT / "ui/export_dialog.py").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_EXPORT_QUALITY_PCT = 55", ed_src)
        self.assertIn("self.sl_quality.setValue(DEFAULT_EXPORT_QUALITY_PCT)", ed_src)

        # Verify quality 55% maps to CRF/QP 24
        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        q_start = exp_src.index("def quality_pct_to_crf(")
        q_end = exp_src.index("def estimate_export_size_mb(")
        q_ns = {}
        exec(exp_src[q_start:q_end], q_ns)
        self.assertEqual(q_ns["quality_pct_to_crf"](55), 24)

        # Verify Claude's _pick_temp_root() and fps-first patch are preserved intact
        self.assertIn("def _pick_temp_root(", exp_src)
        self.assertIn("STALL_TIMEOUT_SEC = 180.0", exp_src)
        self.assertIn('base_parts.append(f"fps={fps}")', exp_src)

        # Verify run_export_preflight reports temp space info
        p_start = ed_src.index("def run_export_preflight(")
        p_end = ed_src.index("try:\n    from PySide6")
        p_ns = {
            "os": __import__("os"),
            "shutil": __import__("shutil"),
            "Path": Path,
            "MAX_SAFE_REVERSE_SEC": 35.0,
            "_flatten_clips": lambda cs: list(cs),
        }
        exec(ed_src[p_start:p_end], p_ns)
        with tempfile.TemporaryDirectory() as td:
            good_vid = Path(td) / "clip.mp4"
            good_vid.write_bytes(b"ok")
            c = types.SimpleNamespace(
                name="clip.mp4", filepath=str(good_vid), media_type="video",
                track_index=0, start_sec=0.0, duration_sec=5.0,
                reversed=False, reversed_filepath="", speed=1.0,
            )
            res = p_ns["run_export_preflight"]([c], [{"name": "V1", "type": "video", "visible": True}], str(Path(td) / "out.mp4"), {"width": 1920, "height": 1080})
            self.assertFalse(res["errors"])
            self.assertTrue(any("Temp space" in m for m in res["info"]) or any("temp space" in w.lower() for w in res["warnings"]))

    def test_all_fx_names_logged_and_inspector_fx_perf_warning(self):
        fx_src = (ROOT / "fx_library.py").read_text(encoding="utf-8")
        fx_ns = {"chroma_key_to_ffmpeg": lambda _fx: ""}
        exec(fx_src[fx_src.index("MPV_NATIVE_FX_IDS = {"):fx_src.index("def build_mpv_vf_chain(")], fx_ns)

        exp_src = (ROOT / "exporter.py").read_text(encoding="utf-8")
        g_start = exp_src.index("def _grading_to_ffmpeg_filter(")
        g_end = exp_src.index("def build_ffmpeg_export_command(")
        start = exp_src.index("def _has_active_grading_dict(")
        end = exp_src.index("class CompositorExportWorker(")
        e_ns = {"fx_to_ffmpeg": fx_ns["fx_to_ffmpeg"]}
        exec(exp_src[g_start:g_end] + "\n" + exp_src[start:end], e_ns)

        # 3 FX should ALL appear in direct_reason (not truncated to [:2])
        c = types.SimpleNamespace(
            clip_id="v1", name="main.mp4", filepath="/tmp/main.mp4",
            track_index=0, start_sec=0.0, duration_sec=20.0, media_type="video",
            source_offset=0.0, orig_duration_sec=20.0, reversed_filepath="",
            pos_x=0.5, pos_y=0.5, scale=1.0, scale_x=1.0, scale_y=1.0,
            crop_left=0.0, crop_right=0.0, crop_top=0.0, crop_bottom=0.0,
            rotation=0.0, opacity=100.0, blend_mode="Normal", keyframes={},
            bg_removed=False, speed=1.0, reversed=False,
            transition_in="None", transition_out="None", transition_dur=0.6,
            transition_in_dur=0.6, transition_out_dur=0.6,
            fx_stack=[
                {"id": "letterbox", "enabled": True, "intensity": 55},
                {"id": "film_grain", "enabled": True, "intensity": 45},
                {"id": "vignette", "enabled": True, "intensity": 60},
            ],
            color_grading={}, chroma_key={"enabled": False}, bones=[], text_anim="None",
        )
        segs = e_ns["_plan_export_segments"](
            [c], [{"name": "V1", "type": "video", "visible": True}],
            20.0, 24, 1920, 1080, True, {}, {"/tmp/main.mp4": {"width": 1920, "height": 1080}},
        )
        self.assertEqual(segs[0]["kind"], "ffmpeg_direct")
        self.assertEqual(segs[0]["direct_reason"], "fx: letterbox,film_grain,vignette")

        # Test describe_fx_stack_performance() in ui/inspector.py
        ins_src = (ROOT / "ui/inspector.py").read_text(encoding="utf-8")
        fn_s = ins_src.index("_HEAVY_CPU_FX_IDS =")
        fn_e = ins_src.index("class NoWheelFilter(")
        i_ns = {
            "FFMPEG_SAFE_NATIVE_FX_IDS": e_ns["FFMPEG_SAFE_NATIVE_FX_IDS"],
            "MPV_NATIVE_FX_IDS": fx_ns["MPV_NATIVE_FX_IDS"],
        }
        exec(ins_src[fn_s:fn_e], i_ns)
        desc = i_ns["describe_fx_stack_performance"]

        self.assertEqual(desc([]), "")
        self.assertEqual(desc([{"id": "sharpen", "enabled": True}]), "")
        w_cpu = desc([{"id": "vignette", "enabled": True}, {"id": "film_grain", "enabled": True}])
        self.assertIn("CPU FFmpeg filter export", w_cpu)
        self.assertIn("1/2 or 1/4", w_cpu)
        w_py = desc([{"id": "beat_flash", "enabled": True}])
        self.assertIn("Python compositor export", w_py)





class TestTodo4And5VfrWarningAndPinnedPipInstalls(unittest.TestCase):
    def test_vfr_detection_math_and_import_warning_wiring(self):
        me_src = (ROOT / "media_engine.py").read_text(encoding="utf-8")
        s = me_src.index("def _parse_ffprobe_rate(")
        e = me_src.index("def probe_media(")
        ns = {}
        exec(me_src[s:e], ns)
        detect_vfr = ns["detect_vfr_from_stream"]

        # Constant 60 fps -> not VFR
        is_vfr, avg_f, r_f = detect_vfr({"avg_frame_rate": "60/1", "r_frame_rate": "60/1"})
        self.assertFalse(is_vfr)
        self.assertAlmostEqual(avg_f, 60.0, places=2)

        # Standard 29.97 NTSC (30000/1001 vs 30/1 -> 0.1% diff) -> not VFR
        is_vfr_ntsc, _, _ = detect_vfr({"avg_frame_rate": "30000/1001", "r_frame_rate": "30/1"})
        self.assertFalse(is_vfr_ntsc)

        # Phone VFR recording (avg 28.4 fps vs r_frame_rate 60/1) -> VFR!
        is_vfr_phone, avg_p, r_p = detect_vfr({"avg_frame_rate": "142/5", "r_frame_rate": "60/1"})
        self.assertTrue(is_vfr_phone)
        self.assertAlmostEqual(avg_p, 28.4, places=2)
        self.assertAlmostEqual(r_p, 60.0, places=2)

        # Malformed / 0/0 rates handled safely without ZeroDivisionError
        is_vfr_bad, _, _ = detect_vfr({"avg_frame_rate": "0/0", "r_frame_rate": "0/0"})
        self.assertFalse(is_vfr_bad)

        # Wiring in probe_media, main.py, and ui/media_bin.py
        self.assertIn('"is_vfr": is_vfr', me_src)
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("format_vfr_warning(meta)", main_src)
        self.assertIn("VFR Warning:", me_src)
        mb_src = (ROOT / "ui/media_bin.py").read_text(encoding="utf-8")
        self.assertIn("[VFR Warning:", mb_src)

    def test_optional_pip_installs_are_pinned_and_require_confirmation(self):
        ai_src = (ROOT / "ai_engine.py").read_text(encoding="utf-8")
        s = ai_src.index("OPTIONAL_PACKAGE_PINS = {")
        e = ai_src.index("def check_ai_environment(")
        ns = {}
        exec(ai_src[s:e], ns)
        pins = ns["OPTIONAL_PACKAGE_PINS"]
        resolve = ns["resolve_pinned_packages"]

        self.assertIn(">=", pins["piper-tts"])
        self.assertIn("<", pins["piper-tts"])
        self.assertIn(">=", pins["faster-whisper"])
        self.assertIn("<", pins["faster-whisper"])
        self.assertIn(">=", pins["yt-dlp"])
        self.assertIn("<", pins["yt-dlp"])
        self.assertEqual(resolve(["piper-tts", "yt-dlp"]), [pins["piper-tts"], pins["yt-dlp"]])
        self.assertEqual(resolve(["custom-pkg==1.0.0"]), ["custom-pkg==1.0.0"])
        self.assertIn("self.packages = resolve_pinned_packages(packages)", ai_src)

        sd_src = (ROOT / "ui/settings_dialog.py").read_text(encoding="utf-8")
        sd_inst = sd_src[sd_src.index("def _install_pkg("):sd_src.index("def _download_piper_voice(")]
        self.assertIn("resolve_pinned_packages(pkgs)", sd_inst)
        self.assertIn("QMessageBox.question(", sd_inst)
        self.assertIn("pip install --upgrade", sd_inst)

        wd_src = (ROOT / "ui/web_downloader.py").read_text(encoding="utf-8")
        self.assertEqual(wd_src.count('resolve_pinned_packages(["yt-dlp"])'), 2)
        self.assertEqual(wd_src.count('"Install yt-dlp?"'), 2)

        req_src = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("piper-tts>=1.2.0,<2.0.0", req_src)
        self.assertIn("faster-whisper>=1.1.0,<2.0.0", req_src)
        self.assertIn("yt-dlp>=2025.1.0,<2028.0.0", req_src)





class TestTodo7And8LicenseAuditAndHeadlessLaunch(unittest.TestCase):
    def test_license_file_and_starter_kit_asset_licenses(self):
        import json
        import zipfile

        lic_path = ROOT / "LICENSE"
        self.assertTrue(lic_path.exists(), "Missing LICENSE file at repository root")
        lic_txt = lic_path.read_text(encoding="utf-8")
        self.assertIn("MIT License", lic_txt)
        self.assertIn("Permission is hereby granted", lic_txt)

        rm_txt = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("## License", rm_txt)
        self.assertIn("CC0-1.0", rm_txt)

        starter_dir = ROOT / "starter_kits"
        packs = sorted(starter_dir.glob("*.slicutpack"))
        self.assertGreaterEqual(len(packs), 3)
        allowed_licenses = {"CC0-1.0", "CC-BY-4.0", "MIT"}
        for sp in packs:
            with zipfile.ZipFile(sp, "r") as zf:
                names = zf.namelist()
                self.assertIn("manifest.json", names, f"{sp.name} missing manifest.json")
                mf = json.loads(zf.read("manifest.json").decode("utf-8"))
                self.assertIn(mf.get("license"), allowed_licenses, f"{sp.name} has unverified license: {mf.get('license')}")
                self.assertTrue(mf.get("author"), f"{sp.name} missing author")
                # Ensure no unverified third-party font binaries slipped into official starter kits
                font_files = [n for n in names if n.lower().endswith((".ttf", ".otf", ".woff2"))]
                self.assertEqual(font_files, [], f"{sp.name} contains unexpected font files: {font_files}")

    def test_ci_workflow_runs_headless_offscreen_smoke(self):
        wf_path = ROOT / ".github" / "workflows" / "tests.yml"
        self.assertTrue(wf_path.exists())
        wf_txt = wf_path.read_text(encoding="utf-8")
        self.assertIn("QT_QPA_PLATFORM: offscreen", wf_txt)
        self.assertIn("PySide6", wf_txt)
        self.assertIn("libgl1", wf_txt)
        self.assertIn("libegl1", wf_txt)

    @unittest.skipUnless(
        __import__("importlib.util").util.find_spec("PySide6") is not None,
        "PySide6 not installed in this environment",
    )
    def test_headless_qt_window_launch_and_clean_shutdown(self):
        import os
        import subprocess
        import tempfile

        script = (
            "import locale, sys\n"
            "from PySide6.QtWidgets import QApplication\n"
            "import main\n"
            "app = QApplication([])\n"
            "locale.setlocale(locale.LC_NUMERIC, 'C')\n"
            "win = main.SliCutWindow()\n"
            "assert win.timeline is not None\n"
            "assert win.preview is not None\n"
            "assert win.inspector is not None\n"
            "assert win.media_bin is not None\n"
            "assert win.kits_panel is not None\n"
            "app.processEvents()\n"
            "win.close()\n"
            "app.processEvents()\n"
            "print('HEADLESS_SMOKE_OK')\n"
        )
        with tempfile.TemporaryDirectory() as tmp_home:
            env = dict(os.environ)
            env["HOME"] = tmp_home
            env["QT_QPA_PLATFORM"] = "offscreen"
            env["LC_NUMERIC"] = "C"
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Headless launch failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertIn("HEADLESS_SMOKE_OK", proc.stdout)




class TestV420KokoroAndUiPolish(unittest.TestCase):
    def test_kokoro_and_pyav_pins_and_workers(self):
        ai_src = (ROOT / "ai_engine.py").read_text(encoding="utf-8")
        self.assertIn("KOKORO_VOICE_PRESETS", ai_src)
        self.assertIn("class KokoroTTSWorker(", ai_src)
        self.assertIn("class KokoroModelDownloadWorker(", ai_src)
        self.assertIn('"kokoro-onnx":', ai_src)
        self.assertIn('"av": "av>=11.0.0,<19.0.0"', ai_src)

        sd_src = (ROOT / "ui/settings_dialog.py").read_text(encoding="utf-8")
        self.assertIn("self.btn_install_kokoro", sd_src)
        self.assertIn("self.btn_dl_kokoro_models", sd_src)
        self.assertIn("self.kokoro_dir_edit", sd_src)
        self.assertIn('["faster-whisper", "av"]', sd_src)

        req_src = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("kokoro-onnx>=0.4.7,<1.0.0", req_src)
        self.assertIn("av>=11.0.0,<19.0.0", req_src)

    def test_ui_tweaks_ai_subtabs_compact_filters_and_kit_grid(self):
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('tabs.addTab(voice_tab, "Voiceover")', main_src)
        self.assertIn('tabs.addTab(cap_tab, "Captions")', main_src)
        self.assertIn("self.tts_input.setMinimumHeight(180)", main_src)
        self.assertNotIn("Click ▶ to preview • Click effect name to apply", main_src)

        pc_src = (ROOT / "ui/preview_cards.py").read_text(encoding="utf-8")
        self.assertIn("filter_row = QHBoxLayout()", pc_src)
        self.assertIn("filter_row.addWidget(self.search_edit, 1)", pc_src)
        self.assertIn("filter_row.addWidget(self.cat_combo)", pc_src)

        ck_src = (ROOT / "ui/community_kits.py").read_text(encoding="utf-8")
        self.assertIn("class KitGridCard(", ck_src)
        self.assertIn("class ThumbnailBatchWorker(", ck_src)
        self.assertIn("def _open_detail_view(", ck_src)
        self.assertIn("thumbnail_url", ck_src)


if __name__ == "__main__":
    unittest.main()
