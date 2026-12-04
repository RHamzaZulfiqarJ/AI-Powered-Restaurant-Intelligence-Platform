"""Frame annotation, face anonymisation and annotated video output (Module 1.4)."""

from restaurant_ai.annotation.draw import AnnotationStyle, annotate
from restaurant_ai.annotation.face_detector import YuNetFaceDetector
from restaurant_ai.annotation.privacy import BlurMethod, PrivacyFilter, blur_faces, face_region
from restaurant_ai.annotation.video import VideoSink

__all__ = [
    "AnnotationStyle",
    "BlurMethod",
    "PrivacyFilter",
    "VideoSink",
    "YuNetFaceDetector",
    "annotate",
    "blur_faces",
    "face_region",
]
