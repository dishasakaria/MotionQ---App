"""
mainController.py — Face Control System main entry point.

Modes (activate by voice):
  'eye'      (0) → Eye tracking + double blink to click
  'smile'    (1) → Eye tracking + smile to right-click
  'head'     (2) → Head tilt to scroll + eye tracking
  'voice'    (3) → Full voice command controller
  'keyboard' (4) → Floating on-screen keyboard + eye tracking

Controls: Q = stop current mode | Ctrl+C = exit
"""
import os
import sys

for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

import contextlib
import queue
import threading
import time
import traceback
import cv2
import json

try:
    import pyaudio
    PYAUDIO_AVAILABLE = True
except ImportError:
    pyaudio = None
    PYAUDIO_AVAILABLE = False

from eyefeature          import EyeTrackingMouse
from smile               import run_smile_control
from head                import run_head_control
from calibration_manager import CalibrationManager
from voice_commands      import VoiceCommandController
from virtual_keyboard    import run_keyboard_mode   # ← NEW
from vosk_backend        import (
    SD_AVAILABLE,
    StrictListener,
    get_cached_vosk_model,
    resolve_resource_path,
    validate_vosk_model,
)

try:
    from motionq_config import load_motionq_env
    load_motionq_env()
except ImportError:
    pass

voice_mode_active = threading.Event()
voice_mic_released = threading.Event()
app_shutdown_requested = threading.Event()
pending_mode_switch_q: queue.Queue = queue.Queue(maxsize=4)

MODE_RETURN_MAP = {
    'MODE:EYE': 0,
    'MODE:SMILE': 1,
    'MODE:HEAD': 2,
    'MODE:KEYBOARD': 4,
    'KEYBOARD': 4,
}

# ── Speech recognition imports ────────────────────────────────────────────────

VOSK_AVAILABLE = False
try:
    from vosk import Model, KaldiRecognizer
    VOSK_AVAILABLE = True
except ImportError:
    print("⚠️  Vosk not installed")

SPEECH_REC_AVAILABLE = False
try:
    import speech_recognition as sr
    SPEECH_REC_AVAILABLE = True
except ImportError:
    print("⚠️  SpeechRecognition not installed")

# ── Mode configuration ────────────────────────────────────────────────────────

VALID_COMMANDS = {
    'eye':      0,
    'smile':    1,
    'head':     2,
    'voice':    3,
    'keyboard': 4,   # ← NEW
}

STOP_MOTIONQ_SIGNAL = -1

STOP_MOTIONQ_PHRASES = {
    'stop motion q':    'STOP_MOTIONQ',
    'stop motion cue':  'STOP_MOTIONQ',
    'exit motion q':    'STOP_MOTIONQ',
    'exit motion cue':  'STOP_MOTIONQ',
    'quit motion q':    'STOP_MOTIONQ',
    'quit motion cue':  'STOP_MOTIONQ',
}

MODE_NAMES = {
    0: "👁️  Eye Tracking",
    1: "👁️😊 Eye + Smile",
    2: "🔄 Head Scroll",
    3: "🎙️ Voice Commands",
    4: "⌨️  Virtual Keyboard",   # ← NEW
}


# ══════════════════════════════════════════════════════════════════════════════
# Voice recognition listeners (for switching modes)
# ══════════════════════════════════════════════════════════════════════════════


