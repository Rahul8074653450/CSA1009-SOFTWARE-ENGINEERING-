from datetime import datetime
import time


class AlertManager:

    def __init__(self, persist_callback=None):
        self.alerts = []
        self.last_status = None
        self.last_alert_times = {}
        self.cooldown_seconds = 10
        self.persist_callback = persist_callback

    def check_event(self, status):

        event_details = {
            "Normal: One face detected": (
                "Face Detected",
                "One face was detected in the camera frame."
            ),

            "ALERT: No face detected": (
                "No Face Detected",
                "No face was detected in the camera frame."
            ),

            "REVIEW: Multiple faces detected": (
                "Multiple Faces Detected",
                "Multiple faces were detected. Invigilator review required."
            ),

            "REVIEW: Significant face movement": (
                "Significant Face Movement",
                "Significant face-position change detected. Invigilator review required."
            )
        }

        # Ignore statuses that are not recognized
        if status not in event_details:
            self.last_status = status
            return

        event, description = event_details[status]

        current_time = time.time()
        last_time = self.last_alert_times.get(event, 0)

        # Record the event only after its cooldown period
        if current_time - last_time >= self.cooldown_seconds:

            self.add_alert(event, description)

            self.last_alert_times[event] = current_time

        self.last_status = status

    def add_alert(self, event, description, severity="Medium"):

        alert = {
            "event": event,
            "description": description,
            "severity": severity,
            "timestamp": datetime.now().strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            "status": "Pending Review"
        }

        self.alerts.insert(0, alert)
        if callable(self.persist_callback):
            try:
                self.persist_callback(alert)
            except Exception:
                pass

    def get_alerts(self):
        return self.alerts

    def clear_alerts(self):
        self.alerts.clear()
        self.last_alert_times.clear()