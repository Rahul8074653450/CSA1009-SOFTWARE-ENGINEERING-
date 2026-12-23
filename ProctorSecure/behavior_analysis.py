import cv2
import os


class BehaviorAnalyzer:

    def __init__(self):
        cascade_path = os.path.join(
            os.path.dirname(__file__),
            "models",
            "haarcascade_frontalface_default.xml"
        )

        if not os.path.exists(cascade_path):
            raise FileNotFoundError(
                f"Face detection XML file not found: {cascade_path}"
            )

        self.cascade_path = cascade_path
        self.face_detector = None
        if hasattr(cv2, "CascadeClassifier"):
            detector = cv2.CascadeClassifier(cascade_path)
            if not detector.empty():
                self.face_detector = detector

    def _detect_faces_fallback(self, frame):
        """Fallback region detector for OpenCV 5.x builds without CascadeClassifier."""
        if frame is None or frame.size == 0:
            return []
        ycrcb = cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb)
        mask = cv2.inRange(ycrcb, (0, 133, 77), (255, 173, 127))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        faces = []
        for cnt in contours:
            x, y, w, h = cv2.boundingRect(cnt)
            if w >= 50 and h >= 50 and 0.6 <= (w / float(h)) <= 1.6:
                faces.append((x, y, w, h))
        return faces

    def analyze_frame(self, frame):

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        if self.face_detector is not None:
            faces = self.face_detector.detectMultiScale(
                gray,
                scaleFactor=1.1,
                minNeighbors=5,
                minSize=(50, 50)
            )
        else:
            faces = self._detect_faces_fallback(frame)

        face_count = len(faces)

        for (x, y, w, h) in faces:
            cv2.rectangle(
                frame,
                (x, y),
                (x + w, y + h),
                (0, 200, 0),
                2
            )

        if face_count == 0:
            status = "ALERT: No face detected"

        elif face_count > 1:
            status = "REVIEW: Multiple faces detected"

        else:
            status = "Normal: One face detected"

        color = (0, 0, 255) if face_count != 1 else (0, 180, 0)

        cv2.putText(
            frame,
            status,
            (20, 35),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            color,
            2
        )

        return frame, {
            "face_count": face_count,
            "status": status
        }