import cv2
import base64

from behavior_analysis import BehaviorAnalyzer
from alert_manager import AlertManager


class CameraManager:

    def __init__(self):
        self.camera = None
        self.analyzer = BehaviorAnalyzer()
        self.alert_manager = AlertManager()

    def start_camera(self):
        if self.camera is None or not self.camera.isOpened():
            self.camera = cv2.VideoCapture(0)

        return self.camera.isOpened()

    def get_frame(self):
        if self.camera is None or not self.camera.isOpened():
            return None

        success, frame = self.camera.read()

        if not success:
            return None

        # Analyze the webcam frame
        frame, result = self.analyzer.analyze_frame(frame)

        # Check whether an alert should be recorded
        self.alert_manager.check_event(result["status"])

        # Convert the analyzed frame to JPEG
        success, buffer = cv2.imencode(".jpg", frame)

        if not success:
            return None

        encoded_frame = base64.b64encode(
            buffer.tobytes()
        ).decode("utf-8")

        return {
            "image": encoded_frame,
            "face_count": result["face_count"],
            "status": result["status"]
        }

    def stop_camera(self):
        if self.camera is not None:
            self.camera.release()
            self.camera = None 