def _listen_with_pyaudio_vosk(confidence_threshold: float = 0.70):
    """Fallback offline mode listener using PyAudio + model/ when sounddevice is unavailable."""
    if not PYAUDIO_AVAILABLE:
        raise RuntimeError("Neither sounddevice nor PyAudio is available.")

    model = get_cached_vosk_model("model", allow_download=False)
    if model is None:
        model_path = resolve_resource_path("model")
        valid, err_msg = validate_vosk_model(model_path)
        if not valid:
            raise RuntimeError(err_msg)
        model = Model(model_path)

    grammar = '["eye", "smile", "head", "voice", "keyboard", "[unk]"]'

    def make_recognizer():
        rec = KaldiRecognizer(model, 16000)
        rec.SetWords(True)
        rec.SetGrammar(grammar)
        return rec

    def open_mic():
        audio = pyaudio.PyAudio()
        try:
            stream = audio.open(
                format=pyaudio.paInt16,
                channels=1,
                rate=16000,
                input=True,
                frames_per_buffer=800
            )
            stream.start_stream()
            return audio, stream
        except Exception:
            audio.terminate()
            raise

    def close_mic(audio, stream):
        if stream is not None:
            try:
                if stream.is_active():
                    stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

        if audio is not None:
            try:
                audio.terminate()
            except Exception:
                pass

    p, stream = open_mic()
    rec = make_recognizer()
    print("✅ Vosk Voice System Ready (OFFLINE, PyAudio fallback)")
    print("🔊 Listening for mode commands...\n")

    last_command_time = 0
    cooldown = 2.5
    consecutive_errors = 0

    try:
        while True:
            if voice_mode_active.is_set():
                close_mic(p, stream)
                p, stream = None, None
                voice_mic_released.set()
                while voice_mode_active.is_set() and not app_shutdown_requested.is_set():
                    time.sleep(0.05)
                voice_mic_released.clear()
                if app_shutdown_requested.is_set():
                    yield STOP_MOTIONQ_SIGNAL
                    break
                while not pending_mode_switch_q.empty():
                    try:
                        yield pending_mode_switch_q.get_nowait()
                    except queue.Empty:
                        break
                while not voice_mode_active.is_set() and not app_shutdown_requested.is_set():
                    try:
                        p, stream = open_mic()
                        consecutive_errors = 0
                        break
                    except Exception as e:
                        print(f"⚠️ Waiting for microphone: {e}")
                        time.sleep(1)
                rec = make_recognizer()
                continue

            try:
                data = stream.read(800, exception_on_overflow=False)
                consecutive_errors = 0
            except Exception as e:
                consecutive_errors += 1
                print(f"⚠️ Microphone read error: {e}")
                if consecutive_errors >= 5:
                    traceback.print_exc()
                    close_mic(p, stream)
                    p, stream = None, None
                    time.sleep(0.5)
                    p, stream = open_mic()
                    rec = make_recognizer()
                    consecutive_errors = 0
                else:
                    time.sleep(0.1)
                continue

            if voice_mode_active.is_set():
                continue

            if rec.AcceptWaveform(data):
                result = json.loads(rec.Result())
                text = " ".join(result.get("text", "").lower().split())
                if hasattr(rec, "Reset"):
                    rec.Reset()
                if not text:
                    continue

                words = text.split()
                word_results = result.get("result", [])
                if len(words) != 1 or text == "[unk]" or text not in VALID_COMMANDS:
                    print(f"🚫 Rejected mode (not exact single command): {text!r}")
                    continue

                if word_results:
                    if len(word_results) != 1 or word_results[0].get("word", "").lower() != text:
                        print(f"🚫 Rejected mode (token mismatch): {text!r}")
                        continue
                    if "conf" in word_results[0]:
                        conf = float(word_results[0]["conf"])
                        if conf < confidence_threshold:
                            print(f"🚫 Rejected mode '{text}' (conf={conf:.2f} < {confidence_threshold:.2f})")
                            continue

                if time.time() - last_command_time < cooldown:
                    continue

                mode_idx = VALID_COMMANDS[text]
                print(f"✅ COMMAND: {text.upper()}\n")
                last_command_time = time.time()
                yield mode_idx
    finally:
        close_mic(p, stream)


