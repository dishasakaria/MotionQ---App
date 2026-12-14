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
    DEFAULT_MODE_MODEL,
    SD_AVAILABLE,
    STRICT_GRAMMAR,
    StrictListener,
    acquire_single_instance,
    get_cached_vosk_model,
    resolve_resource_path,
    validate_vosk_model,
)

try:
    import pyttsx3
    _TTS_OK = True
except ImportError:
    pyttsx3 = None
    _TTS_OK = False

voice_mode_active = threading.Event()
voice_mic_released = threading.Event()
app_exit_requested = threading.Event()
_tts_lock = threading.Lock()
_tts_speaking = False
_tts_end_ts = 0.0


def is_mode_mic_suppressed() -> bool:
    return _tts_speaking or ((time.monotonic() - _tts_end_ts) < 0.35)


def speak_prompt(text: str):
    """Speak a calibration, status, or error prompt aloud synchronously."""
    global _tts_speaking, _tts_end_ts
    print(f"🔊 {text}")
    if not _TTS_OK:
        return
    with _tts_lock:
        _tts_speaking = True
        com_init = False
        engine = None
        try:
            try:
                import pythoncom
                pythoncom.CoInitialize()
                com_init = True
            except ImportError:
                pass
            engine = pyttsx3.init()
            engine.setProperty("rate", 165)
            engine.setProperty("volume", 0.9)
            engine.say(text)
            engine.runAndWait()
        except Exception as e:
            print(f"⚠️ TTS error: {e}")
        finally:
            if engine is not None:
                try:
                    engine.stop()
                except Exception:
                    pass
            if com_init:
                try:
                    import pythoncom
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
            _tts_end_ts = time.monotonic()
            _tts_speaking = False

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

QUIT_MODE = -1
RECALIBRATE_MODE = -2

VALID_COMMANDS = {
    'eye':               0,
    'smile':             1,
    'head':              2,
    'voice':             3,
    'keyboard':          4,   # ← NEW
    'quit motion':       QUIT_MODE,
    'quit motion q':     QUIT_MODE,
    'quit motion queue': QUIT_MODE,
    'quit motion cue':   QUIT_MODE,
    'quit motion you':   QUIT_MODE,
    'recalibrate':       RECALIBRATE_MODE,
}

MODE_NAMES = {
    0: "👁️  Eye Tracking",
    1: "👁️😊 Eye + Smile",
    2: "🔄 Head Scroll",
    3: "🎙️ Voice Commands",
    4: "⌨️  Virtual Keyboard",   # ← NEW
}

MODE_SPOKEN_NAMES = {
    0: "eye tracking",
    1: "smile",
    2: "head scroll",
    3: "voice",
    4: "keyboard",
}


# ══════════════════════════════════════════════════════════════════════════════
# Voice recognition listeners (for switching modes)
# ══════════════════════════════════════════════════════════════════════════════


