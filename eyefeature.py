import cv2
import mediapipe as mp
import pyautogui
import numpy as np
from collections import deque
import time

pyautogui.FAILSAFE = False
pyautogui.PAUSE = 0.001

class EyeTrackingMouse:
    def __init__(self, smoothing_frames=7, sensitivity=3.0, jitter_deadzone_px=2.0):
        self.mp_face_mesh = mp.solutions.face_mesh
        self.face_mesh = self.mp_face_mesh.FaceMesh(
            max_num_faces=1,
            refine_landmarks=True,
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5
        )
        
        self.screen_w, self.screen_h = pyautogui.size()
        self.smoothing_frames = smoothing_frames
        self.x_coords = deque(maxlen=smoothing_frames)
        self.y_coords = deque(maxlen=smoothing_frames)
        self.sensitivity = sensitivity
        self.jitter_deadzone_px = float(jitter_deadzone_px)
        self._last_cursor_x = None
        self._last_cursor_y = None
        
        self.blink_threshold = 0.018
        self.blink_open_threshold = 0.022

        # Distance-invariant Eye Aspect Ratio (EAR) adaptive baseline & state
        self._open_ear = None
        self._using_ear = False
        self._last_metric = 0.0
        self._last_close_thr = 0.17

        # Double Blink State Machine (OPEN -> CLOSED -> OPEN cycles)
        self.blink_state = "IDLE"
        self.blink_start_time = 0.0
        self.blink_end_time = 0.0
        self.double_blink_window = 1.25
        self.min_blink_duration = 0.025
        self.max_blink_duration = 0.80
        self.min_inter_blink_gap = 0.04
        self.click_cooldown_sec = 0.70
        self._last_click_time = 0.0
        self._eyes_closed = False
        self._wait_for_open = False
        
        self.last_message = ""
        self.last_message_color = (255, 255, 255)
        self.last_message_frames = 0
        
        # Eye landmarks
        self.LEFT_EYE_TOP = 159
        self.LEFT_EYE_BOTTOM = 145
        self.RIGHT_EYE_TOP = 386
        self.RIGHT_EYE_BOTTOM = 374
        self.LEFT_EYE_EAR_PAIRS = ((160, 144), (158, 153))
        self.RIGHT_EYE_EAR_PAIRS = ((385, 380), (387, 373))
        self.LEFT_EYE_CORNERS = (33, 133)
        self.RIGHT_EYE_CORNERS = (362, 263)
        self.LEFT_IRIS = [474, 475, 476, 477]
        self.RIGHT_IRIS = [469, 470, 471, 472]
        
        self.is_calibrated = False
        self.iris_range_x = None
        self.iris_range_y = None

    def reset_blink_state(self):
        """Reset transient blink FSM state between sessions/modes."""
        self.blink_state = "IDLE"
        self.blink_start_time = 0.0
        self.blink_end_time = 0.0
        self._eyes_closed = False
        self._wait_for_open = False
        self._open_ear = None
        
    def get_iris_position(self, landmarks, frame_w, frame_h):
        left_iris_x = np.mean([landmarks[i].x for i in self.LEFT_IRIS])
        left_iris_y = np.mean([landmarks[i].y for i in self.LEFT_IRIS])
        right_iris_x = np.mean([landmarks[i].x for i in self.RIGHT_IRIS])
        right_iris_y = np.mean([landmarks[i].y for i in self.RIGHT_IRIS])
        
        avg_x = (left_iris_x + right_iris_x) / 2
        avg_y = (left_iris_y + right_iris_y) / 2
        
        return avg_x, avg_y

    @staticmethod
    def _landmark_dist(a, b, frame_w, frame_h):
        return float(np.hypot((a.x - b.x) * frame_w, (a.y - b.y) * frame_h))
    
    def detect_blink(self, landmarks, frame_h, frame_w=None):
        w = frame_w if frame_w else int(round(max(frame_h, 1) * 4 / 3))
        h = max(frame_h, 1)

        l_outer, l_inner = landmarks[self.LEFT_EYE_CORNERS[0]], landmarks[self.LEFT_EYE_CORNERS[1]]
        r_outer, r_inner = landmarks[self.RIGHT_EYE_CORNERS[0]], landmarks[self.RIGHT_EYE_CORNERS[1]]

        # Prefer distance-invariant EAR when eye corner landmarks are present;
        # fall back to normalized vertical height for minimal synthetic fixtures.
        if abs(l_outer.x - l_inner.x) > 0.005 and abs(r_outer.x - r_inner.x) > 0.005:
            l_w = max(1e-6, self._landmark_dist(l_outer, l_inner, w, h))
            r_w = max(1e-6, self._landmark_dist(r_outer, r_inner, w, h))
            l_v = sum(self._landmark_dist(landmarks[t], landmarks[b], w, h) for t, b in self.LEFT_EYE_EAR_PAIRS) / len(self.LEFT_EYE_EAR_PAIRS)
            r_v = sum(self._landmark_dist(landmarks[t], landmarks[b], w, h) for t, b in self.RIGHT_EYE_EAR_PAIRS) / len(self.RIGHT_EYE_EAR_PAIRS)
            ear = ((l_v / l_w) + (r_v / r_w)) / 2.0

            if self._open_ear is None:
                self._open_ear = max(0.20, min(0.36, ear))

            close_thr = min(0.23, max(0.14, self._open_ear * 0.74))
            open_thr = min(0.26, max(0.17, self._open_ear * 0.86))
            self._using_ear = True
            self._last_metric = ear
            self._last_close_thr = close_thr

            if self._eyes_closed:
                if ear >= open_thr:
                    self._eyes_closed = False
            else:
                if ear < close_thr:
                    self._eyes_closed = True
                elif ear >= open_thr:
                    self._open_ear = 0.96 * self._open_ear + 0.04 * min(0.38, ear)
            return self._eyes_closed

        left_eye_height = abs(landmarks[self.LEFT_EYE_TOP].y - landmarks[self.LEFT_EYE_BOTTOM].y) * h
        right_eye_height = abs(landmarks[self.RIGHT_EYE_TOP].y - landmarks[self.RIGHT_EYE_BOTTOM].y) * h
        avg_eye_height = (left_eye_height + right_eye_height) / 2
        ratio = avg_eye_height / h
        self._using_ear = False
        self._last_metric = ratio
        self._last_close_thr = self.blink_threshold
        if self._eyes_closed:
            if ratio >= self.blink_open_threshold:
                self._eyes_closed = False
        else:
            if ratio < self.blink_threshold:
                self._eyes_closed = True
        return self._eyes_closed
    
    def smooth_coordinates(self, x, y):
        self.x_coords.append(x)
        self.y_coords.append(y)
        return np.mean(self.x_coords), np.mean(self.y_coords)
    
    def map_to_screen(self, iris_x, iris_y, frame_w, frame_h):
        center_x, center_y = 0.5, 0.5
        offset_x = (iris_x - center_x) * self.sensitivity
        offset_y = (iris_y - center_y) * self.sensitivity
        
        if abs(offset_x) > 0.1:
            offset_x = np.sign(offset_x) * (abs(offset_x) ** 1.2)
        if abs(offset_y) > 0.1:
            offset_y = np.sign(offset_y) * (abs(offset_y) ** 1.2)
        
        screen_x = self.screen_w / 2 + offset_x * self.screen_w
        screen_y = self.screen_h / 2 + offset_y * self.screen_h
        
        screen_x = max(0, min(self.screen_w - 1, screen_x))
        screen_y = max(0, min(self.screen_h - 1, screen_y))
        
        return screen_x, screen_y

    def process_frame(self, frame):
        """
        Process a single frame for eye tracking + blink detection.
        Moves the mouse and handles double-blink click.
        Draws debug info on the frame and returns it.
        Call this from any loop that already has a frame.
        """
        frame_h, frame_w, _ = frame.shape
        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        results = self.face_mesh.process(rgb_frame)

        smooth_x = smooth_y = None

        if results.multi_face_landmarks:
            landmarks = results.multi_face_landmarks[0].landmark

            iris_x, iris_y = self.get_iris_position(landmarks, frame_w, frame_h)
            screen_x, screen_y = self.map_to_screen(iris_x, iris_y, frame_w, frame_h)
            smooth_x, smooth_y = self.smooth_coordinates(screen_x, screen_y)

            is_blinking = self.detect_blink(landmarks, frame_h, frame_w)

            if not is_blinking and self.blink_state != "WAIT_FOR_2":
                if (
                    self._last_cursor_x is None
                    or self._last_cursor_y is None
                    or abs(smooth_x - self._last_cursor_x) >= self.jitter_deadzone_px
                    or abs(smooth_y - self._last_cursor_y) >= self.jitter_deadzone_px
                ):
                    pyautogui.moveTo(smooth_x, smooth_y, duration=0.005)
                    self._last_cursor_x = smooth_x
                    self._last_cursor_y = smooth_y

            current_time = time.monotonic()

            # Double blink state machine: requires two distinct OPEN -> CLOSED -> OPEN cycles
            if self.blink_state == "IDLE":
                if not is_blinking:
                    self._wait_for_open = False
                elif not self._wait_for_open:
                    self.blink_state = "BLINK_1"
                    self.blink_start_time = current_time

            elif self.blink_state == "BLINK_1":
                if is_blinking:
                    if (current_time - self.blink_start_time) > self.max_blink_duration:
                        # Prolonged eye closure — ignore and wait until eyes reopen
                        self.blink_state = "IDLE"
                        self._wait_for_open = True
                else:
                    duration = current_time - self.blink_start_time
                    if self.min_blink_duration <= duration <= self.max_blink_duration:
                        self.blink_state = "WAIT_FOR_2"
                        self.blink_end_time = current_time
                    else:
                        self.blink_state = "IDLE"

            elif self.blink_state == "WAIT_FOR_2":
                gap = current_time - self.blink_end_time
                if gap > self.double_blink_window:
                    self.blink_state = "IDLE"
                elif is_blinking:
                    if gap < self.min_inter_blink_gap:
                        # Re-closed too quickly (mid-blink flutter); treat as single closure
                        self.blink_state = "IDLE"
                        self._wait_for_open = True
                    else:
                        self.blink_state = "BLINK_2"
                        self.blink_start_time = current_time

            elif self.blink_state == "BLINK_2":
                if is_blinking:
                    if (current_time - self.blink_start_time) > self.max_blink_duration:
                        self.blink_state = "IDLE"
                        self._wait_for_open = True
                else:
                    duration = current_time - self.blink_start_time
                    if (
                        self.min_blink_duration <= duration <= self.max_blink_duration
                        and (current_time - self._last_click_time) >= self.click_cooldown_sec
                    ):
                        try:
                            pyautogui.click()
                            self._last_click_time = current_time
                            self.last_message = "✅ DOUBLE BLINK CLICK!"
                            self.last_message_color = (0, 255, 0)
                            self.last_message_frames = 30
                            print("✅ Double Blink -> CLICK!")
                        except Exception as e:
                            print(f"Click error: {e}")
                    self.blink_state = "IDLE"
                    self._wait_for_open = False

            # Draw debug overlay
            status_color = (100, 100, 100)
            if self.blink_state == "WAIT_FOR_2":
                status_color = (0, 255, 255)
            elif is_blinking:
                status_color = (0, 0, 255)

            cv2.circle(frame, (30, 30), 10, status_color, -1)
            metric_lbl = (
                f"EAR:{self._last_metric:.2f}<{self._last_close_thr:.2f}"
                if self._using_ear
                else f"R:{self._last_metric:.3f}<{self._last_close_thr:.3f}"
            )
            state_label = (
                "BLINK 1 OK - BLINK AGAIN!"
                if self.blink_state == "WAIT_FOR_2"
                else self.blink_state
            )
            cv2.putText(frame, f"Eye: {state_label} ({metric_lbl})", (50, 36),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, status_color, 1)

            if self.last_message_frames > 0:
                cv2.putText(frame, self.last_message, (frame_w // 2 - 150, 100),
                            cv2.FONT_HERSHEY_SIMPLEX, 1.0, self.last_message_color, 3)
                self.last_message_frames -= 1
        else:
            self._eyes_closed = False
            self.blink_state = "IDLE"
            self._wait_for_open = False
            cv2.putText(frame, "No face (eye)", (10, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)

        return frame

    def run_modular(self, cap, stop_flag):
        """Standalone eye tracking loop (eye-only mode)."""
        self.reset_blink_state()
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        
        print("👁️ Eye Tracking Active!")
        print("Move eyes to control cursor, DOUBLE BLINK to click")
        print("Press Q to quit\n")
        
        cv2.namedWindow('Eye Tracking - Q to Quit', cv2.WINDOW_NORMAL)
        cv2.moveWindow('Eye Tracking - Q to Quit', 100, 100)
        cv2.resizeWindow('Eye Tracking - Q to Quit', 640, 480)
        
        try:
            while cap.isOpened() and not stop_flag.is_set():
                success, frame = cap.read()
                if not success:
                    break
                
                frame = cv2.flip(frame, 1)
                frame = self.process_frame(frame)  # ← uses shared method
                
                cv2.imshow('Eye Tracking - Q to Quit', frame)
                
                key = cv2.waitKey(1) & 0xFF
                if key == ord('q'):
                    break
                elif key == ord('c'):
                    self.x_coords.clear()
                    self.y_coords.clear()
                    self._last_cursor_x = None
                    self._last_cursor_y = None
                    print("Calibration reset")
        finally:
            cv2.destroyAllWindows()