def listen_with_vosk(confidence_threshold: float = 0.70, diagnostics: bool = True):
    print("\n⏳ Loading Vosk model (OFFLINE)...")

    if SD_AVAILABLE:
        listener = StrictListener(
            model_name="model",
            cooldown=2.5,
            confidence_threshold=confidence_threshold,
            diagnostics=diagnostics,
            exact_phrases=STOP_MOTIONQ_PHRASES,
        )
        if listener.ready:
            print("✅ Vosk Voice System Ready (OFFLINE, sounddevice)")
            print("🔊 Listening for mode commands (or say 'stop motionq')...\n")
            first_run = True
            while not app_shutdown_requested.is_set():
                if voice_mode_active.is_set():
                    voice_mic_released.set()
                    while voice_mode_active.is_set() and not app_shutdown_requested.is_set():
                        time.sleep(0.05)
                    voice_mic_released.clear()
                    if app_shutdown_requested.is_set():
                        yield STOP_MOTIONQ_SIGNAL
                        break
                    while not pending_mode_switch_q.empty():
                        try:
                            yield pending_mode_switch_q.get_nowait()
                        except queue.Empty:
                            break
                    first_run = False
                    continue

                with contextlib.closing(
                    listener.listen(stop_event=voice_mode_active, calibrate_first=first_run)
                ) as mode_gen:
                    for word in mode_gen:
                        if app_shutdown_requested.is_set():
                            yield STOP_MOTIONQ_SIGNAL
                            return
                        if voice_mode_active.is_set():
                            break
                        if word == "STOP_MOTIONQ":
                            app_shutdown_requested.set()
                            yield STOP_MOTIONQ_SIGNAL
                            return
                        if word in VALID_COMMANDS:
                            yield VALID_COMMANDS[word]
                    first_run = False
                if app_shutdown_requested.is_set():
                    yield STOP_MOTIONQ_SIGNAL
                    break
                # If StrictListener exited because voice_mode_active was set, loop to
                # top to signal voice_mic_released immediately; if it exited cleanly
                # without voice_mode_active, pause briefly before re-arming.
                if not voice_mode_active.is_set():
                    time.sleep(0.05)
            return

        print("⚠️  StrictListener could not initialize — trying PyAudio Vosk fallback")

    yield from _listen_with_pyaudio_vosk(confidence_threshold=confidence_threshold)



def listen_with_google():
    print("\n✅ Using Google Web Speech API (ONLINE)")
    print("🔊 Listening... (Say commands CLEARLY)\n")

    recognizer = sr.Recognizer()
    recognizer.energy_threshold       = 5000
    recognizer.dynamic_energy_threshold = False
    recognizer.pause_threshold        = 0.8
    recognizer.phrase_threshold       = 0.3
    recognizer.non_speaking_duration  = 0.5

    microphone = sr.Microphone()

    print("🎤 Calibrating for ambient noise (stay QUIET for 3 seconds)...")
    with microphone as source:
        recognizer.adjust_for_ambient_noise(source, duration=3)
    print(f"✅ Calibration done! (Threshold: {recognizer.energy_threshold})\n")

    last_command_time = 0
    cooldown = 2.5
    consecutive_errors = 0

    try:
        while True:
            try:
                if voice_mode_active.is_set():
                    microphone = None
                    voice_mic_released.set()
                    while voice_mode_active.is_set():
                        time.sleep(0.1)
                    voice_mic_released.clear()
                    microphone = sr.Microphone()
                    continue

                with microphone as source:
                    print("🎤 Ready for mode command...")
                    audio = recognizer.listen(source, timeout=2, phrase_time_limit=3)

                if voice_mode_active.is_set():
                    continue

                try:
                    text = " ".join(
                        recognizer.recognize_google(
                            audio, language='en-US', show_all=False
                        ).lower().split()
                    )
                    consecutive_errors = 0

                    if time.time() - last_command_time < cooldown:
                        remaining = cooldown - (time.time() - last_command_time)
                        print(f"⏳ Cooldown ({remaining:.1f}s remaining)")
                        continue

                    print(f"🗣️  Heard: '{text}'")

                    # Strict exact single-command match (reject multi-word sentences)
                    if text in VALID_COMMANDS:
                        mode_idx = VALID_COMMANDS[text]
                        print(f"✅ COMMAND: {text.upper()}\n")
                        last_command_time = time.time()
                        yield mode_idx
                    else:
                        print("❓ Not an exact mode command — ignored\n")

                except sr.UnknownValueError:
                    consecutive_errors = 0
                    continue
                except sr.RequestError as e:
                    print(f"❌ Google API error: {e}")
                    time.sleep(2)
                    continue

            except sr.WaitTimeoutError:
                consecutive_errors = 0
                continue
            except Exception as e:
                consecutive_errors += 1
                print(f"⚠️ Google listener error: {e}")
                if consecutive_errors >= 5:
                    traceback.print_exc()
                    raise
                time.sleep(0.2)
                continue
    finally:
        microphone = None