def _listen_with_pyaudio_vosk(confidence_threshold: float = 0.70):
    """Fallback offline mode listener using PyAudio when sounddevice is unavailable."""
    if not PYAUDIO_AVAILABLE:
        raise RuntimeError("Neither sounddevice nor PyAudio is available.")

    model = get_cached_vosk_model(DEFAULT_MODE_MODEL, allow_download=False)
    if model is None and DEFAULT_MODE_MODEL != "model":
        model = get_cached_vosk_model("model", allow_download=False)
    if model is None:
        model_path = resolve_resource_path("model")
        valid, err_msg = validate_vosk_model(model_path)
        if not valid:
            raise RuntimeError(err_msg)
        model = Model(model_path)

    grammar = json.dumps(STRICT_GRAMMAR)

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
        while not app_exit_requested.is_set():
            if voice_mode_active.is_set():
                close_mic(p, stream)
                p, stream = None, None
                voice_mic_released.set()
                while voice_mode_active.is_set() and not app_exit_requested.is_set():
                    time.sleep(0.05)
                if app_exit_requested.is_set():
                    return
                voice_mic_released.clear()
                while not voice_mode_active.is_set() and not app_exit_requested.is_set():
                    try:
                        p, stream = open_mic()
                        consecutive_errors = 0
                        break
                    except Exception as e:
                        print(f"⚠️ Waiting for microphone: {e}")
                        time.sleep(1)
                if app_exit_requested.is_set():
                    return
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

            if voice_mode_active.is_set() or app_exit_requested.is_set():
                continue

            if is_mode_mic_suppressed():
                if hasattr(rec, "Reset"):
                    rec.Reset()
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
                if text == "[unk]" or text not in VALID_COMMANDS:
                    print(f"🚫 Rejected mode (not exact command): {text!r}")
                    continue

                if word_results:
                    if len(word_results) != len(words):
                        print(f"🚫 Rejected mode (token count mismatch): {text!r}")
                        continue
                    token_ok = True
                    for tok, expected in zip(word_results, words):
                        if tok.get("word", "").lower() != expected:
                            print(f"🚫 Rejected mode (token mismatch): {text!r}")
                            token_ok = False
                            break
                        if "conf" in tok:
                            conf = float(tok["conf"])
                            if conf < confidence_threshold:
                                print(f"🚫 Rejected mode '{text}' (conf={conf:.2f} < {confidence_threshold:.2f})")
                                token_ok = False
                                break
                    if not token_ok:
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
    print(f"\n⏳ Loading Vosk model ({DEFAULT_MODE_MODEL}, OFFLINE)...")

    if SD_AVAILABLE:
        listener = StrictListener(
            model_name=DEFAULT_MODE_MODEL,
            cooldown=2.5,
            confidence_threshold=confidence_threshold,
            is_muted_fn=is_mode_mic_suppressed,
            diagnostics=diagnostics,
        )
        if listener.ready:
            print(f"✅ Vosk Voice System Ready (OFFLINE, sounddevice, model={listener.model_name})")
            print("🔊 Listening for mode commands...\n")
            first_run = True
            while not app_exit_requested.is_set():
                if voice_mode_active.is_set():
                    voice_mic_released.set()
                    while voice_mode_active.is_set() and not app_exit_requested.is_set():
                        time.sleep(0.05)
                    if app_exit_requested.is_set():
                        return
                    voice_mic_released.clear()
                    first_run = False
                    continue

                with contextlib.closing(
                    listener.listen(stop_event=voice_mode_active, calibrate_first=first_run)
                ) as mode_gen:
                    for word in mode_gen:
                        if app_exit_requested.is_set():
                            return
                        if voice_mode_active.is_set():
                            break
                        if word in VALID_COMMANDS:
                            yield VALID_COMMANDS[word]
                    first_run = False
                if app_exit_requested.is_set():
                    return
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
        while not app_exit_requested.is_set():
            try:
                if voice_mode_active.is_set():
                    microphone = None
                    voice_mic_released.set()
                    while voice_mode_active.is_set() and not app_exit_requested.is_set():
                        time.sleep(0.1)
                    if app_exit_requested.is_set():
                        return
                    voice_mic_released.clear()
                    microphone = sr.Microphone()
                    continue

                with microphone as source:
                    print("🎤 Ready for mode command...")
                    audio = recognizer.listen(source, timeout=2, phrase_time_limit=3)

                if voice_mode_active.is_set() or app_exit_requested.is_set():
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

            if result == 'RECALIBRATE':
                recalibrate_all(cap, calibration_manager)
            elif result == 'QUIT_MOTION':
                app_exit_requested.set()

        except Exception as e:
            print(f"❌ Voice mode error: {e}")
            speak_prompt("Voice mode encountered an error.")
            traceback.print_exc()

        finally:
            if not app_exit_requested.is_set():
                voice_mode_active.clear()

        if not app_exit_requested.is_set():
            if result == 'EYE':
                print("\n🔀 Voice → Eye Tracking mode\n")
                stop_flag.clear()
                eye_tracker.run_modular(cap, stop_flag)
            elif result == 'SMILE':
                print("\n🔀 Voice → Smile mode\n")
                stop_flag.clear()
                run_smile_control(cap, stop_flag, calibration_manager, eye_tracker=eye_tracker)
            elif result == 'HEAD':
                print("\n🔀 Voice → Head Scroll mode\n")
                stop_flag.clear()
                run_head_control(cap, stop_flag, calibration_manager, eye_tracker=eye_tracker)
            elif result == 'KEYBOARD':
                print("\n🔀 Voice → Keyboard mode\n")
                stop_flag.clear()
                run_keyboard_mode(
                    cap, stop_flag, eye_tracker=eye_tracker
                )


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
    speak_prompt("Starting smile calibration. Please keep a neutral face for 3 seconds.")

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

    try:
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
        speak_prompt("Now smile big for 3 seconds.")
        time.sleep(0.3)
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
    finally:
        try:
            face_mesh.close()
        except Exception:
            pass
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
    speak_prompt("Starting head calibration. Hold your head steady looking at the center for 3 seconds.")

    import mediapipe as mp
    mp_face_mesh = mp.solutions.face_mesh
    face_mesh    = mp_face_mesh.FaceMesh(refine_landmarks=True)

    try:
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
    finally:
        try:
            face_mesh.close()
        except Exception:
            pass
        cv2.destroyAllWindows()

    calibration_manager.set_head_calibration(neutral_y)
    print(f"✅ Head neutral: {neutral_y:.1f}\n")


