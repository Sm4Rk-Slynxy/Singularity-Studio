Run python install_face_models.py to fetch the optional weights into the Studio data directory. YuNet and SFace are unmodified ONNX models from [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/48b10fa505aeb51fbd127fc60a5c660040e823b7/models).
Each model's license is included in this directory. The files were checked against the repository's Git LFS digests.
Studio uses the [OpenCV SFace example threshold](https://docs.opencv.org/4.x/d0/dd4/tutorial_dnn_face.html) for a review warning. It is not a probability or a guarantee of identity.