def listen_for_commands(allow_online_fallback: bool = False):
    print("\n🎤 Initializing Voice Recognition System...")
    print("⚠️  IMPORTANT: Wait 2.5 seconds between commands")

    if VOSK_AVAILABLE:
        print("📡 Attempting OFFLINE recognition (Vosk)...")
        try:
            yield from listen_with_vosk()
            return
        except Exception as e:
            print(f"❌ Vosk failed: {e}")
            traceback.print_exc()

    if allow_online_fallback and SPEECH_REC_AVAILABLE:
        print("📡 Falling back to optional ONLINE recognition (Google)...")
        time.sleep(1)
        yield from listen_with_google()
        return

    if SPEECH_REC_AVAILABLE and not allow_online_fallback:
        print("ℹ️  Online Google fallback is disabled (offline-first default).")

    print("\n" + "=" * 60)
    print("❌ NO VOICE RECOGNITION AVAILABLE")
    print("=" * 60)
    while True:
        yield None
        time.sleep(1)


# ══════════════════════════════════════════════════════════════════════════════
# Feature runner
# ══════════════════════════════════════════════════════════════════════════════

def run_feature(mode: int, cap, stop_flag: threading.Event,
                calibration_manager, eye_tracker):
    """
    Run the selected feature mode.
    eye_tracker is always passed so smile/keyboard mode can use it simultaneously.
    """
    print(f"\n{'='*50}")
    print(f"🚀 ACTIVATED: {MODE_NAMES[mode]}")
    print(f"{'='*50}\n")

    if mode == 0:
        # Eye tracking only
        eye_tracker.run_modular(cap, stop_flag)

    elif mode == 1:
        # Smile detection + eye tracking simultaneously
        run_smile_control(cap, stop_flag, calibration_manager, eye_tracker=eye_tracker)

    elif mode == 2:
        # Head tilt scrolling + eye tracking simultaneously (shared camera loop)
        run_head_control(cap, stop_flag, calibration_manager, eye_tracker=eye_tracker)

    
    elif mode == 3:
        result = None

        if not voice_mode_active.is_set():
            voice_mic_released.clear()
            voice_mode_active.set()

        try:
            # Wait until main listener releases the microphone
            if not voice_mic_released.wait(timeout=5):
                raise RuntimeError(
                    "Main listener did not release microphone."
                )

            vc = VoiceCommandController(cap=cap)
            result = vc.run(stop_flag)

            if result == 'STOP_MOTIONQ':
                print("\n🛑 'stop motionq' requested — shutting down MotionQ...\n")
                app_shutdown_requested.set()
            elif result in MODE_RETURN_MAP and not stop_flag.is_set():
                target_mode = MODE_RETURN_MAP[result]
                print(f"\n🔀 Voice → {MODE_NAMES.get(target_mode, target_mode)}\n")
                try:
                    pending_mode_switch_q.put_nowait(target_mode)
                except queue.Full:
                    pass

        except Exception as e:
            print(f"❌ Voice mode error: {e}")
            traceback.print_exc()

        finally:
            voice_mode_active.clear()

        if result == 'STOP_MOTIONQ':
            return


    elif mode == 4:
        # Virtual keyboard + eye tracking (for hands-free key clicking)
        run_keyboard_mode(cap, stop_flag, eye_tracker=eye_tracker)

    print(f"\n⏹️  STOPPED: {MODE_NAMES[mode]}\n")
    print("🔊 Listening for mode commands...\n")


# ══════════════════════════════════════════════════════════════════════════════
# Calibration helpers (unchanged)
# ══════════════════════════════════════════════════════════════════════════════

