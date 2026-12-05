# Car Video Agent — approved scope, 2026-11-19

The owner approved Node.js/HyperFrames reuse, creation after clicking Approve, and implementation in
one feature PR for phone testing. This is the video milestone only; Facebook publishing is unchanged.

Input: an approved ad, its selected processed photos, approved vehicle information and contact
configuration. Output: a local 1080×1920, 24-second MP4 with voice and music, poster, version metadata and run records.

Acceptance criteria:

- Approve queues the video without waiting for the render; draft saves do not render.
- A separate Videos section lists each car, status, poster and posted marker.
- The owner can play/download, edit text and photos, choose a look, re-make and recover a version.
- Typed requests use local Ollama and show proposed changes before explicit Apply or Dismiss.
- Reopening an ad marks its video changed; re-approval refreshes the source and retains manual edits.
- Render failures keep earlier versions. Restart recovers queued/interrupted work.
- Delete moves videos to a recoverable Recently deleted section.
- Layout findings prevent Ready status. No publishing or messaging action is performed.

Verification uses synthetic fixtures, HTTP integration tests, the local-model change benchmark and
a real render. Final phone acceptance still requires the owner to play, save and re-make a video
from the feature build on the iPhone. A PR does not deploy the feature to the live app.