def recalibrate_all(cap, calibration_manager):
    """Run full smile + head recalibration hands-free by voice."""
    auto_calibrate_smile(cap, calibration_manager)
    auto_calibrate_head(cap, calibration_manager)
    speak_prompt("Recalibration complete. Say eye, smile, head, voice, or keyboard.")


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
    speak_prompt("MotionQ ready. Say eye, smile, head, voice, or keyboard.")
    print("\n🎤 Say: 'EYE', 'SMILE', 'HEAD', 'VOICE', 'KEYBOARD', 'RECALIBRATE', or 'QUIT MOTION'\n")


# ══════════════════════════════════════════════════════════════════════════════
# Entry point
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    if not acquire_single_instance("App"):
        print("ℹ️  MotionQ is already running.")
        sys.exit(0)

    print("=" * 60)
    print("🎯 FACE CONTROL SYSTEM")
    print("=" * 60)
    print("\n📋 Features:")
    print("   • 'EYE'         → Eye tracking + double blink to click")
    print("   • 'SMILE'       → Smile to right-click  +  eye tracking")
    print("   • 'HEAD'        → Head tilt to scroll + eye tracking")
    print("   • 'VOICE'       → Full voice command controller")
    print("   • 'KEYBOARD'    → Floating on-screen keyboard + eye tracking")
    print("   • 'RECALIBRATE' → Re-run smile & head calibration")
    print("   • 'QUIT MOTION' → Exit MotionQ completely")
    print("\nControls: Say a mode name or 'quit motion' (or Q / Ctrl+C)")
    print("=" * 60)

    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        speak_prompt("Cannot open webcam. Please check your camera.")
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
        with contextlib.closing(listen_for_commands()) as cmd_gen:
            for new_mode in cmd_gen:
                if app_exit_requested.is_set():
                    break
                if new_mode is None:
                    continue

                if new_mode == QUIT_MODE:
                    print("\n⏹️  'QUIT MOTION' received — closing MotionQ...")
                    if thread is not None and thread.is_alive():
                        stop_flag.set()
                        thread.join(timeout=3)
                    app_exit_requested.set()
                    speak_prompt("Closing MotionQ.")
                    break

                if new_mode == RECALIBRATE_MODE:
                    if thread is not None and thread.is_alive():
                        stop_flag.set()
                        thread.join(timeout=3)
                        time.sleep(0.3)
                    current_mode = None
                    recalibrate_all(cap, calibration_manager)
                    continue

                if (
                    thread is not None
                    and thread.is_alive()
                    and current_mode == new_mode
                    and (new_mode != 3 or voice_mode_active.is_set())
                ):
                    speak_prompt(f"Already in {MODE_SPOKEN_NAMES.get(new_mode, 'that')} mode.")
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
        app_exit_requested.set()
        if stop_flag:
            stop_flag.set()
        if thread:
            thread.join(timeout=2)

    finally:
        app_exit_requested.set()
        if stop_flag:
            stop_flag.set()
        if thread and thread.is_alive():
            thread.join(timeout=3)
        cap.release()
        cv2.destroyAllWindows()
        print("\n✅ Goodbye!\n")