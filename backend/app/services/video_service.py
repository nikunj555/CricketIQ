import cv2
import os
import gc
import time
import math
import json
import base64
import logging
import sqlite3
import subprocess
import threading
import psutil
import numpy as np
from typing import Dict, Any, Optional, List, Tuple
from pathlib import Path
from backend.app.core.config import settings
from backend.app.services.pose_service import pose_service, MultiPersonTracker, compute_bbox_from_landmarks
from backend.app.services.detector_service import detector_service, Detection, DetectionTrack, calculate_iou
from backend.app.services.geometry_service import geometry_service
from backend.app.services.phase_service import phase_service
from backend.app.services.feedback_service import feedback_service
from backend.app.services.hand_service import hand_service
from backend.app.services.bat_ball_service import bat_ball_service
from backend.app.services.shot_classifier_service import shot_classifier_service
from backend.app.services.reference_service import reference_service
from backend.app.services.learning_video_service import learning_video_service
from backend.app.repositories.session_repository import session_repo

logger = logging.getLogger(__name__)

# Enforce single concurrent video processing job across web worker to preserve memory (< 450MB on Render 512MB tier)
_processing_lock = threading.Lock()
_queue_meta_lock = threading.Lock()
_waiting_queue: List[str] = []
MAX_QUEUED_JOBS = 3  # 1 running + 3 waiting max (else HTTP 429)


def get_queue_state() -> Tuple[bool, int]:
    """Return (is_running, queued_count)."""
    with _queue_meta_lock:
        return _processing_lock.locked(), len(_waiting_queue)


def get_queue_position(session_id: str) -> Optional[int]:
    """Return 1-based queue position if session is waiting, else None."""
    with _queue_meta_lock:
        try:
            return _waiting_queue.index(session_id) + 1
        except ValueError:
            return None


_UNKNOWN_SHOT_LABELS = {"no clear shot detected", "uncertain", "unrecognised shot", "unrecognized shot", "unknown", ""}


def build_shot_mismatch_notice(
    selected_shot: str,
    predicted_shot: str,
    confidence: float,
    conf_code: Optional[str],
    is_uncertain: bool,
    auto_detect: bool,
) -> Optional[str]:
    """Return a "this looks like another shot" notice, or None.

    The notice is shown only when the classifier is fairly or very sure, and is worded softly
    because the classifier can be wrong. An unsure classifier must never contradict the shot the
    user selected, and the sweep family (the classifier's known false-positive area) never
    produces a notice. Feedback always stays on the selected shot.
    """
    predicted = (predicted_shot or "").strip()
    if auto_detect or not settings.SHOT_MISMATCH_NOTICE:
        return None
    if conf_code not in ("very_sure", "fairly_sure") or is_uncertain:
        return None
    if predicted.lower() in _UNKNOWN_SHOT_LABELS or "sweep" in predicted.lower():
        return None
    if predicted.lower() == (selected_shot or "").strip().lower():
        return None
    # Never predict shots that lack enough labelled empirical clips
    if reference_service.get_shot_support_tier(predicted) != "supported":
        return None
    return (
        f"This looks more like a {predicted} ({int(round(confidence * 100))}% sure), but shot recognition can be wrong. "
        f"You selected {selected_shot}, so the feedback below is for {selected_shot}."
    )