def auto_calibrate_smile(cap, calibration_manager):
    """Calibrate smile using lip corner distance."""
    print("\n📸 Smile Calibration Starting...")
    print("⚠️  Keep NEUTRAL face (no smile) for 3 seconds!")

    import mediapipe as mp
    import math

    mp_face_mesh = mp.solutions.face_mesh
    face_mesh = mp_face_mesh.FaceMesh(
        max_num_faces=1,
        refine_landmarks=True,
        min_detection_confidence=0.5,
        min_tracking_confidence=0.5,
    )

    LEFT_LIP_CORNER  = 61
    RIGHT_LIP_CORNER = 291

    cv2.namedWindow("Calibration", cv2.WINDOW_NORMAL)
    cv2.moveWindow("Calibration", 100, 100)
    cv2.resizeWindow("Calibration", 640, 480)

    # ── Neutral phase ──────────────────────────────────────────────────────
    neutral_samples = []
    start = time.time()
    while time.time() - start < 3:
        ret, frame = cap.read()
        if not ret:
            continue
        frame     = cv2.flip(frame, 1)
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results   = face_mesh.process(rgb_frame)
        if results.multi_face_landmarks:
            h, w, _ = frame.shape
            lm = results.multi_face_landmarks[0].landmark
            lc = lm[LEFT_LIP_CORNER];  rc = lm[RIGHT_LIP_CORNER]
            x1, y1 = int(lc.x * w), int(lc.y * h)
            x2, y2 = int(rc.x * w), int(rc.y * h)
            dist = math.sqrt((x2-x1)**2 + (y2-y1)**2)
            neutral_samples.append(dist)
            cv2.circle(frame, (x1, y1), 5, (0, 255, 255), -1)
            cv2.circle(frame, (x2, y2), 5, (0, 255, 255), -1)
            cv2.line(frame, (x1, y1), (x2, y2), (0, 255, 255), 2)
            cv2.putText(frame, f"Distance: {dist:.1f}", (10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 0), 2)
        remaining = int(3 - (time.time() - start))
        cv2.putText(frame, f"NEUTRAL FACE: {remaining}s", (80, 240),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 3)
        cv2.imshow("Calibration", frame)
        cv2.waitKey(1)

    neutral_distance = (sum(neutral_samples) / len(neutral_samples)
                        if neutral_samples else 50.0)
    print(f"✅ Neutral distance: {neutral_distance:.1f}")

    # ── Smile phase ────────────────────────────────────────────────────────
    print("Now SMILE BIG for 3 seconds!")
    time.sleep(0.5)
    smile_samples = []
    start = time.time()
    while time.time() - start < 3:
        ret, frame = cap.read()
        if not ret:
            continue
        frame     = cv2.flip(frame, 1)
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results   = face_mesh.process(rgb_frame)
        if results.multi_face_landmarks:
            h, w, _ = frame.shape
            lm = results.multi_face_landmarks[0].landmark
            lc = lm[LEFT_LIP_CORNER];  rc = lm[RIGHT_LIP_CORNER]
            x1, y1 = int(lc.x * w), int(lc.y * h)
            x2, y2 = int(rc.x * w), int(rc.y * h)
            dist = math.sqrt((x2-x1)**2 + (y2-y1)**2)
            smile_samples.append(dist)
            cv2.circle(frame, (x1, y1), 5, (0, 255, 0), -1)
            cv2.circle(frame, (x2, y2), 5, (0, 255, 0), -1)
            cv2.line(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
            cv2.putText(frame, f"Distance: {dist:.1f}", (10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 0), 2)
        remaining = int(3 - (time.time() - start))
        cv2.putText(frame, f"SMILE BIG: {remaining}s", (180, 240),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 0), 3)
        cv2.imshow("Calibration", frame)
        cv2.waitKey(1)

    smile_distance = (sum(smile_samples) / len(smile_samples)
                      if smile_samples else neutral_distance * 1.2)
    cv2.destroyAllWindows()

    diff = smile_distance - neutral_distance
    smile_threshold = max(diff * 0.6, 8)
    calibration_manager.set_smile_calibration(neutral_distance, smile_threshold)
    print(f"✅ Smile distance : {smile_distance:.1f}")
    print(f"✅ Difference     : {diff:.1f}")
    print(f"✅ Threshold      : {smile_threshold:.1f}")
    print(f"✅ Triggers when  > {neutral_distance + smile_threshold:.1f}\n")


def auto_calibrate_head(cap, calibration_manager):
    print("\n📸 Head Calibration Starting...")
    print("Hold head STEADY for 3 seconds!")

    import mediapipe as mp
    mp_face_mesh = mp.solutions.face_mesh
    face_mesh    = mp_face_mesh.FaceMesh(refine_landmarks=True)

    cv2.namedWindow("Calibration", cv2.WINDOW_NORMAL)
    cv2.moveWindow("Calibration", 100, 100)
    cv2.resizeWindow("Calibration", 640, 480)

    neutral_samples = []
    start = time.time()
    while time.time() - start < 3:
        ret, frame = cap.read()
        if not ret:
            continue
        frame     = cv2.flip(frame, 1)
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results   = face_mesh.process(rgb_frame)
        if results.multi_face_landmarks:
            h, w, _ = frame.shape
            nose = results.multi_face_landmarks[0].landmark[1]
            nose_y = int(nose.y * h)
            neutral_samples.append(nose_y)
            cv2.circle(frame, (int(nose.x * w), nose_y), 6, (0, 255, 0), -1)
        remaining = int(3 - (time.time() - start))
        cv2.putText(frame, f"HOLD STEADY: {remaining}s", (150, 240),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 255), 3)
        cv2.imshow("Calibration", frame)
        cv2.waitKey(1)

    neutral_y = (sum(neutral_samples) / len(neutral_samples)
                 if neutral_samples else 240)
    cv2.destroyAllWindows()
    calibration_manager.set_head_calibration(neutral_y)
    print(f"✅ Head neutral: {neutral_y:.1f}\n")


