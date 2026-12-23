
import cv2

camera = cv2.VideoCapture(0)

if not camera.isOpened():
    print("Error: Webcam could not be opened.")
else:
    print("Webcam connected successfully.")
    print("Press Q to close the camera window.")

    while True:
        success, frame = camera.read()

        if not success:
            print("Error: Could not read webcam video.")
            break

        cv2.imshow("ProctorSecure - Camera Test", frame)

        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

camera.release()
cv2.destroyAllWindows()