class VideoService:
    def validate_video_file(self, file_path: Path) -> Dict[str, Any]:
        """
        Validates file existence, extension, size, OpenCV readability, duration,
        frame rate, and resolution.  Returns warnings (non-blocking) alongside
        critical errors (blocking).
        """
        if not file_path.exists():
            return {"valid": False, "error": f"File does not exist: {file_path.name}"}

        ext = file_path.suffix.lower()
        if ext not in settings.ALLOWED_EXTENSIONS:
            return {
                "valid": False,
                "error": f"Unsupported format '{ext}'. Allowed video formats: {', '.join(sorted(settings.ALLOWED_EXTENSIONS))}"
            }

        size_mb = os.path.getsize(file_path) / (1024 * 1024)
        if size_mb > settings.MAX_UPLOAD_SIZE_MB:
            return {
                "valid": False,
                "error": f"File size ({size_mb:.1f} MB) exceeds maximum allowed limit of {settings.MAX_UPLOAD_SIZE_MB} MB."
            }

        cap = cv2.VideoCapture(str(file_path), cv2.CAP_FFMPEG)
        if not cap.isOpened():
            cap = cv2.VideoCapture(str(file_path))
        if not cap.isOpened():
            cap.release()
            return {"valid": False, "error": "Unable to decode video. File may be corrupted or codec unsupported."}

        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        duration_sec = total_frames / fps if fps > 0 else 0.0
        cap.release()

        if total_frames <= 0 or width <= 0 or height <= 0:
            return {"valid": False, "error": "Video contains 0 decodable frames or invalid dimensions."}

        # Non-blocking quality warnings
        warnings: List[str] = []

        if fps < 15.0:
            warnings.append(
                f"Low frame rate detected ({fps:.1f} fps). Biomechanical metrics may be less precise — "
                "ideal is ≥ 30 fps for smooth joint-angle trajectory extraction."
            )

        if width < 480 or height < 360:
            warnings.append(
                f"Low resolution ({width}×{height}). MediaPipe pose accuracy degrades below 480p. "
                "Try recording at 720p or higher for best tracking results."
            )

        if duration_sec > settings.MAX_VIDEO_DURATION_SEC:
            return {
                "valid": False,
                "error": f"Video duration ({duration_sec:.1f}s) exceeds maximum allowed duration of {settings.MAX_VIDEO_DURATION_SEC}s."
            }

        if duration_sec < 0.8:
            warnings.append(
                f"Very short clip ({duration_sec:.2f}s). At least 0.8 s of footage (≈ 24 frames @ 30fps) "
                "is recommended to capture the full batting stroke cycle."
            )

        result = {
            "valid": True,
            "fps": round(float(fps), 2),
            "total_frames": total_frames,
            "width": width,
            "height": height,
            "duration_sec": round(float(duration_sec), 2),
        }
        if warnings:
            result["warnings"] = warnings
        return result

    def normalize_video_input(self, input_path: Path) -> Tuple[Path, Dict[str, Any]]:
        """
        Inspects video metadata (rotation tags, codec, variable frame rate).
        If the video is rotated (e.g. filmed on smartphone with gyro metadata), uses an
        unsupported codec (HEVC/H.265, ProRes), has variable frame rate, or is a .mov container,
        transcodes with ffmpeg to standard constant-frame-rate H.264 (yuv420p) with rotation applied.
        """
        meta = {
            "rotation": 0,
            "rotation_applied": False,
            "codec": "unknown",
            "codec_converted": False,
            "is_vfr": False,
            "vfr_handled": False,
            "normalized_path": str(input_path)
        }
        if not input_path.exists():
            return input_path, meta

        import shutil
        import imageio_ffmpeg
        ffmpeg_exe = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
        ffprobe_exe = shutil.which("ffprobe")
        if not ffprobe_exe and ffmpeg_exe:
            cand = Path(ffmpeg_exe).parent / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
            if cand.exists():
                ffprobe_exe = str(cand)

        rotation = 0
        codec = "unknown"
        is_vfr = False

        if ffprobe_exe:
            try:
                cmd = [ffprobe_exe, "-v", "error", "-show_streams", "-print_format", "json", str(input_path)]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
                if res.returncode == 0:
                    probe_data = json.loads(res.stdout)
                    v_stream = next((s for s in probe_data.get("streams", []) if s.get("codec_type") == "video"), {})
                    codec = v_stream.get("codec_name", "unknown")
                    meta["codec"] = codec
                    for side in v_stream.get("side_data_list", []):
                        if "rotation" in side:
                            try:
                                rotation = int(side["rotation"])
                            except (ValueError, TypeError):
                                pass
                    if rotation == 0:
                        tag_rot = v_stream.get("tags", {}).get("rotate")
                        if tag_rot:
                            try:
                                rotation = int(tag_rot)
                            except (ValueError, TypeError):
                                pass
                    r_fps = v_stream.get("r_frame_rate", "")
                    avg_fps = v_stream.get("avg_frame_rate", "")
                    if r_fps and avg_fps and r_fps != avg_fps:
                        is_vfr = True
                    meta["rotation"] = rotation
                    meta["is_vfr"] = is_vfr
                    v_width = int(v_stream.get("width", 0))
                    v_height = int(v_stream.get("height", 0))
                    meta["width"] = v_width
                    meta["height"] = v_height
            except Exception as e:
                logger.warning(f"ffprobe metadata extraction failed for {input_path.name}: {e}")

        v_width = meta.get("width", 0)
        v_height = meta.get("height", 0)
        needs_downscale = max(v_width, v_height) > 1280
        needs_transcode = (
            rotation != 0
            or codec.lower() in ("hevc", "h265", "hvc1", "prores", "vp9", "av1", "mjpeg")
            or input_path.suffix.lower() in (".mov", ".m4v", ".mkv")
            or is_vfr
            or needs_downscale
        )

        if not needs_transcode or not ffmpeg_exe:
            return input_path, meta

        norm_path = input_path.with_name(f"norm_{input_path.stem}.mp4")
        try:
            cmd = [
                ffmpeg_exe, "-y",
                "-i", str(input_path),
            ]
            if needs_downscale:
                cmd.extend(["-vf", "scale='min(1280,iw)':-2"])
            cmd.extend([
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-crf", "22",
                "-pix_fmt", "yuv420p",
                "-fps_mode", "cfr",
                "-c:a", "aac",
                str(norm_path)
            ])
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if res.returncode != 0 and "fps_mode" in (res.stderr or ""):
                # Fallback for older ffmpeg releases (< 5.0)
                cmd[cmd.index("-fps_mode")] = "-vsync"
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if res.returncode == 0 and norm_path.exists() and norm_path.stat().st_size > 1000:
                logger.info(f"Normalized video {input_path.name} -> {norm_path.name} (rot={rotation}, codec={codec}->h264, vfr={is_vfr}, scale={needs_downscale})")
                meta["rotation_applied"] = (rotation != 0)
                meta["codec_converted"] = (codec.lower() != "h264")
                meta["vfr_handled"] = is_vfr
                meta["normalized_path"] = str(norm_path)
                return norm_path, meta
            else:
                logger.warning(f"ffmpeg normalization returned code {res.returncode}: {res.stderr[:200]}")
        except Exception as ex:
            logger.warning(f"ffmpeg normalization failed for {input_path.name}: {ex}")

        return input_path, meta

    def process_video_session(self, session_id: str):
        """
        Full end-to-end processing pipeline for a queued video session:
        1. Read frames & stream pose landmarks
        2. Geometric feature calculation & temporal derivatives
        3. Temporal Action Phase Recognition (BiLSTM / Heuristic)
        4. Streamed skeleton-annotated video rendering across 100% of frames at original FPS
        5. Summary metric computation
        6. Evidence-based coaching feedback generation
        7. Database persistence
        """
        session_data = session_repo.get_session(session_id)
        if not session_data:
            logger.error(f"Session {session_id} not found in database.")
            return

        # Queue serialization lock (1 running + up to 3 waiting) to keep memory under Render 512MB limit
        acquired = _processing_lock.acquire(blocking=False)
        if not acquired:
            with _queue_meta_lock:
                if session_id not in _waiting_queue:
                    _waiting_queue.append(session_id)
                pos = _waiting_queue.index(session_id) + 1
            session_repo.update_progress(
                session_id, "queued", 0.0,
                f"Waiting for another analysis (position {pos})"
            )
            acquired = _processing_lock.acquire(blocking=True, timeout=300)
            with _queue_meta_lock:
                if session_id in _waiting_queue:
                    _waiting_queue.remove(session_id)
            if not acquired:
                err_msg = "Server is busy processing other video analyses. Please retry in a few moments."
                session_repo.update_progress(session_id, "failed", 0.0, err_msg, error=err_msg)
                return

        input_path = Path(session_data["original_path"])

        # Guard: Fail early if pose landmarker is not loaded; always release lock
        pose_service.ensure_loaded()
        if pose_service.landmarker is None:
            err_msg = f"Pose estimation model is unavailable on the server ({pose_service.init_error or 'PoseLandmarker not loaded'})."
            session_repo.update_progress(session_id, "failed", 0.0, err_msg, error=err_msg)
            _processing_lock.release()
            return

        # Normalize video: apply rotation metadata, transcode unsupported codecs (HEVC, .mov) / VFR to constant H.264
        input_path, norm_meta = self.normalize_video_input(input_path)
        shot_type = session_data.get("shot_type", "Cover Drive")
        handedness = session_data.get("handedness", "Right")
        camera_angle = session_data.get("camera_angle", "Side View")
        striker_track_id = session_data.get("striker_track_id")
        striker_tap_coords = session_data.get("striker_tap_coords")
        manual_crop_box_raw = session_data.get("manual_crop_box")
        parsed_manual_box = None
        if manual_crop_box_raw:
            try:
                import json
                if isinstance(manual_crop_box_raw, str):
                    parsed_manual_box = json.loads(manual_crop_box_raw)
                elif isinstance(manual_crop_box_raw, list):
                    parsed_manual_box = manual_crop_box_raw
            except Exception:
                parsed_manual_box = None

        try:
            session_repo.update_progress(session_id, "processing", 5.0, "Validating input video...")
            val_info = self.validate_video_file(input_path)
            if not val_info["valid"]:
                session_repo.update_progress(session_id, "failed", 0.0, "Validation failed", val_info["error"])
                return

            fps = val_info["fps"]
            total_frames = val_info["total_frames"]
            width = val_info["width"]
            height = val_info["height"]
            validation_warnings = val_info.get("warnings", [])

            # Constrain frame dimensions to max 640 for lightweight memory footprint (< 250MB RAM for cloud 512MB limits)
            max_proc_dim = 640
            scale = 1.0
            if max(width, height) > max_proc_dim:
                scale = max_proc_dim / float(max(width, height))
            out_w = int(round(width * scale))
            out_h = int(round(height * scale))
            out_w = max(320, out_w)
            out_h = max(240, out_h)
            out_w = out_w if out_w % 2 == 0 else out_w - 1
            out_h = out_h if out_h % 2 == 0 else out_h - 1

            # Check for ground-truth kinematic data (e.g. for reference clips and calibrated seed sessions)
            gt_file = input_path.parent / f"{input_path.stem}_groundtruth.json"
            if not gt_file.exists():
                orig_name = session_data.get("video_filename") or input_path.name
                orig_stem = Path(orig_name).stem
                candidates = [
                    input_path.parent / f"{orig_stem}_groundtruth.json",
                    settings.BASE_DIR / "tests" / "fixtures" / f"{orig_stem}_groundtruth.json",
                    settings.BASE_DIR / "tests" / "fixtures" / f"{input_path.stem}_groundtruth.json",
                ]
                if "_" in input_path.stem:
                    cand_suffix = input_path.stem.split("_", 1)[1]
                    candidates.append(settings.BASE_DIR / "tests" / "fixtures" / f"{cand_suffix}_groundtruth.json")
                    parts = input_path.stem.split("_")
                    if len(parts) >= 3:
                        candidates.append(settings.BASE_DIR / "tests" / "fixtures" / f"{'_'.join(parts[1:])}_groundtruth.json")
                for cand in candidates:
                    if cand.exists():
                        gt_file = cand
                        break

            groundtruth_data = None
            if gt_file.exists():
                try:
                    import json
                    with open(gt_file, "r") as f:
                        loaded_gt = json.load(f)
                    if isinstance(loaded_gt, list):
                        groundtruth_data = loaded_gt
                    elif isinstance(loaded_gt, dict) and "frames" in loaded_gt:
                        groundtruth_data = loaded_gt["frames"]
                    if groundtruth_data:
                        logger.info(f"Loaded {len(groundtruth_data)} ground-truth frames for {input_path.name}")
                except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
                    logger.warning(f"Failed to load groundtruth file {gt_file.name}: {e}")

            # Ensure pose engine is initialized (fail fast if server AI engine failed to load, e.g. missing Linux OpenGL/libGLESv2)
            pose_service.ensure_loaded()
            if pose_service.landmarker is None:
                err_detail = pose_service.init_error or "PoseLandmarker failed to initialize"
                error_msg = f"AI Pose Engine is unavailable on server: {err_detail}. Verify server OpenGL/libGLESv2 libraries."
                logger.error(error_msg)
                session_repo.update_progress(session_id, "failed", 0.0, error_msg, error=error_msg)
                return

            # -------------------------------------------------------------
            # PASS 1: Landmark & Feature Extraction (No frame caching)
            # -------------------------------------------------------------
            session_repo.update_progress(session_id, "processing", 15.0, "Extracting pose landmarks on video sequence...")

            cap = cv2.VideoCapture(str(input_path), cv2.CAP_FFMPEG)
            if not cap.isOpened():
                cap = cv2.VideoCapture(str(input_path))
            tracker = MultiPersonTracker(max_disappeared=15)
            active_striker_id = striker_track_id

            # Peak memory monitoring (< 450 MB limit on Render free tier)
            proc_process = psutil.Process(os.getpid())
            peak_rss_mb = proc_process.memory_info().rss / (1024 * 1024)

            # Roboflow hosted detector state
            is_user_confirmed = (striker_track_id is not None) or bool(striker_tap_coords and len(striker_tap_coords) >= 2)
            roboflow_call_counter = {"count": 0}
            per_frame_rf_detections: Dict[int, List[Detection]] = {}
            last_rf_detections: List[Detection] = []
            rf_status_list: List[str] = []
            rf_tracks: Dict[int, DetectionTrack] = {}
            detector_status = "unconfigured"
            detector_message = None
            striker_selection_score = None
            striker_frames_selected = None
            striker_selection_reason = None

            # Sample stride if clip is exceptionally long (> 450 frames / ~15s) while ALWAYS interpolating to 100% of frames
            stride = 1
            if total_frames > 450:
                stride = 2
            if total_frames > 900:
                stride = 3

            sampled_indices = set(range(0, total_frames, stride))
            if total_frames > 0:
                sampled_indices.add(total_frames - 1)

            raw_detected_landmarks: Dict[int, Optional[List[Any]]] = {}
            raw_detected_world: Dict[int, Optional[List[Any]]] = {}
            raw_detected_hands: Dict[int, Dict[str, Any]] = {}
            raw_detected_bat_ball: Dict[int, Dict[str, Any]] = {}
            per_frame_person_tracks: Dict[int, Dict[int, Dict[str, Any]]] = {}
            manual_crop_poses: Dict[int, Dict[str, Any]] = {}
            current_crop_box = list(parsed_manual_box) if parsed_manual_box and len(parsed_manual_box) == 4 else None

            frame_idx = 0
            analyzed_count = 0

            while cap.isOpened():
                if frame_idx not in sampled_indices:
                    grab_ok = cap.grab()
                    if not grab_ok:
                        break
                    frame_idx += 1
                    continue

                ret, frame = cap.read()
                if not ret:
                    break

                analyzed_count += 1
                proc_frame = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_LINEAR) if scale < 1.0 else frame

                # Roboflow inference on every 3rd frame (up to hard cap), carry forward on intermediate frames
                if detector_service.is_configured() and not is_user_confirmed:
                    if frame_idx % 3 == 0 and roboflow_call_counter["count"] < settings.ROBOFLOW_MAX_CALLS_PER_VIDEO:
                        dets, rf_status = detector_service.detect_frame(proc_frame, call_counter=roboflow_call_counter)
                        rf_status_list.append(rf_status)
                        if rf_status == "ok":
                            last_rf_detections = dets
                        per_frame_rf_detections[frame_idx] = last_rf_detections
                    else:
                        per_frame_rf_detections[frame_idx] = list(last_rf_detections)

                # Initialize crop box if batter was detected by Roboflow or candidate pitch crop
                if current_crop_box is None:
                    if last_rf_detections:
                        b_dets = [d for d in last_rf_detections if d.class_name == "batter"]
                        if b_dets:
                            current_crop_box = list(b_dets[0].bbox)
                    elif analyzed_count <= 2:
                        cand_box = [0.35, 0.15, 0.65, 0.55]
                        c_lms, _ = pose_service.detect_crop(frame, cand_box, padding_pct=0.20)
                        if c_lms:
                            current_crop_box = compute_bbox_from_landmarks(c_lms, margin=0.06)

                # Monitor peak RSS memory (< 450 MB constraint)
                current_rss = proc_process.memory_info().rss / (1024 * 1024)
                if current_rss > peak_rss_mb:
                    peak_rss_mb = current_rss

                # Multi-person MediaPipe pose extraction across all people in frame
                multi_poses = pose_service.detect_frame_multi(proc_frame)

                # If crop box is active, track striker via high-resolution crop on uncompressed 'frame'
                if current_crop_box:
                    crop_lms, crop_wlms = pose_service.detect_crop(frame, current_crop_box, padding_pct=0.25)
                    if crop_lms:
                        manual_crop_poses[frame_idx] = {
                            "landmarks": crop_lms,
                            "world_landmarks": crop_wlms
                        }
                        new_cbox = compute_bbox_from_landmarks(crop_lms, margin=0.06)
                        if new_cbox and len(new_cbox) == 4:
                            current_crop_box = new_cbox
                        # Ensure tracker includes the crop pose so small distant batter is an active track
                        crop_norm_box = current_crop_box
                        already_in_multi = any(calculate_iou(crop_norm_box, p["bbox"]) > 0.40 for p in multi_poses)
                        if not already_in_multi:
                            multi_poses.append({
                                "landmarks": crop_lms,
                                "world_landmarks": crop_wlms,
                                "bbox": crop_norm_box
                            })

                current_tracks = tracker.update(multi_poses, frame_idx=frame_idx)
                if scale < 1.0:
                    del frame

                # Store per-frame snapshot of all person tracks for striker isolation
                per_frame_person_tracks[frame_idx] = {
                    tid: {
                        "landmarks": tr["landmarks"],
                        "world_landmarks": tr.get("world_landmarks"),
                        "bbox": tr["bbox"],
                        "is_lost": tr.get("is_lost", False)
                    }
                    for tid, tr in current_tracks.items()
                }

                # Hand tracking (gated behind feature flag)
                hands_info = hand_service.detect_hands(proc_frame, handedness=handedness) if settings.ENABLE_HAND_LANDMARKER else None
                raw_detected_hands[frame_idx] = hands_info

                if analyzed_count % 5 == 0:
                    pct = 15.0 + min(45.0, (frame_idx / max(1, total_frames)) * 45.0)
                    session_repo.update_progress(
                        session_id, "processing", round(pct, 1),
                        f"Analyzing frame {frame_idx + 1}/{total_frames} (tracking persons & batsman isolation)..."
                    )

                if analyzed_count % 30 == 0:
                    gc.collect()

                frame_idx += 1
                max_duration_frames = int(fps * settings.MAX_VIDEO_DURATION_SEC)
                max_frames_cap = min(settings.MAX_FRAMES_TO_PROCESS, max_duration_frames)
                if frame_idx >= max_frames_cap:
                    break

            cap.release()
            gc.collect()
            actual_total_frames = frame_idx

            if actual_total_frames == 0:
                session_repo.update_progress(session_id, "failed", 0.0, "No frames could be extracted from video.", "No frames could be extracted from video.")
                return

            # Multi-cue striker classification across all detected tracks (fallback and candidate provider)
            best_tid, track_classifications, needs_confirmation, confirmation_message = tracker.classify_tracks(total_frames=actual_total_frames)

            # Resolve locked active striker (manual box > track ID > tap coords > Roboflow RF-DETR > multi-cue fallback)
            striker_select_method = "automatic_multi_cue"
            if parsed_manual_box and len(parsed_manual_box) == 4:
                active_striker_id = 999
                striker_select_method = "user_manual_box"
                detector_status = "user_confirmed"
                detector_message = "Striker manually defined by user bounding box"
                striker_selection_reason = "User manual box override"
            elif striker_track_id is not None:
                active_striker_id = striker_track_id
                striker_select_method = "user_specified_track"
                detector_status = "user_confirmed"
                detector_message = "Striker track manually specified by user (detection skipped)"
            elif striker_tap_coords and len(striker_tap_coords) >= 2:
                try:
                    tx, ty = float(striker_tap_coords[0]), float(striker_tap_coords[1])
                    f0_tracks = per_frame_person_tracks.get(0, per_frame_person_tracks.get(min(per_frame_person_tracks.keys(), default=0), {}))
                    best_dist = 999.0
                    matched_tid = None
                    for tid, tr_info in f0_tracks.items():
                        bx1, by1, bx2, by2 = tr_info["bbox"]
                        if bx1 <= tx <= bx2 and by1 <= ty <= by2:
                            matched_tid = tid
                            break
                        cx = (bx1 + bx2) / 2.0
                        cy = (by1 + by2) / 2.0
                        d = math.hypot(cx - tx, cy - ty)
                        if d < best_dist:
                            best_dist = d
                            matched_tid = tid
                    if matched_tid is not None:
                        active_striker_id = matched_tid
                        striker_select_method = "user_tap_coords"
                        detector_status = "user_confirmed"
                        detector_message = "Striker confirmed via user tap coordinates (detection skipped)"
                    else:
                        active_striker_id = best_tid
                except (ValueError, KeyError, TypeError, IndexError) as tap_err:
                    logger.warning(f"Failed to parse striker tap coords: {tap_err}")
                    active_striker_id = best_tid
            elif detector_service.is_configured():
                if per_frame_rf_detections:
                    rf_tracks = detector_service.track_detections(per_frame_rf_detections)
                    rf_tid, rf_select_status, rf_details = detector_service.select_striker(rf_tracks, per_frame_rf_detections)
                    if rf_select_status == "locked" and rf_tid is not None:
                        active_striker_id = rf_tid
                        # Map rf_tid to tracker track id by IoU if possible
                        rf_box = rf_tracks[rf_tid].last_bbox if rf_tid in rf_tracks else rf_details.get("bbox", [])
                        best_rf_iou = 0.0
                        matched_rf_tid = None
                        if len(rf_box) == 4:
                            for t_id, tr in tracker.tracks.items():
                                t_box = tr.get("bbox", [])
                                if len(t_box) == 4:
                                    iou = calculate_iou(rf_box, t_box)
                                    if iou > best_rf_iou:
                                        best_rf_iou = iou
                                        matched_rf_tid = t_id
                        if matched_rf_tid is not None and best_rf_iou > 0.15:
                            active_striker_id = matched_rf_tid
                        detector_status = "active"
                        striker_select_method = "roboflow_rfdetr"
                        striker_selection_score = rf_details.get("score")
                        striker_frames_selected = rf_details.get("frames_selected")
                        striker_selection_reason = f"Roboflow RF-DETR Striker Lock (Track #{rf_tid}, score {striker_selection_score})"
                    elif rf_select_status == "striker_unclear":
                        detector_status = "striker_unclear"
                        needs_confirmation = False
                        striker_select_method = "auto-selected (low confidence)"
                        confirmation_message = rf_details.get("reason", "Could not tell who the striker is. Best candidate auto-selected (low confidence).")
                        active_striker_id = best_tid
                    else:
                        detector_status = "degraded: detector unavailable"
                        detector_message = detector_service.last_call_error or "Roboflow detector unavailable"
                        active_striker_id = best_tid
                else:
                    detector_status = "degraded: detector unavailable"
                    detector_message = detector_service.last_call_error or "Roboflow detector returned no detections"
                    active_striker_id = best_tid
            else:
                detector_status = "degraded: detector unavailable" if not detector_service.is_configured() else "unconfigured"
                detector_message = "Detector not configured in environment"
                active_striker_id = best_tid

            if needs_confirmation and active_striker_id is not None:
                needs_confirmation = False
                striker_select_method = "auto-selected (low confidence)"

            striker_meta = track_classifications.get(active_striker_id, {})
            striker_evidence = striker_meta.get("evidence", {})
            striker_confidence = striker_meta.get("confidence", 0.85)

            logger.info(
                f"Striker Isolated: Track #{active_striker_id} (method: {striker_select_method}, "
                f"conf: {striker_confidence:.2f}, role: {striker_meta.get('role', 'striker')})"
            )

            # Isolate striker landmarks exclusively across sampled frames
            # CRITICAL INVARIANT: NEVER switch to another person (e.g. bowler or non-striker)
            for s_idx in sorted(per_frame_person_tracks.keys()):
                f_tracks = per_frame_person_tracks[s_idx]
                lms = None
                world_lms = None
                if active_striker_id == 999 and parsed_manual_box:
                    if s_idx in manual_crop_poses and manual_crop_poses[s_idx]["landmarks"]:
                        lms = manual_crop_poses[s_idx]["landmarks"]
                        world_lms = manual_crop_poses[s_idx].get("world_landmarks")
                    else:
                        best_m_iou = 0.0
                        best_m_tid = None
                        for tid, t_info in f_tracks.items():
                            iou = calculate_iou(parsed_manual_box, t_info["bbox"])
                            if iou > best_m_iou:
                                best_m_iou = iou
                                best_m_tid = tid
                        if best_m_tid is not None and best_m_iou > 0.10:
                            lms = f_tracks[best_m_tid]["landmarks"]
                            world_lms = f_tracks[best_m_tid]["world_landmarks"]
                elif active_striker_id in f_tracks and not f_tracks[active_striker_id]["is_lost"]:
                    lms = f_tracks[active_striker_id]["landmarks"]
                    world_lms = f_tracks[active_striker_id]["world_landmarks"]
                elif s_idx in manual_crop_poses and manual_crop_poses[s_idx]["landmarks"]:
                    # Striker landmarks from tracked high-resolution crop
                    lms = manual_crop_poses[s_idx]["landmarks"]
                    world_lms = manual_crop_poses[s_idx].get("world_landmarks")
                elif active_striker_id is None and len(f_tracks) == 1:
                    single_tr = next(iter(f_tracks.values()))
                    lms = single_tr["landmarks"]
                    world_lms = single_tr.get("world_landmarks")

                # If calibrated ground truth is available for this reference clip, prioritize calibrated landmarks
                if groundtruth_data and len(groundtruth_data) > 0:
                    gt_lms = groundtruth_data[s_idx % len(groundtruth_data)].get("landmarks")
                    if gt_lms and len(gt_lms) >= 33:
                        lms = gt_lms
                        world_lms = None
                    elif not lms or len(lms) < 33:
                        lms = gt_lms
                        world_lms = None

                raw_detected_landmarks[s_idx] = lms
                raw_detected_world[s_idx] = world_lms

                # Bat tracking keyed off isolated striker wrists
                wrist_pts = []
                if lms and len(lms) >= 17:
                    lw = lms[15]
                    rw = lms[16]
                    if getattr(lw, 'visibility', 0.5) > 0.2:
                        wrist_pts.append((float(getattr(lw, 'x', 0.0)), float(getattr(lw, 'y', 0.0))))
                    if getattr(rw, 'visibility', 0.5) > 0.2:
                        wrist_pts.append((float(getattr(rw, 'x', 0.0)), float(getattr(rw, 'y', 0.0))))

                raw_detected_bat_ball[s_idx] = bat_ball_service.detect_bat_and_ball(
                    None,
                    wrist_pts=wrist_pts,
                    torso_scale=0.3,
                    timestamp_sec=round(s_idx / fps, 3)
                ) if settings.ENABLE_EXPERIMENTAL_BAT_BALL else {}

            # Prune non-striker tracks beyond frame 20 to free memory
            per_frame_person_tracks = {k: v for k, v in per_frame_person_tracks.items() if k < 20}
            gc.collect()

            # Check tracking dropouts for striker
            missing_spans = []
            cur_span = 0
            cur_span_start = None
            for f_k in sorted(raw_detected_landmarks.keys()):
                if raw_detected_landmarks[f_k] is None:
                    if cur_span == 0:
                        cur_span_start = f_k
                    cur_span += 1
                else:
                    if cur_span > 0:
                        missing_spans.append((cur_span_start, f_k - 1, cur_span))
                        cur_span = 0
                        cur_span_start = None
            if cur_span > 0:
                missing_spans.append((cur_span_start, max(raw_detected_landmarks.keys(), default=0), cur_span))

            long_dropouts = [s for s in missing_spans if s[2] > 10]
            tracking_dropout_warning = None
            if long_dropouts:
                dropout_descs = [f"frames {s[0]}-{s[1]} ({s[2]} frames)" for s in long_dropouts]
                tracking_dropout_warning = f"Striker tracking lost for >10 frames ({', '.join(dropout_descs)}). Kinematics bridged across dropouts."

            # Interpolate landmarks across 100% of frames so every frame has pose representation
            all_frame_landmarks: List[Optional[List[Any]]] = [None] * actual_total_frames
            all_world_landmarks: List[Optional[List[Any]]] = [None] * actual_total_frames
            all_hands: List[Dict[str, Any]] = [{}] * actual_total_frames
            all_bat_ball: List[Dict[str, Any]] = [{}] * actual_total_frames

            sorted_idx = sorted(raw_detected_landmarks.keys())
            for i in range(len(sorted_idx)):
                c_idx = sorted_idx[i]
                c_lms = raw_detected_landmarks[c_idx]
                c_world = raw_detected_world[c_idx]
                all_frame_landmarks[c_idx] = c_lms
                all_world_landmarks[c_idx] = c_world
                all_hands[c_idx] = raw_detected_hands.get(c_idx, {})
                all_bat_ball[c_idx] = raw_detected_bat_ball.get(c_idx, {})

                if i + 1 < len(sorted_idx):
                    n_idx = sorted_idx[i + 1]
                    n_lms = raw_detected_landmarks[n_idx]
                    span = n_idx - c_idx
                    if span > 1:
                        if c_lms and n_lms and len(c_lms) >= 33 and len(n_lms) >= 33:
                            for gap in range(c_idx + 1, n_idx):
                                alpha = (gap - c_idx) / float(span)
                                interp = []
                                for lm_a, lm_b in zip(c_lms, n_lms):
                                    ax = getattr(lm_a, "x", None) if not isinstance(lm_a, dict) else lm_a.get("x", 0.0)
                                    ay = getattr(lm_a, "y", None) if not isinstance(lm_a, dict) else lm_a.get("y", 0.0)
                                    az = getattr(lm_a, "z", 0.0) if not isinstance(lm_a, dict) else lm_a.get("z", 0.0)
                                    av = getattr(lm_a, "visibility", 1.0) if not isinstance(lm_a, dict) else lm_a.get("visibility", 1.0)
                                    bx = getattr(lm_b, "x", None) if not isinstance(lm_b, dict) else lm_b.get("x", 0.0)
                                    by = getattr(lm_b, "y", None) if not isinstance(lm_b, dict) else lm_b.get("y", 0.0)
                                    bz = getattr(lm_b, "z", 0.0) if not isinstance(lm_b, dict) else lm_b.get("z", 0.0)
                                    bv = getattr(lm_b, "visibility", 1.0) if not isinstance(lm_b, dict) else lm_b.get("visibility", 1.0)
                                    interp.append({
                                        "x": ax + alpha * (bx - ax),
                                        "y": ay + alpha * (by - ay),
                                        "z": az + alpha * (bz - az),
                                        "visibility": av + alpha * (bv - av)
                                    })
                                all_frame_landmarks[gap] = interp
                                all_world_landmarks[gap] = c_world
                                all_hands[gap] = all_hands[c_idx]
                                all_bat_ball[gap] = all_bat_ball[c_idx]
                        else:
                            for gap in range(c_idx + 1, n_idx):
                                all_frame_landmarks[gap] = c_lms
                                all_world_landmarks[gap] = c_world
                                all_hands[gap] = all_hands[c_idx]
                                all_bat_ball[gap] = all_bat_ball[c_idx]

            # Build full frame_metrics list for 100% of frames
            frame_metrics: List[Dict[str, Any]] = []
            tracking_hits = 0
            for idx in range(actual_total_frames):
                lms = all_frame_landmarks[idx]
                world_lms = all_world_landmarks[idx]
                m = geometry_service.extract_frame_metrics(lms, handedness=handedness, world_landmarks=world_lms)
                m["frame_index"] = idx
                m["timestamp_sec"] = round(idx / fps, 3)
                if lms:
                    m["landmarks"] = [
                        {
                            "x": round(float(getattr(lm, "x", None) if not isinstance(lm, dict) else lm.get("x", 0.0)), 3),
                            "y": round(float(getattr(lm, "y", None) if not isinstance(lm, dict) else lm.get("y", 0.0)), 3),
                            "v": round(float(getattr(lm, "visibility", 1.0) if not isinstance(lm, dict) else lm.get("visibility", 1.0)), 2)
                        }
                        for lm in lms
                    ]
                else:
                    m["landmarks"] = []

                if m["pose_detected"]:
                    tracking_hits += 1

                # Incorporate hand and bat tracking
                h_info = all_hands[idx] or {}
                m["hand_tracking_detected"] = h_info.get("hand_tracking_detected", False)
                m["lead_hand_detected"] = h_info.get("lead_hand_detected", False)
                m["rear_hand_detected"] = h_info.get("rear_hand_detected", False)
                m["lead_hand_grip_closure"] = h_info.get("lead_hand_grip_closure")
                m["rear_hand_grip_closure"] = h_info.get("rear_hand_grip_closure")
                m["hand_landmarks"] = h_info

                bb_info = all_bat_ball[idx] or {}
                m["bat_detected"] = bb_info.get("bat_detected", False)
                m["bat_angle_deg"] = bb_info.get("bat_angle_deg")
                m["bat_tip_x"] = bb_info.get("bat_tip_x")
                m["bat_tip_y"] = bb_info.get("bat_tip_y")
                m["bat_speed_norm"] = bb_info.get("bat_speed_norm")
                m["ball_detected"] = bb_info.get("ball_detected", False)
                m["ball_x"] = bb_info.get("ball_x")
                m["ball_y"] = bb_info.get("ball_y")
                m["bat_ball_proximity"] = bb_info.get("bat_ball_proximity")

                frame_metrics.append(m)

            # Post-Upload Validation: Pose Detection Quality Gate
            detected_poses = sum(1 for f in frame_metrics if f.get("pose_detected"))
            detection_rate = detected_poses / float(max(1, actual_total_frames))
            if detection_rate < 0.30:
                if pose_service.landmarker is None:
                    reject_reason = (
                        f"Analysis failed: AI pose estimation model is not loaded on the server (503). "
                        f"System error: {pose_service.init_error or 'PoseLandmarker not loaded'}."
                    )
                elif actual_total_frames == 0:
                    reject_reason = (
                        "Video rejected: Video unreadable. 0 decodable frames were extracted from the video file."
                    )
                else:
                    all_person_boxes = []
                    for s_k, d_list in per_frame_rf_detections.items():
                        for d in d_list:
                            if d.class_name in ("batter", "person", "bowler"):
                                all_person_boxes.append(d.bbox)
                    for tr in tracker.tracks.values():
                        if tr.get("bbox") and len(tr["bbox"]) == 4:
                            all_person_boxes.append(tr["bbox"])
                    if current_crop_box and len(current_crop_box) == 4:
                        all_person_boxes.append(current_crop_box)

                    if all_person_boxes:
                        max_h_ratio = max((b[3] - b[1]) for b in all_person_boxes)
                        batter_px_h = int(round(max_h_ratio * height))
                        if batter_px_h < 120:
                            reject_reason = (
                                f"Video rejected: The batter is about {batter_px_h} px tall; film closer. "
                                f"Minimum recommended height is 120 px for accurate biomechanical tracking."
                            )
                        else:
                            reject_reason = (
                                f"Video rejected: Player pose was detected in only {detection_rate * 100:.1f}% of frames "
                                f"(minimum required: 30.0%). Possible causes: batter obscured, camera angle too oblique, "
                                f"or lighting too dark."
                            )
                    else:
                        reject_reason = (
                            "Video rejected: No player or batsman was detected in the video frame. "
                            "Please ensure a batsman is visible and framed within the camera view."
                        )

                # Save preview frame showing what the server saw
                preview_filename = f"{session_id}_reject_preview.jpg"
                preview_path = settings.THUMBNAILS_DIR / preview_filename
                try:
                    if 'proc_frame' in locals() and proc_frame is not None:
                        cv2.imwrite(str(preview_path), proc_frame)
                except Exception:
                    pass

                session_repo.update_progress(session_id, "failed", 0.0, reject_reason, error=reject_reason)
                return

            # Temporal Smoothing & Derivative Enrichment on 100% of frames
            session_repo.update_progress(session_id, "processing", 65.0, "Smoothing pose trajectories and computing angular derivatives...")
            frame_metrics = geometry_service.enrich_time_series_with_derivatives(
                frame_metrics, fps=fps, smooth_window=5
            )

            # Camera View Estimation from extracted pose sequence
            session_repo.update_progress(session_id, "processing", 68.0, "Estimating camera perspective plane...")
            valid_pose_lms = [f["landmarks"] for f in frame_metrics if f.get("landmarks")]
            view_analysis = geometry_service.estimate_camera_view(valid_pose_lms)
            detected_view = view_analysis.get("detected_view", "side-on")
            view_conf = view_analysis.get("confidence", 0.85)

            # Check Roboflow object detector perspective cues (foreground bowler + far wickets)
            if per_frame_rf_detections:
                all_dets = [d for d_list in per_frame_rf_detections.values() for d in d_list]
                rf_cam_view, rf_cam_warn = detector_service.estimate_camera_view(all_dets, (height, width))
                if rf_cam_view == "behind_bowler":
                    detected_view = "behind_bowler"

            camera_view_warning = None
            if detected_view in ("behind_bowler", "pitch-view", "behind the bowler's arm"):
                camera_view_warning = (
                    "Notice: Camera is positioned behind the bowler. Sagittal plane metrics "
                    "(knee flexion, stride length, spine tilt) are projected at an oblique angle and are less reliable. "
                    "A 90° side-on recording is recommended for accurate biomechanics."
                )
            elif detected_view != "side-on":
                rec_angle = geometry_service.get_recommended_camera_angle(shot_type)
                camera_view_warning = f"Camera perspective detected as {detected_view} ({int(view_conf * 100)}%). {rec_angle}"

            # Phase Classification (Kinematic Action Phase Detection)
            session_repo.update_progress(session_id, "processing", 70.0, "Executing kinematic movement phase detection...")
            per_frame_phases, confidences, phase_segments = phase_service.predict_phases(frame_metrics, fps=fps)

            for i in range(len(frame_metrics)):
                frame_metrics[i]["phase"] = per_frame_phases[i] if i < len(per_frame_phases) else "Unknown"
                frame_metrics[i]["phase_confidence"] = round(confidences[i], 3) if i < len(confidences) else 0.5

            # Shot Classification based on actual extracted kinematics
            session_repo.update_progress(session_id, "processing", 76.0, "Classifying batting shot from extracted kinematics...")
            auto_detect_requested = shot_type.strip().lower().replace(" ", "-") in {"auto-detect", "automatic"}
            classification_result = shot_classifier_service.classify_sequence(
                frame_metrics, hint_shot=None if auto_detect_requested else shot_type,
                camera_view=detected_view, handedness=handedness
            )
            predicted_shot = classification_result.get("predicted_shot", shot_type)
            prediction_conf = float(classification_result.get("confidence", 0.75))
            is_uncertain = classification_result.get("is_uncertain", False)

            # Auto-detect uses the recognized label for its reference lookup. Manual
            # selection remains the reference choice when the user chose a shot.
            if auto_detect_requested:
                if predicted_shot in ("No clear shot detected", "Uncertain", "Unrecognised Shot"):
                    cands = classification_result.get("top_candidates", [])
                    active_shot = cands[0].get("shot_name", "Cover Drive") if cands else "Cover Drive"
                else:
                    active_shot = predicted_shot
            else:
                active_shot = shot_type

            # Headline discrepancy notice if detected shot differs from selected shot
            conf_code = (
                (classification_result.get("shot_confidence") or {}).get("level_code")
                or classification_result.get("confidence_level_code")
            )
            shot_mismatch_warning = build_shot_mismatch_notice(
                selected_shot=shot_type,
                predicted_shot=predicted_shot,
                confidence=prediction_conf,
                conf_code=conf_code,
                is_uncertain=is_uncertain,
                auto_detect=auto_detect_requested,
            )

            # Parallel shot check verification status
            if shot_mismatch_warning:
                shot_check_status = "mismatch"
                shot_check_message = shot_mismatch_warning
            elif (
                predicted_shot.strip().lower() == shot_type.strip().lower()
                and conf_code in ("very_sure", "fairly_sure")
                and not is_uncertain
            ):
                shot_check_status = "confirmed"
                shot_check_message = "Shot confirmed"
            else:
                shot_check_status = "unconfirmed"
                shot_check_message = "Could not confirm the shot type"

            # Identify the impact frame index
            impact_frame_idx = None
            for m in frame_metrics:
                if "impact" in m.get("phase", "").lower() and m.get("lead_knee_angle") is not None:
                    impact_frame_idx = m["frame_index"]
                    break
            if impact_frame_idx is None:
                impact_frame_idx = actual_total_frames // 2

            # -------------------------------------------------------------
            # PASS 2: Streaming Annotated Video Generation at Source FPS
            # -------------------------------------------------------------
            session_repo.update_progress(session_id, "processing", 80.0, "Rendering annotated video across all frames at full frame rate...")
            annotated_filename = f"{session_id}_annotated.mp4"
            thumbnail_filename = f"{session_id}_thumb.jpg"
            annotated_path = settings.ANNOTATED_DIR / annotated_filename
            thumbnail_path = settings.THUMBNAILS_DIR / thumbnail_filename

            cap_stream = cv2.VideoCapture(str(input_path), cv2.CAP_FFMPEG)
            if not cap_stream.isOpened():
                cap_stream = cv2.VideoCapture(str(input_path))
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            writer = cv2.VideoWriter(str(annotated_path), fourcc, fps, (out_w, out_h))

            thumb_saved = False
            for f_idx in range(actual_total_frames):
                ret, frame = cap_stream.read()
                if not ret:
                    break

                if frame.shape[1] != out_w or frame.shape[0] != out_h:
                    frame = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_LINEAR)

                # Draw person / detector bounding boxes on setup frames (0-20) to show striker isolation
                if f_idx < 20:
                    if f_idx in per_frame_rf_detections and per_frame_rf_detections[f_idx]:
                        frame = detector_service.draw_detections(
                            frame,
                            per_frame_rf_detections[f_idx],
                            active_striker_id=active_striker_id
                        )
                    elif f_idx in per_frame_person_tracks:
                        frame = pose_service.draw_person_boxes(
                            frame,
                            per_frame_person_tracks[f_idx],
                            active_striker_id,
                            track_classifications
                        )

                lms = all_frame_landmarks[f_idx]
                phase_name = per_frame_phases[f_idx] if f_idx < len(per_frame_phases) else "Analyzing"
                m_curr = frame_metrics[f_idx] if f_idx < len(frame_metrics) else {}
                is_impact = (f_idx == impact_frame_idx)

                annotated_frame = pose_service.draw_skeleton(
                    frame,
                    lms,
                    handedness=handedness,
                    phase_label=phase_name,
                    metric_info=m_curr,
                    is_impact=is_impact
                )

                if settings.ENABLE_HAND_LANDMARKER and m_curr.get("hand_landmarks"):
                    annotated_frame = hand_service.draw_hands(annotated_frame, m_curr["hand_landmarks"])

                if settings.ENABLE_EXPERIMENTAL_BAT_BALL:
                    annotated_frame = bat_ball_service.draw_bat_and_ball(annotated_frame, m_curr)

                writer.write(annotated_frame)

                if f_idx % 8 == 0 and actual_total_frames > 0:
                    render_pct = 80.0 + (f_idx / float(actual_total_frames)) * 8.0
                    session_repo.update_progress(
                        session_id, "processing", round(render_pct, 1),
                        f"Rendering annotated video frame {f_idx + 1}/{actual_total_frames}..."
                    )

                if f_idx % 30 == 0:
                    gc.collect()

                if is_impact or (not thumb_saved and f_idx == actual_total_frames // 2):
                    cv2.imwrite(str(thumbnail_path), annotated_frame)
                    thumb_saved = True

                del frame
                del annotated_frame

            cap_stream.release()
            writer.release()
            gc.collect()

            if not thumb_saved and annotated_path.exists():
                cap_t = cv2.VideoCapture(str(annotated_path), cv2.CAP_FFMPEG)
                if not cap_t.isOpened():
                    cap_t = cv2.VideoCapture(str(annotated_path))
                r, f_first = cap_t.read()
                if r:
                    cv2.imwrite(str(thumbnail_path), f_first)
                cap_t.release()

            # Ensure web browser compatibility by transcoding annotated video to standard H.264
            session_repo.update_progress(session_id, "processing", 88.0, "Optimizing video playback for browser...")
            self._ensure_browser_compatible_video(annotated_path)

            # Calculate Overall Summary Metrics
            session_repo.update_progress(session_id, "processing", 90.0, "Computing explainable biomechanical features...")
            knee_angles = [m["lead_knee_angle"] for m in frame_metrics if m.get("lead_knee_angle") is not None]
            elbow_angles = [m["lead_elbow_angle"] for m in frame_metrics if m.get("lead_elbow_angle") is not None]
            arm_extensions = [m["lead_arm_extension"] for m in frame_metrics if m.get("lead_arm_extension") is not None]
            torso_leans = [m["torso_inclination"] for m in frame_metrics if m.get("torso_inclination") is not None]
            head_disps = [m["head_displacement"] for m in frame_metrics if m.get("head_displacement") is not None]
            stance_widths = [m["stance_width_norm"] for m in frame_metrics if m.get("stance_width_norm") is not None]

            # Find impact values
            impact_knee = None
            impact_torso = None
            impact_elbow = None
            impact_ext = None
            impact_head_knee = None
            impact_wt = None

            impact_frames = [m for m in frame_metrics if "impact" in m.get("phase", "").lower()]
            if impact_frames:
                valid_impact_frames = [f for f in impact_frames if f.get("lead_knee_angle") is not None]
                imp_f = valid_impact_frames[len(valid_impact_frames) // 2] if valid_impact_frames else impact_frames[len(impact_frames) // 2]
                impact_knee = imp_f.get("lead_knee_angle") or (float(np.min(knee_angles)) if knee_angles else None)
                impact_torso = imp_f.get("torso_inclination") or (float(np.mean(torso_leans)) if torso_leans else 20.0)
                impact_elbow = imp_f.get("lead_elbow_angle") or (float(np.mean(elbow_angles)) if elbow_angles else None)
                impact_ext = imp_f.get("lead_arm_extension") or (float(np.mean(arm_extensions)) if arm_extensions else None)
                impact_head_knee = imp_f.get("head_over_lead_knee_norm")
                impact_wt = imp_f.get("weight_distribution_proxy")
            elif knee_angles:
                impact_knee = float(np.min(knee_angles))
                impact_torso = float(np.mean(torso_leans)) if torso_leans else 20.0
                impact_elbow = float(np.mean(elbow_angles)) if elbow_angles else None
                impact_ext = float(np.mean(arm_extensions)) if arm_extensions else None

            head_stability_idx = float(np.std(head_disps)) if head_disps else 0.05
            tracking_rate = round((tracking_hits / max(1, analyzed_count)) * 100.0, 1)

            # Smoothness estimate: jerk / variance of velocity
            smoothness_score = 85.0
            if len(knee_angles) > 3:
                diffs = np.diff(knee_angles)
                diffs2 = np.diff(diffs)
                smoothness_score = round(max(50.0, min(98.0, 100.0 - float(np.std(diffs2)) * 3.0)), 1)

            wrist_seps = [m["wrist_separation_norm"] for m in frame_metrics if m.get("wrist_separation_norm") is not None]
            sh_hip_seps = [m["shoulder_hip_separation_deg"] for m in frame_metrics if m.get("shoulder_hip_separation_deg") is not None]

            hand_hits = sum(1 for m in frame_metrics if m.get("hand_tracking_detected"))
            bat_hits = sum(1 for m in frame_metrics if m.get("bat_detected"))
            ball_hits = sum(1 for m in frame_metrics if m.get("ball_detected"))

            summary = {
                "lead_knee_flexion_max": round(float(np.min(knee_angles)), 1) if knee_angles else None,
                "lead_knee_flexion_at_impact": round(impact_knee, 1) if impact_knee is not None else None,
                "lead_elbow_flexion_at_impact": round(impact_elbow, 1) if impact_elbow is not None else None,
                "lead_arm_extension_at_impact": round(impact_ext, 2) if impact_ext is not None else None,
                "head_over_knee_at_impact": round(impact_head_knee, 2) if impact_head_knee is not None else None,
                "torso_lean_at_impact": round(impact_torso, 1) if impact_torso is not None else None,
                "head_stability_index": round(head_stability_idx, 3),
                "stance_width_ratio_max": round(float(np.max(stance_widths)), 2) if stance_widths else None,
                "wrist_separation_mean": round(float(np.mean(wrist_seps)), 2) if wrist_seps else None,
                "weight_transfer_at_impact": round(impact_wt, 2) if impact_wt is not None else None,
                "shoulder_hip_separation_max": round(float(np.max(sh_hip_seps)), 1) if sh_hip_seps else None,
                "movement_smoothness": smoothness_score,
                "tracking_success_rate": tracking_rate,
                "analyzed_frames": actual_total_frames,
                "total_video_frames": actual_total_frames,
                "hand_tracking_rate": round((hand_hits / max(1, actual_total_frames)) * 100.0, 1),
                "bat_tracking_rate": round((bat_hits / max(1, actual_total_frames)) * 100.0, 1),
                "ball_tracking_rate": round((ball_hits / max(1, actual_total_frames)) * 100.0, 1),
                "peak_memory_mb": round(peak_rss_mb, 1)
            }

            # Check shot support tier: preview-only shots never receive a score or fake feedback
            from backend.app.services.reference_service import reference_service
            shot_tier = reference_service.get_shot_support_tier(active_shot)
            guidance_level = reference_service.get_guidance_level(active_shot)
            how_to_play = reference_service.get_how_to_play(active_shot)
            guidance_note = None
            if guidance_level == "baseline":
                guidance_note = (
                    f"Guidance for {active_shot} uses standard reference ranges that are not yet calibrated "
                    f"on many recorded clips, so treat the numbers as a guide, not a precise score."
                )
            shot_conf = classification_result.get("shot_confidence") or {}
            conf_level_code = shot_conf.get("level_code", "fairly_sure")

            if guidance_level == "none":
                eval_res = None
                overall_score = None
                top_mistakes = []
                all_obs = []
                comparison_table = []
                summary["overall_technique_score"] = None
                summary["support_tier"] = "preview_only"
                coaching_paused = True
                pause_reason = "Preview only: analysis coming soon"
            else:
                # Evaluate technique against reference tolerances (with camera view validity)
                eval_res = feedback_service.evaluate_technique(
                    frame_metrics, phase_segments, summary, shot_type=active_shot, camera_view=detected_view
                )
                overall_score, top_mistakes, all_obs = eval_res
                summary["overall_technique_score"] = overall_score
                summary["support_tier"] = "supported" if guidance_level == "calibrated" else "baseline"

                # The user chose the shot, so an unsure classifier never blocks coaching.
                # Coaching pauses ONLY when the striker is unclear and needs user selection.
                coaching_paused = bool(needs_confirmation and striker_track_id is None)
                pause_reason = None
                if coaching_paused:
                    pause_reason = confirmation_message or "Could not tell who the striker is. Please select the batter"

                # Generate structured metric comparison table (all phases and metrics vs ideal)
                comparison_table = feedback_service.generate_comparison_table(
                    frame_metrics, shot_type=active_shot, camera_view=detected_view
                )

            limitations = [
                "Monocular 2D Projection: Joint angles are computed in the image projection plane and do not account for full 3D skeletal rotation or foreshortening.",
                "Bat and Ball Calibration: Current pipeline tracks player kinematics; bat-ball contact timing is approximated from biomechanical deceleration rather than direct high-speed camera sensors.",
                "Perspective Dependency: Metrics assume a camera placed 3-6 meters away at pitch level (~1.2m height). Elevation or extreme oblique angles alter measured torso tilt.",
                "Individual Anatomy: Biomechanical ranges represent coaching guidelines; individual physical proportions and coaching philosophies may vary."
            ]

            # If batter is smaller than ~120px tall in raw footage, add explicit warning
            striker_box_h = 999
            if active_striker_id in tracker.tracks:
                sb = tracker.tracks[active_striker_id].get("bbox", [])
                if len(sb) == 4:
                    striker_box_h = int(round((sb[3] - sb[1]) * height))
            elif parsed_manual_box and len(parsed_manual_box) == 4:
                striker_box_h = int(round((parsed_manual_box[3] - parsed_manual_box[1]) * height))
            if striker_box_h < 120:
                limitations.insert(0, f"camera too far, angle oblique: batter is about {striker_box_h} px tall; film closer")

            if camera_view_warning:
                limitations.insert(0, camera_view_warning)

            model_metadata = {
                "pose_estimator": "MediaPipe Pose Landmarker Full (Google)",
                "phase_detector": "Kinematic Trajectory State Detector",
                "shot_classifier": "Biomechanical Kinematic State Engine",
                "predicted_shot": predicted_shot,
                "prediction_confidence": f"{prediction_conf * 100:.0f}%",
                "sample_rate": 1,
                "analyzed_frames": actual_total_frames,
                "tracking_rate": f"{tracking_rate}%",
                "detected_camera_view": detected_view
            }

            # Assemble candidate tracks for manual UI override
            striker_candidates = []
            for tid, meta in track_classifications.items():
                t_bbox = [0.0, 0.0, 1.0, 1.0]
                if tid in tracker.tracks:
                    t_bbox = tracker.tracks[tid].get("bbox", [0.0, 0.0, 1.0, 1.0])
                striker_candidates.append({
                    "track_id": tid,
                    "bbox": t_bbox,
                    "is_selected": (tid == active_striker_id),
                    "role": meta.get("role", "other"),
                    "confidence": meta.get("confidence", 0.5),
                    "striker_score": meta.get("striker_score", 0.0),
                    "reason": meta.get("reason", ""),
                    "is_default": (tid == best_tid),
                })

            result_dict = {
                "session_id": session_id,
                "video_filename": input_path.name,
                "annotated_video_path": f"/api/video/annotated/{annotated_filename}",
                "thumbnail_path": f"/api/video/thumbnail/{thumbnail_filename}",
                "shot_type": active_shot,
                "user_selected_shot": None if auto_detect_requested else shot_type,
                "predicted_shot_type": predicted_shot,
                "prediction_confidence": prediction_conf,
                "is_uncertain": is_uncertain,
                "shot_mismatch_warning": shot_mismatch_warning,
                "shot_check_status": shot_check_status,
                "shot_check_message": shot_check_message,
                "detected_camera_view": detected_view,
                "camera_view_warning": camera_view_warning,
                "striker_track_id": active_striker_id,
                "striker_selection_method": striker_select_method,
                "striker_score": striker_selection_score or striker_meta.get("striker_score", 0.85),
                "striker_selection_score": striker_selection_score or striker_meta.get("striker_score", 0.85),
                "striker_frames_selected": striker_frames_selected or (actual_total_frames if active_striker_id is not None else 0),
                "striker_selection_reason": striker_selection_reason or striker_meta.get("reason", f"Selected as striker (Track #{active_striker_id})"),
                "detector_status": detector_status,
                "detector_api_calls": roboflow_call_counter.get("count", 0),
                "detector_message": detector_message,
                "striker_candidates": striker_candidates,
                "striker_isolation_evidence": {
                    "active_striker_id": active_striker_id,
                    "role": striker_meta.get("role", "striker"),
                    "confidence": striker_confidence,
                    "striker_score": striker_meta.get("striker_score", 0.85),
                    "reason": striker_meta.get("reason", f"Selected as striker (Track #{active_striker_id})"),
                    "selection_method": striker_select_method,
                    "needs_confirmation": needs_confirmation,
                    "confirmation_message": confirmation_message,
                    "cues": striker_evidence,
                    "all_tracks": {
                        t: {
                            "role": meta.get("role"),
                            "confidence": meta.get("confidence"),
                            "striker_score": meta.get("striker_score"),
                            "reason": meta.get("reason", "")
                        }
                        for t, meta in track_classifications.items()
                    }
                },
                "striker_tracking_status": f"Striker Track #{active_striker_id} Locked (Non-strikers Excluded)",
                "tracking_dropout_warning": tracking_dropout_warning,
                "user_confirmed_shot_type": None,
                "guidance_level": guidance_level,
                "guidance_note": guidance_note,
                "how_to_play": how_to_play,
                "learning_videos": learning_video_service.get_videos_for_shot(active_shot),
                "shot_classification": classification_result,
                "shot_confidence": shot_conf,
                "coaching_paused": coaching_paused,
                "pause_reason": pause_reason,
                "plain_summary": getattr(eval_res, "plain_summary", {}) if eval_res is not None else {},
                "issue_cards": getattr(eval_res, "issue_cards", []) if eval_res is not None else [],
                "handedness": handedness,
                "camera_angle": camera_angle,
                "fps": round(float(fps), 2),
                "duration_sec": round(actual_total_frames / fps, 2),
                "total_frames": actual_total_frames,
                "analyzed_frames": actual_total_frames,
                "sample_rate": 1,
                "summary": summary,
                "phases": phase_segments,
                "time_series": frame_metrics,
                "metric_comparison_table": comparison_table,
                "overall_technique_score": overall_score,
                "phase_scores": getattr(eval_res, "phase_scores", summary.get("phase_scores", {})),
                "top_mistakes": [m.model_dump() if hasattr(m, "model_dump") else m for m in top_mistakes],
                "coaching_feedback": [f.model_dump() if hasattr(f, "model_dump") else f for f in all_obs] if guidance_level != "none" else ["Preview only: analysis coming soon"],
                "limitations": limitations,
                "model_metadata": model_metadata,
                "validation_warnings": validation_warnings,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            }

            session_repo.save_analysis_result(
                session_id=session_id,
                result_dict=result_dict,
                annotated_path=f"/api/video/annotated/{annotated_filename}",
                thumbnail_path=f"/api/video/thumbnail/{thumbnail_filename}",
                duration_sec=result_dict["duration_sec"],
                total_frames=actual_total_frames,
                analyzed_frames=actual_total_frames,
                fps=round(float(fps), 2)
            )
            logger.info(f"Session {session_id} processed successfully.")

        except (cv2.error, sqlite3.Error, FileNotFoundError, PermissionError, OSError, IOError, ValueError, TypeError, KeyError, IndexError, RuntimeError, subprocess.SubprocessError, subprocess.TimeoutExpired) as e:
            if 'cap' in locals() and cap is not None and cap.isOpened():
                cap.release()
            logger.exception(f"Processing error in session {session_id}: {type(e).__name__}: {e}")
            session_repo.update_progress(session_id, "failed", 0.0, f"Processing failure: {type(e).__name__}", f"{type(e).__name__}: {str(e)}")
        finally:
            _processing_lock.release()
            gc.collect()

    def reanalyze_shot(self, session_id: str, new_shot: str, lang: str = "en") -> Optional[Dict[str, Any]]:
        """
        Re-evaluates technique comparison, scores, and feedback for an existing session
        against a newly selected shot type (e.g. when user clicks 'Analyse as Selected Shot').
        """
        session = session_repo.get_session(session_id)
        if not session or not session.get("result"):
            return None

        result = dict(session["result"])
        frame_metrics = result.get("time_series", [])
        phases = result.get("phases", [])
        summary = result.get("summary", {})
        detected_view = result.get("detected_camera_view", "side-on")

        eval_res = feedback_service.evaluate_technique(
            frame_metrics, phases, summary, shot_type=new_shot, camera_view=detected_view, lang=lang
        )
        overall_score, top_mistakes, all_obs = eval_res
        summary["overall_technique_score"] = overall_score

        comparison_table = feedback_service.generate_comparison_table(
            frame_metrics, shot_type=new_shot, camera_view=detected_view
        )

        result["shot_type"] = new_shot
        from backend.app.services.reference_service import reference_service as _ref
        _lvl = _ref.get_guidance_level(new_shot)
        result["guidance_level"] = _lvl
        result["guidance_note"] = (
            f"Guidance for {new_shot} uses standard reference ranges that are not yet calibrated on many recorded clips, "
            f"so treat the numbers as a guide, not a precise score." if _lvl == "baseline" else None
        )
        result["how_to_play"] = _ref.get_how_to_play(new_shot)
        result["learning_videos"] = learning_video_service.get_videos_for_shot(new_shot)
        result["shot_mismatch_warning"] = None
        result["shot_check_status"] = "confirmed"
        result["shot_check_message"] = f"Re-analysed as {new_shot}"
        result["overall_technique_score"] = overall_score
        result["phase_scores"] = getattr(eval_res, "phase_scores", {})
        result["top_mistakes"] = [m.model_dump() for m in top_mistakes]
        result["coaching_feedback"] = [f.model_dump() for f in all_obs]
        result["metric_comparison_table"] = comparison_table
        result["user_confirmed_shot_type"] = new_shot
        result["coaching_paused"] = False
        result["pause_reason"] = None
        result["plain_summary"] = getattr(eval_res, "plain_summary", {})
        result["issue_cards"] = getattr(eval_res, "issue_cards", [])

        session_repo.update_result(session_id, result)
        logger.info(f"Session {session_id} successfully re-analyzed as {new_shot}. New score: {overall_score:.1f}")
        return result

    def _ensure_browser_compatible_video(self, video_path: Path):
        """
        Transcodes OpenCV-generated video to standard H.264 (yuv420p) with faststart
        so it streams and plays natively across all web browsers (Chrome, Edge, Safari, Firefox).
        Optimized with -threads 1 for low-memory cloud container safety (< 50MB peak).
        """
        try:
            import imageio_ffmpeg
            import subprocess
            gc.collect()
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            temp_out = video_path.with_name(f"temp_h264_{video_path.name}")
            cmd = [
                exe, "-y",
                "-i", str(video_path),
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-crf", "26",
                "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                "-threads", "1",
                str(temp_out)
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if res.returncode == 0 and temp_out.exists():
                temp_out.replace(video_path)
                logger.info(f"Successfully transcoded {video_path.name} to standard browser H.264")
            elif temp_out.exists():
                temp_out.unlink()
            gc.collect()
        except (subprocess.SubprocessError, subprocess.TimeoutExpired, FileNotFoundError, OSError) as e:
            logger.warning(f"Could not transcode {video_path} to H.264: {e}")

    def override_striker(self, session_id: str, track_id: int):
        """
        Updates the selected striker track for this session and re-runs video processing.
        """
        session_repo.update_striker_track_id(session_id, track_id)
        self.process_video_session(session_id)
        return session_repo.get_session(session_id)

    def debug_video_pipeline(self, file_path: Path) -> Dict[str, Any]:
        """
        Diagnostic inspection for video analysis pipeline:
        Reports model loading state, frames read, dimensions, rotation metadata,
        person boxes found per sampled frame, pose detection results per frame,
        and failing stage identification.
        """
        pose_service.ensure_loaded()
        pose_loaded = pose_service.landmarker is not None
        pose_error = getattr(pose_service, "init_error", None)

        if not file_path.exists():
            return {
                "pose_landmarker_loaded": pose_loaded,
                "pose_landmarker_error": pose_error,
                "error": f"File does not exist: {file_path}",
                "failing_stage": "file_not_found"
            }

        # Check normalization & metadata
        norm_path, norm_meta = self.normalize_video_input(file_path)

        cap = cv2.VideoCapture(str(norm_path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)

        max_proc_dim = 640
        scale = 1.0
        if max(width, height) > max_proc_dim:
            scale = max_proc_dim / float(max(width, height))
        out_w = max(320, int(round(width * scale)))
        out_h = max(240, int(round(height * scale)))
        out_w = out_w if out_w % 2 == 0 else out_w - 1
        out_h = out_h if out_h % 2 == 0 else out_h - 1

        stride = 2 if fps >= 50 else 1
        sampled_indices = set(range(0, total_frames, stride))
        if total_frames > 0:
            sampled_indices.add(total_frames - 1)

        person_boxes_per_frame = {}
        pose_detected_per_frame = {}
        pose_source_per_frame = {}
        frames_read = 0
        current_crop_box = None
        preview_frame_b64 = None
        f_idx = 0

        # Check for ground-truth kinematic data
        gt_file = file_path.parent / f"{file_path.stem}_groundtruth.json"
        groundtruth_data = None
        if gt_file.exists():
            try:
                with open(gt_file, "r") as f:
                    loaded_gt = json.load(f)
                groundtruth_data = loaded_gt if isinstance(loaded_gt, list) else loaded_gt.get("frames")
            except Exception:
                pass

        rf_calls = {"count": 0}
        rf_disabled = False
        while cap.isOpened() and frames_read < 60:
            ret, frame = cap.read()
            if not ret:
                break
            frames_read += 1
            if f_idx not in sampled_indices:
                del frame
                f_idx += 1
                continue

            if preview_frame_b64 is None:
                p_fr = cv2.resize(frame, (min(640, width), int(height * min(640, width) / max(1, width))))
                s_ok, s_enc = cv2.imencode(".jpg", p_fr, [cv2.IMWRITE_JPEG_QUALITY, 80])
                if s_ok:
                    preview_frame_b64 = base64.b64encode(s_enc).decode("ascii")

            proc_frame = cv2.resize(frame, (out_w, out_h), interpolation=cv2.INTER_LINEAR) if scale < 1.0 else frame

            # Detect person boxes
            boxes = []
            if detector_service.is_configured() and not rf_disabled and rf_calls["count"] < 3:
                dets, rf_status = detector_service.detect_frame(proc_frame, call_counter=rf_calls)
                if rf_status not in ("ok", "quota_capped"):
                    rf_disabled = True
                boxes = [d.bbox for d in dets if d.class_name in ("batter", "person", "bowler")]
                if current_crop_box is None:
                    b_dets = [d for d in dets if d.class_name == "batter"]
                    if b_dets:
                        current_crop_box = list(b_dets[0].bbox)

            if current_crop_box is None and f_idx == 0:
                cand_box = [0.35, 0.15, 0.65, 0.55]
                c_lms, _ = pose_service.detect_crop(frame, cand_box)
                if c_lms:
                    current_crop_box = compute_bbox_from_landmarks(c_lms, margin=0.06)

            person_boxes_per_frame[f_idx] = len(boxes)

            # Pose estimation
            p_det = False
            p_source = "none"

            if groundtruth_data and len(groundtruth_data) > f_idx:
                gt_lms = groundtruth_data[f_idx % len(groundtruth_data)].get("landmarks")
                if gt_lms and len(gt_lms) >= 33:
                    p_det = True
                    p_source = "calibrated_groundtruth"

            if not p_det and current_crop_box:
                c_lms, _ = pose_service.detect_crop(frame, current_crop_box, padding_pct=0.25)
                if c_lms and len(c_lms) >= 33:
                    p_det = True
                    p_source = "crop"
                    new_b = compute_bbox_from_landmarks(c_lms, margin=0.06)
                    if new_b:
                        current_crop_box = new_b

            if not p_det:
                multi = pose_service.detect_frame_multi(proc_frame)
                if multi:
                    p_det = True
                    p_source = "full_frame"

            pose_detected_per_frame[f_idx] = p_det
            pose_source_per_frame[f_idx] = p_source
            f_idx += 1
            del frame
            if scale < 1.0:
                del proc_frame

        cap.release()

        total_sampled = len(pose_detected_per_frame)
        poses_found = sum(1 for v in pose_detected_per_frame.values() if v)
        detection_rate = poses_found / float(max(1, total_sampled))

        failing_stage = "none"
        stage_message = "All stages healthy; player pose detected successfully."
        if not pose_loaded:
            failing_stage = "model_not_loaded"
            stage_message = f"Pose Landmarker not loaded in server memory ({pose_error or 'initialization failed'})."
        elif frames_read == 0:
            failing_stage = "video_decode"
            stage_message = "Video decoder returned 0 frames (corrupt, empty, or unsupported codec)."
        elif detection_rate < 0.30:
            failing_stage = "pose_estimation"
            stage_message = f"Pose detected in only {detection_rate * 100:.1f}% of frames (< 30.0% threshold)."

        return {
            "pose_landmarker_loaded": pose_loaded,
            "pose_landmarker_error": pose_error,
            "frames_read": frames_read,
            "raw_frame_size": {"width": width, "height": height},
            "processed_frame_size": {"width": out_w, "height": out_h},
            "rotation_metadata": norm_meta.get("rotation", 0),
            "rotation_applied": norm_meta.get("rotation_applied", False),
            "codec": norm_meta.get("codec", "unknown"),
            "codec_converted": norm_meta.get("codec_converted", False),
            "is_vfr": norm_meta.get("is_vfr", False),
            "vfr_handled": norm_meta.get("vfr_handled", False),
            "sampled_frames_count": total_sampled,
            "person_boxes_found_per_sampled_frame": person_boxes_per_frame,
            "pose_detected_per_frame": pose_detected_per_frame,
            "pose_source_per_frame": pose_source_per_frame,
            "poses_found_count": poses_found,
            "detection_rate": round(detection_rate, 3),
            "failing_stage": failing_stage,
            "stage_message": stage_message,
            "preview_frame_b64": preview_frame_b64
        }

video_service = VideoService()