def initial_calibration(cap, calibration_manager):
    print("\n" + "=" * 60)
    print("🎯 AUTOMATIC CALIBRATION")
    print("=" * 60)

    if not calibration_manager.is_calibrated('smile'):
        auto_calibrate_smile(cap, calibration_manager)
    else:
        cal = calibration_manager.get_smile_calibration()
        print(f"✅ Smile already calibrated:")
        print(f"   Neutral  : {cal['neutral_intensity']:.1f}")
        print(f"   Threshold: {cal['smile_threshold']:.1f}\n")

    if not calibration_manager.is_calibrated('head'):
        auto_calibrate_head(cap, calibration_manager)
    else:
        print("✅ Head already calibrated\n")

    print("=" * 60)
    print("✅ CALIBRATION COMPLETE!")
    print("=" * 60)
    print("\n🎤 Say: 'EYE', 'SMILE', 'HEAD', 'VOICE', or 'KEYBOARD'\n")


# ══════════════════════════════════════════════════════════════════════════════
# Entry point
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    print("=" * 60)
    print("🎯 FACE CONTROL SYSTEM")
    print("=" * 60)
    print("\n📋 Features:")
    print("   • 'EYE'      → Eye tracking + double blink to click")
    print("   • 'SMILE'    → Smile to right-click  +  eye tracking")
    print("   • 'HEAD'     → Head tilt to scroll + eye tracking")
    print("   • 'VOICE'    → Full voice command controller")
    print("   • 'KEYBOARD' → Floating on-screen keyboard + eye tracking")
    print("\nControls: Q = Stop current mode | Ctrl+C = Exit")
    print("=" * 60)

    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("❌ Cannot open webcam!")
        sys.exit(1)

    cap.set(cv2.CAP_PROP_FRAME_WIDTH,  640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    print("\n✅ Webcam ready!")

    calibration_manager = CalibrationManager()
    initial_calibration(cap, calibration_manager)

    # One shared eye tracker instance (reused across modes)
    eye_tracker = EyeTrackingMouse()

    current_mode = None
    stop_flag    = None
    thread       = None

    try:
        for new_mode in listen_for_commands():
            if new_mode == STOP_MOTIONQ_SIGNAL or app_shutdown_requested.is_set():
                print("\n🛑 Stopping MotionQ on voice request...")
                app_shutdown_requested.set()
                if stop_flag is not None:
                    stop_flag.set()
                if thread is not None and thread.is_alive():
                    thread.join(timeout=3)
                break

            if new_mode is None:
                continue

            if (
                thread is not None
                and thread.is_alive()
                and current_mode == new_mode
                and (new_mode != 3 or voice_mode_active.is_set())
            ):
                print("ℹ️  Already running this mode. Press Q to stop first.")
                continue

            # Stop whatever is running
            if thread is not None and thread.is_alive():
                print("\n⏸️  Stopping current mode...")
                stop_flag.set()
                thread.join(timeout=3)
                time.sleep(0.5)

            # Start new mode
            current_mode = new_mode
            stop_flag    = threading.Event()
            if current_mode == 3:
                voice_mic_released.clear()
                voice_mode_active.set()

            thread = threading.Thread(
                target=run_feature,
                args=(current_mode, cap, stop_flag,
                      calibration_manager, eye_tracker),
            )
            thread.daemon = True
            try:
                thread.start()
            except Exception:
                if current_mode == 3:
                    voice_mode_active.clear()
                raise
            time.sleep(0.3)

    except KeyboardInterrupt:
        print("\n\n⏹️  Shutting down...")
        if stop_flag:
            stop_flag.set()
        if thread:
            thread.join(timeout=2)

    finally:
        cap.release()
        cv2.destroyAllWindows()
        print("\n✅ Goodbye!\n")