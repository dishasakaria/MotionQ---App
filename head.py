import os
import time
import cv2
import mediapipe as mp
import pyautogui


def run_head_control(
    cap,
    stop_flag,
    calibration_manager,
    eye_tracker=None,
    scroll_threshold: float = 20.0,
    release_threshold: float = 12.0,
    scroll_amount: int = 2,
    scroll_interval: float = 0.15,
    wheel_unit: int | None = None,
    debug_hud: bool = True,
    debug_log_interval: float = 0.5,
):
    """
    Head-tilt scrolling controller.
    When eye_tracker is provided, captures each frame once and runs both
    eye tracking (cursor + double-blink click) and head scrolling on the same frame.

    Note on Windows: pyautogui.scroll(n) passes n directly as MOUSEEVENTF_WHEEL
    dwData, where one standard Windows wheel notch (WHEEL_DELTA) is 120.
    wheel_unit defaults to 60 on Windows so scroll_amount=2 sends 120 (1 notch).
    """
    pyautogui.FAILSAFE = False
    mp_face_mesh = mp.solutions.face_mesh
    face_mesh = mp_face_mesh.FaceMesh(refine_landmarks=True)

    try:
        # Set smaller resolution
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

        SCROLL_THRESHOLD = float(scroll_threshold)
        RELEASE_THRESHOLD = min(float(release_threshold), SCROLL_THRESHOLD)
        SCROLL_AMOUNT = int(scroll_amount)
        SCROLL_INTERVAL = float(scroll_interval)
        WHEEL_UNIT = (60 if os.name == "nt" else 1) if wheel_unit is None else int(wheel_unit)
        EFFECTIVE_SCROLL = max(1, SCROLL_AMOUNT * WHEEL_UNIT)

        # Get saved calibration (must exist from startup)
        calibration = calibration_manager.get_head_calibration()

        if not calibration:
            print("❌ ERROR: Head not calibrated! This should not happen.")
            return

        neutral_y = calibration['neutral_y']
        print(f"✅ Using saved head calibration: neutral_y={neutral_y:.1f}")
        print(
            f"Head movement scroll active! "
            f"(eye_tracking={'ON' if eye_tracker else 'OFF'}, "
            f"threshold=±{SCROLL_THRESHOLD:.0f}, release=±{RELEASE_THRESHOLD:.0f}, "
            f"amount={SCROLL_AMOUNT} ({EFFECTIVE_SCROLL} dwData), interval={int(SCROLL_INTERVAL * 1000)}ms)"
        )

        cv2.namedWindow("Head Scroll Control - Q to Quit", cv2.WINDOW_NORMAL)
        cv2.moveWindow("Head Scroll Control - Q to Quit", 100, 100)
        cv2.resizeWindow("Head Scroll Control - Q to Quit", 640, 480)

        scroll_state = "NEUTRAL"
        last_scroll_time = 0.0
        last_debug_log_time = 0.0
        text_y = 80 if eye_tracker is not None else 50

        while not stop_flag.is_set():
            ret, frame = cap.read()
            if not ret:
                break

            frame = cv2.flip(frame, 1)
            # Convert raw frame for head tracking before eye overlay drawing
            rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

            if eye_tracker is not None:
                frame = eye_tracker.process_frame(frame)

            results = face_mesh.process(rgb_frame)
            scrolled_now = False
            executed_delta = 0

            if results.multi_face_landmarks:
                face_landmarks = results.multi_face_landmarks[0]
                h, w, _ = frame.shape
                nose = face_landmarks.landmark[1]
                nose_y = int(nose.y * h)

                dy = nose_y - neutral_y

                # Hysteresis deadband prevents chatter near threshold
                if scroll_state == "NEUTRAL":
                    if dy > SCROLL_THRESHOLD:
                        scroll_state = "DOWN"
                    elif dy < -SCROLL_THRESHOLD:
                        scroll_state = "UP"
                elif scroll_state == "DOWN":
                    if dy < -SCROLL_THRESHOLD:
                        scroll_state = "UP"
                    elif dy <= RELEASE_THRESHOLD:
                        scroll_state = "NEUTRAL"
                elif scroll_state == "UP":
                    if dy > SCROLL_THRESHOLD:
                        scroll_state = "DOWN"
                    elif dy >= -RELEASE_THRESHOLD:
                        scroll_state = "NEUTRAL"

                now = time.monotonic()
                if scroll_state == "DOWN":
                    status = "Scrolling Down"
                    if (now - last_scroll_time) >= SCROLL_INTERVAL:
                        try:
                            pyautogui.scroll(-EFFECTIVE_SCROLL)
                            last_scroll_time = now
                            scrolled_now = True
                            executed_delta = -EFFECTIVE_SCROLL
                        except Exception as e:
                            print(f"❌ Head scroll down error: {e}")
                elif scroll_state == "UP":
                    status = "Scrolling Up"
                    if (now - last_scroll_time) >= SCROLL_INTERVAL:
                        try:
                            pyautogui.scroll(EFFECTIVE_SCROLL)
                            last_scroll_time = now
                            scrolled_now = True
                            executed_delta = EFFECTIVE_SCROLL
                        except Exception as e:
                            print(f"❌ Head scroll up error: {e}")
                else:
                    status = "Neutral"

                if debug_hud:
                    cv2.putText(
                        frame,
                        f"NoseY:{nose_y} Neutral:{neutral_y:.1f} dy:{dy:+.1f}",
                        (20, text_y),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        (255, 255, 255),
                        2,
                    )
                    cv2.putText(
                        frame,
                        f"Thresh:+-{SCROLL_THRESHOLD:.0f} Rel:+-{RELEASE_THRESHOLD:.0f} | {status}",
                        (20, text_y + 26),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        (0, 255, 255) if scroll_state != "NEUTRAL" else (200, 200, 200),
                        2,
                    )
                    cv2.putText(
                        frame,
                        f"Scroll: {'YES (' + str(executed_delta) + ')' if scrolled_now else 'NO'}",
                        (20, text_y + 52),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        (0, 255, 0) if scrolled_now else (160, 160, 160),
                        2,
                    )
                    if (now - last_debug_log_time) >= debug_log_interval:
                        print(
                            f"[HEAD DEBUG] nose_y={nose_y} neutral_y={neutral_y:.1f} "
                            f"dy={dy:+.1f} thresh=±{SCROLL_THRESHOLD:.0f} "
                            f"state={scroll_state} scrolled={scrolled_now} ({executed_delta})"
                        )
                        last_debug_log_time = now
                else:
                    cv2.putText(
                        frame,
                        f"dy: {int(dy)} {status}",
                        (30, text_y),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.7,
                        (255, 255, 255),
                        2,
                    )
            else:
                scroll_state = "NEUTRAL"
                cv2.putText(
                    frame,
                    "No face detected.",
                    (20, text_y),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.7,
                    (0, 0, 255),
                    2,
                )

            if eye_tracker is not None:
                h, w, _ = frame.shape
                cv2.putText(
                    frame,
                    "EYE + HEAD",
                    (w - 150, 25),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (0, 255, 128),
                    2,
                )

            cv2.imshow("Head Scroll Control - Q to Quit", frame)

            key = cv2.waitKey(1) & 0xFF
            if key == ord('q'):
                break
    finally:
        try:
            face_mesh.close()
        except Exception:
            pass
        cv2.destroyAllWindows()


def run_head_eye_control(
    cap,
    stop_flag,
    calibration_manager,
    eye_tracker,
    scroll_threshold: float = 20.0,
    release_threshold: float = 12.0,
    scroll_amount: int = 2,
    scroll_interval: float = 0.15,
    wheel_unit: int | None = None,
    debug_hud: bool = True,
    debug_log_interval: float = 0.5,
):
    """Explicit alias for combined eye tracking + head scrolling mode."""
    return run_head_control(
        cap,
        stop_flag,
        calibration_manager,
        eye_tracker=eye_tracker,
        scroll_threshold=scroll_threshold,
        release_threshold=release_threshold,
        scroll_amount=scroll_amount,
        scroll_interval=scroll_interval,
        wheel_unit=wheel_unit,
        debug_hud=debug_hud,
        debug_log_interval=debug_log_interval,
    )
